#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.13"
# dependencies = ["pytest"]
# ///
"""
Tests for zotero-index.py, against the synthetic export in tests/export.json.

Most tests drive the real CLI in a subprocess, with XDG_CONFIG_HOME and XDG_CACHE_HOME pointed into a temp dir; path mapping is also tested directly.

    uv run tests/test_zotero_index.py   # self-contained (installs pytest via uv)
    pytest tests/                       # if pytest is already available
"""
import importlib.util, json, os, shutil, subprocess, sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parent / "zotero-index.py"
spec = importlib.util.spec_from_file_location("zotero_index", SCRIPT)
zi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(zi)

CONFIG = """export = "{export}"
[path_map]
'C:\\Users\\alice\\Sync\\Zotero' = "/home/alice/sync/Zotero"
'C:\\Users\\alice\\Sync\\Zotero\\Archive' = "/mnt/archive"
"""


@pytest.fixture
def env(tmp_path):
    export = tmp_path / "library.json"
    shutil.copy(HERE / "export.json", export)
    (tmp_path / "config" / "zotero-index").mkdir(parents=True)
    (tmp_path / "config" / "zotero-index" / "config.toml").write_text(CONFIG.format(export=export))
    return tmp_path


def run(env, *args, cmd=(sys.executable, str(SCRIPT))):
    e = dict(os.environ, XDG_CONFIG_HOME=str(env / "config"), XDG_CACHE_HOME=str(env / "cache"), HOME=str(env))
    return subprocess.run([*cmd, *args], capture_output=True, text=True, env=e, cwd=env)


def touch_later(path):
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 10**9))


# --- path mapping ---

PATH_MAP = {r"C:\Users\alice\Sync\Zotero": "~/sync/Zotero", r"C:\Users\alice\Sync\Zotero\Archive": "/mnt/archive", "/srv/zotero": "/data/zotero"}


@pytest.mark.parametrize("raw, expected", [
    (r"C:\Users\alice\Sync\Zotero\sm\smith_example_2020.pdf", (os.path.expanduser("~/sync/Zotero/sm/smith_example_2020.pdf"), True)),
    (r"C:\Users\alice\Sync\Zotero\Archive\x.pdf", ("/mnt/archive/x.pdf", True)),           # longest prefix wins
    (r"c:\users\ALICE\sync\zotero\sm\a.pdf", (os.path.expanduser("~/sync/Zotero/sm/a.pdf"), True)),  # Windows prefixes ignore case
    (r"C:\Users\alice\Sync\ZoteroOld\a.pdf", ("C:/Users/alice/Sync/ZoteroOld/a.pdf", False)),  # only on a whole component
    (r"C:\Users\alice\Zotero\storage\K\a.pdf", ("C:/Users/alice/Zotero/storage/K/a.pdf", False)),
    ("/srv/zotero/a\\b.pdf", ("/data/zotero/a\\b.pdf", True)),                                # POSIX: backslash is just a character
    ("/SRV/zotero/a.pdf", ("/SRV/zotero/a.pdf", False)),                                      # POSIX prefixes are case-sensitive
])
def test_map_path(raw, expected):
    assert zi.map_path(raw, PATH_MAP) == expected


def test_empty_path_map_passes_paths_through():
    assert zi.map_path(r"C:\x\y.pdf", {}) == ("C:/x/y.pdf", True)


# --- config ---

def test_missing_config_names_expected_path(env):
    shutil.rmtree(env / "config")
    r = run(env, "path", "smith_example_2020")
    assert r.returncode == 3 and str(env / "config" / "zotero-index" / "config.toml") in r.stderr


def test_missing_export_is_a_short_error(env):
    (env / "library.json").unlink()
    r = run(env, "show", "smith_example_2020")
    assert r.returncode == 3 and "export not found" in r.stderr and "Traceback" not in r.stderr


def test_export_flag_overrides_config_and_works_without_one(env):
    other = env / "other.json"
    data = json.loads((env / "library.json").read_text())
    data["items"][0]["title"] = "From the other export"
    other.write_text(json.dumps(data))
    assert "From the other export" in run(env, "show", "smith_example_2020", "--export", str(other)).stdout
    shutil.rmtree(env / "config")
    r = run(env, "path", "smith_example_2020", "--export", str(other))  # no config: no path_map, paths pass through
    assert r.returncode == 0 and "C:/Users/alice/Sync/Zotero/sm/smith_example_2020.pdf" in r.stdout


def test_config_flag_overrides_location(env):
    alt = env / "alt.toml"
    alt.write_text(f'export = "library.json"\n[path_map]\n\'C:\\Users\\alice\\Sync\\Zotero\' = "/elsewhere"\n')  # relative to the config
    shutil.rmtree(env / "config")
    r = run(env, "--config", str(alt), "path", "smith_example_2020", "--ext", "pdf")
    assert r.stdout == "/elsewhere/sm/smith_example_2020.pdf\n"


def test_explicit_missing_config_is_an_error_even_with_export(env):
    r = run(env, "show", "smith_example_2020", "--config", str(env / "nope.toml"), "--export", str(env / "library.json"))
    assert r.returncode == 3 and "nope.toml" in r.stderr


# --- several exports ---

def second_export(env, title="From the second export", age=0):
    """Write a retitled copy of the export beside the first, age seconds off its mtime, and list both in the config."""
    other = env / "second.json"
    data = json.loads((env / "library.json").read_text())
    data["items"][0]["title"] = title
    other.write_text(json.dumps(data))
    st = (env / "library.json").stat()
    os.utime(other, ns=(st.st_atime_ns, st.st_mtime_ns + age * 10**9))
    cfg = env / "config" / "zotero-index" / "config.toml"
    cfg.write_text(cfg.read_text().replace(f'export = "{env / "library.json"}"', f'export = ["{env / "library.json"}", "second.json"]'))
    (env / "config" / "zotero-index" / "second.json").symlink_to(other)  # a relative entry is relative to the config, as for a single export
    return other


def test_newest_export_wins_and_the_other_takes_over_when_it_is_newer(env):
    second_export(env, age=10)
    r = run(env, "show", "smith_example_2020")
    assert "From the second export" in r.stdout and r.stderr == ""
    os.utime(env / "library.json", ns=(0, (env / "second.json").stat().st_mtime_ns + 10**9))
    assert "An Example of Usable Security" in run(env, "show", "smith_example_2020").stdout


def test_equal_mtimes_use_the_export_listed_first(env):
    second_export(env)
    assert "An Example of Usable Security" in run(env, "show", "smith_example_2020").stdout


def test_missing_export_is_skipped_with_a_warning(env):
    second_export(env, age=-10)
    (env / "library.json").unlink()
    r = run(env, "show", "smith_example_2020")
    assert r.returncode == 0 and "From the second export" in r.stdout and "skipped" in r.stderr and "library.json" in r.stderr


def test_all_exports_missing_names_them_all(env):
    second_export(env).unlink()
    (env / "library.json").unlink()
    r = run(env, "show", "smith_example_2020")
    assert r.returncode == 3 and "export not found" in r.stderr and "library.json" in r.stderr and "second.json" in r.stderr


def test_unreadable_newest_export_falls_back_with_a_warning(env):
    other = second_export(env, age=10)
    other.write_text('{"config": ')  # as if caught halfway through being written
    os.utime(other, ns=(0, (env / "library.json").stat().st_mtime_ns + 10**10))
    r = run(env, "show", "smith_example_2020")
    assert r.returncode == 0 and "An Example of Usable Security" in r.stdout and "skipped" in r.stderr and "not a BetterBibTeX JSON export" in r.stderr


def test_all_exports_unreadable_is_a_short_error(env):
    second_export(env, age=10).write_text("nope")
    (env / "library.json").write_text("nope")
    r = run(env, "show", "smith_example_2020")
    assert r.returncode == 3 and "library.json" in r.stderr and "second.json" in r.stderr and "Traceback" not in r.stderr


def test_export_flag_overrides_the_list(env):
    second_export(env, age=10)
    assert "An Example of Usable Security" in run(env, "show", "smith_example_2020", "--export", str(env / "library.json")).stdout


def test_export_of_the_wrong_type_is_a_short_error(env):
    cfg = env / "config" / "zotero-index" / "config.toml"
    cfg.write_text("export = 3\n")
    r = run(env, "show", "smith_example_2020")
    assert r.returncode == 3 and "must be a path or a list" in r.stderr and "Traceback" not in r.stderr


# --- index freshness ---

def test_rebuilds_when_export_changes(env):
    assert "An Example of Usable Security" in run(env, "show", "smith_example_2020").stdout
    data = json.loads((env / "library.json").read_text())
    data["items"][0]["title"] = "A Retitled Example"
    (env / "library.json").write_text(json.dumps(data))
    touch_later(env / "library.json")
    assert "A Retitled Example" in run(env, "show", "smith_example_2020").stdout


def test_rebuilds_when_config_changes(env):
    assert run(env, "path", "smith_example_2020", "--ext", "pdf").stdout.startswith("/home/alice/sync/Zotero/")
    cfg = env / "config" / "zotero-index" / "config.toml"
    cfg.write_text(cfg.read_text().replace("/home/alice/sync/Zotero", "/media/zotero"))
    touch_later(cfg)
    assert run(env, "path", "smith_example_2020", "--ext", "pdf").stdout == "/media/zotero/sm/smith_example_2020.pdf\n"


def test_fresh_index_does_not_read_the_export(env):
    assert run(env, "show", "smith_example_2020").returncode == 0
    (env / "library.json").chmod(0)  # still stat-able, no longer readable
    try:
        assert run(env, "show", "smith_example_2020").returncode == 0
    finally:
        (env / "library.json").chmod(0o644)
    assert not list((env / "cache" / "zotero-index").glob(".tmp-*"))


# --- commands ---

def test_path_and_ext_filter(env):
    r = run(env, "path", "smith_example_2020")
    assert r.stdout.splitlines() == ["/home/alice/sync/Zotero/sm/smith_example_2020.pdf", "/mnt/archive/smith_example_2020-slides.pptx"]
    assert run(env, "path", "smith_example_2020", "--ext", ".PDF").stdout.splitlines() == ["/home/alice/sync/Zotero/sm/smith_example_2020.pdf"]


def test_path_exit_1_when_none(env):
    assert run(env, "path", "lee_noattachment_2018").returncode == 1
    assert run(env, "path", "no_such_2000").returncode == 1
    assert run(env, "path", "smith_example_2020", "--ext", "epub").returncode == 1


def test_path_unmapped_goes_to_stderr(env):
    r = run(env, "path", "kim_storage_2022")
    assert r.returncode == 1 and r.stdout == "" and "unmapped: C:/Users/alice/Zotero/storage/ABCD1234/kim_storage_2022.pdf" in r.stderr
    j = json.loads(run(env, "path", "kim_storage_2022", "--json").stdout)
    assert j[0]["mapped"] is False


def test_duplicate_citekey_prints_all_and_exits_2(env):
    r = run(env, "path", "doe_duplicate_2021")
    assert r.returncode == 2 and len(r.stdout.splitlines()) == 2 and "CCCC3333" in r.stderr and "DDDD4444" in r.stderr
    r = run(env, "show", "doe_duplicate_2021", "--json")
    assert r.returncode == 2 and {x["itemKey"] for x in json.loads(r.stdout)} == {"CCCC3333", "DDDD4444"}


def test_show_record(env):
    r = run(env, "show", "smith_example_2020", "--json")
    (rec,) = json.loads(r.stdout)
    assert rec["authors"] == ["Smith, Alice", "Jones, Carol"]  # editors are not authors
    assert (rec["year"], rec["doi"], rec["tags"]) == ("2020", "10.1234/example.2020", ["usability", "Security"])
    assert len(rec["attachments"]) == 2  # the URL-only attachment has no path


def test_show_full_only_on_request(env):
    """show stays lean for research reading; --full adds every field and the creators' roles, for editing the entry."""
    lean = run(env, "show", "smith_example_2020").stdout
    assert "https://example.org/smith2020" not in lean and "accessDate" not in lean
    assert "full" not in json.loads(run(env, "show", "smith_example_2020", "--json").stdout)[0]
    assert "full" not in json.loads(run(env, "search", "example", "--json").stdout)[0]
    full = run(env, "show", "smith_example_2020", "--full").stdout
    assert "editor: " in full and "author: Smith, Alice" in full
    assert full.index("publicationTitle") < full.index("url") < full.index("accessDate") < full.index("abstract")
    (rec,) = json.loads(run(env, "show", "smith_example_2020", "--full", "--json").stdout)
    assert rec["full"]["fields"]["accessDate"] == "2021-03-04" and "citationKey" not in rec["full"]["fields"]


def test_collection_paths(env):
    (rec,) = json.loads(run(env, "show", "smith_example_2020", "--json").stdout)
    assert rec["collections"] == ["Reading", "Teaching", "Teaching/Module A/Week 1"]
    (rec,) = json.loads(run(env, "show", "org_handbook_2019", "--json").stdout)
    assert rec["collections"] == ["Teaching/Module A"]


def test_doi_lookup(env):
    assert run(env, "doi", "10.1234/EXAMPLE.2020").stdout == "smith_example_2020\n"
    assert run(env, "doi", "https://doi.org/10.5555/handbook").stdout == "org_handbook_2019\n"  # DOI from the extra field
    assert run(env, "doi", "10.0000/none").returncode == 1


def test_search(env):
    assert run(env, "search", "EXAMPLE", "smith").stdout == "smith_example_2020  2020  Smith, Alice  An Example of Usable Security\n"
    assert run(env, "search", "organisation").stdout.startswith("org_handbook_2019  2019  Example Organisation")
    assert {l.split()[0] for l in run(env, "search", "--tag", "USABILITY").stdout.splitlines()} == {"smith_example_2020", "lee_noattachment_2018"}
    assert {l.split()[0] for l in run(env, "search", "--collection", "module a").stdout.splitlines()} == {"smith_example_2020", "org_handbook_2019"}
    assert {l.split()[0] for l in run(env, "search", "--collection", "Teaching/Module A/Week 1").stdout.splitlines()} == {"smith_example_2020"}
    assert run(env, "search", "--collection", "Module").returncode == 1  # whole components only
    assert {l.split()[0] for l in run(env, "search", "--year", "2019-2020").stdout.splitlines()} == {"smith_example_2020", "org_handbook_2019"}
    assert run(env, "search", "--year", "2022").stdout.startswith("kim_storage_2022  2022")
    assert run(env, "search", "nothing matches this").returncode == 1


def test_check(env):
    r = run(env, "check")
    assert r.returncode == 0
    out = r.stdout
    assert "6 items" in out
    assert "## 1 citekeys shared by several items  [duplicates]\ndoe_duplicate_2021\n  CCCC3333  A Duplicated Paper\n  DDDD4444" in out
    assert "## 1 attachment filenames not starting with the citekey  [misnamed]" in out
    assert "org_handbook_2019  /home/alice/sync/Zotero/or/scan0001.pdf" in out
    assert "## 1 items without attachments  [no-attachment]\nlee_noattachment_2018" in out
    assert "## 1 unmapped attachment paths  [unmapped]\nkim_storage_2022  C:/Users/alice/Zotero/storage" in out
    j = json.loads(run(env, "check", "--json").stdout)
    assert [d["citekey"] for d in j["duplicates"]] == ["doe_duplicate_2021"]
    assert [m["citekey"] for m in j["misnamed"]] == ["org_handbook_2019"]


def test_check_only_and_counts(env):
    out = run(env, "check", "--only", "duplicates", "--only", "no-attachment", "--counts").stdout
    assert out.splitlines()[2:] == ["## 1 citekeys shared by several items  [duplicates]", "",
                                    "## 1 items without attachments  [no-attachment]"]
    assert list(json.loads(run(env, "check", "--only", "unmapped", "--json").stdout)) == ["unmapped"]
    assert run(env, "check", "--only", "nonsense").returncode == 2


def rec(citekey, title="A title", type="webpage", creators=("author: X",), **fields):
    return {"citekey": citekey, "itemKey": citekey.upper()[:8], "type": type, "title": title, "attachments": [],
            "full": {"creators": list(creators), "fields": fields, "notes": 0}}


def test_check_finds_weak_entries():
    """What a browser connector leaves behind when it saves a web page without a translator."""
    report = zi.check_report([
        rec("_what_g", type="document", creators=()), rec("gartner_gartner_"), rec("noauthor_about_nodate"), rec("smith_fine_2020"),
        rec("cjeu_x_2023", title=""),
        rec("a_proxy_2020", url="https://www-sciencedirect-com.libproxy.ucl.ac.uk/science/article/pii/S1"),
        rec("b_proxy_2020", url="https://journals.sagepub.com/doi/abs/10.1/x?casa_token=abc"),
        rec("c_open_2020", url="https://www.ezproxy-free.example.org/x"),  # a site name, not a proxy host
        rec("d_site_2023", title="Reflecting on 5 years of the GDPR | Blog | OneTrust"),
        rec("e_site_2023", title="Precautionary principle - EUR-Lex", url="https://eur-lex.europa.eu/x"),
        rec("f_site_2023", title="Art. 71 Penalties - EU AI Act", websiteTitle="EU AI Act"),
        rec("g_dash_2023", title="Privacy - a losing game", url="https://example.org/x"),  # a dash in the title itself
    ])
    keys = lambda name: [d["citekey"] for d in report[name]]
    assert keys("document") == keys("no-creators") == ["_what_g"]
    assert keys("no-title") == ["cjeu_x_2023"]
    assert keys("weak-citekey") == ["_what_g", "gartner_gartner_", "noauthor_about_nodate"]
    assert keys("proxy-url") == ["a_proxy_2020", "b_proxy_2020"]
    assert keys("site-in-title") == ["d_site_2023", "e_site_2023", "f_site_2023"]


def test_runs_through_a_symlink(env):
    link = env / "bin" / "zotero-index"
    link.parent.mkdir()
    link.symlink_to(SCRIPT)
    r = run(env, "doi", "10.1234/example.2020", cmd=(sys.executable, str(link)))
    assert r.stdout == "smith_example_2020\n"


# --- sidecars ---

SIDECARS = """
[sidecars]
dir = "{dir}"
prefix = '\\w{{1,2}}'
abstract = "extraction.structured_abstract"
summary = "extraction"
marks = ['^<!-- figure ']
"""


@pytest.fixture
def senv(env):
    shutil.copytree(HERE / "sidecars", env / "sidecars")
    config = env / "config" / "zotero-index" / "config.toml"
    config.write_text(config.read_text() + SIDECARS.format(dir=env / "sidecars"))
    return env


def test_show_lists_sidecars_and_their_abstract(senv):
    out = run(senv, "show", "smith_example_2020").stdout
    assert f"fulltext    {senv}/sidecars/sm/smith_example_2020.md  (23 lines)" in out
    assert f"summary     {senv}/sidecars/sm/smith_example_2020.json" in out
    assert "structured abstract (generated by example/model-7B, 2026-12-01):\n  background: Passwords are hard.\n  aims: To study" in out
    assert "limitations" not in out  # nulls are dropped


def test_show_json_carries_sidecars(senv):
    [rec] = json.loads(run(senv, "show", "smith_example_2020", "--json").stdout)
    assert rec["sidecars"]["md_lines"] == 23 and rec["sidecars"]["abstract"]["aims"].startswith("To study")


def test_show_without_sidecars(senv):
    out = run(senv, "show", "org_handbook_2019").stdout
    assert "fulltext" not in out and "structured abstract" not in out


def test_summary_renders_compactly(senv):
    r = run(senv, "summary", "smith_example_2020")
    assert r.returncode == 0
    assert r.stdout.splitlines()[0].endswith("smith_example_2020.json  (generated by example/model-7B, 2026-12-01)")
    assert "keywords: usable security; passwords\n" in r.stdout
    assert "findings:\n  - text: Users preferred stripes.\n    evidence:\n      - section: 2 Method\n        quote: Invented method.\n" in r.stdout
    assert "theories" not in r.stdout and "null" not in r.stdout
    assert json.loads(run(senv, "summary", "smith_example_2020", "--json").stdout)["document_kind"] == "empirical_study"


def test_summary_errors(env, senv):
    assert run(senv, "summary", "org_handbook_2019").returncode == 1
    assert run(senv, "summary", "../sidecars/sm/smith_example_2020").returncode == 1  # a citekey is never a path


def test_summary_needs_config(env):
    r = run(env, "summary", "smith_example_2020")
    assert r.returncode == 3 and "[sidecars]" in r.stderr


def test_outline(senv):
    o = json.loads(run(senv, "outline", "smith_example_2020", "--json").stdout)
    assert [(h["line"], h["end"], h["level"], h["text"]) for h in o["headings"]] == [
        (8, 21, 1, "1 Introduction"), (11, 21, 2, "1.1 Background"), (22, 23, 1, "2 Method")]  # front matter and code block skipped
    assert o["marks"] == [{"line": 18, "text": '<!-- figure p2-1 alt="An invented chart" -->'}]
    out = run(senv, "outline", "smith_example_2020").stdout.splitlines()
    assert out[1:] == [" 8-21  # 1 Introduction", "11-21  ## 1.1 Background", "18     <!-- figure p2-1 alt=\"An invented chart\" -->",
                       "22-23  # 2 Method"]


def test_path_sidecars(senv):
    r = run(senv, "path", "smith_example_2020", "--sidecars")
    assert r.stdout.split() == [f"{senv}/sidecars/sm/smith_example_2020.md", f"{senv}/sidecars/sm/smith_example_2020.json"]
    assert run(senv, "path", "org_handbook_2019", "--sidecars").returncode == 1


def test_search_abstracts(senv):
    assert run(senv, "search", "zebra").returncode == 1
    assert run(senv, "search", "zebra", "--abstracts").stdout.startswith("smith_example_2020")   # the sidecar's abstract
    assert run(senv, "search", "invented abstract", "--abstracts").stdout.startswith("smith_example_2020")  # Zotero's
    assert run(senv, "search", "zebra", "usable", "--abstracts").returncode == 0                 # terms across metadata and abstract


def test_search_fulltext(senv):
    md = senv / "sidecars" / "sm" / "smith_example_2020.md"
    md.write_text(md.read_text() + "\nA walled\ngarden, and another walled garden.\n")
    r = run(senv, "search", "walled garden", "--fulltext")
    assert r.returncode == 0 and r.stdout.startswith("smith_example_2020") and r.stdout.rstrip().endswith("(2 hits)")  # across a line break
    assert run(senv, "search", "walled garden", "--abstracts").returncode == 1
    assert run(senv, "search", "walled garden", "usable", "--fulltext").returncode == 0      # terms across metadata and transcript
    assert run(senv, "search", "walled garden", "--fulltext", "--year", "2021").returncode == 1  # filters still apply
    assert json.loads(run(senv, "search", "walled garden", "--fulltext", "--json").stdout)[0]["hits"] == 2


def test_search_fulltext_needs_config(env):
    r = run(env, "search", "anything", "--fulltext")
    assert r.returncode == 3 and "[sidecars]" in r.stderr


def test_search_abstracts_without_sidecars(env):
    assert run(env, "search", "invented abstract", "--abstracts").stdout.startswith("smith_example_2020")


@pytest.mark.parametrize("obj, lines", [
    ({"a": None, "b": [], "c": {"d": ""}}, []),
    ({"a": [1, None, "x  y"]}, ["a: 1; x y"]),
    ([{"a": 1, "b": {"c": 2}}], ["- a: 1", "  b:", "    c: 2"]),
])
def test_render(obj, lines):
    assert zi.render(obj) == lines


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, *sys.argv[1:]]))


def test_title_and_year_under_type_specific_names():
    """A case's title is caseName and a statute's nameOfAct, with dates to match: no-title must not list them."""
    export = {"items": [
        {"itemType": "case", "citationKey": "bverfg_census_1983", "caseName": "Census Act", "dateDecided": "1983-12-15"},
        {"itemType": "statute", "citationKey": "eu_directive_1995", "nameOfAct": "Directive 95/46/EC", "dateEnacted": "1995-10-24"},
        {"itemType": "email", "citationKey": "x_re_2020", "subject": "Re: data", "date": "2020-01-02"},
    ]}
    recs = {r["citekey"]: r for r in zi.build_records(export, {})}
    assert [(r["title"], r["year"]) for r in recs.values()] == [("Census Act", "1983"), ("Directive 95/46/EC", "1995"), ("Re: data", "2020")]
    assert zi.check_report(list(recs.values()))["no-title"] == []
