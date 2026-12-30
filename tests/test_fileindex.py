"""SPEC-0700: the derived SQLite index answers as the files do, or not at all."""
import collections
import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from nightwright import explore as EX
from nightwright import fileindex as FI
from nightwright import identity as ID
from nightwright import org as O
from nightwright import org_write as OW
from nightwright import specmeta as SM
from nightwright.cli import cli

pytestmark = pytest.mark.integration

OLD = (1_600_000_000 * 10**9,) * 2
COMMANDS = [("hub", "--json"), ("next",), ("next", "--json"), ("ideas",), ("ideas", "--json"),
            ("idea", "search", "words", "--json"), ("idea", "show", "IDEA-002", "--json")]
QUERIES = ["words", "WORDS", "ord", "c++", "a_b%", "100%", "naïve", "NAÏVE", "straße", "İstanbul",
           "日本", "words 2", "foo.bar(", '"quoted"', "\\n", "absent", "*", "q3 words"]


def _write(path, text):
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=OLD)                          # older than the racy window
    return path


def _spec(specs, n, title=None, **fm):
    fields = {"id": f"SPEC-{n:04d}", "title": title or f"T{n}", "created": "2020-01-02", **fm}
    front = "".join(f"{k}: {v}\n" for k, v in fields.items())
    return _write(specs / f"{n:04d}-s.md", f"---\n{front}---\n\n## Context\nbody {n}\n")


def _idea(n, summary, state="INCUBATE", extra=""):
    return (f"* {state} thing {n}\n:PROPERTIES:\n:ID: IDEA-{n:03d}\n{extra}"
            f":CREATED: [2020-01-0{n}]\n:END:\n** Summary\n{summary}\n"
            f"** Open questions\n*** OPEN q{n} foo.bar(\n*** RESOLVED r{n}\n"
            f"** Log\n*** [2020-02-0{n} Mon]\nlogged {n}\n")


def _new_process():
    """Forget what this process holds in memory; the index gets what was pending."""
    FI.flush()
    SM._SPECS.clear()
    SM._LISTINGS.clear()
    SM._parsed.cache_clear()
    EX._LINES_CACHE.clear()
    EX._ENRICHED.clear()
    ID._LINKS_MEMO.clear()
    O.invalidate_tasks_cache()


@pytest.fixture
def world(tmp_path, monkeypatch):
    specs = tmp_path / "specs"
    specs.mkdir()
    _spec(specs, 1, kind="epic", status="accepted", source_idea="IDEA-001")
    _spec(specs, 2, status="done", parent="SPEC-0001")
    _spec(specs, 3, status="draft", source_idea="IDEA-003")
    org = _write(tmp_path / "ideas.org", "#+TODO: IDEA INCUBATE SPECCED | PROMOTED DROPPED\n"
                 + _idea(1, "words C++ a_b% 100%", "SPECCED", ":SPEC: SPEC-0001\n")
                 + _idea(2, "Words naïve STRASSE straße İstanbul 日本")
                 + _idea(3, 'WORDS "quoted" back\\nslash', "SPECCED", ":SPEC: SPEC-0003\n")
                 + _idea(4, "closed words", "DROPPED"))
    cfg = {"org_files": [str(org)], "org_ideas_file": str(org), "specs_dir": str(specs),
           "org_idea_keywords": ["IDEA", "INCUBATE", "SPECCED", "|", "PROMOTED", "DROPPED"]}
    for name in ("CONFIG", "DATA", "CACHE"):
        monkeypatch.setenv(f"NW_{name}_DIR", str(tmp_path / name.lower()))
    monkeypatch.delenv(O.CACHE_DIR_ENV)
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "config.yaml").write_text(json.dumps(cfg))
    _new_process()
    yield {"specs": specs, "org": org, "cfg": cfg, "tmp": tmp_path}
    _new_process()


def _run(*argv):
    _new_process()
    result = CliRunner().invoke(cli, list(argv))
    assert result.exit_code == 0, result.output + repr(result.exception)
    FI.flush()
    out = result.output
    if out.startswith("{"):
        doc = json.loads(out)
        doc.pop("generated_at", None)
        return doc
    return out


def _outputs():
    return [_run(*argv) for argv in COMMANDS]


def _from_files(monkeypatch):
    """What the commands print with the index off."""
    with monkeypatch.context() as m:
        m.setenv(FI.OFF_ENV, "0")
        return _outputs()


@pytest.fixture
def parsed(monkeypatch):
    """Counts parsed or scanned source files: spec front matter, org task parses, idea scans."""
    seen = collections.Counter()

    def count(module, name, label):
        real = getattr(module, name)
        monkeypatch.setattr(module, name, lambda *a, **k: (seen.update([label]), real(*a, **k))[1])

    count(SM, "load_yaml", "spec")
    own = SimpleNamespace(load=ID.yaml.load, YAMLError=ID.yaml.YAMLError)   # not the config's
    monkeypatch.setattr(ID, "yaml", own)
    count(own, "load", "spec")
    count(O, "_parse_file", "org")
    count(O.orgparse, "loadi", "org")
    count(ID, "idea_heads", "org")
    count(EX, "_file_lines", "org text")
    return seen


def _db():
    path = FI.db_path()
    assert path and os.path.exists(path)
    return path


def test_a_current_index_parses_nothing_and_an_edit_one_file(world, parsed, monkeypatch):
    first = _outputs()
    assert parsed["spec"] and parsed["org"]
    parsed.clear()
    assert _outputs() == first
    assert not parsed
    _spec(world["specs"], 3, title="renamed", status="accepted", source_idea="IDEA-003")
    changed = _outputs()
    assert parsed == {"spec": 1}
    assert changed != first and changed == _from_files(monkeypatch)


def test_org_edit_add_and_remove_are_seen_next_time(world, monkeypatch):
    _outputs()
    org, specs = world["org"], world["specs"]
    text = org.read_text(encoding="utf-8")
    assert _run("idea", "search", "zebra", "--json")["ideas"] == []
    _write(org, text.replace("words C++", "zebra C++"))
    assert [r["id"] for r in _run("idea", "search", "zebra", "--json")["ideas"]] == ["IDEA-001"]
    assert _outputs() == _from_files(monkeypatch)
    _write(org, text + _idea(5, "a new one"))
    assert "thing 5" in json.dumps(_run("idea", "show", "IDEA-005", "--json"))
    added = _spec(specs, 9, kind="epic", status="accepted")
    assert _outputs() == _from_files(monkeypatch)
    added.unlink()
    _write(org, text)
    assert CliRunner().invoke(cli, ["idea", "show", "IDEA-005"]).exit_code != 0
    assert _outputs() == _from_files(monkeypatch)


def test_indexed_extensions_follow_the_org_file(world, parsed):
    org = world["org"]
    drawer = "** Ext Nw\n:PROPERTIES:\n:KEY: {}\n:END:\n** Summary\nwords C++"
    text = org.read_text(encoding="utf-8").replace("** Summary\nwords C++", drawer.format("one"))
    argv = ("idea", "show", "IDEA-001", "--json")
    _write(org, text)
    assert _run(*argv)["extensions"] == {"Nw": {"KEY": "one"}}
    parsed.clear()
    assert _run(*argv)["extensions"] == {"Nw": {"KEY": "one"}}
    assert not parsed["org text"]                   # the drawer came from the index
    _write(org, text.replace(":KEY: one", ":KEY: three"))
    assert _run(*argv)["extensions"] == {"Nw": {"KEY": "three"}}


def test_a_file_changed_within_the_racy_window_is_not_stored(world):
    _outputs()
    path = world["specs"] / "0003-s.md"
    text = path.read_text()
    path.write_text(text.replace("draft", "ready"))
    os.utime(path)
    assert SM.read_spec(path)[0]["status"] == "ready"
    FI.flush()
    with sqlite3.connect(_db()) as conn:
        rows = conn.execute("SELECT sig FROM files WHERE kind='spec' AND path=?",
                            (str(path),)).fetchall()
    assert rows != [(FI.signature(os.stat(path)),)]


def test_two_checkouts_keep_their_own_rows(world, monkeypatch, parsed):
    other = world["tmp"] / "other"
    other.mkdir()
    _spec(other, 1, title="elsewhere", status="draft", source_idea="IDEA-001")
    config = world["tmp"] / "config" / "config.yaml"

    def use(specs):
        config.write_text(json.dumps({**world["cfg"], "specs_dir": str(specs)}))
        return _outputs()

    here, there = use(world["specs"]), use(other)
    assert here != there
    parsed.clear()
    assert (use(world["specs"]), use(other)) == (here, there)
    assert not parsed
    assert there == _from_files(monkeypatch)


def _garbage(path):
    with open(path, "wb") as f:
        f.write(b"not a database at all" * 500)


def _damaged_pages(path):
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    size = os.path.getsize(path)
    with open(path, "r+b") as f:
        f.seek(4096)
        f.write(b"\xa5" * (size - 4096))


def _other_tables(path):
    with sqlite3.connect(path) as conn:
        conn.execute("DROP TABLE files")


def _bad_rows(path):
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE files SET value=?", (b"{\xff",))


def _truncated(path):
    os.truncate(path, 1000)


@pytest.mark.parametrize("damage", [_garbage, _damaged_pages, _other_tables, _bad_rows, _truncated,
                                    os.unlink])
def test_a_damaged_database_changes_nothing_and_is_rebuilt(world, parsed, monkeypatch, damage):
    want = _outputs()
    path = _db()
    FI.use(None)                                    # closed; the next command opens it again
    damage(path)
    assert _outputs() == want
    parsed.clear()
    assert _outputs() == want
    assert not parsed


@pytest.mark.parametrize("exclusive", [False, True])
def test_a_locked_database_is_done_without(world, monkeypatch, exclusive):
    want = _outputs()
    path = _db()
    FI.use(None)
    monkeypatch.setattr(FI, "_BUSY_MS", 10)
    holder = sqlite3.connect(path, isolation_level=None)
    try:
        if exclusive:                               # shuts readers out too
            holder.execute("PRAGMA locking_mode=EXCLUSIVE")
        holder.execute("BEGIN IMMEDIATE")
        holder.execute("DELETE FROM pruned")
        _spec(world["specs"], 3, title="while locked", status="draft", source_idea="IDEA-003")
        got = _outputs()
        assert got != want and got == _from_files(monkeypatch)
    finally:
        holder.close()
    assert os.path.exists(FI.db_path())             # busy is not corrupt


def test_an_unwritable_cache_dir_is_done_without(world, monkeypatch):
    want = _from_files(monkeypatch)
    blocker = world["tmp"] / "file"
    blocker.write_text("")
    monkeypatch.setenv("NW_CACHE_DIR", str(blocker / "cache"))
    assert _outputs() == want


def test_another_version_has_its_own_database(world, monkeypatch, parsed):
    want = _outputs()
    old = _db()
    monkeypatch.setattr(FI, "_stamp_memo", "f" * 12)
    parsed.clear()
    assert _outputs() == want
    assert parsed["spec"] and _db() != old and os.path.exists(old)


@pytest.mark.parametrize("query", QUERIES)
def test_search_equals_the_file_search(world, monkeypatch, query):
    argv = ("idea", "search", query, "--json", "--limit", "0")
    with monkeypatch.context() as m:
        m.setenv(FI.OFF_ENV, "0")
        want = _run(*argv)
    assert _run(*argv) == want                      # building
    assert _run(*argv) == want                      # from the index


def test_an_idea_read_before_the_file_changed_reports_the_drift(world):
    _outputs()
    task = OW.resolve_selector(OW_cfg(), "IDEA-002")
    text = world["org"].read_text(encoding="utf-8")
    _write(world["org"], text.replace(":ID: IDEA-002", ":ID: IDEA-020"))
    with pytest.raises(ValueError, match="drift"):
        EX.read_idea_enrichment({}, task)


def OW_cfg():
    from nightwright.config import load_config
    return load_config()


def test_concurrent_commands_and_edits(world, monkeypatch):
    """Processes build one index from nothing while specs change; nobody fails or sees a mix."""
    argv = [sys.executable, "-m", "nightwright", "ideas", "list", "--json"]
    for n in range(20, 60):
        _spec(world["specs"], n, status="draft", parent="SPEC-0001")
    for round_ in range(3):
        running = [subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                   for _ in range(4)]
        for n in range(20, 60):
            _spec(world["specs"], n, title=f"round {round_}", status="done", parent="SPEC-0001")
        for process in running:
            out, err = process.communicate(timeout=120)
            assert process.returncode == 0, err
            assert len(json.loads(out)["ideas"]) == 3
    assert _outputs() == _from_files(monkeypatch)


def test_threads_share_the_index(world):
    OW_cfg()
    paths = [_write(world["tmp"] / f"f{n}.txt", f"text {n}") for n in range(20)]
    errors = []

    def work():
        try:
            for _ in range(10):
                for path in paths:
                    got = FI.cached("t", str(path), "", lambda p=path: [p.read_text()])
                    assert got == [path.read_text()]
                FI.flush()
        except Exception as exc:                    # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=work) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors


def test_rows_of_vanished_files_and_old_databases_go(world):
    _outputs()
    specs = world["specs"]
    (specs / "0002-s.md").unlink()
    stale = os.path.join(os.path.dirname(_db()), "files-v0-old.sqlite3")
    open(stale, "w").close()
    os.utime(stale, ns=OLD)
    with sqlite3.connect(_db()) as conn:
        conn.execute("UPDATE pruned SET day=0")
        for name in ("0001-s.md", "0002-s.md"):     # a second kind of row for each path
            conn.execute("INSERT INTO files SELECT 'other', path, shape, sig, day, value FROM "
                         "files WHERE kind='spec' AND path=?", (str(specs / name),))
    _spec(specs, 7, status="draft")
    _outputs()
    with sqlite3.connect(_db()) as conn:
        paths = {p for p, in conn.execute("SELECT path FROM files")}
        other = [p for p, in conn.execute("SELECT path FROM files WHERE kind='other'")]
    assert str(specs / "0002-s.md") not in paths and str(specs / "0007-s.md") in paths
    assert other == [str(specs / "0001-s.md")]       # every kind goes, and only the vanished one's
    assert not os.path.exists(stale)


@pytest.mark.parametrize("value", [
    None, [None, "text\n"], {"a": [1, 2.5, True, None, "ü\u2028"], "b": {}},
    {"d": dt.date(2020, 1, 2), "t": dt.datetime(2020, 1, 2, 3, 4, 5, 6, dt.timezone.utc)},
    ["\x00date", '"\\u0000date"']])
def test_values_come_back_equal(value):
    got = FI.decode(FI.encode(value))
    assert got == value and repr(got) == repr(value)


@pytest.mark.parametrize("value", [{1: "a"}, ("a",), {"\x00date": "x"}, {"a": {1}}, "\ud800"])
def test_values_that_would_change_are_refused(value):
    with pytest.raises((TypeError, ValueError)):
        FI.encode(value)


@pytest.mark.parametrize("name", ["orgparse", "click"])
def test_dist_version_is_what_the_metadata_says(name):
    from importlib import metadata
    assert FI.dist_version(name) == metadata.version(name)


def test_dist_version_of_a_missing_package():
    assert FI.dist_version("nightwright-no-such-package") is None
