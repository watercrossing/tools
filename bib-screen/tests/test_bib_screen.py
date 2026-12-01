import importlib.util, pathlib

HERE = pathlib.Path(__file__).parent
spec = importlib.util.spec_from_file_location('bib_screen', HERE.parent / 'bib-screen.py')
bs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bs)

BIB = r"""
@inproceedings{a,
author = {M{\"u}ller, Anna and Smith, Bob},
title = {Users \& Their Passwords: An Interview Study},
keywords = {usable security, passwords},
abstract = {We interviewed 20 participants&nbsp;about passwords. A qualitative thematic analysis follows.},
doi = {10.1/a}
}
@inproceedings{b,
author = {Lee, Chris},
title = {Faster Lattice Signatures},
keywords = {post-quantum, lattices},
abstract = {We make signatures faster.},
doi = {10.1/b}
}
"""


def bib(tmp_path):
    f = tmp_path / 'p.bib'
    f.write_text(BIB, encoding='utf-8')
    return str(f)


def test_load_cleans_entities_and_latex(tmp_path):
    p = bs.load(bib(tmp_path))
    assert p[0]['title'] == 'Users & Their Passwords: An Interview Study'
    assert '\xa0' not in p[0]['abstract'] and '&nbsp;' not in p[0]['abstract']
    assert p[0]['authors'][0] == 'Müller, Anna'


def test_indices():
    assert bs.indices('3, 7,10-12') == {3, 7, 10, 11, 12}
    assert bs.indices('') == set()
    assert {5, 999} <= bs.indices('5-') and 4 not in bs.indices('5-')


def test_list_and_grep(tmp_path, capsys):
    bs.main(['list', bib(tmp_path)])
    out = capsys.readouterr().out.splitlines()
    assert out == ['0 Users & Their Passwords: An Interview Study | usable security, passwords', '1 Faster Lattice Signatures | post-quantum, lattices']
    bs.main(['grep', bib(tmp_path), 'interview|participants|qualitative'])
    assert capsys.readouterr().out.startswith('0 ')
    bs.main(['grep', bib(tmp_path), 'interview|participants', '--exclude', '0'])
    assert capsys.readouterr().out == ''


def test_authors_ignores_accents_and_checks_first_name(tmp_path, capsys):
    bs.main(['authors', bib(tmp_path), 'Anna Muller', 'Lee, Dana'])
    out = capsys.readouterr().out
    assert '-> Müller, Anna' in out and 'Lee' not in out


def test_show_open_range_stops_at_last_entry(tmp_path, capsys):
    bs.main(['show', bib(tmp_path), '1-'])
    out = capsys.readouterr().out
    assert out.startswith('## 1 Faster Lattice Signatures') and 'https://doi.org/10.1/b' in out
