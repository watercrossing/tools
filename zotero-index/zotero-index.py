#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# ///
"""Query a Zotero library offline, from a Better BibTeX auto-export ("BetterBibTeX JSON", with "Keep updated" on).

No Zotero install, no web API, no API key: the export is the only input, e.g. synced to other machines by a cloud drive.
Attachment paths in the export are absolute paths on the exporting host, often Windows; a [path_map] in the config rewrites them for this one.

The config can name several exports, e.g. one per machine that writes one: each run stats them all and uses the most recently modified.

Optionally, a [sidecars] directory holds files generated per citekey, <citekey>.md (a full-text transcript) and <citekey>.json (a structured
summary): show lists them with the summary's abstract, summary prints the summary as compact text, outline gives the transcript's headings with
line ranges, so that a reader can go from the record to the abstract to one section without reading the whole paper.

A slim index is cached per export under $XDG_CACHE_HOME/zotero-index/. Every run stats the export (and the config) once and rebuilds the index
only if mtime or size changed, so an export sitting on a slow FUSE mount is read only when it has actually changed. The index file's first line
is a small header holding those stat values, so a fresh index is detected without parsing the rest.

Exit status: 0 found, 1 nothing found, 2 a citekey is shared by several items (all are printed; none is picked), 3 config or export missing
(or, for summary and outline, no [sidecars] configured).
"""
import argparse, hashlib, json, os, re, sys, tempfile, tomllib
from pathlib import Path

INDEX_VERSION = 2
# Export keys show prints anyway, or that are Zotero's or Better BibTeX's bookkeeping; the rest go into show --full
NOT_FIELDS = {"citationKey", "itemKey", "key", "itemType", "title", "creators", "tags", "attachments", "notes", "abstractNote", "DOI", "relations",
              "collections", "itemID", "uri", "select", "version", "libraryID", "multi", "dateModified", "autoJournalAbbreviation", "citekey"}
SKIP_TYPES = {"note", "attachment", "annotation"}
EXIT_NONE, EXIT_DUPLICATE, EXIT_SETUP = 1, 2, 3
WINDOWS_RE = re.compile(r'^(?:[A-Za-z]:[\\/]|\\\\)')
DOI_RE = re.compile(r'^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)', re.I)
EXTRA_DOI_RE = re.compile(r'^DOI:\s*(\S+)', re.I | re.M)
YEAR_RE = re.compile(r'\b(\d{4})\b')


class SetupError(Exception):
    pass


# --- configuration ---------------------------------------------------------------------------------------------------------------------------

def default_config_path():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "zotero-index" / "config.toml"


def cache_dir():
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "zotero-index"


def load_config(config_arg, export_arg):
    """Return (config path or None, export paths, path_map, sidecars or None). The config is optional only when --export names the export."""
    path = Path(config_arg).expanduser() if config_arg else default_config_path()
    if path.is_file():
        with path.open("rb") as f:
            try:
                cfg = tomllib.load(f)
            except tomllib.TOMLDecodeError as e:
                raise SetupError(f"{path}: {e}")
    elif config_arg or not export_arg:
        raise SetupError(f"no config at {path}; create it with export = \"/path/to/library.json\", or pass --export")
    else:
        path, cfg = None, {}
    exports = export_arg or cfg.get("export")
    exports = [exports] if isinstance(exports, str) else exports
    if not exports:
        raise SetupError(f"{path}: no 'export' set; add export = \"/path/to/library.json\", or pass --export")
    if not isinstance(exports, list) or not all(isinstance(e, str) for e in exports):
        raise SetupError(f"{path}: 'export' must be a path or a list of paths")
    base = path.parent if path and not export_arg else Path.cwd()
    path_map = {k: str(v) for k, v in (cfg.get("path_map") or {}).items()}
    return path, [(base / Path(e).expanduser()).absolute() for e in exports], path_map, load_sidecars(path, cfg.get("sidecars"))


def load_sidecars(path, sc):
    if not sc:
        return None
    if not isinstance(sc, dict) or not isinstance(sc.get("dir"), str):
        raise SetupError(f"{path}: [sidecars] needs dir = \"/path/to/sidecars\"")
    try:
        prefix = re.compile(sc.get("prefix") or "")
        marks = [re.compile(m) for m in sc.get("marks") or []]
    except re.error as e:
        raise SetupError(f"{path}: [sidecars]: bad regex: {e}")
    return {"dir": (path.parent / Path(sc["dir"]).expanduser()).absolute(), "prefix": prefix if prefix.pattern else None, "marks": marks,
            "abstract": sc.get("abstract", ""), "summary": sc.get("summary", "")}


# --- path mapping ----------------------------------------------------------------------------------------------------------------------------

def normalise(p):
    """Windows paths get forward slashes; POSIX paths are left alone (a backslash is a legal filename character there)."""
    return p.replace("\\", "/") if WINDOWS_RE.match(p) else p


def map_path(raw, path_map):
    """Rewrite an exported attachment path for this host: longest matching prefix wins, on a whole path component.

    Returns (path, mapped). Windows prefixes compare case-insensitively, as Windows does. With an empty path_map, paths pass through unchanged
    and count as mapped: there is nothing to translate."""
    p = normalise(raw)
    if not path_map:
        return p, True
    best = None
    for src, dst in path_map.items():
        s = normalise(src).rstrip("/")
        fold = (lambda x: x.lower()) if WINDOWS_RE.match(src) else (lambda x: x)
        if fold(p) == fold(s) or fold(p).startswith(fold(s) + "/"):
            if best is None or len(s) > len(best[0]):
                best = (s, dst)
    if best is None:
        return p, False
    dst = os.path.expanduser(best[1]).rstrip("/") or "/"
    rest = p[len(best[0]):].lstrip("/")
    return (f"{dst}/{rest}" if rest else dst).replace("//", "/"), True


# --- building the index ----------------------------------------------------------------------------------------------------------------------

def norm_doi(doi):
    return DOI_RE.sub("", doi.strip()).lower() if doi else ""


def creator_name(c):
    return c.get("name") or ", ".join(x for x in (c.get("lastName"), c.get("firstName")) if x)


def collection_paths(collections):
    """itemID -> sorted list of full collection paths ("A/B/C"). Membership is listed on the collection, not on the item."""
    def full(key, seen=()):
        c = collections[key]
        parent = c.get("parent")
        if parent and parent in collections and parent not in seen:
            return f"{full(parent, seen + (key,))}/{c['name']}"
        return c["name"]
    member = {}
    for key, c in collections.items():
        name = full(key)
        for item_id in c.get("items", []):
            member.setdefault(item_id, set()).add(name)
    return {k: sorted(v) for k, v in member.items()}


# Zotero keeps the base title and date under each type's own name, and the export uses that name: a case has no "title"
TITLE_FIELDS = ("title", "caseName", "nameOfAct", "subject")
DATE_FIELDS = ("date", "dateDecided", "dateEnacted", "issueDate")


def build_records(export, path_map):
    members = collection_paths(export.get("collections") or {})
    records = []
    for it in export.get("items", []):
        if it.get("itemType") in SKIP_TYPES or not it.get("citationKey"):
            continue
        creators = it.get("creators") or []
        authors = [creator_name(c) for c in creators if c.get("creatorType", "author") == "author"] or [creator_name(c) for c in creators]
        doi = it.get("DOI") or next(iter(EXTRA_DOI_RE.findall(it.get("extra") or "")), "")
        year = YEAR_RE.search(next((it[f] for f in DATE_FIELDS if it.get(f)), ""))
        title = next((it[f] for f in TITLE_FIELDS if it.get(f)), "")
        attachments = [dict(zip(("path", "mapped"), map_path(a["path"], path_map))) for a in it.get("attachments") or [] if a.get("path")]
        records.append({
            "citekey": it["citationKey"], "itemKey": it.get("itemKey") or it.get("key", ""), "type": it.get("itemType", ""),
            "title": title, "authors": [a for a in authors if a], "year": year.group(1) if year else "", "doi": norm_doi(doi),
            "tags": [t["tag"] if isinstance(t, dict) else t for t in it.get("tags") or []], "collections": members.get(it.get("itemID"), []),
            "attachments": attachments, "abstract": it.get("abstractNote", ""),
            # for show --full only: what editing an entry needs, and research reading doesn't
            "full": {"creators": [f"{c.get('creatorType', 'author')}: {creator_name(c)}" for c in creators],
                     "fields": {k: str(v) for k, v in it.items() if k not in NOT_FIELDS and isinstance(v, (str, int)) and str(v).strip()},
                     "notes": len(it.get("notes") or [])},
        })
    return records


def stamp(path):
    if path is None:
        return None
    st = path.stat()
    return [str(path), st.st_mtime_ns, st.st_size]


def load_index(config_path, exports, path_map):
    """Return the records of the most recently modified export that can be read; on equal mtimes, the one listed first. The rest are only statted."""
    stamps, problems = {}, []
    for export in exports:
        try:
            stamps[export] = stamp(export)
        except OSError as e:
            problems.append(f"{export}: {e.strerror}")
    if not stamps:
        where = f" (set in {config_path})" if config_path else ""
        raise SetupError(f"export not found: {', '.join(problems)}{where}; expected config at {config_path or default_config_path()}")
    for export in sorted(stamps, key=lambda e: stamps[e][1], reverse=True):
        try:
            records = load_export(export, {"version": INDEX_VERSION, "export": stamps[export], "config": stamp(config_path)}, path_map)
        except SetupError as e:
            problems.append(str(e))
            continue
        for problem in problems:
            print(f"zotero-index: skipped {problem}", file=sys.stderr)
        return records
    raise SetupError("; ".join(problems))


def load_export(export_path, header, path_map):
    """Return one export's records, rebuilding its cached index if the export or config changed since it was written."""
    cache = cache_dir() / f"{hashlib.sha256(str(export_path).encode()).hexdigest()[:16]}.json"
    try:
        with cache.open(encoding="utf-8") as f:
            if json.loads(f.readline()) == header:
                return json.loads(f.read())
    except (OSError, ValueError):
        pass
    try:
        with export_path.open(encoding="utf-8") as f:
            export = json.load(f)
    except OSError as e:
        raise SetupError(f"cannot read export {export_path}: {e.strerror}")
    except ValueError as e:
        raise SetupError(f"{export_path}: not a BetterBibTeX JSON export ({e})")
    records = build_records(export, path_map)
    cache.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=cache.parent, prefix=".tmp-", suffix=".json", delete=False) as tmp:
        tmp.write(json.dumps(header) + "\n" + json.dumps(records, ensure_ascii=False))
    os.replace(tmp.name, cache)  # atomic, so a concurrent run sees either the old index or the new one, never half of one
    return records


# --- sidecars --------------------------------------------------------------------------------------------------------------------------------

def sidecar_paths(sc, citekey):
    """{"md": path, "json": path} for the sidecars of citekey that exist; the subfolder is the prefix regex's first match, if one is set."""
    if not sc or "/" in citekey or citekey in ("", ".", ".."):
        return {}
    m = sc["prefix"].search(citekey) if sc["prefix"] else None
    folder = sc["dir"] / m.group(0) if m else sc["dir"]
    return {ext: p for ext in ("md", "json") if (p := folder / f"{citekey}.{ext}").is_file()}


def dig(obj, dotted):
    for k in dotted.split(".") if dotted else []:
        obj = obj.get(k) if isinstance(obj, dict) else None
    return obj


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"zotero-index: cannot read {path}: {e}", file=sys.stderr)
        return None


def generated(summary):
    """ "by <model>, <date>" from a summary's provenance object, if it has one."""
    prov = summary.get("provenance") if isinstance(summary, dict) else None
    if not isinstance(prov, dict):
        return ""
    return ", ".join(x for x in (f"by {prov['model']}" if prov.get("model") else "", str(prov.get("date") or "")) if x)


def empty(v):
    return v is None or v == "" or (isinstance(v, (list, dict)) and all(empty(x) for x in (v.values() if isinstance(v, dict) else v)))


def scalar(v):
    return " ".join(str(v).split())


def render(obj, depth=0):
    """Nested JSON as indented, YAML-like lines without the nulls and empty fields: about a quarter shorter than the JSON itself."""
    pad, lines = "  " * depth, []
    inline = lambda v: not isinstance(v, (dict, list)) or (isinstance(v, list) and not any(isinstance(x, (dict, list)) for x in v))
    flat = lambda v: "; ".join(scalar(x) for x in v if not empty(x)) if isinstance(v, list) else scalar(v)
    if isinstance(obj, dict):
        for k, v in obj.items():
            if not empty(v):
                lines += [f"{pad}{k}: {flat(v)}"] if inline(v) else [f"{pad}{k}:", *render(v, depth + 1)]
    elif isinstance(obj, list):
        for v in obj:
            if not empty(v):
                sub = [f"{pad}  {flat(v)}"] if inline(v) else render(v, depth + 1)
                lines += [f"{pad}- {sub[0].lstrip()}", *sub[1:]]
    elif not empty(obj):
        lines.append(pad + scalar(obj))
    return lines


HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
FENCE_RE = re.compile(r"^\s*(```|~~~)")


def outline(path, marks):
    """Headings with the line range each covers (up to the next heading of the same or a higher level), and lines matching any mark.

    YAML front matter and fenced code blocks are skipped."""
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    heads, found, fence, start = [], [], False, 0
    if lines and lines[0].strip() == "---":
        start = next((i + 1 for i in range(1, len(lines)) if lines[i].strip() == "---"), 0)
    for i, line in enumerate(lines[start:], start + 1):
        if FENCE_RE.match(line):
            fence = not fence
        elif not fence and (m := HEADING_RE.match(line)):
            heads.append({"line": i, "end": len(lines), "level": len(m.group(1)), "text": m.group(2)})
        elif not fence and any(r.search(line) for r in marks):
            found.append({"line": i, "text": line.strip()})
    for j, h in enumerate(heads):
        h["end"] = next((n["line"] - 1 for n in heads[j + 1:] if n["level"] <= h["level"]), len(lines))
    return {"path": str(path), "lines": len(lines), "headings": heads, "marks": found}


def count_lines(path):
    with path.open("rb") as f:
        return sum(1 for _ in f)


def sidecar_info(sc, citekey):
    """What show adds for a citekey: the sidecars' paths, the transcript's length, the summary's abstract and who generated it."""
    paths = sidecar_paths(sc, citekey)
    info = {k: str(p) for k, p in paths.items()}
    if "md" in paths:
        info["md_lines"] = count_lines(paths["md"])
    if "json" in paths and (summary := read_json(paths["json"])) is not None:
        info["generated"] = generated(summary)
        if sc["abstract"] and not empty(abstract := dig(summary, sc["abstract"])):
            info["abstract"] = abstract
    return info


# --- commands --------------------------------------------------------------------------------------------------------------------------------

def emit_json(obj):
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def lean(hits):
    return [{k: v for k, v in r.items() if k != "full"} for r in hits]


def emit(args, hits, line):
    if args.json:
        emit_json(lean(hits))
    else:
        for r in hits:
            print(line(r))


def by_citekey(records, citekey):
    hits = [r for r in records if r["citekey"] == citekey]
    if len(hits) > 1:
        print(f"zotero-index: citekey {citekey} is shared by {len(hits)} items:", file=sys.stderr)
        for r in hits:
            print(f"  {r['itemKey']}  {r['title']}", file=sys.stderr)
    return hits


def status(hits, found=None):
    return EXIT_DUPLICATE if len(hits) > 1 else 0 if (hits if found is None else found) else EXIT_NONE


def cmd_path(records, args):
    hits = by_citekey(records, args.citekey)
    if args.sidecars:
        found = [str(p) for p in sidecar_paths(args.sc, args.citekey).values()] if hits else []
        if args.json:
            emit_json(found)
        else:
            for f in found:
                print(f)
        return status(hits, found)
    exts = {e.lower().lstrip(".") for e in args.ext or []}
    found = [dict(citekey=r["citekey"], itemKey=r["itemKey"], **a) for r in hits for a in r["attachments"]
             if not exts or Path(a["path"]).suffix.lower().lstrip(".") in exts]
    if args.json:
        emit_json(found)
    else:
        for a in found:
            if a["mapped"]:
                print(a["path"])
            else:
                print(f"zotero-index: unmapped: {a['path']}", file=sys.stderr)
    return status(hits, [a for a in found if a["mapped"]])


def show_text(r, show_full=False):
    rows = [("citekey", r["citekey"]), ("itemKey", r["itemKey"]), ("type", r["type"]), ("title", r["title"]),
            ("authors", "; ".join(r["authors"])), ("year", r["year"]), ("doi", r["doi"]), ("tags", "; ".join(r["tags"]))]
    rows += [("collections" if i == 0 else "", c) for i, c in enumerate(r["collections"])]
    rows += [("attachments" if i == 0 else "", a["path"] + ("" if a["mapped"] else "  (unmapped)")) for i, a in enumerate(r["attachments"])]
    sc = r.get("sidecars") or {}
    rows += [("fulltext", f"{sc['md']}  ({sc['md_lines']} lines)" if "md" in sc else ""), ("summary", sc.get("json", ""))]
    rows += [("abstract", r["abstract"])]
    width = 12
    if full := r.get("full") if show_full else None:
        rows[4] = ("creators", "; ".join(full["creators"]) or "(none)")
        width = 2 + max(map(len, ["notes", *full["fields"]]))
        first = ["date", "publicationTitle", "websiteTitle", "blogTitle", "bookTitle", "proceedingsTitle", "publisher", "institution", "url",
                 "accessDate"]
        rank = lambda k: (first.index(k) if k in first else len(first), k == "extra", k)
        rows[-1:-1] = [(k, full["fields"][k].replace("\n", "\n" + " " * width)) for k in sorted(full["fields"], key=rank)]
        rows[-1:-1] = [("notes", str(full["notes"]) if full["notes"] else "")]
    text = "\n".join(f"{k:<{width}}{v}".rstrip() for k, v in rows if v or not k)
    if "abstract" in sc:
        text += f"\n\nstructured abstract{f' (generated {g})' if (g := sc.get('generated')) else ''}:\n" + "\n".join(render(sc["abstract"], 1))
    return text


def cmd_show(records, args):
    hits = by_citekey(records, args.citekey)
    if args.sc and hits and (info := sidecar_info(args.sc, args.citekey)):
        hits = [dict(r, sidecars=info) for r in hits]
    if args.json:
        emit_json(hits if args.full else lean(hits))
    elif hits:
        print("\n\n".join(show_text(r, args.full) for r in hits))
    return status(hits)


def sidecar_command(args, ext):
    if not args.sc:
        print("zotero-index: no [sidecars] in the config", file=sys.stderr)
        return None, EXIT_SETUP
    path = sidecar_paths(args.sc, args.citekey).get(ext)
    if not path:
        print(f"zotero-index: no {ext} sidecar for {args.citekey}", file=sys.stderr)
        return None, EXIT_NONE
    return path, 0


def cmd_summary(records, args):
    path, code = sidecar_command(args, "json")
    if path is None or (summary := read_json(path)) is None:
        return code or EXIT_NONE
    part = dig(summary, args.sc["summary"])
    if args.json:
        emit_json(part)
    else:
        print(f"{path}{f'  (generated {g})' if (g := generated(summary)) else ''}", *render(part), sep="\n")
    return 0


def cmd_outline(records, args):
    path, code = sidecar_command(args, "md")
    if path is None:
        return code
    o = outline(path, args.sc["marks"])
    if args.json:
        emit_json(o)
        return 0
    width = len(str(o["lines"]))
    print(f"{o['path']}  ({o['lines']} lines)")
    entries = [(h["line"], f"{h['line']:>{width}}-{h['end']:<{width}}  {'#' * h['level']} {h['text']}") for h in o["headings"]]
    entries += [(m["line"], f"{m['line']:>{width}} {'':<{width}}  {m['text'][:150]}") for m in o["marks"]]
    for _, e in sorted(entries):
        print(e)
    if not o["headings"]:
        print("zotero-index: no headings in the transcript", file=sys.stderr)
    return 0


def one_line(r):
    return f"{r['citekey']}  {r['year'] or '-'}  {r['authors'][0] if r['authors'] else '-'}  {r['title']}"


def cmd_doi(records, args):
    hits = [r for r in records if r["doi"] and r["doi"] == norm_doi(args.doi)]
    emit(args, hits, lambda r: r["citekey"])
    return 0 if hits else EXIT_NONE


def year_match(spec):
    lo, _, hi = spec.partition("-")
    return lambda y: bool(y) and (lo or "0000") <= y <= (hi or ("9999" if _ else lo))


def squash(text):
    """Lower case with all whitespace runs as one space, so a phrase still matches where the transcript wraps it onto the next line."""
    return " ".join(text.lower().split())


def cmd_search(records, args):
    if args.fulltext and not args.sc:
        print("zotero-index: --fulltext needs [sidecars] in the config", file=sys.stderr)
        return EXIT_SETUP
    terms = [squash(t) for t in args.terms]
    coll = f"/{args.collection.strip('/').lower()}/" if args.collection else None
    tags = {t.lower() for t in args.tag or []}
    years = year_match(args.year) if args.year else None

    def matches(r):
        """All terms in the metadata, or with --abstracts in it and the abstracts, or with --fulltext anywhere in the paper.

        Returns None for no match, else the number of times the terms occur in the transcript (0 without --fulltext). Abstracts are read
        only for items whose metadata alone does not match; with --fulltext, every transcript is read, to count."""
        hay = squash("\n".join([r["title"], r["citekey"], *r["authors"], *r["tags"]]))
        if not (args.abstracts or args.fulltext):
            return 0 if all(t in hay for t in terms) else None
        paths = sidecar_paths(args.sc, r["citekey"])
        if not all(t in hay for t in terms):
            summary = read_json(paths["json"]) if args.sc and args.sc["abstract"] and "json" in paths else None
            hay = squash("\n".join([hay, r["abstract"], *render(dig(summary, args.sc["abstract"]) if summary else None)]))
        if not args.fulltext:
            return 0 if all(t in hay for t in terms) else None
        text = squash(paths["md"].read_text(encoding="utf-8", errors="replace")) if "md" in paths else ""
        return sum(text.count(t) for t in terms) if all(t in hay or t in text for t in terms) else None

    hits = []
    for r in records:
        if ((coll is None or any(coll in f"/{c.lower()}/" for c in r["collections"])) and tags <= {t.lower() for t in r["tags"]}
                and (years is None or years(r["year"])) and (n := matches(r)) is not None):
            hits.append(dict(r, hits=n) if args.fulltext else r)
    if args.fulltext:
        hits.sort(key=lambda r: -r["hits"])  # stable: equal counts keep the library's order
    emit(args, hits, (lambda r: f"{one_line(r)}  ({r['hits']} hits)") if args.fulltext else one_line)
    return 0 if hits else EXIT_NONE


# A link through a university's proxy only works for someone logged in there: EZproxy (libproxy., ezproxy., ezp.), OpenAthens, SAGE's casa_token
# (whole host labels only: www-sciencedirect-com.libproxy.ucl.ac.uk, ezproxy.lib.example.edu, ezp-prod1.hul.harvard.edu, but not ezproxy-free.org)
PROXY_RE = re.compile(r'//(?:[^/]*\.)?(?:libproxy|ezproxy\d*|ezp(?:-prod)?\d*|openathens)\.|\.idm\.oclc\.org[/:]|[?&]casa_token=', re.I)
SITE_TAIL_RE = re.compile(r'\s+([|–—-])\s+([^|–—]{1,60})$')


def site_key(text):
    return re.sub(r'[^a-z0-9]', '', text.lower().removeprefix('www.'))


def site_in_title(r):
    """'Headline | Site', or 'Headline - Site' when the tail is the item's site, venue or domain: what a browser saves as a web page's title."""
    if not (m := SITE_TAIL_RE.search(r["title"])):
        return False
    tail, f = site_key(m.group(2)), (r.get("full") or {}).get("fields", {})
    host = re.sub(r'^https?://(?:www\.)?([^/:]+).*', r'\1', f.get("url", ""))
    domain = host.split(".")[-2] if host.count(".") else host  # 'onetrust' from www.onetrust.com
    sites = [site_key(s) for s in [*(f.get(k, "") for k in ("websiteTitle", "blogTitle", "publicationTitle", "publisher", "institution")), domain, host]]
    return m.group(1) == "|" or any(s and (s.startswith(tail) or tail.startswith(s)) for s in sites if len(s) > 2)


CHECKS = {  # name: (heading, test or None for the ones built below, line)
    "duplicates": "citekeys shared by several items",
    "misnamed": "attachment filenames not starting with the citekey",
    "no-attachment": "items without attachments",
    "unmapped": "unmapped attachment paths",
    "no-creators": "items without creators",
    "no-title": "items without a title",
    "document": "items typed Document (often a web page saved with no translator)",
    "weak-citekey": "citekeys made with no creator or no date (_x_, x_, noauthor_, _nodate)",
    "proxy-url": "URLs through a library proxy (only work when logged in there)",
    "site-in-title": "titles ending in the site's name",
}


def check_report(records):
    seen = {}
    for r in records:
        seen.setdefault(r["citekey"], []).append(r)
    item = lambda r: {"citekey": r["citekey"], "itemKey": r["itemKey"], "title": r["title"]}
    full = lambda r: r.get("full") or {"creators": [], "fields": {}}
    return {
        "duplicates": [{"citekey": k, "items": [{"itemKey": r["itemKey"], "title": r["title"]} for r in rs]}
                       for k, rs in sorted(seen.items()) if len(rs) > 1],
        "misnamed": [{"citekey": r["citekey"], "path": a["path"]} for r in records for a in r["attachments"]
                     if not a["path"].rsplit("/", 1)[-1].startswith(r["citekey"])],
        "no-attachment": [item(r) for r in records if not r["attachments"]],
        "unmapped": [{"citekey": r["citekey"], "path": a["path"]} for r in records for a in r["attachments"] if not a["mapped"]],
        "no-creators": [item(r) for r in records if not full(r)["creators"]],
        "no-title": [item(r) for r in records if not r["title"].strip()],
        "document": [item(r) for r in records if r["type"] == "document"],
        "weak-citekey": [item(r) for r in records if re.search(r'^_|_$|^noauthor_|_nodate$', r["citekey"])],
        "proxy-url": [{"citekey": r["citekey"], "url": u} for r in records if PROXY_RE.search(u := full(r)["fields"].get("url", ""))],
        "site-in-title": [item(r) for r in records if site_in_title(r)],
    }


def check_line(name, d):
    if name == "duplicates":
        return f"{d['citekey']}\n" + "\n".join(f"  {i['itemKey']}  {i['title']}" for i in d["items"])
    return "  ".join(d[k] for k in ("citekey", "itemKey", "title", "path", "url") if k in d)


def cmd_check(records, args):
    report = check_report(records)
    names = args.only or list(CHECKS)
    if args.json:
        emit_json({n: report[n] for n in names})
        return 0
    print(f"{len(records)} items")
    for n in names:
        print(f"\n## {len(report[n])} {CHECKS[n]}  [{n}]", *([] if args.counts else [check_line(n, d) for d in report[n]]), sep="\n")
    return 0


# --- CLI -------------------------------------------------------------------------------------------------------------------------------------

def main(argv=None):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="machine-readable output")
    common.add_argument("--config", default=argparse.SUPPRESS, help=f"config file (default: {default_config_path()})")
    common.add_argument("--export", default=argparse.SUPPRESS, help="BetterBibTeX JSON export, overriding the config's 'export'")
    ap = argparse.ArgumentParser(prog="zotero-index", description=__doc__.split("\n\n")[0], parents=[common])
    sub = ap.add_subparsers(dest="command", required=True)
    p = sub.add_parser("path", parents=[common], help="attachment path(s) of an item, one per line")
    p.add_argument("citekey")
    p.add_argument("--ext", action="append", help="only attachments with this extension (repeatable), e.g. --ext pdf")
    p.add_argument("--sidecars", action="store_true", help="the item's sidecars (.md, .json) instead of its attachments")
    p = sub.add_parser("show", parents=[common], help="the full record of an item, with its sidecars and their abstract")
    p.add_argument("citekey")
    p.add_argument("--full", action="store_true", help="every field too (URL, access date, venue, extra, ...) and the creators' roles, for editing")
    sub.add_parser("summary", parents=[common], help="the item's .json sidecar, as compact text").add_argument("citekey")
    sub.add_parser("outline", parents=[common], help="headings of the item's .md sidecar, with line ranges").add_argument("citekey")
    sub.add_parser("doi", parents=[common], help="citekey(s) for a DOI").add_argument("doi")
    p = sub.add_parser("search", parents=[common], help="case-insensitive search of title, authors, tags and citekey (all terms must match)")
    p.add_argument("terms", nargs="*")
    p.add_argument("--collection", help="in this collection or below it; a full path (A/B) or any run of whole components (B)")
    p.add_argument("--tag", action="append", help="has this tag, case-insensitive (repeatable: all must match)")
    p.add_argument("--year", help="a year (2020) or a range (2018-2020, 2018-, -2020)")
    p.add_argument("--abstracts", action="store_true", help="terms may also match the Zotero abstract and the sidecar's abstract")
    p.add_argument("--fulltext", action="store_true",
                   help="terms may match anywhere in the paper, its .md transcript included; ranked by how often they occur there")
    p = sub.add_parser("check", parents=[common], help="data-quality report on the library")
    p.add_argument("--only", action="append", choices=list(CHECKS), metavar="CHECK", help=f"only this check (repeatable): {', '.join(CHECKS)}")
    p.add_argument("--counts", action="store_true", help="only how many each check finds")
    args = ap.parse_args(argv)
    args.json, args.config, args.export = (getattr(args, k, d) for k, d in (("json", False), ("config", None), ("export", None)))
    if args.command == "search" and not (args.terms or args.collection or args.tag or args.year):
        ap.error("search needs at least one term or filter")
    try:
        config_path, exports, path_map, args.sc = load_config(args.config, args.export)
        records = load_index(config_path, exports, path_map)
    except SetupError as e:
        print(f"zotero-index: {e}", file=sys.stderr)
        return EXIT_SETUP
    commands = {"path": cmd_path, "show": cmd_show, "summary": cmd_summary, "outline": cmd_outline, "doi": cmd_doi, "search": cmd_search,
                "check": cmd_check}
    return commands[args.command](records, args)


if __name__ == "__main__":
    sys.exit(main())
