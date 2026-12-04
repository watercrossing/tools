#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = [
#     "bibtexparser<2",
# ]
# ///
"""Screen a conference's proceedings, exported as one BibTeX file, for papers worth reading.

Built for an LLM (or a person) doing the screening: `list` prints one short line per paper so a whole proceedings fits in a
few reads, `show` prints the abstracts of the candidates only, `grep` catches papers whose titles hide a topic their
abstracts name, and `authors` flags papers by people you know. Entries are numbered by their position in the file.
"""
import argparse, html, re, sys, unicodedata
import bibtexparser
from bibtexparser.bparser import BibTexParser
from bibtexparser.customization import convert_to_unicode


def clean(s):
    # ACM's export carries HTML entities (&amp;, &nbsp;) inside the braces, on top of LaTeX escapes.
    return ' '.join(html.unescape(s or '').split())


def load(path):
    p = BibTexParser(common_strings=True)
    p.customization = convert_to_unicode
    with open(path, encoding='utf-8') as f:
        raw = f.read()
    db = bibtexparser.loads(raw, parser=p)
    # bibtexparser silently drops an entry with unbalanced braces (ACM exports have a few); say so rather than lose papers quietly
    if (n := len(re.findall(r'^@(?!comment|string|preamble|dataset)\w+\{', raw, re.M | re.I))) > len(db.entries):
        print(f'warning: {path}: {n - len(db.entries)} of {n} entries did not parse (unbalanced braces?)', file=sys.stderr)
    return [dict(i=n, title=clean(e.get('title')), kw=clean(e.get('keywords')), abstract=clean(e.get('abstract')),
                 authors=[clean(a) for a in (e.get('author') or '').split(' and ') if a.strip()], doi=e.get('doi', ''), url=e.get('url', ''))
            for n, e in enumerate(db.entries)]


def indices(spec):
    """'3,7,10-12' -> {3, 7, 10, 11, 12}; an open end ('300-') runs to the end of any proceedings."""
    out = set()
    for part in filter(None, (spec or '').replace(' ', '').split(',')):
        a, dash, b = part.partition('-')
        out |= set(range(int(a), (int(b) if b else 10**6 if dash else int(a)) + 1))
    return out


def fold(s):
    return unicodedata.normalize('NFKD', s).encode('ascii', 'ignore').decode().lower()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    new = lambda name, help: (s := sub.add_parser(name, help=help), s.add_argument('bib', help='the proceedings .bib file'))[0]
    s = new('list', 'one line per entry: index, title | author keywords')
    s.add_argument('--kw-width', type=int, default=100, help='truncate keywords to this many characters (0 drops them)')
    s.add_argument('--range', help='only these indices, e.g. 0-299')
    s = new('show', 'title, first author, DOI and abstract of the given entries')
    s.add_argument('ids', help='indices, e.g. 3,7,10-12')
    s.add_argument('--chars', type=int, default=0, help='truncate abstracts to this many characters (0: full)')
    s = new('grep', 'entries whose title+abstract match a regex at least --min distinct ways')
    s.add_argument('pattern', help='case-insensitive regex; alternation of terms works best')
    s.add_argument('--min', type=int, default=2, help='distinct matched strings needed (default 2)')
    s.add_argument('--exclude', help='indices already shortlisted, to see only what the title screen missed')
    s = new('authors', 'entries with an author matching one of the given names')
    s.add_argument('names', nargs='+', help='"Last", "Last, First" or "First Last"; accents and case are ignored')
    a = ap.parse_args(argv)
    P = load(a.bib)

    if a.cmd == 'list':
        keep = indices(a.range) if a.range else None
        for p in P:
            if keep is None or p['i'] in keep:
                print(p['i'], p['title'] + (' | ' + p['kw'][:a.kw_width] if a.kw_width and p['kw'] else ''))
    elif a.cmd == 'show':
        for i in sorted(i for i in indices(a.ids) if i < len(P)):  # an open end ('300-') stops at the last entry
            p = P[i]
            ab = p['abstract'][:a.chars] + ('…' if a.chars and len(p['abstract']) > a.chars else '') if a.chars else p['abstract']
            first = p['authors'][0] if p['authors'] else '?'
            link = 'https://doi.org/' + p['doi'] if p['doi'] else p['url']
            print(f"## {i} {p['title']}\n{first}{' et al.' if len(p['authors']) > 1 else ''}; {link}\n{ab}\n")
    elif a.cmd == 'grep':
        rx, skip = re.compile(a.pattern, re.I), indices(a.exclude)
        for p in P:
            hits = sorted({m.group(0).lower() for m in rx.finditer(p['title'] + ' ' + p['abstract'])})
            if p['i'] not in skip and len(hits) >= a.min:
                print(p['i'], p['title'][:100], '|', ', '.join(hits))
    elif a.cmd == 'authors':
        def keys(name):  # every way a name could be written -> "first last" with first possibly an initial
            last, _, first = name.partition(',') if ',' in name else (name.split()[-1], '', ' '.join(name.split()[:-1]))
            return fold(last.strip()), fold(first.strip())
        wanted = [keys(n) for n in a.names]
        for p in P:
            for au in p['authors']:
                l, f = keys(au)
                if any(l == wl and (not wf or f.split()[:1] == wf.split()[:1]) for wl, wf in wanted):
                    print(p['i'], p['title'][:90], '->', au)
    return 0


if __name__ == '__main__':
    sys.exit(main())
