# proceedings-bib

Fetch a whole conference's proceedings, abstracts included, as one BibTeX file.

The ACM DL exports a proceedings' citations with abstracts in one go; USENIX and NDSS have no such export.
DBLP has the paper lists but no abstracts (and now sits behind a bot challenge), and Crossref has NDSS's DOIs but not its abstracts.
The conference sites themselves do carry the abstracts, so this reads them from there.
The output is what [bib-screen](../bib-screen/) expects.

## Usage

```
./proceedings-bib.py usenix usenixsecurity25 -o usenixsecurity2025.bib
./proceedings-bib.py usenix soups2025 -o soups2025.bib
./proceedings-bib.py ndss 2025 -o ndss2025.bib [--delay 1]
```

- `usenix <slug>`: any USENIX conference by the slug in its URL (`usenix.org/conference/<slug>`): Security, SOUPS, OSDI, NSDI, FAST, ...
  One request: the technical-sessions page carries every abstract.
  The session a paper was presented in goes into `keywords`, which makes a title list much easier to screen.
- `ndss <year>`: the main symposium's accepted papers, one request per paper page (`--delay` seconds apart, default 1), DOIs joined in from Crossref by title.

Progress and a count of papers and abstracts go to stderr.

## Coverage (checked 2026-12-03)

| Venue | With abstracts | Before that |
|---|---|---|
| USENIX Security | 2012 onwards (`usenixsecurity12`) | 404 on usenix.org |
| SOUPS | 2016 onwards (`soups2016`), when it moved to USENIX | not on usenix.org; the ACM DL has 2005 to 2015 |
| NDSS | 2019 onwards | 2014 to 2018: titles, authors, PDF link and DOI only; the site has no paper pages, the abstracts are in the PDFs |

## Notes

- USENIX entries have no DOI; `url` is the presentation page.
- Keynotes and panels are in the USENIX sessions too, usually without an abstract.
- NDSS's workshops (USEC, BAR, ...) are not on the accepted-papers page and are not fetched.
- Braces in an abstract are turned into parentheses: one unbalanced brace would break the whole file.
- Runs under uv; depends on `beautifulsoup4` and `lxml`.
