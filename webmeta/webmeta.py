#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = ["pypdf[crypto]"]  # crypto: many PDFs are AES-encrypted with an empty password (Kansas City Fed)
# ///
"""Bibliographic metadata for a web page, PDF or DOI: title, authors, date, site, a Zotero item type, each with where it came from.

Reads what the page itself declares (Highwire citation_* tags, JSON-LD, article:/Parse.ly tags, OpenGraph, Dublin Core, <title>),
fills in from Crossref when the page names a DOI, and reads the Wayback Machine's copy when the page is gone.
A PDF gives what its document information says, its page count and the text of its first page, where title and authors usually are.
A page that refuses the request (403, 429) is reported as blocked: the archive is not used to get round a refusal.
"""
import argparse, gzip, html, json, os, re, sys, urllib.error, urllib.parse, urllib.request, zlib
from datetime import datetime
from html.parser import HTMLParser

UA = 'webmeta/0.1 (+https://github.com/watercrossing/tools)'
DOI_RE = re.compile(r'\b(10\.\d{4,9}/[^\s"<>#?&]+)', re.I)
BLOCKED, GONE = {401, 403, 429, 451}, {404, 410}
# schema.org @type -> Zotero item type; Article, WebPage and the like fall through to webpage
TYPES = {'NewsArticle': 'newspaperArticle', 'ReportageNewsArticle': 'newspaperArticle', 'OpinionNewsArticle': 'newspaperArticle',
         'AnalysisNewsArticle': 'newspaperArticle', 'BlogPosting': 'blogPost', 'LiveBlogPosting': 'blogPost', 'ScholarlyArticle': 'journalArticle',
         'Report': 'report', 'Book': 'book', 'Chapter': 'bookSection', 'Thesis': 'thesis', 'Dataset': 'dataset', 'PodcastEpisode': 'podcast',
         'VideoObject': 'videoRecording', 'Legislation': 'statute'}
ARTICLEISH = {*TYPES, 'Article', 'TechArticle', 'Review', 'CreativeWork', 'WebPage', 'AboutPage', 'CollectionPage'}
CROSSREF_TYPES = {'journal-article': 'journalArticle', 'proceedings-article': 'conferencePaper', 'book-chapter': 'bookSection', 'book': 'book',
                  'monograph': 'book', 'edited-book': 'book', 'report': 'report', 'posted-content': 'preprint', 'dataset': 'dataset',
                  'dissertation': 'thesis', 'standard': 'standard'}
MONTHS = '%d %B %Y', '%B %d, %Y', '%B %d %Y', '%d %b %Y', '%b %d, %Y', '%B %Y', '%a, %d %b %Y %H:%M:%S %Z'


class Unreachable(Exception):
    pass


def fetch_raw(url, timeout=30):
    """(final url, status, body bytes, content type, charset); network failures that mean the site is gone come back as status 0."""
    req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept': 'text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.5'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read(50_000_000)  # a report PDF runs to tens of MB; a page is far smaller
            # urllib doesn't decompress, and the archive's id_ copies come gzipped as the site served them, whatever we accept
            enc = r.headers.get('Content-Encoding', '').lower()
            body = gzip.decompress(body) if enc == 'gzip' or body[:2] == b'\x1f\x8b' else zlib.decompress(body, -15) if enc == 'deflate' else body
            return r.geturl(), r.status, body, r.headers.get_content_type(), r.headers.get_content_charset()
    except urllib.error.HTTPError as e:
        return url, e.code, b'', '', None
    except urllib.error.URLError as e:
        if isinstance(e.reason, TimeoutError):
            raise Unreachable(f'timed out after {timeout} s')
        return url, 0, b'', '', None  # DNS failure, refused connection: the site is gone
    except TimeoutError:
        raise Unreachable(f'timed out after {timeout} s')


def fetch(url, timeout=30):
    """(final url, status, text)."""
    final, status, body, _, charset = fetch_raw(url, timeout)
    return final, status, body.decode(charset or 'utf-8', 'replace')


def pdf_date(s):
    """D:20230306141316Z00'00' -> 2023-03-06"""
    m = re.match(r"D?:?(\d{4})(\d{2})?(\d{2})?", s or '')
    return '-'.join(p for p in m.groups() if p) if m else None


def extract_pdf(body):
    """Candidates per field from a PDF: its document information, page count and first page's text."""
    import io, logging
    from pypdf import PdfReader
    logging.getLogger('pypdf').setLevel(logging.ERROR)  # its notes on repairing a damaged xref table say nothing about the document  # here, not at the top: only a PDF needs it, and a page lookup stays dependency-free in effect
    try:
        r = PdfReader(io.BytesIO(body))
        info, n = r.metadata or {}, len(r.pages)
        text = r.pages[0].extract_text() or '' if n else ''
    except Exception as e:  # a damaged PDF still says it is one
        return {'type': [('document', 'PDF')], 'firstpage': [(f'unreadable: {e}', 'pypdf')]}
    c = {'type': [('document', 'PDF')], 'pagecount': [(str(n), 'PDF')]}
    # Word and InDesign leave their own names in Title ("Microsoft Word - draft3.docx"); shown, with its source, for what it is worth
    for field, key in (('title', '/Title'), ('authors', '/Author'), ('description', '/Subject')):
        if v := str(info.get(key) or '').strip():
            c[field] = [([a.strip() for a in re.split(r';|\band\b', v) if a.strip()] if field == 'authors' else v, f'PDF {key[1:]}')]
    for field, key in (('date', '/CreationDate'), ('modified', '/ModDate')):
        if d := pdf_date(str(info.get(key) or '')):
            c[field] = [(d, f'PDF {key[1:]}: when the file was made')]
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if lines:
        c['firstpage'] = [(' / '.join(lines)[:1500], 'page 1')]
    if m := DOI_RE.search(text):
        c['doi'] = [(m.group(1).rstrip('.,;)'), 'page 1')]
    return c


def get_json(url):
    final, status, text = fetch(url)
    return json.loads(text) if status == 200 else None


class Head(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.meta, self.jsonld, self.title, self.links, self.lang = [], [], '', {}, ''
        self._in = None

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): v or '' for k, v in attrs}
        if tag == 'meta' and (k := a.get('property') or a.get('name') or a.get('itemprop')) and a.get('content', '').strip():
            self.meta.append((k.strip().lower(), html.unescape(a['content']).strip()))
        elif tag == 'script' and a.get('type', '').lower() == 'application/ld+json':
            self._in = 'ld'
            self.jsonld.append('')
        elif tag == 'title' and not self.title:
            self._in = 'title'
        elif tag == 'link' and a.get('href'):
            for rel in a.get('rel', '').lower().split():
                self.links.setdefault(rel, a['href'])
        elif tag == 'html':
            self.lang = a.get('lang', '')

    def handle_endtag(self, tag):
        if tag in ('script', 'title'):
            self._in = None

    def handle_data(self, data):
        if self._in == 'ld':
            self.jsonld[-1] += data
        elif self._in == 'title':
            self.title += data


def nodes(blobs):
    """Every dict in the page's JSON-LD, @graph and nesting flattened."""
    def walk(o):
        if isinstance(o, list):
            for x in o:
                yield from walk(x)
        elif isinstance(o, dict):
            yield o
            for k, v in o.items():
                if k in ('@graph', 'mainEntity', 'mainEntityOfPage', 'itemListElement') or isinstance(v, list):
                    yield from walk(v)
    for b in blobs:
        try:
            yield from walk(json.loads(b.strip().rstrip(';')))
        except json.JSONDecodeError:
            pass


def types(n):
    t = n.get('@type', [])
    return set(t if isinstance(t, list) else [t])


def names(v):
    """Author names from a JSON-LD or meta value: strings, Person/Organization objects, lists of either; URLs dropped."""
    if isinstance(v, list):
        return [n for x in v for n in names(x)]
    if isinstance(v, dict):
        n = v.get('name') or ' '.join(filter(None, (v.get('givenName'), v.get('familyName'))))
        return names(n) if n else []
    s = re.sub(r'^\s*by\s+', '', html.unescape(str(v)), flags=re.I).strip()
    return [] if not s or re.match(r'https?://', s) else [s]


def norm_date(s):
    s = str(s).strip()
    if m := re.match(r'(\d{4})(?:[-/](\d{1,2})(?:[-/](\d{1,2}))?)?(?![\d])', s):
        return '-'.join(p.zfill(2) for p in m.groups() if p)
    for f in MONTHS:
        try:
            d = datetime.strptime(s, f)
            return d.strftime('%Y-%m' if f == '%B %Y' else '%Y-%m-%d')
        except ValueError:
            pass
    return None


def strip_site(title, sites):
    """'Headline | Site' -> 'Headline' when the tail is the site's name (or the title has nothing else to lose)."""
    parts = re.split(r'\s+[|–—-]\s+', title)
    squash = lambda s: re.sub(r'[^a-z0-9]', '', s.lower().removeprefix('www.'))
    tail = squash(parts[-1])  # 'EU AI Act' matches euaiact.com, 'IAPP' matches IAPP.org
    if len(parts) > 1 and tail and any(s and (squash(s).startswith(tail) or tail.startswith(squash(s)[:12])) for s in sites):
        return ' - '.join(parts[:-1]).strip()
    return title.strip()


def extract(text, url):
    """Candidates per field, best source first: {field: [(value, source), ...]}."""
    h = Head()
    h.feed(text)
    meta = {}
    for k, v in h.meta:
        meta.setdefault(k, []).append(v)
    c = {}

    def add(field, value, source):
        if value and (value := value if isinstance(value, list) else str(value).strip()):
            c.setdefault(field, []).append((value, source))

    first = lambda k: meta.get(k, [None])[0]
    # Highwire Press tags: what scholarly publishers, repositories and Google Scholar use
    add('title', first('citation_title'), 'citation_title')
    add('authors', [re.sub(r'^(.+?),\s*(.+)$', r'\2 \1', a) for a in meta.get('citation_author', [])], 'citation_author')
    for k in ('citation_publication_date', 'citation_date', 'citation_online_date'):
        add('date', norm_date(first(k) or ''), k)
    for k in ('citation_journal_title', 'citation_conference_title', 'citation_book_title', 'citation_technical_report_institution'):
        add('container', first(k), k)
    add('publisher', first('citation_publisher'), 'citation_publisher')
    add('pdf', first('citation_pdf_url'), 'citation_pdf_url')
    for k in ('citation_doi', 'prism.doi', 'dc.identifier', 'dc.identifier.doi', 'bepress_citation_doi'):
        for v in meta.get(k, []):
            if m := DOI_RE.search(v):
                add('doi', m.group(1), k)
    kind = ('journalArticle' if first('citation_journal_title') else 'conferencePaper' if first('citation_conference_title')
            else 'report' if first('citation_technical_report_institution') else 'thesis' if first('citation_dissertation_institution')
            else 'preprint' if first('citation_arxiv_id') or 'arxiv.org' in url else None)
    add('type', kind, 'citation_*')

    # JSON-LD: the main node is the first article-like one with a headline or name
    ld = list(nodes(h.jsonld))
    main = next((n for n in ld if types(n) & ARTICLEISH and (n.get('headline') or n.get('name')) and (n.get('author') or n.get('creator'))), None) \
        or next((n for n in ld if types(n) & (ARTICLEISH - {'WebPage', 'CollectionPage'}) and n.get('headline')), None) \
        or next((n for n in ld if types(n) & ARTICLEISH), None)
    if main:
        t = sorted(types(main))[0] if types(main) else ''
        add('title', main.get('headline') or main.get('name'), f'JSON-LD {t}')
        add('authors', names(main.get('author') or main.get('creator') or []), f'JSON-LD {t}')
        add('date', norm_date(main.get('datePublished') or main.get('dateCreated') or ''), f'JSON-LD {t}.datePublished')
        add('modified', norm_date(main.get('dateModified') or ''), f'JSON-LD {t}.dateModified')
        pub = main.get('publisher') or {}
        if isinstance(pub, dict) and pub.get('@id') and not pub.get('name'):  # a reference to a node elsewhere in the graph
            pub = next((n for n in ld if n.get('@id') == pub['@id'] and n.get('name')), pub)
        # a list of Organization objects on the EU's sites (DMA, 2026-12-10), so names() and not just .get('name')
        add('publisher', '; '.join(names(pub)) or None, f'JSON-LD {t}.publisher')
        add('container', (main.get('isPartOf') or {}).get('name') if isinstance(main.get('isPartOf'), dict) else None, f'JSON-LD {t}.isPartOf')
        add('type', next((TYPES[x] for x in types(main) if x in TYPES), None), f'JSON-LD {t}')
        for v in filter(None, [main.get('identifier'), main.get('sameAs'), main.get('url')]):
            if m := DOI_RE.search(json.dumps(v)):
                add('doi', m.group(1), f'JSON-LD {t}')
    add('site', next((n.get('name') for n in ld if types(n) & {'WebSite'} and n.get('name')), None), 'JSON-LD WebSite')

    # news and blog platforms
    for k in ('article:author', 'author', 'parsely-author', 'sailthru.author', 'byl', 'dc.creator', 'cxenseparse:author'):
        add('authors', [n for v in meta.get(k, []) for n in names(v)], k)
    for k in ('article:published_time', 'parsely-pub-date', 'sailthru.date', 'date', 'dc.date', 'dc.date.issued', 'dcterms.date',
              'pubdate', 'publish-date', 'cxenseparse:recs:publishtime'):
        add('date', norm_date(first(k) or ''), k)
    add('modified', norm_date(first('article:modified_time') or ''), 'article:modified_time')
    add('site', first('og:site_name'), 'og:site_name')
    add('site', first('application-name'), 'application-name')
    add('publisher', first('dc.publisher'), 'dc.publisher')
    add('title', first('og:title'), 'og:title')
    add('title', first('dc.title'), 'dc.title')
    add('title', first('twitter:title'), 'twitter:title')
    add('title', re.sub(r'\s+', ' ', h.title), '<title>')
    add('type', 'newspaperArticle' if first('og:type') == 'article' and first('article:section') else None, 'og:type article')
    add('description', first('description') or first('og:description'), 'description')
    add('language', h.lang or first('dc.language') or first('og:locale'), 'lang')
    add('canonical', urllib.parse.urljoin(url, h.links['canonical']) if 'canonical' in h.links else None, 'link rel=canonical')
    if m := DOI_RE.search(urllib.parse.unquote(url)):
        add('doi', m.group(1), 'url')

    # the same title from every source, with the site's name taken off
    sites = [v for v, _ in c.get('site', []) + c.get('publisher', [])] + [urllib.parse.urlsplit(h.links.get('canonical') or url).hostname or '']
    c['title'] = [(strip_site(html.unescape(v), sites), s) for v, s in c.get('title', [])]
    # 'Headline | Blog | Site' loses only its last part; another source with just the headline wins
    if c['title'] and (short := next((t for t in c['title'][1:] if len(t[0]) < len(c['title'][0][0]) and
                                      re.match(r'\s*[|–—:-]\s', c['title'][0][0][len(t[0]):]) and c['title'][0][0].startswith(t[0])), None)):
        c['title'].insert(0, short)
    return c


def crossref(doi):
    m = (get_json(f'https://api.crossref.org/works/{urllib.parse.quote(doi)}') or {}).get('message')
    if not m:
        return {}
    dp = next((m[k]['date-parts'][0] for k in ('published-print', 'published-online', 'issued') if m.get(k, {}).get('date-parts', [[None]])[0][0]), None)
    c = {'title': (m.get('title') or [None])[0], 'container': (m.get('container-title') or [None])[0], 'publisher': m.get('publisher'),
         'date': '-'.join(str(p).zfill(2) for p in dp) if dp else None, 'type': CROSSREF_TYPES.get(m.get('type')),
         'volume': m.get('volume'), 'issue': m.get('issue'), 'pages': m.get('page'), 'issn': (m.get('ISSN') or [None])[0],
         'authors': [' '.join(filter(None, (a.get('given'), a.get('family')))) or a.get('name') for a in m.get('author', [])] or None}
    return {k: [(v, 'Crossref')] for k, v in c.items() if v}


def unpaywall(doi):
    if not (email := os.environ.get('UNPAYWALL_EMAIL')):
        return None
    r = get_json(f'https://api.unpaywall.org/v2/{urllib.parse.quote(doi)}?email={urllib.parse.quote(email)}') or {}
    best = r.get('best_oa_location') or {}
    if best.get('url_for_pdf'):
        return best['url_for_pdf'], 'Unpaywall'
    return (best['url'], 'Unpaywall, open-access page: no direct PDF') if best.get('url') else None


def wayback(url, at):
    """The archived copy nearest `at` (YYYY-MM-DD, or None for the latest): (raw-content url, YYYY-MM-DD) or None."""
    # The CDX index, not /wayback/available: that one answers "no snapshots" for pages the index has (2026-12-10, wita.org)
    q = f'https://web.archive.org/cdx/search/cdx?url={urllib.parse.quote(url, safe="")}&output=json&filter=statuscode:200&limit=' \
        + (f'1&sort=closest&closest={at.replace("-", "").ljust(8, "0")}' if at else '-1')
    rows = get_json(q) or []
    if len(rows) < 2:
        return None
    ts, original = rows[1][1], rows[1][2]
    return f'https://web.archive.org/web/{ts}id_/{original}', f'{ts[:4]}-{ts[4:6]}-{ts[6:8]}'  # id_: the page as served, without the toolbar


def lookup(target, at=None, archive=False):
    """{'url', 'fields': {name: [(value, source), ...]}, 'notes': [...]}, raising Unreachable when there is nothing to read."""
    notes, fields = [], {}
    is_doi = not re.match(r'https?://', target) or urllib.parse.urlsplit(target).hostname in ('doi.org', 'dx.doi.org')
    doi = m.group(1) if is_doi and (m := DOI_RE.search(urllib.parse.unquote(target))) else None
    url = target
    if not doi:
        if not re.match(r'https?://', url):
            url = 'https://' + url
        final, status, body, ctype, charset = (url, None, b'', '', None) if archive else fetch_raw(url)
        if status in BLOCKED:
            raise Unreachable(f'{status}: the site refuses automated requests; open it in a browser')
        if archive or status in GONE or status == 0:
            snap = wayback(url, at)
            if not snap:
                raise Unreachable(f'{"no archived copy" if archive else f"gone ({status or "no such site"}) and no archived copy"} of {url}')
            notes.append(('archived copy as requested' if archive else f'live page gone ({status or "site unreachable"}); read the archived copy')
                         + f' of {snap[1]}: {snap[0].replace("id_/", "/")}')
            final, status, body, ctype, charset = fetch_raw(snap[0])
        if status != 200 or not body:
            raise Unreachable(f'{status} from {final}')
        url = final
        is_pdf = ctype == 'application/pdf' or body[:5] == b'%PDF-'
        fields = extract_pdf(body) if is_pdf else extract(body.decode(charset or 'utf-8', 'replace'), url)
        doi = (fields.get('doi') or [(None,)])[0][0]
    if doi:
        for k, v in crossref(doi).items():
            fields[k] = v + fields.get(k, [])  # Crossref first: it is the publisher's own deposit
        fields.setdefault('doi', [(doi, 'input')])
        if oa := unpaywall(doi):
            fields.setdefault('pdf', []).insert(0, oa)
    fields.setdefault('type', [('webpage', 'default')])

    dates = list(dict.fromkeys(v for v, _ in fields.get('date', [])))
    if len(dates) > 1 and len({d[:7] for d in dates}) > 1:
        notes.append('sources disagree on the date: ' + ', '.join(f'{v} ({s})' for v, s in fields['date'] if v != dates[0] or s == fields['date'][0][1]))
    if at and dates and dates[0] > at:
        notes.append(f'published {dates[0]}, after the access date {at}: probably when the site was rebuilt, not when this was written')
    if (a := fields.get('authors')) and set(a[0][0]) & {v for v, _ in fields.get('site', []) + fields.get('publisher', [])}:
        notes.append('the author given is the site itself')
    return {'url': url, 'fields': fields, 'notes': notes}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('target', help='a URL, or a DOI')
    ap.add_argument('--at', help='when the page was read (YYYY-MM-DD, e.g. Zotero\'s access date): picks the archived copy, and flags later dates')
    ap.add_argument('--archive', action='store_true', help='read the archived copy nearest --at though the live page answers (it has changed since)')
    ap.add_argument('--json', action='store_true', help='every candidate for every field, with its source')
    ap.add_argument('--all', action='store_true', help='list the other candidates under each field too')
    args = ap.parse_args()
    if args.at and not re.fullmatch(r'\d{4}(-\d{2}(-\d{2})?)?', args.at):
        ap.error('--at takes YYYY, YYYY-MM or YYYY-MM-DD')
    try:
        r = lookup(args.target, args.at, args.archive)
    except Unreachable as e:
        print(f'webmeta: {e}', file=sys.stderr)
        return 3 if str(e)[:3].isdigit() and int(str(e)[:3]) in BLOCKED else 1
    if args.json:
        print(json.dumps({'url': r['url'], 'notes': r['notes'],
                          'fields': {k: [{'value': v, 'source': s} for v, s in vs] for k, vs in r['fields'].items()}}, ensure_ascii=False, indent=1))
        return 0
    order = ['type', 'title', 'authors', 'date', 'modified', 'container', 'site', 'publisher', 'volume', 'issue', 'pages', 'issn', 'doi', 'pdf',
             'pagecount', 'canonical', 'language', 'description', 'firstpage']
    print(f'{"url":<11} {r["url"]}')
    for k in sorted(r['fields'], key=lambda k: order.index(k) if k in order else 99):
        vs = r['fields'][k]
        seen = set()
        for i, (v, s) in enumerate(vs if args.all else vs[:1]):
            shown = '; '.join(v) if isinstance(v, list) else v
            if k in ('description', 'firstpage'):
                cap = 150 if k == 'description' else 600
                shown = shown[:cap] + ('…' if len(shown) > cap else '')
            if shown in seen:
                continue
            seen.add(shown)
            print(f'{k if i == 0 else "":<11} {shown}  ({s})' if i == 0 else f'{"":<13}{shown}  ({s})')
    for n in r['notes']:
        print(f'note: {n}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
