"""SPEC-0857: the `:ORIGIN:` of a generated idea, and the one-time backfill."""
import dataclasses
import json
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from click.testing import CliRunner

from nightwright import explore as EX
from nightwright import idea_origin as IO
from nightwright import org as ORG
from nightwright import org_write as OW
from nightwright.agentic import followups as FU
from nightwright.agentic import queue as Q
from nightwright.agentic import store
from nightwright.agentic.dashboard import ideas_build as IB
from nightwright.cli import cli

from test_agentic_e2e import make_cfg, make_repo, script

pytestmark = pytest.mark.fast

CID = "SPEC-0001-20261226-abcd"
CHECK = f"Run post-merge check AC2 of SPEC-0001 [postmerge {CID} AC2]"
FAILED = f"Post-merge check AC2 of SPEC-0001 failed [checkfail {CID} AC2]"
STAMP = "[2026-12-01 Tue 10:00]"


@pytest.mark.parametrize("value,origin", [
    (IO.postmerge_check(CID, "AC2"), ("postmerge-check", CID, "AC2")),
    (IO.check_failed(CID, "AC12"), ("check-failed", CID, "AC12")),
    (IO.review_leftover(CID), ("review-leftover", CID, None)),
    (IO.review_leftover("legacy-SPEC-0207"), ("review-leftover", "legacy-SPEC-0207", None)),
    (IO.review_leftover("0123456789ab"), ("review-leftover", "0123456789ab", None)),
])
def test_values_are_formatted_and_parsed(value, origin):
    assert IO.parse(value) == origin and IO.class_of(value) == origin[0]


@pytest.mark.parametrize("value", [
    None, "", "none", "postmerge-check", f"postmerge-check {CID}", f"postmerge-check {CID} 2",
    f"check-failed {CID} AC2 extra", "review-leftover", "review-leftover a b", "split AC1"])
def test_absent_unknown_and_malformed_values_are_none(value):
    assert IO.parse(value) is None and IO.class_of(value) == "none"


@pytest.mark.parametrize("heading,value", [
    (CHECK, f"postmerge-check {CID} AC2"),
    (FAILED + "  ", f"check-failed {CID} AC2"),
    ("nwfu:0123456789ab [SPEC-0001] r: t", "review-leftover 0123456789ab"),
    ("wtfu:0123456789ab [SPEC-0001] r: t", "review-leftover 0123456789ab"),
    (f"nwfug:{CID} [SPEC-0001] review follow-ups (1 finding)", f"review-leftover {CID}"),
    ("wtfug:legacy-SPEC-0001 [SPEC-0001] review follow-ups",
     "review-leftover legacy-SPEC-0001"),
    ("about nwfu:0123456789ab in the middle", None),
    (f"[postmerge {CID} AC2] not at the end", None),
    ("nwfu: no token", None), ("", None), (None, None)])
def test_the_value_a_heading_stands_for(heading, value):
    assert IO.from_heading(heading) == value


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    org = tmp_path / "org"
    org.mkdir()
    c = {
        "org_files": [str(org)], "org_todo_keywords": ["TODO", "|", "DONE"],
        "org_idea_keywords": ["IDEA", "INCUBATE", "SPECCED", "|", "PROMOTED", "DROPPED"],
        "timezone": "America/New_York", "_tz": ZoneInfo("America/New_York"),
        "data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "cfg"),
        "org_capture_file": str(org / "inbox.org"), "org_ideas_file": str(org / "ideas.org"),
        "specs_dir": str(tmp_path / "specs"), "agentic": {},
    }
    monkeypatch.setattr("nightwright.cli.load_config", lambda: c)
    return c


def ideas(cfg):
    ORG.invalidate_tasks_cache()
    return {t.id: t for t in ORG.load_tasks(cfg) if t.is_idea}


def test_add_idea_writes_the_origin_only_when_it_is_given(cfg):
    given = OW.add_idea(cfg, "filed by nw", origin=IO.postmerge_check(CID, "AC2"))[2]
    r = CliRunner().invoke(cli, ["idea", CHECK])             # a marker in the text
    assert r.exit_code == 0, r.output
    got = ideas(cfg)
    assert got[given].properties["ORIGIN"] == f"postmerge-check {CID} AC2"
    [captured] = [t for i, t in got.items() if i != given]
    assert captured.heading == CHECK and "ORIGIN" not in captured.properties


def _entry(state, heading, iid, *extra):
    lines = [f":ID: {iid}", f":UPDATED: {STAMP}", *extra]
    return f"* {state} {heading}\n:PROPERTIES:\n" + "".join(f"{x}\n" for x in lines) + ":END:\n"


HEAD = "#+TODO: IDEA INCUBATE SPECCED | PROMOTED DROPPED\n\n"


def _corpus(cfg):
    """Marked and unmarked ideas in the ideas file, a rotated file and the archive; `IDEA-001`
    is on two entries, and one heading has no drawer."""
    folder = Path(cfg["org_ideas_file"]).parent
    files = {
        "ideas.org": HEAD + _entry("IDEA", CHECK, "IDEA-001") + _entry("IDEA", "plain", "IDEA-002")
        + _entry("IDEA", FAILED, "IDEA-003", ":ORIGIN: kept as it is")
        + f"* INCUBATE wtfu:0123456789ab [SPEC-0001] r: no drawer :tag:\n** Summary\n"
          f"*** IDEA {CHECK} inside another idea\n",
        "ideas-20261101-2.org": HEAD + _entry("IDEA", FAILED, "IDEA-001"),
        "ideas-archive.org": HEAD + _entry("DROPPED", f"nwfug:{CID} [SPEC-0001] x", "IDEA-005"),
        "ideas-notes.org": HEAD + _entry("IDEA", CHECK, "IDEA-006"),         # not an ideas file
    }
    for name, text in files.items():
        (folder / name).write_text(text)
    return folder, files


def test_the_backfill_marks_the_ideas_of_all_ideas_files_once(cfg):
    folder, files = _corpus(cfg)
    assert IO.backfill(cfg) == 4
    drawer = f":UPDATED: {STAMP}\n"
    now = {name: (folder / name).read_text() for name in files}
    assert now["ideas-notes.org"] == files["ideas-notes.org"]
    assert now["ideas-20261101-2.org"] == files["ideas-20261101-2.org"].replace(
        ":END:\n", f"  :ORIGIN: check-failed {CID} AC2\n:END:\n")
    assert now["ideas-archive.org"] == files["ideas-archive.org"].replace(
        ":END:\n", f"  :ORIGIN: review-leftover {CID}\n:END:\n")
    want = files["ideas.org"].replace(
        drawer + ":END:\n* IDEA plain",
        drawer + f"  :ORIGIN: postmerge-check {CID} AC2\n:END:\n* IDEA plain").replace(
        "** Summary\n",
        "  :PROPERTIES:\n  :ORIGIN: review-leftover 0123456789ab\n  :END:\n** Summary\n")
    got = now["ideas.org"]
    assert [ln.strip() for ln in got.splitlines()] == [ln.strip() for ln in want.splitlines()]
    assert IO.done_path(cfg).exists()

    (folder / "ideas.org").write_text(got + _entry("IDEA", CHECK, "IDEA-007"))
    before = (folder / "ideas.org").read_text()
    assert IO.backfill(cfg) is None and (folder / "ideas.org").read_text() == before


def test_a_failed_backfill_leaves_no_done_file(cfg, monkeypatch):
    folder, files = _corpus(cfg)

    def boom(*a, **kw):
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(OW, "_atomic_backup_write", boom)
        with pytest.raises(OSError):
            IO.backfill(cfg)
    assert not IO.done_path(cfg).exists()
    assert IO.backfill(cfg) == 4


def test_the_command_says_how_many_or_that_it_ran(cfg, monkeypatch):
    _corpus(cfg)

    def boom(_cfg):
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(IO, "_idea_files", boom)
        r = CliRunner().invoke(cli, ["ideas", "backfill-origin"])
        assert r.exit_code == 1 and "disk full" in r.output
    r = CliRunner().invoke(cli, ["ideas", "backfill-origin"])
    assert r.exit_code == 0 and r.output == "marked 4 ideas with :ORIGIN:\n"
    r = CliRunner().invoke(cli, ["ideas", "backfill-origin"])
    assert r.exit_code == 0 and r.output == "the :ORIGIN: backfill already ran\n"


def _journal(cfg, kind):
    return [r for p in Path(cfg["data_dir"]).rglob("runner.jsonl")
            for r in map(json.loads, p.read_text().splitlines()) if r.get("kind") == kind]


def test_a_runner_start_runs_the_backfill_once_and_goes_on_when_it_fails(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    iid = OW.add_idea(cfg, CHECK)[2]
    real, at_tick = IO._idea_files, []

    def boom(_cfg):
        raise OSError("disk full")

    monkeypatch.setattr(IO, "_idea_files", boom)
    assert Q.run(cfg, once=True) == 1                       # it still ticks
    [failed] = _journal(cfg, "idea_origin_backfill_failed")
    assert "disk full" in failed["error"] and not IO.done_path(cfg).exists()

    monkeypatch.setattr(IO, "_idea_files", real)
    tick = Q.tick

    def first_tick(*a, **kw):
        at_tick.append(IO.done_path(cfg).exists())          # done before the first dispatch
        return tick(*a, **kw)

    monkeypatch.setattr(Q, "tick", first_tick)
    Q.run(cfg, once=True)
    Q.run(cfg, once=True)
    assert at_tick == [True, True]
    assert [r["marked"] for r in _journal(cfg, "idea_origin_backfill")] == [1]
    assert ideas(cfg)[iid].properties["ORIGIN"] == f"postmerge-check {CID} AC2"


def test_the_heading_lookup_of_repeated_failure_bugs_needs_no_origin(cfg):
    """`repeats.py` finds its bugs by their heading marker: they are filed once."""
    mark = "nwrf:demo/stage/gate"
    bug = OW.add_idea(cfg, f"Stage gate doubled {mark}", kind="bug")[2]
    IO.backfill(cfg)
    assert "ORIGIN" not in ideas(cfg)[bug].properties
    assert FU.find_marker(cfg, mark, open_only=True) == bug


def test_a_snapshot_has_no_origin_key_until_the_backfill_has_run(cfg, monkeypatch):
    iid = OW.add_idea(cfg, CHECK)[2]

    def boom(_cfg):
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(IO, "_idea_files", boom)
        with pytest.raises(OSError):
            IO.backfill(cfg)
        assert "origin" not in EX.idea_show_payload(cfg, ideas(cfg)[iid])
    IO.backfill(cfg)
    plain = OW.add_idea(cfg, CHECK)[2]                      # a marker, filed by a person
    got = ideas(cfg)
    assert EX.idea_show_payload(cfg, got[iid])["origin"] == f"postmerge-check {CID} AC2"
    assert EX.idea_show_payload(cfg, got[plain])["origin"] is None


@pytest.mark.parametrize("origin,asked", [
    (IO.postmerge_check(CID, "AC2"), [(CID, "AC2")]),
    (IO.check_failed(CID, "AC2"), []), (None, [])])
def test_the_ideas_page_takes_the_check_from_the_origin(monkeypatch, origin, asked):
    from nightwright.agentic import postcheck as PC
    got = []
    monkeypatch.setattr(store, "read_state", lambda cfg, cid: cid)
    monkeypatch.setattr(PC, "view", lambda cfg, st, key: got.append((st, key)) or ["fact"])
    heading = "retitled by hand" if origin else CHECK
    item = SimpleNamespace(task=SimpleNamespace(heading=heading,
                                                properties={"ORIGIN": origin} if origin else {}))
    assert IB._postmerge_check({}, item) == (["fact"] if asked else [])
    assert got == asked


def test_the_backfill_writes_nothing_at_a_line_that_is_no_heading(cfg, monkeypatch):
    folder, files = _corpus(cfg)
    real = ORG._parse_file

    def shifted(*args):
        return [dataclasses.replace(t, line=t.line + 1) for t in real(*args)]

    monkeypatch.setattr(ORG, "_parse_file", shifted)
    with pytest.raises(ValueError, match="is not a headline"):
        IO.backfill(cfg)
    assert {name: (folder / name).read_text() for name in files} == files
    assert not IO.done_path(cfg).exists()


def test_a_config_with_no_data_dir_has_not_run_the_backfill():
    assert IO.done({}) is False
