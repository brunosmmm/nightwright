"""SPEC-0632: `nw.dashboard.roadmap.v1` and `nw queue roadmap` on a seeded specs dir and data dir."""
import datetime as dt
import json

import pytest
import yaml
from click.testing import CliRunner

from fixtures.dashboard_data import _campaign, make_cfg
from nightwright.agentic import queue as Q
from nightwright.agentic import roadmap_view as RV
from nightwright.cli import cli

pytestmark = pytest.mark.fast

NOW = dt.datetime.now().astimezone()


@pytest.fixture
def cfg(tmp_path):
    repo, data, conf = tmp_path / "repo", tmp_path / "data", tmp_path / "config"
    for d in (repo / "docs" / "specs", data, conf):
        d.mkdir(parents=True)
    ideas = tmp_path / "ideas.org"
    ideas.write_text("")
    return {**make_cfg(data, conf), "specs_dir": str(repo / "docs" / "specs"),
            "org_files": [str(ideas)], "org_ideas_file": str(ideas),
            "org_idea_keywords": ["IDEA", "INCUBATE", "SPECCED", "|", "DONE_IDEA"]}


def spec(cfg, n, status="accepted", deps=(), body="", **fm):
    meta = {"id": f"SPEC-{n:04d}", "title": f"Spec {n}", "status": status, **fm}
    if deps:
        meta["depends_on"] = [f"SPEC-{d:04d}" for d in deps]
    path = f"{cfg['specs_dir']}/{n:04d}-s{n}.md"
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"---\n{yaml.safe_dump(meta)}---\n{body}")


def camp(cfg, cid, state, n=None, *, age=30, project="Meta-Tools", **extra):
    root = cfg["specs_dir"].removesuffix("/docs/specs")
    st = {"repo": {"root": root, "base": "main", "branch": f"nw/{cid}"}, "spec_id": None}
    if n is not None:
        st["spec_id"] = f"SPEC-{n:04d}"
        st["spec"] = {"rel_path": f"docs/specs/{n:04d}-s{n}.md", "internal": True}
    _campaign(cfg, cid, state, NOW, created_min=age, project=project, **{**st, **extra})
    return cid


def sections(doc):
    return {s["key"]: [r["id"] for r in s["rows"]] for s in doc["sections"]}


def flat(doc):
    out, todo = [], [r for s in doc["sections"] for r in s["rows"]]
    while todo:
        r = todo.pop(0)
        out.append(r)
        todo = r["children"] + todo
    return out


def by_id(doc):
    return {r["id"]: r for r in flat(doc)}


def ids(rows):
    return [r["id"] for r in rows]


S = "SPEC-{:04d}".format


def test_row_set_and_campaign_matching(cfg):
    for n, status in ((0, "accepted"), (1, "draft"), (2, "proposed"), (3, "accepted"),
                      (4, "in-progress"), (5, "done"), (6, "superseded"), (7, "rejected")):
        spec(cfg, n, status)
    spec(cfg, 8, kind="epic")
    spec(cfg, 9, source_idea="IDEA-9")
    spec(cfg, 10, source_idea="IDEA-10")
    spec(cfg, 11, source_idea="IDEA-10")
    camp(cfg, "c-by-id", "IMPLEMENTING", 3)
    camp(cfg, "c-by-idea", "QUEUED", kind="idea", idea={"id": "IDEA-9", "heading": "Nine"})
    camp(cfg, "c-shared", "PARKED", kind="idea", idea={"id": "IDEA-10", "heading": "Ten"})
    camp(cfg, "c-other", "PARKED", 4, project="other")          # same spec id, another project
    camp(cfg, "c-other-done", "MERGED", spec_id="OTHR-0001", project="other")
    camp(cfg, "c-merge", "PARKED", kind="merge", merge={"branch": "topic", "note": "Merge topic"})
    camp(cfg, "c-notyet", "OPENING", spec_id="SPEC-0099")
    rows = flat(RV.build(cfg))
    assert sorted(ids(rows)) == sorted([S(1), S(2), S(3), S(4), S(8), S(9), S(10), S(11),
                                        "IDEA-10", S(4), "merge:topic", S(99)])
    got = {(r["id"], r["project"]): r for r in rows}
    assert got[S(3), "Meta-Tools"]["campaign"] == "c-by-id"
    assert got[S(9), "Meta-Tools"]["campaign"] == "c-by-idea"
    assert got["IDEA-10", "Meta-Tools"]["campaign"] == "c-shared"
    assert got[S(10), "Meta-Tools"]["campaign"] is None
    assert got[S(4), "Meta-Tools"]["campaign"] is None and got[S(4), "other"]["campaign"] == "c-other"
    assert got["merge:topic", "Meta-Tools"]["title"] == "Merge topic"


def test_every_section_in_table_order(cfg):
    spec(cfg, 1), camp(cfg, "c1", "GATING", 1)
    spec(cfg, 2), camp(cfg, "c2", "PARKED", 2, park={"reason": "budget_cap"})
    spec(cfg, 3), camp(cfg, "c3", "QUEUED", 3)
    spec(cfg, 4)
    spec(cfg, 5, "in-progress")
    spec(cfg, 6), camp(cfg, "c6", "ABANDONED", 6)
    spec(cfg, 7, "draft")
    spec(cfg, 8, deps=(900,))                                   # missing: unlisted
    spec(cfg, 9, kind="epic")
    spec(cfg, 90, "done", parent=S(9)), spec(cfg, 91, "rejected", parent=S(9))
    spec(cfg, 10, kind="epic")
    spec(cfg, 92, "done", parent=S(10)), spec(cfg, 93, "accepted", parent=S(10))
    spec(cfg, 11, kind="epic")                                  # no child at all
    spec(cfg, 12, kind="epic", deps=(4,))                       # nested epic
    spec(cfg, 13), camp(cfg, "c13", "MERGED", 13)
    doc = RV.build(cfg)
    assert [(s["key"], s["title"]) for s in doc["sections"]] == list(RV.SECTIONS)
    assert sections(doc) == {
        "running": [S(1)], "parked": [S(2)], "queued": [S(3)],
        "can_start": [S(4), S(93)], "unattended": [S(5), S(13)], "stopped": [S(6)],
        "needs_acceptance": [S(7)], "blocked": [S(8)], "to_close": [S(9)],
        "open_projects": [S(10), S(11)]}
    rows = by_id(doc)
    assert ids(rows[S(4)]["children"]) == [S(12)]
    assert rows[S(9)]["parts"] == {"finished": 2, "total": 2}
    assert rows[S(10)]["parts"] == {"finished": 1, "total": 2}
    assert rows[S(12)]["parts"] == {"finished": 0, "total": 0} and rows[S(4)]["parts"] is None
    assert rows[S(2)]["park_reason"] == "budget_cap"
    spec(cfg, 4, "done")                                        # empty sections are absent
    assert "can_start" in sections(RV.build(cfg))
    spec(cfg, 93, "done")
    assert "can_start" not in sections(RV.build(cfg))


@pytest.mark.parametrize("status,newer,section", [
    ("accepted", "MERGED", "unattended"), ("accepted", "HANDED_OFF", "unattended"),
    ("in-progress", "MERGED", "unattended"), ("draft", "HANDED_OFF", "needs_acceptance"),
    ("proposed", "MERGED", "needs_acceptance"), ("accepted", "ABANDONED", "stopped")])
def test_the_newest_campaign_decides_over_an_older_abandoned_one(cfg, status, newer, section):
    spec(cfg, 1, status)
    camp(cfg, "c-old", "ABANDONED", 1, age=90)
    camp(cfg, "c-new", newer, 1, age=10)
    doc = RV.build(cfg)
    assert sections(doc) == {section: [S(1)]}
    assert by_id(doc)[S(1)]["campaign"] == "c-new"


def test_campaign_state_and_note(cfg):
    for n in range(1, 6):
        spec(cfg, n)
    camp(cfg, "c-live", "WAITING", 1, age=90), camp(cfg, "c-after", "MERGED", 1, age=5)
    camp(cfg, "c-ab", "ABANDONED", 2)
    camp(cfg, "c-mg", "MERGED", 3)
    camp(cfg, "c-ho", "HANDED_OFF", 4)
    rows = by_id(RV.build(cfg))
    got = {n: (rows[S(n)]["campaign"], rows[S(n)]["state"], rows[S(n)]["note"])
           for n in range(1, 6)}
    assert got == {1: ("c-live", "WAITING", None),
                   2: ("c-ab", "ABANDONED", "campaign abandoned"),
                   3: ("c-mg", "MERGED", "campaign merged"),
                   4: ("c-ho", "HANDED_OFF", "campaign handed off"),
                   5: (None, None, None)}
    assert all(r["spec_status"] == "accepted" for r in rows.values())


def test_blockers_nesting_and_frees(cfg):
    spec(cfg, 1), spec(cfg, 2)
    spec(cfg, 3, "done")
    spec(cfg, 4, deps=(1, 2, 3, 900))                           # 2 frees more than 1
    spec(cfg, 5, deps=(2,))
    spec(cfg, 6, deps=(4, 5))                                   # diamond over 2
    spec(cfg, 7, deps=(1,)), camp(cfg, "c7", "IMPLEMENTING", 7)
    rows = by_id(doc := RV.build(cfg))
    assert rows[S(2)]["frees"] == 3 and rows[S(1)]["frees"] == 3   # 1: 4, 6, 7
    assert rows[S(4)]["frees"] == 1
    # equal frees: the lowest id takes the row, the rest (unlisted too) is `also_needs`
    assert ids(rows[S(1)]["children"]) == [S(4)]
    assert rows[S(4)]["also_needs"] == [S(2), S(900)]
    assert ids(rows[S(2)]["children"]) == [S(5)]
    assert sections(doc)["running"] == [S(7)] and rows[S(7)]["also_needs"] == [S(1)]
    assert sections(doc)["can_start"] == [S(1), S(2)]
    assert sorted(ids(flat(doc))) == [S(n) for n in (1, 2, 4, 5, 6, 7)]
    spec(cfg, 8, deps=(2,))                                     # now 2 frees more
    rows = by_id(doc := RV.build(cfg))
    assert S(4) in ids(rows[S(2)]["children"]) and rows[S(4)]["also_needs"] == [S(1), S(900)]
    assert sections(doc)["can_start"] == [S(2), S(1)]
    assert ids(rows[S(2)]["children"]) == [S(4), S(5), S(8)]    # by frees, then id


def test_after_and_superseded_dependencies(cfg):
    spec(cfg, 1), spec(cfg, 2, "done")
    spec(cfg, 3, "superseded", superseded_by=S(4)), spec(cfg, 4)
    spec(cfg, 5, deps=(3,))
    spec(cfg, 6), camp(cfg, "c6", "QUEUED", 6,
                       after=[{"ref": S(1), "kind": "spec"}, {"ref": S(2), "kind": "spec"}])
    doc = RV.build(cfg)
    rows = by_id(doc)
    assert sections(doc)["blocked"] == [S(5)] and rows[S(5)]["also_needs"] == [S(3)]
    assert ids(rows[S(1)]["children"]) == [S(6)] and rows[S(6)]["also_needs"] == []
    assert rows[S(6)]["after"] == [S(1), S(2)] and rows[S(6)]["blocked_by"]
    assert "queued" not in sections(doc)
    spec(cfg, 4, "done")                                        # the replacement landed
    assert S(5) in sections(RV.build(cfg))["can_start"]


def test_cycles_and_self_loop_terminate(cfg):
    spec(cfg, 1, deps=(2,)), spec(cfg, 2, deps=(1,)), spec(cfg, 3, deps=(3,))
    spec(cfg, 4, deps=(1,))
    doc = RV.build(cfg)
    rows = by_id(doc)
    assert sections(doc) == {"blocked": [S(1), S(2), S(3)]}
    assert rows[S(1)]["cycle"] == [S(2)] and rows[S(2)]["cycle"] == [S(1)]
    assert rows[S(3)]["cycle"] == [S(3)]
    assert rows[S(1)]["also_needs"] == [] and ids(rows[S(1)]["children"]) == [S(4)]
    assert (rows[S(1)]["frees"], rows[S(2)]["frees"], rows[S(3)]["frees"]) == (2, 2, 0)
    assert sorted(ids(flat(doc))) == [S(1), S(2), S(3), S(4)]


def test_summary(cfg, tmp_path):
    states = ("GATING", "IMPLEMENTING", "PARKED", "QUEUED", "WAITING", "MERGED")
    for n, state in enumerate(states, 1):
        spec(cfg, n)
        camp(cfg, f"c{n}", state, n)
    spec(cfg, 20, "done")
    (tmp_path / "ideas.org").write_text(
        "#+TODO: IDEA INCUBATE SPECCED | DONE_IDEA\n"
        "* IDEA open one\n* INCUBATE two\n:PROPERTIES:\n:PROJECT: Meta-Tools\n:END:\n"
        "** Summary\nbody\n* SPECCED no spec yet\n"
        "* SPECCED has one\nSCHEDULED: <2026-01-01>\n:PROPERTIES:\n:SPEC: SPEC-0001\n:END:\n"
        "* IDEA elsewhere\n:PROPERTIES:\n:PROJECT: other\n:END:\n* DONE_IDEA closed\n")
    total = Q.slots_for(cfg)
    summary = RV.build(cfg)["summary"]
    assert summary == {"running": 2, "parked": 1, "queued": 2,
                       "slots": {"total": total, "busy": 1, "free": max(0, total - 1)},
                       "finished": 1, "ideas": 3}
    assert sum(t.is_idea and Q.idea_is_open(t) for t in Q._ideas(cfg)) == 4   # 3 + `other`
    (tmp_path / "ideas.org").unlink()
    assert RV.build(cfg)["summary"]["ideas"] is None


@pytest.mark.parametrize("body,expected", [
    ("- [x] a\n- [X] b\n", True), ("- [x] a\n- [ ] b\n", False), ("no boxes\n", False),
    ("- [x] a\n```\n- [ ] sample\n```\n", True), ("````\n```\n- [x] sample\n````\n", False),
    ("  1. [x] numbered\n~~~md\n- [ ] sample\n~~~\n", True)])
def test_ticked_not_closed(cfg, body, expected):
    spec(cfg, 1, "in-progress", body=body)
    assert by_id(RV.build(cfg))[S(1)]["ticked_not_closed"] is expected


def _snapshot(root):
    return {p: p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def test_cli_text_and_json_write_nothing(cfg, tmp_path, monkeypatch):
    title = "A title long enough that a narrow terminal would have to cut it " * 3 + "[END]"
    spec(cfg, 1, title=title)
    spec(cfg, 2, deps=(1, 900), body="- [x] done\n"), camp(cfg, "c2", "QUEUED", 2)
    spec(cfg, 3, kind="epic"), spec(cfg, 30, "done", parent=S(3))
    spec(cfg, 4), camp(cfg, "c4", "ABANDONED", 4)
    camp(cfg, "c5", "PARKED", spec_id="OTHR-0001", project="other", park={"reason": "budget_cap"})
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    monkeypatch.setattr(Q, "unqueued_view", lambda *a, **k: pytest.fail("unqueued_view called"))
    before = _snapshot(tmp_path)
    text = CliRunner().invoke(cli, ["queue", "roadmap"])
    raw = CliRunner().invoke(cli, ["queue", "roadmap", "--json"])
    assert text.exit_code == 0 and raw.exit_code == 0, text.output + raw.output
    assert json.loads(raw.output) == RV.build(cfg)
    assert json.loads(raw.output)["schema"] == "nw.dashboard.roadmap.v1"
    assert _snapshot(tmp_path) == before
    lines = text.output.splitlines()
    free = Q.slots_for(cfg)
    assert lines[0] == f"0 running · {free} free slots · 1 queued"
    assert f"  {S(1)}  {' '.join(title.split())}  accepted  Frees 1" in lines
    child = next(l for l in lines if l.startswith(f"    {S(2)}"))
    for piece in ("QUEUED", "also needs SPEC-0900", "  queued  ", "blocked: waiting on SPEC-0001",
                  "ticked, not closed"):
        assert piece in child, child
    assert "  OTHR-0001  —  PARKED  other  parked: budget_cap" in lines
    assert "  SPEC-0003  Spec 3  accepted  1/1 parts finished" in lines
    assert "  SPEC-0004  Spec 4  accepted  campaign abandoned" in lines
    assert lines[-1] == "1 finished · open ideas: 0"


def test_nothing_queued(cfg):
    assert RV.text_lines(RV.build(cfg))[0].endswith("· nothing queued")
