# bib-screen

Screen a conference's proceedings for papers worth reading, from one BibTeX export of the whole proceedings.

Conference websites often list only titles, and digital libraries show abstracts one paper at a time.
A digital library's bulk citation export (the ACM DL's included) usually carries every abstract, though, so the whole proceedings is one file.
That file is too big to read whole: CCS 2026's 588 papers are 1.3 MB, about 330k tokens.
`bib-screen` slices it so that a reader, human or LLM, reads titles for everything and abstracts only for the candidates.

## Usage

```
./bib-screen.py list    proceedings.bib [--range 300-] [--kw-width 100]
./bib-screen.py show    proceedings.bib 3,7,10-12 [--chars 1100]
./bib-screen.py grep    proceedings.bib 'interview|participants|qualitative|incentive' [--min 2] [--exclude 3,7,10-12]
./bib-screen.py authors proceedings.bib Sasse "Parkin, Simon" "Kami Vaniea"
```

Entries are numbered by their position in the file, so the numbers from one command work in the next.

- `list`: index, title and the authors' own keywords, one line each; about 40 tokens per paper.
- `show`: title, first author, DOI link and abstract for the given indices.
- `grep`: entries whose title and abstract match the regex in at least `--min` distinct ways, for papers whose title hides what the abstract names; `--exclude` drops the ones already shortlisted.
- `authors`: entries with an author you name; accents and case are ignored, and a first name, if given, must match too.

## A screening pass

1. `list` everything and read it, shortlisting generously by title and keywords.
2. `grep` the abstracts for the vocabulary of your field, excluding the shortlist, to catch what titles hide.
3. `show` the shortlist and rank it from the abstracts.
4. `authors` for people you know.

## Notes

- ACM's export puts HTML entities (`&amp;`, `&nbsp;`) inside BibTeX fields on top of LaTeX escapes; both are decoded.
- Proceedings exports include keynotes, posters, demos, doctoral-symposium abstracts and workshop summaries alongside full papers; their titles usually say so (`POSTER:`, `DEMO:`).
- bibtexparser silently drops an entry whose braces don't balance, and ACM's export has a few (stray `}` in maths in an abstract, mangled `keywords`); bib-screen warns on stderr when entries go missing, and the fix is to balance the braces in the file.
- Runs under uv; the only dependency is `bibtexparser` 1.x.
  Tests: `uv run --with pytest --with 'bibtexparser<2' pytest tests`.
