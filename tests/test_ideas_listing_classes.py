"""SPEC-0864: `nw ideas` and `nw next` leave generated ideas out until asked, and JSON idea rows
say where an idea came from."""
import json
from zoneinfo import ZoneInfo

import pytest
from click.testing import CliRunner

from nightwright import idea_origin as IO
from nightwright import org as ORG
from nightwright.cli import cli
from nightwright.console import console

pytestmark = pytest.mark.fast

CID = "SPEC-0009-20261226-abcd"
CHECK = IO.postmerge_check(CID, "AC1")
FAILED = IO.check_failed(CID, "AC2")
LEFTOVER = IO.review_leftover(CID)
CLASSES = {"--checks": "zz-check", "--failed-checks": "zz-failed", "--leftovers": "zz-left"}
GENERATED = [*CLASSES.values(), "zz-left2"]
# a person's ideas: one plain, one with a generated-idea marker in its title and no `:ORIGIN:`,
# one with a value that does not parse
MARKED = "nwfu:0123456789ab zz-marked"
PEOPLE = ["zz-person", "zz-marked", "zz-odd"]
LEFT_OUT = ("left out: post-merge checks 1 (--checks) · failed checks 1 (--failed-checks) · "
            "review leftovers 2 (--leftovers); --all lists them too")


def _entry(state, title, n, *, origin="", project="Meta-Tools", spec=""):
    lines = [f":ID: IDEA-{n:03d}", f":PROJECT: {project}", f":UPDATED: [2026-12-{n:02d} Tue 10:00]"]
    if origin:
        lines.append(f":ORIGIN: {origin}")
    if spec:
        lines.append(f":SPEC: {spec}")
    return f"* {state} {title}\n:PROPERTIES:\n" + "".join(f"{x}\n" for x in lines) + ":END:\n"


CORPUS = (
    _entry("IDEA", "zz-person", 1)
    + _entry("IDEA", MARKED, 2)
    + _entry("INCUBATE", "zz-odd", 3, origin="something else")
    + _entry("INCUBATE", "zz-check", 4, origin=CHECK)
    + _entry("IDEA", "zz-failed", 5, origin=FAILED)
    + _entry("IDEA", "zz-left", 6, origin=LEFTOVER)
    + _entry("IDEA", "zz-left2", 7, origin=LEFTOVER, project="jerome")
    + _entry("DROPPED", "zz-gone", 8, origin=LEFTOVER))


def _cfg(tmp_path, monkeypatch, text=CORPUS):
    org, specs = tmp_path / "org", tmp_path / "specs"
    org.mkdir()
    specs.mkdir()
    cfg = {
        "org_files": [str(org)], "org_todo_keywords": ["TODO", "|", "DONE"],
        "org_idea_keywords": ["IDEA", "INCUBATE", "SPECCED", "|", "PROMOTED", "DROPPED"],
        "org_question_keywords": ["OPEN", "|", "RESOLVED"],
        "timezone": "America/New_York", "_tz": ZoneInfo("America/New_York"),
        "data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "cfg"),
        "org_capture_file": str(org / "inbox.org"), "org_ideas_file": str(org / "ideas.org"),
        "specs_dir": str(specs), "agentic": {},
    }
    (org / "ideas.org").write_text(
        "#+TODO: IDEA INCUBATE SPECCED | PROMOTED DROPPED\n\n" + text)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    monkeypatch.setattr(console, "_width", 200)
    ORG.invalidate_tasks_cache()
    return cfg


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    return _cfg(tmp_path, monkeypatch)


def run(*args):
    r = CliRunner().invoke(cli, list(args))
    assert r.exit_code == 0, r.output
    return r


def titles(text, names=tuple(PEOPLE + GENERATED + ["zz-gone"])):
    """The names of the ideas the output lists; `zz-left` is not found inside `zz-left2`."""
    words = text.split()
    return sorted(n for n in names if n in words)


def listed(r):
    doc = json.loads(r.stdout)
    return sorted(row["heading"].split()[-1] for row in doc["ideas"])


def last_line(text):
    return text.rstrip("\n").splitlines()[-1].strip()


LISTINGS = [("ideas",), ("ideas", "--tree"), ("next",)]


@pytest.mark.parametrize("command", LISTINGS, ids=" ".join)
def test_the_table_and_tree_leave_generated_classes_out_and_say_so(cfg, command):
    out = run(*command).stdout
    assert titles(out) == sorted(PEOPLE)
    assert "3 shown)" in out
    assert last_line(out) == LEFT_OUT
    if "--tree" in command:
        assert "Meta-Tools  3" in out and "jerome" not in out


@pytest.mark.parametrize("command", [("ideas",), ("next",)], ids=" ".join)
def test_json_leaves_them_out_and_says_so_on_stderr(cfg, command):
    r = run(*command, "--json")
    assert listed(r) == sorted(PEOPLE)
    assert r.stderr == LEFT_OUT + "\n"
    assert "left out" not in r.stdout


@pytest.mark.parametrize("command", [("ideas",), ("next",)], ids=" ".join)
@pytest.mark.parametrize("flag", sorted(CLASSES))
def test_each_flag_brings_back_its_own_class_only(cfg, command, flag):
    back = [CLASSES[flag], *(["zz-left2"] if flag == "--leftovers" else [])]
    r = run(*command, flag, "--json")
    assert listed(r) == sorted(PEOPLE + back)
    words = {"--checks": "post-merge checks 1", "--failed-checks": "failed checks 1",
             "--leftovers": "review leftovers 2"}
    assert [w for f, w in words.items() if w in r.stderr] == [w for f, w in words.items()
                                                              if f != flag]
    out = run(*command, flag).stdout
    assert titles(out) == sorted(PEOPLE + back)
    assert f"{3 + len(back)} shown)" in out


@pytest.mark.parametrize("command", LISTINGS, ids=" ".join)
def test_all_and_the_three_flags_leave_nothing_out(cfg, command):
    for args in (("--all",), tuple(CLASSES)):
        r = run(*command, *args)
        # `nw ideas --all` also lists the dropped one; `nw next` never does
        gone = ["zz-gone"] if args == ("--all",) and command[0] == "ideas" else []
        assert titles(r.stdout) == sorted(PEOPLE + GENERATED + gone)
        assert "left out" not in r.stdout and r.stderr == ""


def test_the_count_is_taken_after_the_other_filters(cfg):
    assert last_line(run("ideas", "--project", "jerome").stdout) == \
        "left out: review leftovers 1 (--leftovers); --all lists them too"
    assert run("ideas", "--state", "INCUBATE", "--json").stderr == \
        "left out: post-merge checks 1 (--checks); --all lists them too\n"
    # the dropped leftover is not in the default view, so it is not counted (`LEFT_OUT` says 2)
    assert last_line(run("ideas").stdout) == LEFT_OUT
    r = run("ideas", "--state", "INCUBATE", "--project", "jerome", "--json")
    assert listed(r) == [] and "left out" not in r.stderr


@pytest.mark.parametrize("command,empty", [(("ideas",), "no matching ideas"),
                                           (("ideas", "--tree"), "no matching ideas"),
                                           (("next",), "no ideas need a next step")])
def test_an_empty_result_still_says_what_was_left_out(cfg, command, empty):
    out = run(*command, "--project", "jerome").stdout
    assert "0 shown)" in out and empty in out
    assert last_line(out) == "left out: review leftovers 1 (--leftovers); --all lists them too"


@pytest.mark.parametrize("command", LISTINGS, ids=" ".join)
def test_nothing_left_out_means_no_line(tmp_path, monkeypatch, command):
    _cfg(tmp_path, monkeypatch, _entry("IDEA", "zz-person", 1))
    r = run(*command)
    assert titles(r.stdout) == ["zz-person"]
    assert "left out" not in r.stdout and r.stderr == ""


def test_a_removed_ancestor_is_still_drawn_as_context(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path, monkeypatch,
               _entry("IDEA", "zz-check", 1, origin=CHECK, spec="SPEC-0001")
               + _entry("IDEA", "zz-person", 2, spec="SPEC-0002"))
    for n, extra in ((1, "kind: epic\n"), (2, "parent: SPEC-0001\n")):
        (tmp_path / "specs" / f"{n:04d}-x.md").write_text(
            f"---\nid: SPEC-{n:04d}\ntitle: s\nstatus: accepted\n{extra}---\n\nx\n")
    out = run("ideas", "--tree").stdout
    assert titles(out) == ["zz-check", "zz-person"]
    assert "1 shown)" in out and last_line(out) == \
        "left out: post-merge checks 1 (--checks); --all lists them too"
    assert titles(run("ideas").stdout) == ["zz-person"]


def test_query_and_search_find_every_class(cfg):
    every = sorted(PEOPLE + GENERATED + ["zz-gone"])
    for args in (("ideas", "--query", "zz"), ("idea", "search", "zz"),
                 ("ideas", "--query", "zz", "--checks")):
        r = run(*args, "--json")
        assert listed(r) == every and r.stderr == ""
        out = run(*args).stdout
        assert titles(out) == every and "left out" not in out


def test_the_hub_still_lists_generated_ideas(cfg):
    assert listed(run("hub", "--json")) == sorted(PEOPLE + GENERATED)


ORIGINS = {"IDEA-001": None, "IDEA-002": None, "IDEA-003": "something else", "IDEA-004": CHECK,
           "IDEA-005": FAILED, "IDEA-006": LEFTOVER, "IDEA-007": LEFTOVER, "IDEA-008": LEFTOVER}


@pytest.mark.parametrize("args,ids", [
    (("ideas", "--all"), range(1, 9)), (("next", "--all"), range(1, 8)),
    (("ideas", "--query", "zz"), range(1, 9)), (("hub",), range(1, 8))])
def test_json_rows_have_the_stored_origin_when_there_is_one(cfg, args, ids):
    rows = {r["id"]: r for r in json.loads(run(*args, "--json").stdout)["ideas"]}
    assert sorted(rows) == [f"IDEA-{n:03d}" for n in ids]
    for iid, row in rows.items():
        assert row.get("origin") == ORIGINS[iid]
        assert ("origin" in row) == (ORIGINS[iid] is not None)


def test_unqueued_idea_rows_always_have_origin(cfg):
    items = json.loads(run("queue", "unqueued", "--json").stdout)["items"]
    assert {r["id"]: r["origin"] for r in items} == {"IDEA-003": "something else",
                                                     "IDEA-004": CHECK}
    with open(cfg["org_ideas_file"], "a") as f:
        f.write(_entry("INCUBATE", "zz-plain", 9))
    ORG.invalidate_tasks_cache()
    rows = json.loads(run("queue", "unqueued", "--json").stdout)["items"]
    [plain] = [r for r in rows if r["id"] == "IDEA-009"]
    assert "origin" in plain and plain["origin"] is None
