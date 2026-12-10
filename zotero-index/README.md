# zotero-index

Query a Zotero library offline, from a [Better BibTeX](https://retorque.re/zotero-better-bibtex/) auto-export.
No Zotero install, no web API, no API key: just the export file, e.g. synced to your other machines by a cloud drive.

```sh
zotero-index path smith_example_2020 --ext pdf     # where is the PDF?
zotero-index show smith_example_2020               # the record
zotero-index show --full smith_example_2020        # every field, for fixing the entry
zotero-index doi 10.1234/example.2020              # which citekey has this DOI?
zotero-index search usable security --year 2018-   # one line per hit: citekey  year  first-author  title
zotero-index check --counts                        # data-quality report: how many each check finds
zotero-index check --only document                 # one check's list
zotero-index summary smith_example_2020            # its generated summary, if you have sidecars
zotero-index outline smith_example_2020            # its transcript's headings, with line ranges
```

One file, standard library only, run with [uv](https://docs.astral.sh/uv/).

## Why

Zotero knows where every attachment lives, but only on the machine running Zotero, and only while it runs.
Better BibTeX can auto-export the whole library as JSON and keep that file updated; put it in a synced folder and every other machine has the library's metadata, collections and attachment paths too.
What it lacks is a way to *ask* it anything: the export is several MB of nested JSON, and its attachment paths are absolute paths on the exporting host (`C:\Users\alice\Sync\Zotero\sm\smith_example_2020.pdf`), useless as they stand on a Linux box where the same folder is `~/sync/Zotero`.

This tool reads the export, rewrites the paths for the host it runs on, and answers the questions you actually have: where is the file for this citekey, which citekey is this DOI, what's in this collection.

## Install

Symlink it onto your `PATH`; nothing in it depends on where it lives.

```sh
ln -s ~/src/tools/zotero-index/zotero-index.py ~/.local/bin/zotero-index
```

## Set up Better BibTeX

In Zotero: right-click *My Library* → *Export Library…* → format **BetterBibTeX JSON**, tick **Keep updated**, and save it somewhere synced.
Include notes if you like; they are skipped.
Better BibTeX then rewrites the file as the library changes, whenever Zotero is running.

## Configure

`$XDG_CONFIG_HOME/zotero-index/config.toml` (default `~/.config/zotero-index/config.toml`):

```toml
export = "~/sync/Zotero/library.json"

[path_map]   # prefix in the export = prefix to emit; longest match wins
'C:\Users\alice\Sync\Zotero' = "~/sync/Zotero"
'C:\Users\alice\Sync\Zotero\Archive' = "/mnt/archive/zotero"
```

`export` can also be a list, for a library exported from more than one machine; the most recently modified file is used:

```toml
export = ["~/sync/Zotero/library.json", "/var/lib/zotero/library-local.json"]
```

- Use single-quoted TOML strings for Windows paths, so backslashes are literal.
- `~` is expanded in `export` and in the mapped-to prefixes; a relative `export` is relative to the config file.
- Prefixes match on whole path components (`…\Zotero` does not match `…\ZoteroOld`), case-insensitively for Windows paths.
  Windows paths come out with forward slashes.
- An attachment whose path matches no prefix is **unmapped**: `path` reports it on stderr rather than printing a path that doesn't exist here, and `check` lists them all.
  Typically these are files Zotero still keeps in its own `storage/` folder on the exporting machine.
- With no `[path_map]` at all, paths are passed through unchanged (forward slashes aside), for a library exported on the same machine.
- With a list, `[path_map]` applies to every export, so give it the prefixes of each exporting machine.
  On equal modification times the export listed first wins.
  A listed export that is missing or can't be parsed is skipped with a warning on stderr, as long as another one works.

### Sidecars

If something generates files per citekey (a full-text transcript and a structured summary, say, from an OCR and extraction pipeline), point the tool at them and it hands them out alongside the record:

```toml
[sidecars]
dir = "~/papers/sidecars"                       # holds <citekey>.md and <citekey>.json
prefix = '\w{1,2}'                              # optional: in a subfolder named by this regex's first match against the citekey
abstract = "extraction.structured_abstract"     # optional: dotted path, in the .json, to the abstract that show prints
summary = "extraction"                          # optional: dotted path to the part summary prints (default: all of it)
marks = ['^<!-- figure ']                       # optional: regexes for further lines outline lists, e.g. figure markers
```

- `<citekey>.md` is a markdown transcript, `<citekey>.json` any JSON; neither has to exist for every item.
- With `prefix = '\w{1,2}'`, `d.molina_does_2021` is looked for in `d/` and `smith_example_2020` in `sm/` (a ZotMoov-style layout).
- If the `.json` has a `provenance` object with `model` and `date`, `show` and `summary` say what generated it.
- The point is cheap reading in steps: `show` gives the record and the summary's abstract, `summary` the whole summary, `outline` the transcript's sections, and an editor or agent then reads only the lines of the section it needs.

`--config FILE` reads a different config; `--export FILE` overrides the export path or list, and with it the config becomes optional.
A missing config or export is a short error naming the path it expected.

## Commands

| Command | Prints | Exit 1 when |
|---|---|---|
| `path CITEKEY [--ext pdf]… [--sidecars]` | attachment paths, one per line; with `--sidecars`, the paths of its `.md` and `.json` instead | no (mapped) attachment matches |
| `show CITEKEY [--full]` | the record: type, title, authors, year, DOI, tags, collections, attachments, abstract; and, with sidecars, their paths, the transcript's length in lines and the summary's abstract. Kept short on purpose, for reading. `--full` is for editing the entry: every other field (full date, venue, URL, access date, `extra`, …), each creator with its role, `(none)` when there are none, and the number of notes | no such citekey |
| `summary CITEKEY` | the `.json` sidecar (its `summary` part) as indented text, nulls and empty fields left out | no `.json` |
| `outline CITEKEY` | the `.md` sidecar's headings, each with the line range it covers (to the next heading of the same or a higher level), and lines matching `marks`; front matter and code blocks are skipped | no `.md` |
| `doi DOI` | the citekey(s) with that DOI (any case; a `https://doi.org/` or `doi:` prefix is fine) | no match |
| `search [TERMS…] [--collection C] [--tag T]… [--year Y] [--abstracts \| --fulltext]` | `citekey  year  first-author  title` per hit; with `--fulltext`, followed by `(N hits)` and sorted by N | no hits |
| `check [--only CHECK]… [--counts]` | a data-quality report, one section per check, each headed by its count and its name for `--only`: `duplicates` (citekeys shared by several items), `misnamed` (attachment filenames that don't start with their citekey), `no-attachment`, `unmapped` (paths), and the marks of an entry saved without a translator, as a browser connector does with many web pages: `no-creators`, `no-title`, `document` (item type Document), `weak-citekey` (made with no creator or no date: `_title_`, `x_`, `noauthor_`, `_nodate`), `proxy-url` (a link through a university's EZproxy or OpenAthens, or SAGE's `casa_token`, which only works for someone logged in there) and `site-in-title` (`Headline \| Site`, or `Headline - Site` when the tail is the item's site, venue or domain). `--counts` prints only the headings; `--json` gives one list per check | never |

- `search` terms are case-insensitive substrings, all of which must occur in the title, authors, tags or citekey.
  `--collection` takes a full path (`Teaching/Module A`) or any run of whole components (`Module A`), and includes subcollections.
  `--tag` is an exact, case-insensitive tag; repeat it to require several.
  `--year` takes `2020`, `2018-2020`, `2018-` or `-2020`.
  `--abstracts` lets the terms match in the item's abstract and its summary's abstract too (all of them still have to occur somewhere).
  `--fulltext` lets them match anywhere in the paper, its `.md` transcript included, and ranks the hits by how often the terms occur in the transcript; whitespace is normalised on both sides, so `"walled garden"` (quoted, one term) also matches where the transcript wraps it onto the next line.
  It reads every transcript, so it takes a few seconds on a library of a few thousand papers.
- Every command takes `--json` for machine-readable output.
- A DOI is taken from the item's DOI field, or from a `DOI: …` line in *Extra* for item types without one.
- Title and year come from the field each item type uses for them: `caseName` and `dateDecided` for a case, `nameOfAct` and `dateEnacted` for a statute, `subject` for an email, `issueDate` for a patent.

**A citekey shared by several items is never resolved silently.**
`path` and `show` print every item with that key, list them on stderr, and exit **2**.
(Better BibTeX can produce shared keys, e.g. when an item was added twice; `check` lists them so you can merge the duplicates in Zotero.)

Exit status 3 means the config or the export is missing or unreadable, or `summary` or `outline` was run without a `[sidecars]` section.

## The index

Reading a multi-MB export on every call would be slow, especially if it sits on a network or FUSE mount, so the tool keeps a slim index in `$XDG_CACHE_HOME/zotero-index/` (default `~/.cache/zotero-index/`), one per export.

Every run stats each export and the config once, picks the newest export, and compares its mtime and size with the values its index was built from.
If anything changed, it re-reads that export and rebuilds; otherwise the export is not opened at all, and the others never are.
The index is written to a temp file and renamed into place, so concurrent runs are safe.
There is no file watcher and nothing to schedule: the next query after the export changes picks it up.
Delete the cache directory to force a rebuild.

## Not in scope

Writing to Zotero, the Zotero web API, searching the attachments themselves (only the sidecars' transcripts), regular expressions in search (grep the sidecars for those), generating sidecars, watching files.

## Tests

```sh
uv run tests/test_zotero_index.py
```

They run against a small synthetic export, [`tests/export.json`](tests/export.json), which doubles as an example of the format.
