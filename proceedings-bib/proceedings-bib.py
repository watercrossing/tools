#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = [
#     "beautifulsoup4",
#     "lxml",
# ]
# ///
"""Fetch a whole conference's proceedings, abstracts included, as one BibTeX file.

USENIX conferences (Security, SOUPS, OSDI, ...) put every abstract on one technical-sessions page;
NDSS needs one request per paper, with DOIs joined in from Crossref.
"""
import argparse, json, re, sys, time, unicodedata, urllib.error, urllib.parse, urllib.request
from bs4 import BeautifulSoup

UA = 'proceedings-bib/0.1 (+https://github.com/watercrossing/tools)'


def get(url, tries=4):
    for n in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA}), timeout=60) as r:
                return r.read().decode('utf-8', 'replace')
        except Exception as e:
            if n == tries - 1 or 400 <= getattr(e, 'code', 0) < 500:
                raise
            print(f'retry {url}: {e}', file=sys.stderr)
            time.sleep(2 ** (n + 1))


def text(el):
    return re.sub(r'\s+', ' ', el.get_text(' ')).strip() if el else ''


def split_names(s):
    return [n.strip(' ,;') for n in re.split(r',\s*(?:and\s+)?|\s+and\s+', s) if n.strip(' ,;')]


def usenix(conf):
    base = 'https://www.usenix.org'
    try:
        soup = BeautifulSoup(get(f'{base}/conference/{conf}/technical-sessions'), 'lxml')
    except urllib.error.HTTPError as e:  # some years (SOUPS 2026) call it "program"
        if e.code != 404:
            raise
        soup = BeautifulSoup(get(f'{base}/conference/{conf}/program'), 'lxml')
    booktitle = re.sub(r'Technical Sessions|Program|Proceedings', '', text(soup.select_one('title')).split('|')[0]).strip()
    if not booktitle:  # older pages are titled just "Technical Sessions"
        m = re.fullmatch(r'([a-z]+?)(\d+)', conf)
        booktitle = {'usenixsecurity': "USENIX Security '", 'soups': 'SOUPS '}.get(m.group(1), m.group(1) + ' ') + m.group(2) if m else conf
    seen = set()
    for art in soup.select('.node-paper'):  # <article> since about 2017, <div> before
        a = art.select_one('h2 a')
        if not a or a['href'] in seen:
            continue
        seen.add(a['href'])
        ab = art.select_one('.field-name-field-paper-description-long') or art.select_one('.field-name-field-paper-description')
        if ab and (lab := ab.select_one('.field-label')):
            lab.decompose()
        people = art.select_one('.field-name-field-paper-people-text p') or art.select_one('.field-name-field-paper-people-text')
        names, buf = [], ''
        for c in (people.contents if people else []):
            if getattr(c, 'name', None) == 'em':  # an affiliation ends a run of names
                names += split_names(buf)
                buf = ''
            else:
                buf += c.get_text() if hasattr(c, 'get_text') else str(c)
        names += split_names(buf)
        sess = art.find_parent(class_='node-session')
        yield dict(key=f"{conf}-{a['href'].rstrip('/').rsplit('/', 1)[-1]}", title=text(a), author=names, abstract=text(ab),
                   keywords=text(sess.select_one('h2')) if sess else '', url=base + a['href'], booktitle=booktitle)


def norm(t):
    t = unicodedata.normalize('NFKD', t).lower()
    return re.sub(r'[^a-z0-9]', '', t)


def crossref_dois(year):
    q = urllib.parse.urlencode({'filter': f'from-pub-date:{year}-01-01,until-pub-date:{year}-12-31', 'rows': 1000, 'select': 'DOI,title'})
    items = json.loads(get(f'https://api.crossref.org/prefixes/10.14722/works?{q}'))['message']['items']
    return {norm(i['title'][0]): i['DOI'] for i in items if i.get('title') and f'ndss.{year}' in i['DOI']}


def ndss(year, delay):
    soup = BeautifulSoup(get(f'https://www.ndss-symposium.org/ndss{year}/accepted-papers/'), 'lxml')
    links = list(dict.fromkeys(a['href'] for a in soup.select('a[href*="/ndss-paper/"]') if '/ndss-paper/' in a['href']))
    dois = crossref_dois(year)
    booktitle = f'Network and Distributed System Security Symposium (NDSS) {year}'
    if not links:  # before 2019 there are no paper pages: titles, authors and PDF links only, no abstracts
        blocks = soup.select('div.single-paper')
        print(f'ndss{year}: {len(blocks)} papers, titles only (no paper pages), {len(dois)} DOIs from Crossref', file=sys.stderr)
        for n, b in enumerate(blocks):
            title, pdf = text(b.select_one('h3')), b.select_one('a[href$=".pdf"]')
            yield dict(key=f'ndss{year}-{n:03d}', title=title, author=split_names(text(b.select_one('h3 ~ p'))), abstract='', keywords='',
                       url=pdf['href'] if pdf else '', doi=dois.get(norm(title), ''), booktitle=booktitle)
        return
    print(f'ndss{year}: {len(links)} papers, {len(dois)} DOIs from Crossref', file=sys.stderr)
    for n, url in enumerate(links):
        time.sleep(delay)
        p = BeautifulSoup(get(url), 'lxml')
        title = text(p.select_one('h1.entry-title') or p.select_one('h1'))
        data = p.select_one('.paper-data')
        paras = [text(x) for x in data.find_all('p') if text(x)] if data else []
        # the authors are the first paragraph, inside <strong>; nested <p>s repeat text, so drop exact repeats
        paras = list(dict.fromkeys(paras))
        authors = text(data.select_one('strong')) if data and data.select_one('strong') else (paras[0] if paras else '')
        abstract = ' '.join(x for x in paras if x != authors and x not in authors)
        abstract = re.sub(r'^abstract\W*', '', abstract, flags=re.I)  # some pages lead with "Abstract—"
        bare = re.sub(r'\([^()]*(\([^()]*\)[^()]*)*\)', '', authors)  # drop "(Affiliation)", one level of nesting
        yield dict(key=f'ndss{year}-{n:03d}', title=title, author=split_names(bare), abstract=abstract, keywords='',
                   url=url, doi=dois.get(norm(title), ''), booktitle=booktitle)
        if n % 25 == 24:
            print(f'  {n + 1}/{len(links)}', file=sys.stderr)


def bib(e, year):
    esc = lambda s: s.replace('{', '(').replace('}', ')')  # an unbalanced brace in an abstract breaks the whole file
    fields = dict(title=e['title'], author=' and '.join(e['author']), booktitle=e['booktitle'], year=str(year),
                  keywords=e.get('keywords', ''), doi=e.get('doi', ''), url=e['url'], abstract=e['abstract'])
    body = ',\n'.join(f'  {k} = {{{esc(v)}}}' for k, v in fields.items() if v)
    return f'@inproceedings{{{e["key"]},\n{body}\n}}\n'


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    u = sub.add_parser('usenix', help='a USENIX conference, by its URL slug, e.g. usenixsecurity25 or soups2025')
    u.add_argument('conf')
    n = sub.add_parser('ndss', help='NDSS main-symposium papers for a year')
    n.add_argument('year', type=int)
    n.add_argument('--delay', type=float, default=1.0, help='seconds between paper pages (default 1)')
    for p in (u, n):
        p.add_argument('-o', '--out', help='output file (default stdout)')
    a = ap.parse_args()
    if a.cmd == 'usenix':
        m = re.search(r'(\d{2,4})$', a.conf)
        year = int(m.group(1)) + (2000 if len(m.group(1)) == 2 else 0) if m else ''
        entries = list(usenix(a.conf))
    else:
        year, entries = a.year, list(ndss(a.year, a.delay))
    if not entries:
        sys.exit(f'no papers found for {a.cmd} {a.conf if a.cmd == "usenix" else a.year}: page layout not recognised?')
    out = ''.join(bib(e, year) for e in entries)
    (open(a.out, 'w', encoding='utf-8').write(out) if a.out else sys.stdout.write(out))
    print(f'{len(entries)} papers, {sum(1 for e in entries if e["abstract"])} with abstracts', file=sys.stderr)


if __name__ == '__main__':
    main()
