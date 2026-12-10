# webmeta

Bibliographic metadata for a web page, a PDF or a DOI: title, authors, date, site and a suggested Zotero item type, each with the tag it came from.
For fixing a reference manager's entries for web pages, which the browser connector often saves with no author, no date and the site's name stuck on the title.

```sh
webmeta https://www.politico.eu/article/eu-commission-cooks-up-gdpr-steroids-shot/
webmeta https://iapp.org/news/a/... --at 2023-10-06      # flags a published date later than when you read it
webmeta https://www.wita.org/atp-research/... --at 2023-11-07   # gone: reads the archived copy nearest that date
webmeta https://www.euaiact.com/article/71 --at 2023-12-12 --archive   # changed since: read the archived copy anyway
webmeta 10.1016/j.hrmr.2009.03.007                      # a DOI (or a doi.org link): Crossref's record
webmeta https://example.org/report.pdf                  # a PDF: its document information, page count and first page
webmeta --json <url>                                    # every candidate for every field, with its source
```

```
url         https://www.politico.eu/article/eu-commission-cooks-up-gdpr-steroids-shot/
type        newspaperArticle  (JSON-LD NewsArticle)
title       European Commission cooks up GDPR steroids shot  (JSON-LD NewsArticle)
authors     Clothilde Goujard  (JSON-LD NewsArticle)
date        2023-07-04  (JSON-LD NewsArticle.datePublished)
site        POLITICO  (og:site_name)
```

One file, run with [uv](https://docs.astral.sh/uv/); standard library only, apart from [pypdf](https://pypi.org/project/pypdf/) (with its crypto extra, since many PDFs are encrypted with an empty password) for reading PDFs.

## Where it looks

Best first; `--all` lists the runners-up under each field, `--json` all of them.

1. **Crossref**, when the page names a DOI or you give one: it is the publisher's own deposit.
   With `UNPAYWALL_EMAIL` set, [Unpaywall](https://unpaywall.org/products/api) adds an open-access PDF (or an open-access page, when it has no direct PDF link).
2. **Highwire `citation_*` tags**, which scholarly publishers, repositories and arXiv set for Google Scholar.
3. **JSON-LD**: the article-like node (`NewsArticle`, `BlogPosting`, `Report`, …), with `author` or `creator`, and `@id` references into a `@graph` followed.
4. **News and blog platform tags**: `article:author`, `article:published_time`, Parse.ly, Sailthru, `byl`.
5. **OpenGraph, Dublin Core and `<title>`.**

A **PDF** (by its content type, or a body starting `%PDF-`) has none of these.
It gives its document information (`Title`, `Author`, `Subject`), its page count, and the text of its first page as `firstpage`, which is where a report's title, authors and date usually are; a DOI on that page goes to Crossref as above.
Read the document information with care: `CreationDate` and `ModDate` are when the file was made, and word processors leave their own names in `Title` (`Microsoft Word - draft3.docx`).

The title loses a trailing `| Site` or `- Site` when the tail is the site's declared name or its domain (`- EU AI Act` on euaiact.com), and a shorter title from another source wins when the first is that title plus a section (`Reflecting on 5 years | Blog | OneTrust`).

## What it tells you

- **Notes** under the fields: dates the sources disagree on; a published date after `--at`, which is usually when the site was rebuilt (IAPP's articles all carry 2023-11 dates for that reason), not when the piece was written; an author that is just the site's own name.
- **Exit codes:** 0 found something; 1 gone with no archived copy, timed out, or an error; 3 **blocked**: the site refused the request (401, 403, 429, 451).

## The archive, and what it is not for

When the live page is gone (404, 410, or the domain no longer resolves), it reads the [Wayback Machine](https://web.archive.org/)'s copy nearest `--at`, or the latest copy without it, through the CDX index: the simpler `/wayback/available` endpoint answers "no snapshots" for pages the index has.
`--archive` asks for the archived copy even though the page answers, for a page whose content has changed since you cited it.

A page that **refuses** the request is reported as blocked and left alone: the archive is not used to get round a site's refusal.
It identifies itself honestly (`webmeta/0.1 (+https://github.com/watercrossing/tools)`), so sites behind bot protection (Cloudflare and the like) will refuse it; read those in a browser.

## Tests

```sh
uv run --with pytest --with pypdf pytest webmeta/tests
```

Offline, on synthetic pages and PDFs.
