"""SPEC-0652: the exact-id fast path, the per-file disk cache, linear task building, header-only
keywords and the verified next idea number."""
import datetime as dt
import json
import os
from dataclasses import fields
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import orgparse
import orgparse.node
import pytest
from click.testing import CliRunner

from nightwright import org as ORG
from nightwright import org_write as OW
from nightwright.cli import cli

pytestmark = pytest.mark.fast

IDEA_KEYWORDS = ["IDEA", "INCUBATE", "SPECCED", "|", "PROMOTED", "EXPORTED", "SHIPPED",
                 "DROPPED", "RESEARCHED"]
HEADER = f"#+TODO: {' '.join(IDEA_KEYWORDS)}\n\n"


def _cfg(tmp_path):
    org = tmp_path / "org"
    org.mkdir(exist_ok=True)
    (tmp_path / "data").mkdir(exist_ok=True)
    return {
        "org_files": [str(org)],
        "org_todo_keywords": ["TODO", "|", "DONE"],
        "org_idea_keywords": list(IDEA_KEYWORDS),
        "timezone": "America/New_York",
        "_tz": ZoneInfo("America/New_York"),
        "data_dir": str(tmp_path / "data"),
        "cache_dir": str(tmp_path / "cache"),
        "org_capture_file": str(org / "inbox.org"),
        "org_ideas_file": str(org / "ideas.org"),
        "org_ideas_archive_file": str(org / "ideas-archive.org"),
        "idea_rotation_max_lines": 100_000,
        "specs_dir": str(tmp_path / "specs"),
        "config_dir": str(tmp_path / "config"),
    }


def _write(path, text, *, age_s=10):
    """Write and backdate, so the disk cache may store the file."""
    path = Path(path)
    path.write_text(text, encoding="utf-8")
    then = path.stat().st_mtime - age_s
    os.utime(path, (then, then))
    return path


def _idea(n, state="INCUBATE", body_lines=2):
    filler = "".join(f"  finding {i} about idea {n}, with enough words to weigh something\n"
                     for i in range(body_lines))
    return (f"* {state} idea number {n} :perf:\n"
            f"  :PROPERTIES:\n  :ID: IDEA-{n:03d}\n  :END:\n"
            f"** Summary\n{filler}"
            f"** Open questions\n*** OPEN why {n}?\n"
            f"** Log\n*** [2026-01-01 Thu 10:00]\n{filler}")


@pytest.fixture(autouse=True)
def _fresh_process_cache():
    ORG.invalidate_tasks_cache()
    yield
    ORG.invalidate_tasks_cache()


@pytest.fixture
def parses(monkeypatch):
    """(filename, lines) of everything handed to orgparse: `load`, `loads` and `loadi` all go
    through `parse_lines`."""
    seen = []
    real = orgparse.parse_lines

    def spy(lines, filename, env=None):
        lines = list(lines)
        seen.append((filename, lines))
        return real(lines, filename=filename, env=env)

    monkeypatch.setattr(orgparse, "parse_lines", spy)
    return seen


def _parsed_names(parses):
    return sorted(os.path.basename(name) for name, _ in parses)


def _load_fresh(cfg):
    """`load_tasks` as a new process would run it: no in-process cache."""
    ORG.invalidate_tasks_cache()
    return ORG.load_tasks(cfg)


# ---- a corpus of the real size ---------------------------------------------------------------

def _big_corpus(cfg):
    org = Path(cfg["org_files"][0])
    _write(cfg["org_ideas_archive_file"],
           HEADER + "".join(_idea(n, "SHIPPED", body_lines=9) for n in range(1, 901)))
    _write(cfg["org_ideas_file"], HEADER + "".join(_idea(n) for n in range(901, 931)))
    _write(cfg["org_capture_file"], "#+TODO: TODO | DONE\n* TODO captured\n")
    for f in range(84):
        _write(org / f"notes{f:02d}.org",
               "".join(f"* Area {f}-{i}\n** TODO item {i}\n*** detail\n** DONE other {i}\n"
                       for i in range(12)))


@pytest.fixture
def big(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _big_corpus(cfg)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    return cfg


def _no_full_load(monkeypatch):
    def boom(*a, **kw):
        raise AssertionError("full load")

    monkeypatch.setattr(ORG, "_file_tasks", boom)
    ORG.invalidate_tasks_cache()


def _run(*args):
    result = CliRunner().invoke(cli, list(args))
    assert result.exit_code == 0, (args, result.output, result.exception)
    return result


def _top_headings(lines):
    return [line for line in lines if line.startswith("* ")]


def test_big_corpus_has_the_real_size(big):
    files = ORG._iter_org_paths(big)
    assert len(files) == 87
    assert os.path.getsize(big["org_ideas_archive_file"]) > 1_000_000
    headings = sum(1 for p in files for line in open(p) if line.startswith("*"))
    assert headings > 7_900


@pytest.mark.parametrize("argv", [
    ["show", "{id}"],
    ["show", "{id}", "--json"],
    ["summary", "{id}", "--set", "new summary"],
    ["log", "{id}", "--note", "a finding"],
    ["questions", "{id}", "--add", "and why not?"],
    ["tags", "{id}", "--set", "a,b"],
    ["state", "{id}", "SPECCED"],
])
@pytest.mark.parametrize("number,key", [(905, "org_ideas_file"),
                                        (450, "org_ideas_archive_file")])
def test_exact_id_commands_parse_only_the_named_subtree(big, parses, monkeypatch, argv,
                                                        number, key):
    _no_full_load(monkeypatch)
    idea_id = f"IDEA-{number:03d}"
    _run("idea", *[a.format(id=idea_id) for a in argv])

    assert any(_top_headings(lines) for _, lines in parses)
    for filename, lines in parses:
        assert filename == big[key]
        tops = _top_headings(lines)
        assert len(tops) <= 1
        if tops:
            assert tops[0].endswith(f"idea number {number} :perf:") or ":a:b:" in tops[0]
            assert f"  :ID: {idea_id}" in lines
        assert len(lines) < 60                            # header + one subtree


@pytest.mark.parametrize("options", [[], ["--summary", "what", "--note", "found"]])
def test_capture_parses_only_headers_and_single_subtrees(big, parses, monkeypatch, options):
    archive = Path(big["org_ideas_archive_file"])
    archive.write_text(archive.read_text() + _idea(2000, "DROPPED"))     # just changed
    _no_full_load(monkeypatch)

    out = _run("idea", "capture", "a new thought", *options).output

    assert "IDEA-2001" in out
    assert parses
    for _, lines in parses:
        assert len(_top_headings(lines)) <= 1
        assert len(lines) < 60


# ---- next idea number ------------------------------------------------------------------------

def _full_load_next(cfg):
    numbers = [int(t.properties["ID"][5:]) for t in _load_fresh(cfg)
               if t.is_idea and t.properties.get("ID", "").startswith("IDEA-")]
    return max(numbers, default=0) + 1


def test_next_number_passes_over_quoted_and_non_idea_ids(tmp_path):
    cfg = _cfg(tmp_path)
    _write(cfg["org_ideas_file"],
           HEADER + _idea(3) + "** Log\n  :ID: IDEA-800\n"
           "* TODO not an idea\n  :PROPERTIES:\n  :ID: IDEA-901\n  :END:\n"
           "* IDEA outer\n** IDEA nested, so enrichment\n"
           "   :PROPERTIES:\n   :ID: IDEA-950\n   :END:\n")
    assert OW.next_idea_number(cfg) == 4 == _full_load_next(cfg)


def test_next_number_reused_archived_highest_and_empty(tmp_path):
    cfg = _cfg(tmp_path)
    assert OW.next_idea_number(cfg) == 1
    _write(cfg["org_ideas_file"], HEADER + _idea(5) + _idea(5))
    assert OW.next_idea_number(cfg) == 6 == _full_load_next(cfg)
    _write(cfg["org_ideas_archive_file"],
           HEADER + "* SHIPPED done\n:PROPERTIES:\n:ID:IDEA-41\n:END:\n")
    assert OW.next_idea_number(cfg) == 42 == _full_load_next(cfg)


def test_next_number_never_runs_the_full_load(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _write(cfg["org_ideas_file"], HEADER + _idea(7))
    _no_full_load(monkeypatch)
    assert OW.next_idea_number(cfg) == 8


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode 0 file")
def test_unreadable_file_never_hands_out_a_used_id(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    ideas = _write(cfg["org_ideas_file"], HEADER)     # the only id is in the unreadable file
    archive = _write(cfg["org_ideas_archive_file"], HEADER + _idea(9, "SHIPPED"))
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    before = ideas.read_bytes()
    archive.chmod(0)
    try:
        with pytest.raises(PermissionError):
            OW.next_idea_number(cfg)
        with pytest.raises(PermissionError):
            ORG.find_tasks_by_id(cfg, "IDEA-009")
        result = CliRunner().invoke(cli, ["idea", "capture", "a new thought"])
    finally:
        archive.chmod(0o600)
    assert result.exit_code != 0 and isinstance(result.exception, PermissionError)
    assert ideas.read_bytes() == before


def test_idea_quoting_its_own_id_is_one_fast_path_task(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _write(cfg["org_ideas_file"], HEADER + _idea(60) + "  :ID: IDEA-060\n")
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    _no_full_load(monkeypatch)

    assert [t.id for t in ORG.find_tasks_by_id(cfg, "IDEA-060")] == ["IDEA-060"]
    assert "idea number 60" in _run("idea", "show", "IDEA-060").output


# ---- fast path versus full load ---------------------------------------------------------------

_RICH = """\
#+FILETAGS: :file-tag:
* Area \u2028 with a separator :cattag:
  a pasted\u2028** not a heading\x0c form feed
** IDEA linked [[https://x.example][title]] :sub-tag:
   SCHEDULED: <2026-03-01 Sun> DEADLINE: <2026-03-09 Mon>
   :PROPERTIES:
   :ID: IDEA-010
   :Effort: 1:10
   :TOPIC: DEMO-7
   :EPIC: SPEC-0001
   :END:
   :LOGBOOK:
   CLOCK: [2026-01-02 Fri 09:00]--[2026-01-02 Fri 10:30] =>  1:30
   CLOCK: [2026-01-03 Sat 09:00]
   :END:
*** Summary
*** Open questions
**** OPEN nested
* EXPLORE [#A] later keyword
  CLOSED: [2026-02-02 Mon]
  :PROPERTIES:
  :ID: IDEA-011
  :PROJECT: Override
  :END:
#+TODO: EXPLORE | ARCHIVED
"""


def _equality_corpus(tmp_path):
    cfg = _cfg(tmp_path)
    org = Path(cfg["org_files"][0])
    _write(cfg["org_ideas_file"], HEADER + _RICH)
    _write(cfg["org_ideas_archive_file"], HEADER + _idea(1, "SHIPPED") + _idea(2, "DROPPED"))
    _write(org / "deep.org", "** IDEA starts at level two\n   :PROPERTIES:\n"
                             "   :ID: IDEA-020\n   :END:\n* other\n")
    target = _write(tmp_path / "real-name.org", "* IDEA behind a link\n  :PROPERTIES:\n"
                                                "  :ID: IDEA-030\n  :END:\n")
    (org / "link-name.org").symlink_to(target)
    return cfg


def _typed(task):
    def shape(value):
        if isinstance(value, dict):
            return {k: shape(v) for k, v in value.items()}
        if isinstance(value, (tuple, list)):
            return [shape(v) for v in value]
        return (type(value).__name__, value)

    return {f.name: shape(getattr(task, f.name)) for f in fields(task)}


def test_fast_path_equals_full_load(tmp_path):
    cfg = _equality_corpus(tmp_path)
    full = _load_fresh(cfg)
    for number in (1, 2, 10, 11, 20, 30):
        task_id = f"IDEA-{number:03d}"
        expected = [_typed(t) for t in full if t.id == task_id]
        assert len(expected) == 1
        assert [_typed(t) for t in ORG.find_tasks_by_id(cfg, task_id)] == expected
    linked = ORG.find_tasks_by_id(cfg, "IDEA-030")[0]
    assert linked.file.endswith("link-name.org") and linked.project == "link-name"
    later = ORG.find_tasks_by_id(cfg, "IDEA-011")[0]
    assert later.state == "EXPLORE" and later.project == "Override"
    assert "file-tag" in later.tags
    nested = ORG.find_tasks_by_id(cfg, "IDEA-010")[0]
    assert {"file-tag", "cattag", "sub-tag"} <= nested.tags


def test_selectors_that_fall_back_behave_as_before(tmp_path, monkeypatch):
    cfg = _equality_corpus(tmp_path)
    org = Path(cfg["org_files"][0])
    _write(org / "rotated.org", HEADER + _idea(1, "SHIPPED")
           + "* IDEA quoting\n  :PROPERTIES:\n  :ID: IDEA-040\n  :END:\n** Log\n  :ID: IDEA-777\n")
    line = ORG.find_tasks_by_id(cfg, "IDEA-002")[0].line

    def outcome(selector):
        ORG.invalidate_tasks_cache()
        try:
            return ("task", _typed(OW.resolve_selector(cfg, selector)))
        except ValueError as e:
            return ("error", str(e))

    selectors = ["IDEA-001", "idea-1", "IDEA-999", "IDEA-777", "starts at level", "DEMO-7",
                 f"{cfg['org_ideas_archive_file']}:{line}", "IDEA-10"]
    fast = [outcome(s) for s in selectors]
    monkeypatch.setattr(OW, "find_tasks_by_id", lambda *a: [])
    assert [outcome(s) for s in selectors] == fast
    assert "ambiguous" in fast[0][1]
    assert fast[3] == ("error", "no task matched 'IDEA-777'")
    assert ORG.find_tasks_by_id(cfg, "IDEA-777") == []


def test_file_keywords_reads_headers_only(tmp_path, parses):
    cfg = _equality_corpus(tmp_path)
    plain = _write(tmp_path / "plain.org", "* a\n  #+SEQ_TODO: ONE(o) | TWO\n** b\n"
                                           "#+TYP_TODO: THREE\n")
    bare = _write(tmp_path / "bare.org", "* TODO x\n")
    for path in (cfg["org_ideas_file"], str(plain), str(bare)):
        whole = orgparse.load(path, env=orgparse.node.OrgEnv(
            todos=["TODO"], dones=["DONE"], filename=path)).env
        parses.clear()
        assert OW.file_keywords(cfg, path) == (list(whole.todo_keys), list(whole.done_keys))
        assert not any(line.startswith("*") for _, lines in parses for line in lines)


def test_load_tasks_never_asks_orgparse_for_a_parent(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    path = _write(cfg["org_ideas_file"], HEADER + """\
#+TODO: TODO | DONE
#+FILETAGS: :root:
* Category :one:
** TODO child :two:
**** TODO grandchild, skipping a level :three-part:
** IDEA an idea
*** TODO enrichment, not a task
**** deeper enrichment
** TODO after the idea
* Second
** TODO other
""")
    root = orgparse.load(str(path), env=orgparse.node.OrgEnv(
        todos=["TODO"], dones=["DONE"], filename=str(path)))
    expected = []
    for node in root[1:]:
        ancestors, parent = [], node.parent
        while parent.level:
            ancestors.append(parent)
            parent = parent.parent
        if any(a.todo == "IDEA" for a in ancestors):
            continue
        category = next((a.heading for a in ancestors if a.level == 1), "ideas")
        heading, tags = ORG._heading_and_tags(node.heading, node.tags)
        expected.append((heading, tags, category))

    def boom(self):
        raise AssertionError("parent lookup")

    monkeypatch.setattr(orgparse.node.OrgBaseNode, "_find_parent", boom)
    got = [(t.heading, t.tags, t.project) for t in _load_fresh(cfg)]

    assert got == expected
    assert "enrichment, not a task" not in [heading for heading, _, _ in got]
    grandchild = got[2]
    assert grandchild == ("grandchild, skipping a level",
                          {"root", "one", "two", "three-part"}, "Category")


# ---- disk cache ------------------------------------------------------------------------------

def _small_corpus(tmp_path):
    cfg = _cfg(tmp_path)
    org = Path(cfg["org_files"][0])
    for name in ("a", "b", "c"):
        _write(org / f"{name}.org", f"* TODO {name} one\n")
    return cfg, org


def _entry(cfg, path):
    """The cache entry of `path`."""
    import hashlib
    name = hashlib.sha256(os.fsencode(os.path.realpath(path))).hexdigest() + ".json"
    return Path(os.environ[ORG.CACHE_DIR_ENV]) / name


def test_disk_cache_parses_only_what_changed(tmp_path, parses):
    cfg, org = _small_corpus(tmp_path)
    first = _load_fresh(cfg)
    assert _parsed_names(parses) == ["a.org", "b.org", "c.org"]
    assert _entry(cfg, org / "a.org").stat().st_mode & 0o777 == 0o600

    parses.clear()
    assert _load_fresh(cfg) == first
    assert parses == []

    _write(org / "b.org", "* TODO b changed\n", age_s=5)
    assert [t.heading for t in _load_fresh(cfg)] == ["a one", "b changed", "c one"]
    assert _parsed_names(parses) == ["b.org"]


def test_file_rewritten_right_after_first_read_is_parsed_again(tmp_path, parses, monkeypatch):
    cfg, org = _small_corpus(tmp_path)
    (org / "a.org").write_text("* TODO first\n")                    # fresh mtime
    read_at = (org / "a.org").stat().st_mtime_ns + 99_000_000       # 99 ms later, however slow
    monkeypatch.setattr(ORG, "time", SimpleNamespace(time_ns=lambda: read_at))
    _load_fresh(cfg)
    assert not _entry(cfg, org / "a.org").exists()                  # too young to store
    (org / "a.org").write_text("* TODO again\n")
    parses.clear()
    assert _load_fresh(cfg)[0].heading == "again"
    assert _parsed_names(parses) == ["a.org"]


def test_file_rewritten_during_its_parse_is_not_stored(tmp_path, parses, monkeypatch):
    cfg, org = _small_corpus(tmp_path)
    path = org / "a.org"
    real = ORG._parse_file

    def rewrite_meanwhile(parsed, *args):
        tasks = real(parsed, *args)
        if parsed == str(path):
            monkeypatch.setattr(ORG, "_parse_file", real)          # only the first time
            _write(path, "* TODO written during the parse\n", age_s=5)
        return tasks

    monkeypatch.setattr(ORG, "_parse_file", rewrite_meanwhile)
    assert _load_fresh(cfg)[0].heading == "a one"
    assert not _entry(cfg, path).exists()
    assert _entry(cfg, org / "b.org").exists()
    parses.clear()
    assert _load_fresh(cfg)[0].heading == "written during the parse"
    assert _parsed_names(parses) == ["a.org"]


def test_keywords_and_parser_stamp_are_part_of_the_key(tmp_path, parses, monkeypatch):
    cfg, _ = _small_corpus(tmp_path)
    _load_fresh(cfg)
    for change in (lambda: cfg.update(org_todo_keywords=["TODO", "NEXT", "|", "DONE"]),
                   lambda: cfg.update(org_idea_keywords=["IDEA", "|", "DROPPED"]),
                   lambda: monkeypatch.setattr(ORG, "_parser_stamp", lambda: "newer parser")):
        change()
        parses.clear()
        _load_fresh(cfg)
        assert len(parses) == 3
        parses.clear()
        _load_fresh(cfg)
        assert parses == []


def test_rewrite_keeping_size_and_mtime_is_parsed_again(tmp_path, parses):
    cfg, org = _small_corpus(tmp_path)
    path = org / "a.org"
    _load_fresh(cfg)
    before = path.stat()
    path.write_text("* TODO a two\n")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    while path.stat().st_ctime_ns == before.st_ctime_ns:            # one coarse clock tick
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = path.stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns)
    parses.clear()
    assert _load_fresh(cfg)[0].heading == "a two"
    assert _parsed_names(parses) == ["a.org"]


@pytest.mark.parametrize("damage", [
    lambda good: good[: len(good) // 2],
    lambda good: "\x00\xff garbage",
    lambda good: "[]",
    lambda good: json.dumps({"key": json.loads(good)["key"], "tasks": [{}]}),
    lambda good: json.dumps({"key": json.loads(good)["key"], "tasks": 7}),
    lambda good: good.replace('"level": 1', '"level": "one"'),
    lambda good: good.replace('"scheduled": null', '"scheduled": "soon"'),
], ids=["truncated", "garbage", "list", "no-fields", "no-list", "bad-type", "bad-date"])
def test_damaged_entry_is_rebuilt(tmp_path, parses, damage, capsys):
    cfg, org = _small_corpus(tmp_path)
    first = _load_fresh(cfg)
    entry = _entry(cfg, org / "a.org")
    good = entry.read_text()
    entry.write_text(damage(good), encoding="utf-8")
    parses.clear()

    assert _load_fresh(cfg) == first
    assert _parsed_names(parses) == ["a.org"]
    assert json.loads(entry.read_text()) == json.loads(good)
    assert capsys.readouterr() == ("", "")


def test_unwritable_cache_is_not_an_error(tmp_path, monkeypatch, capsys):
    cfg, org = _small_corpus(tmp_path)
    expected = _load_fresh(cfg)
    entry = _entry(cfg, org / "a.org")
    entry.unlink()
    entry.mkdir()                                                   # entry cannot be replaced
    assert _load_fresh(cfg) == expected
    assert not list(entry.parent.glob("*.tmp"))

    blocker = tmp_path / "a-file"
    blocker.write_text("")
    monkeypatch.setenv(ORG.CACHE_DIR_ENV, str(blocker / "org-tasks"))     # no directory at all
    assert _load_fresh(cfg) == expected
    assert capsys.readouterr() == ("", "")


def test_cached_tasks_equal_parsed_ones_in_every_type(tmp_path, parses):
    cfg = _equality_corpus(tmp_path)
    parsed = [_typed(t) for t in _load_fresh(cfg)]
    parses.clear()
    cached = _load_fresh(cfg)
    assert parses == []
    assert [_typed(t) for t in cached] == parsed
    rich = next(t for t in cached if t.id == "IDEA-010")
    assert rich.scheduled == dt.date(2026, 3, 1) and rich.deadline == dt.date(2026, 3, 9)
    assert rich.clock == ((dt.datetime(2026, 1, 2, 9), dt.datetime(2026, 1, 2, 10, 30)),
                          (dt.datetime(2026, 1, 3, 9), None))
    assert rich.properties["Effort"] == 70
    assert next(t for t in cached if t.id == "IDEA-011").closed == dt.date(2026, 2, 2)


def test_default_location_is_under_the_cache_dir(tmp_path, parses, monkeypatch):
    monkeypatch.delenv(ORG.CACHE_DIR_ENV)
    cfg, _ = _small_corpus(tmp_path)                                # cache_dir under tmp_path
    first = _load_fresh(cfg)
    assert len(list((Path(cfg["cache_dir"]) / "org-tasks").glob("*.json"))) == 3
    parses.clear()
    assert _load_fresh(cfg) == first
    assert parses == []


def test_no_cache_dir_means_no_disk_cache(tmp_path, parses):
    cfg, _ = _small_corpus(tmp_path)
    del cfg["cache_dir"]
    _load_fresh(cfg)
    _load_fresh(cfg)
    assert len(parses) == 6
    assert not list(Path(os.environ[ORG.CACHE_DIR_ENV]).iterdir())
