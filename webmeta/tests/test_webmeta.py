"""Offline tests: extract() and the helpers on synthetic pages. Run: uv run --with pytest pytest webmeta/tests"""
import importlib.util
import json
from pathlib import Path

spec = importlib.util.spec_from_file_location('webmeta', Path(__file__).parent.parent / 'webmeta.py')
w = importlib.util.module_from_spec(spec)
spec.loader.exec_module(w)


def page(head):
    return f'<!DOCTYPE html><html lang="en-GB"><head>{head}</head><body><p>by Someone Else</p></body></html>'


def ld(obj):
    return f'<script type="application/ld+json">{json.dumps(obj)}</script>'


def best(c, field):
    return c[field][0][0] if field in c else None


def test_news_article_from_json_ld():
    c = w.extract(page(ld({'@context': 'https://schema.org', '@type': 'NewsArticle', 'headline': 'A headline',
                           'author': [{'@type': 'Person', 'name': 'Ada Lovelace'}, {'@type': 'Person', 'name': 'Charles Babbage'}],
                           'datePublished': '2023-07-04T15:35:16Z', 'publisher': {'@type': 'Organization', 'name': 'The Paper'}})
                       + '<meta property="og:site_name" content="The Paper"><title>A headline | The Paper</title>'), 'https://example.org/a')
    assert best(c, 'title') == 'A headline'
    assert best(c, 'authors') == ['Ada Lovelace', 'Charles Babbage']
    assert best(c, 'date') == '2023-07-04'
    assert best(c, 'type') == 'newspaperArticle'
    assert best(c, 'publisher') == 'The Paper'  # not the first named node, which is an author


def test_graph_reference_and_creator():
    """Yoast-style @graph: the publisher is an @id reference; Brookings puts the author in creator."""
    c = w.extract(page(ld({'@graph': [{'@type': 'WebPage', 'name': 'X | Site'},
                                      {'@type': 'BlogPosting', 'headline': 'X', 'creator': ['Cameron F. Kerry'], 'publisher': {'@id': '#org'}},
                                      {'@type': 'Organization', '@id': '#org', 'name': 'The Org'},
                                      {'@type': 'BreadcrumbList', 'itemListElement': [{'@type': 'ListItem', 'name': 'Home'}]}]})),
                  'https://example.org/x')
    assert best(c, 'authors') == ['Cameron F. Kerry']
    assert best(c, 'publisher') == 'The Org'
    assert best(c, 'type') == 'blogPost'


def test_highwire_tags_win_and_names_are_turned_round():
    c = w.extract(page('<meta name="citation_title" content="Paper"><meta name="citation_author" content="Whetzel, Deborah L.">'
                       '<meta name="citation_author" content="McDaniel, Michael A."><meta name="citation_publication_date" content="2009/09/01">'
                       '<meta name="citation_journal_title" content="HRMR"><meta name="citation_doi" content="doi:10.1016/j.hrmr.2009.03.007">'
                       + ld({'@type': 'ScholarlyArticle', 'headline': 'Other', 'author': 'Nobody'})), 'https://example.org/p')
    assert best(c, 'title') == 'Paper'
    assert best(c, 'authors') == ['Deborah L. Whetzel', 'Michael A. McDaniel']
    assert best(c, 'date') == '2009-09-01'
    assert best(c, 'doi') == '10.1016/j.hrmr.2009.03.007'
    assert best(c, 'type') == 'journalArticle'


def test_site_suffix_and_shorter_title():
    c = w.extract(page('<title>Reflecting on 5 years | Blog | OneTrust</title><meta property="og:site_name" content="OneTrust">'
                       '<meta property="og:title" content="Reflecting on 5 years">'), 'https://www.onetrust.com/blog/r')
    assert best(c, 'title') == 'Reflecting on 5 years'
    # no site name declared: the domain stands in for it
    assert best(w.extract(page('<title>Art. 71 Penalties - EU AI Act</title>'), 'https://www.euaiact.com/article/71'), 'title') == 'Art. 71 Penalties'
    # a dash inside a title that isn't a site name stays
    assert best(w.extract(page('<title>Privacy - a losing game</title>'), 'https://example.org/'), 'title') == 'Privacy - a losing game'


def test_meta_fallbacks_skip_urls():
    c = w.extract(page('<meta property="article:author" content="https://www.facebook.com/someone">'
                       '<meta name="author" content="By Jessica Klein"><meta property="article:published_time" content="2023-06-15T10:00:00Z">'),
                  'https://example.org/n')
    assert best(c, 'authors') == ['Jessica Klein']
    assert best(c, 'date') == '2023-06-15'


def test_norm_date():
    assert w.norm_date('2018-07-12T11:00:00+00:00') == '2018-07-12'
    assert w.norm_date('2009/9/1') == '2009-09-01'
    assert w.norm_date('2011-11') == '2011-11'
    assert w.norm_date('July 12, 2018') == '2018-07-12'
    assert w.norm_date('12 July 2018') == '2018-07-12'
    assert w.norm_date('soon') is None


def test_names():
    assert w.names([{'@type': 'Person', 'givenName': 'Ada', 'familyName': 'Lovelace'}, 'by Charles Babbage', 'https://x.org/a']) == \
        ['Ada Lovelace', 'Charles Babbage']


def tiny_pdf(text, info):
    """A one-page PDF with an uncompressed text stream and a document information dictionary, offsets computed."""
    stream = f'BT /F1 12 Tf 72 720 Td ({text}) Tj ET'.encode()
    objs = [b'<< /Type /Catalog /Pages 2 0 R >>', b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
            b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>',
            b'<< /Length %d >>\nstream\n' % len(stream) + stream + b'\nendstream',
            b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
            ('<< ' + ' '.join(f'/{k} ({v})' for k, v in info.items()) + ' >>').encode()]
    out, offsets = b'%PDF-1.4\n', []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b'%d 0 obj\n' % i + o + b'\nendobj\n'
    xref = len(out)
    out += b'xref\n0 %d\n0000000000 65535 f \n' % (len(objs) + 1) + b''.join(b'%010d 00000 n \n' % o for o in offsets)
    return out + b'trailer\n<< /Size %d /Root 1 0 R /Info 6 0 R >>\nstartxref\n%d\n%%%%EOF\n' % (len(objs) + 1, xref)


def test_pdf_information_and_first_page():
    c = w.extract_pdf(tiny_pdf('A Report doi:10.1234/abc.5.', {'Title': 'A Report', 'Author': 'Ada Lovelace; Charles Babbage',
                                                                   'CreationDate': "D:20230306141316Z00'00'"}))
    assert best(c, 'type') == 'document'
    assert best(c, 'title') == 'A Report'
    assert best(c, 'authors') == ['Ada Lovelace', 'Charles Babbage']
    assert best(c, 'date') == '2023-03-06'
    assert best(c, 'pagecount') == '1'
    assert 'A Report' in best(c, 'firstpage')
    assert best(c, 'doi') == '10.1234/abc.5'


def test_unreadable_pdf_still_says_so():
    c = w.extract_pdf(b'%PDF-1.4\ngarbage')
    assert best(c, 'type') == 'document' and best(c, 'firstpage').startswith('unreadable')


def test_publisher_as_a_list_of_objects():
    """The EU's DMA site gives JSON-LD publisher as a list of organisations, each with nested objects."""
    c = w.extract(page(ld({'@type': 'CreativeWork', 'name': 'About the DMA', 'publisher': [
        {'@type': ['GovernmentOrganization'], 'identifier': {'@type': 'PropertyValue', 'value': 'COMP'}, 'name': 'Directorate-General for Competition'},
        {'@type': 'GovernmentOrganization', 'name': 'DG CONNECT'}]})), 'https://example.eu/a')
    assert best(c, 'publisher') == 'Directorate-General for Competition; DG CONNECT'
