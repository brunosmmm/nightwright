"""SPEC-0632: `nw.dashboard.roadmap.v1` and `nw queue roadmap` on a seeded specs dir and data dir."""
import datetime as dt
import json
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from fixtures.dashboard_data import _campaign, make_cfg
from nightwright import org as ORG
from nightwright import project_colors as PC
from nightwright.agentic import forecast as FC
from nightwright.agentic import mailbox as MB
from nightwright.agentic import queue as Q
from nightwright.agentic import roadmap_view as RV
from nightwright.agentic import store
from nightwright.specmeta import open_remainders, read_spec_map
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
    if Q.needs_claude({"state": state, **extra}):          # SPEC-0772: with its grant
        extra.setdefault("slot", {"since": NOW.isoformat()})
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
    assert rows[S(9)]["parts"] == {"finished": 1, "rejected": 1, "total": 2,
        "open_scope": 0, "closable": True}
    assert rows[S(10)]["parts"] == {"finished": 1, "rejected": 0, "total": 2,
        "open_scope": 0, "closable": False}
    assert rows[S(12)]["parts"] == {"finished": 0, "rejected": 0, "total": 0,
        "open_scope": 0, "closable": False}
    assert rows[S(4)]["parts"] is None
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
        "** Summary\nbody\n* SPECCED no spec yet\n:PROPERTIES:\n:PROJECT: Meta-Tools\n:END:\n"
        "* SPECCED has one\nSCHEDULED: <2026-01-01>\n:PROPERTIES:\n:SPEC: SPEC-0001\n:END:\n"
        "* IDEA elsewhere\n:PROPERTIES:\n:PROJECT: other\n:END:\n* DONE_IDEA closed\n")
    total = Q.slots_for(cfg)
    summary = RV.build(cfg)["summary"]
    assert summary == {"running": 2, "parked": 1, "queued": 2,
                       "slots": {"total": total, "busy": 1, "free": max(0, total - 1)},
                       "finished": 1, "ideas": 4}      # SPEC-0861: every shown project and none
    assert sum(t.is_idea and Q.idea_is_open(t) for t in Q._ideas(cfg)) == 4   # 3 + `other`
    (tmp_path / "ideas.org").unlink()
    assert RV.build(cfg)["summary"]["ideas"] is None


@pytest.mark.parametrize("body,expected", [
    ("- [x] a\n- [X] b\n", True), ("- [x] a\n- [ ] b\n", False), ("no boxes\n", False),
    ("- [x] a\n```\n- [ ] sample\n```\n", True), ("````\n```\n- [x] sample\n````\n", False),
    ("  1. [x] numbered\n~~~md\n- [ ] sample\n~~~\n", True),
    ("- [x] a\n```x``` is the syntax\n- [ ] b\n", False), ("- [x] a\n- [-] b\n", False),
    ("- [x] a\n- [~] b\n", False)])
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
    spec(cfg, 6, deps=(7,)), spec(cfg, 7, deps=(6,))
    spec(cfg, 8), camp(cfg, "c8", "QUEUED", 8,
                       park_requested={"by": "pat", "detail": "wait for me", "reason": "manual"})
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    monkeypatch.setattr(Q, "unqueued_view", lambda *a, **k: pytest.fail("unqueued_view called"))
    before = _snapshot(tmp_path)
    text = CliRunner().invoke(cli, ["queue", "roadmap"])
    raw = CliRunner().invoke(cli, ["queue", "roadmap", "--json"])
    assert text.exit_code == 0 and raw.exit_code == 0, text.output + raw.output
    assert json.loads(raw.output) == RV.build(cfg)
    assert json.loads(raw.output)["schema"] == "nw.dashboard.roadmap.v1"
    after = _snapshot(tmp_path)
    after.pop(FC.samples_path(cfg), None)      # SPEC-0671: the forecast's one cache file
    for name in (PC.FILE, f"{PC.FILE}.lock"):  # SPEC-0681: the map's one write, and its lock
        after.pop(Path(cfg["data_dir"]) / name)
    after.pop(Path(cfg["data_dir"]) / "cache" / "identity-links.json")     # the names (SPEC-0676)
    after.pop(Path(cfg["data_dir"]) / "cache" / "identity-unmerged.json", None)     # SPEC-0753
    assert after == before
    lines = text.output.splitlines()
    free = Q.slots_for(cfg)
    assert lines[0] == f"0 running · {free} free slots · 2 queued"
    named = "Meta-Tools no idea / "
    assert f"  {named}{S(6)}  Spec 6  accepted  Frees 1  cycle with {S(7)}" in lines
    held = next(l for l in lines if l.startswith(f"  {named}{S(8)}"))
    assert "park requested by pat: wait for me" in held, held
    assert f"  {named}{S(1)}  {' '.join(title.split())}  accepted  Frees 1" in lines
    child = next(l for l in lines if l.startswith(f"    {named}{S(2)}"))
    for piece in ("QUEUED", "also needs SPEC-0900", "  queued  ", "blocked: waiting on SPEC-0001",
                  "ticked, not closed"):
        assert piece in child, child
    assert "  other no idea / OTHR-0001  —  PARKED  parked: budget_cap  no estimate (parked)" in lines
    assert f"  {named}SPEC-0003  Spec 3  accepted  1/1 parts finished" in lines
    assert f"  {named}SPEC-0004  Spec 4  accepted  campaign abandoned" in lines
    assert lines[-1] == "1 finished · open ideas: 0"


def test_nothing_queued(cfg):
    assert RV.text_lines(RV.build(cfg))[0].endswith("· nothing queued")


def test_parked_and_waiting_rows(cfg):
    spec(cfg, 1)
    spec(cfg, 2, deps=(1,)), camp(cfg, "c2", "PARKED", 2, park={"reason": "gate_red"})
    spec(cfg, 3), camp(cfg, "c3", "WAITING", 3)
    spec(cfg, 4, deps=(1,)), camp(cfg, "c4", "WAITING", 4)
    spec(cfg, 5, deps=(900,)), camp(cfg, "c5", "QUEUED", 5)     # nothing listed to nest under
    doc = RV.build(cfg)
    rows = by_id(doc)
    assert sections(doc) == {"parked": [S(2)], "queued": [S(3), S(5)], "can_start": [S(1)]}
    assert rows[S(2)]["also_needs"] == [S(1)]
    assert ids(rows[S(1)]["children"]) == [S(4)]
    assert rows[S(5)]["also_needs"] == [S(900)]


def test_a_queued_campaign_uses_the_admission_list(cfg, monkeypatch):
    spec(cfg, 1), spec(cfg, 2), spec(cfg, 3, "done")
    spec(cfg, 4, deps=(1,)), camp(cfg, "c4", "QUEUED", 4)
    # the campaign's branch copy of the spec, which admission reads, says otherwise
    monkeypatch.setattr(Q, "_admission_frontmatter", lambda st: {
        "id": S(4), "status": "accepted", "depends_on": [S(2), S(3)]})
    rows = by_id(RV.build(cfg))
    assert ids(rows[S(2)]["children"]) == [S(4)] and rows[S(1)]["children"] == []
    assert rows[S(4)]["also_needs"] == []                       # done, so hidden


def test_rows_without_a_listed_spec_have_dependencies(cfg, tmp_path):
    other = {**cfg, "specs_dir": str(tmp_path / "other" / "docs" / "specs")}
    (tmp_path / "other" / "docs" / "specs").mkdir(parents=True)
    spec(other, 1), spec(other, 2, deps=(1,)), spec(other, 3, deps=(1,))
    spec(cfg, 1)                                                # same id, another project
    camp(other, "o1", "PARKED", 1, project="other")
    camp(other, "o2", "QUEUED", 2, project="other")
    camp(other, "o3", "WAITING", 3, project="other")
    spec(cfg, 5, deps=(50,)), camp(cfg, "c50", "PARKED", 50)    # its spec is not on the base yet
    doc = RV.build(cfg)
    got = {(r["id"], r["project"]): r for r in flat(doc)}
    loose = got[S(1), "other"]
    assert [(r["id"], r["project"]) for r in loose["children"]] == [(S(2), "other"),
                                                                   (S(3), "other")]
    assert loose["frees"] == 0                                  # no listed spec waits on it
    assert got[S(1), "Meta-Tools"]["children"] == [] and got[S(1), "Meta-Tools"]["frees"] == 0
    assert ids(got[S(50), "Meta-Tools"]["children"]) == [S(5)]
    assert got[S(50), "Meta-Tools"]["frees"] == 1


def test_children_are_ordered_by_frees_before_id(cfg):
    spec(cfg, 1), spec(cfg, 2, deps=(1,)), spec(cfg, 3, deps=(1,)), spec(cfg, 4, deps=(3,))
    assert ids(by_id(RV.build(cfg))[S(1)]["children"]) == [S(3), S(2)]


def test_no_free_slot_below_zero(cfg):
    total = Q.slots_for(cfg)
    for n in range(1, total + 3):
        spec(cfg, n), camp(cfg, f"c{n}", "IMPLEMENTING", n)
    assert RV.build(cfg)["summary"]["slots"] == {"total": total, "busy": total + 2, "free": 0}


def test_the_slots_are_the_queues_count_without_gating(cfg):
    """SPEC-0724: the header and the add previews count with one function."""
    spec(cfg, 1), camp(cfg, "c1", "GATING", 1)
    spec(cfg, 2), camp(cfg, "c2", "IMPLEMENTING", 2)
    counts = Q.slot_counts(cfg)
    assert counts["busy"] == 1 and counts["total"] == Q.slots_for(cfg)
    assert RV.build(cfg)["summary"]["slots"] == counts


@pytest.mark.parametrize("state,section", [("IMPLEMENTING", "running"), ("PARKED", "parked"),
                                           ("QUEUED", "queued")])
def test_a_live_cycle_member_keeps_its_own_section(cfg, state, section):
    spec(cfg, 1, deps=(2,)), spec(cfg, 2, deps=(1,))
    camp(cfg, "c1", state, 1)
    doc = RV.build(cfg)
    rows = by_id(doc)
    assert sections(doc) == {section: [S(1)], "blocked": [S(2)]}
    assert rows[S(1)]["cycle"] == [S(2)] and rows[S(2)]["cycle"] == [S(1)]
    assert rows[S(1)]["also_needs"] == ([] if state == "QUEUED" else [S(2)])


def test_section_precedence(cfg):
    spec(cfg, 1, "draft"), camp(cfg, "c1", "ABANDONED", 1)
    spec(cfg, 2, "in-progress"), camp(cfg, "c2", "ABANDONED", 2)
    spec(cfg, 3, kind="epic"), camp(cfg, "c3", "ABANDONED", 3)
    spec(cfg, 4, kind="epic", deps=(900,))
    assert sections(RV.build(cfg)) == {"stopped": [S(1), S(2)], "blocked": [S(4)],
                                       "open_projects": [S(3)]}


def test_the_row_takes_the_newest_live_campaign_then_the_highest_id(cfg):
    spec(cfg, 1), spec(cfg, 2), spec(cfg, 3)
    camp(cfg, "c1-new", "IMPLEMENTING", 1, age=10), camp(cfg, "c1-old", "PARKED", 1, age=50)
    camp(cfg, "c2-a", "IMPLEMENTING", 2), camp(cfg, "c2-b", "PARKED", 2)
    camp(cfg, "c3-b", "ABANDONED", 3), camp(cfg, "c3-a", "MERGED", 3)
    rows = by_id(RV.build(cfg))
    assert [rows[S(n)]["campaign"] for n in (1, 2, 3)] == ["c1-new", "c2-b", "c3-b"]


def raw_spec(cfg, n, front):
    with open(f"{cfg['specs_dir']}/{n:04d}-s{n}.md", "w", encoding="utf-8") as f:
        f.write(f"---\n{front}\n---\n- [x] a\n")


def test_an_unreadable_spec_stays_listed_and_keeps_its_epic_open(cfg):
    spec(cfg, 1, kind="epic")
    raw_spec(cfg, 2, f'id: "{S(2)}"\nstatus: "done"\nparent: "{S(1)}"')       # full YAML
    raw_spec(cfg, 3, f"id: {S(3)}\ntitle: Fix: thing\nstatus: accepted\nparent: {S(1)}")
    raw_spec(cfg, 4, "title: [unclosed")                         # nothing to go by
    spec(cfg, 5, deps=(3,))
    doc = RV.build(cfg)
    rows = by_id(doc)
    assert sections(doc) == {"blocked": [S(3), S(4)], "open_projects": [S(1)]}
    assert rows[S(1)]["parts"] == {"finished": 1, "rejected": 0, "total": 2,
        "open_scope": 0, "closable": False}
    assert rows[S(3)]["note"] == "unreadable front matter" and rows[S(3)]["title"] == "Fix: thing"
    assert ids(rows[S(3)]["children"]) == [S(5)]


@pytest.mark.parametrize("state", ["PARKED", "QUEUED", "IMPLEMENTING"])
def test_invalid_yaml_under_a_live_campaign_does_not_fail_the_view(cfg, state):
    raw_spec(cfg, 1, f"id: {S(1)}\ntitle: Fix: thing\nstatus: accepted")
    camp(cfg, "c1", state, 1)
    assert by_id(RV.build(cfg))[S(1)]["campaign"] == "c1"


def test_a_merged_campaign_delivers_an_outbound_dependency(cfg):
    spec(cfg, 1, depends_on=["OTHR-0001"])
    assert sections(RV.build(cfg)) == {"blocked": [S(1)]}
    camp(cfg, "o", "MERGED", spec_id="OTHR-0001")
    assert sections(RV.build(cfg)) == {"can_start": [S(1)]}


def test_an_org_source_that_cannot_be_read_gives_no_idea_count(cfg, tmp_path):
    bad = tmp_path / "bad.org"
    bad.write_bytes(b"\xff\xfe")
    for extra in (str(bad), str(tmp_path / "gone")):
        doc = RV.build({**cfg, "org_files": [*cfg["org_files"], extra]})
        assert doc["summary"]["ideas"] is None
        assert RV.text_lines(doc)[-1].endswith("open ideas: unknown")
    assert RV.build({**cfg, "org_files": [str(tmp_path / "*.nothing")]})["summary"]["ideas"] == 0


def test_no_specs_directory_is_a_cli_error(cfg, monkeypatch):
    def none(_cfg):
        raise ValueError("cannot locate the internal specs directory")
    monkeypatch.setattr("nightwright.specs._specs_dir", none)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    r = CliRunner().invoke(cli, ["queue", "roadmap"])
    assert r.exit_code == 1 and "cannot locate the internal specs directory" in r.output


def test_one_build_loads_the_ideas_and_each_dependency_file_once(cfg, tmp_path, monkeypatch):
    (tmp_path / "ideas.org").write_text("#+TODO: IDEA INCUBATE SPECCED | DONE_IDEA\n"
                                        "* IDEA one\n:PROPERTIES:\n:ID: IDEA-1\n:END:\n"
                                        "* IDEA two\n:PROPERTIES:\n:ID: IDEA-2\n:END:\n")
    for n in (1, 2):
        camp(cfg, f"i{n}", "QUEUED", kind="idea", idea={"id": f"IDEA-{n}", "heading": "h"})
    spec(cfg, 1, "superseded", superseded_by=S(2)), spec(cfg, 2)
    spec(cfg, 3, deps=(1,)), spec(cfg, 4, deps=(1,))
    loads, reads = [], []
    real_load, real_read = ORG.load_tasks, Q._indexed_frontmatter
    monkeypatch.setattr(ORG, "load_tasks", lambda c: loads.append(1) or real_load(c))
    monkeypatch.setattr(Q, "_indexed_frontmatter",
                        lambda p, info: reads.append(str(p)) or real_read(p, info))
    rows = by_id(RV.build(cfg))
    assert rows["IDEA-1"]["blocked_by"] == [] and rows[S(3)]["also_needs"] == [S(1)]
    assert len(loads) == 1
    assert reads and len(reads) == len(set(reads))
    Q._ideas(cfg), Q._ideas(cfg)                                # outside a build: fresh each time
    assert len(loads) == 3


def test_view_keys_needs_frees_ids(cfg):
    spec(cfg, 1), spec(cfg, 2, deps=(1,)), spec(cfg, 3, deps=(1,)), spec(cfg, 4, deps=(2, 3))
    spec(cfg, 5, deps=(6,)), spec(cfg, 6, deps=(5,))
    camp(cfg, "c-one", "PARKED", spec_id="OTHR-0001", project="other")
    camp(cfg, "c-idea", "PARKED", kind="idea", idea={"id": "IDEA-7", "heading": "Seven"})
    camp(cfg, "c-two-a", "PARKED", spec_id="OTHR-0002", project="other")
    camp(cfg, "c-two-b", "PARKED", spec_id="OTHR-0002", project="other")
    rows = flat(RV.build(cfg))
    keys = [r["key"] for r in rows]
    assert len(keys) == len(set(keys))
    assert sorted(keys) == sorted([*(f"Meta-Tools/{S(n)}" for n in range(1, 7)), "other/OTHR-0001",
                                   "c-idea", "c-two-a", "c-two-b"])
    got = {r["id"]: r for r in rows}
    assert got[S(2)]["needs"] == [S(1)]                     # the nesting parent is included
    assert got[S(4)]["needs"] == [S(2), S(3)]
    assert got[S(5)]["needs"] == [S(6)] and got[S(6)]["needs"] == [S(5)]     # a cycle
    assert got[S(1)]["frees_ids"] == [S(2), S(3), S(4)]     # the diamond counts S(4) once
    assert all(len(r["frees_ids"]) == r["frees"] for r in rows)
    assert got["IDEA-7"]["needs"] == [] and got["IDEA-7"]["parent"] is None


@pytest.mark.parametrize("closed_plain", [True, False])
def test_the_parent_project(cfg, closed_plain):
    spec(cfg, 1, kind="epic")
    spec(cfg, 2, "done", kind="epic")
    if not closed_plain:                                    # only full YAML reads it
        raw_spec(cfg, 2, f'id: "{S(2)}"\ntitle: Spec 2\nstatus: "done"')
    spec(cfg, 3, parent=S(1)), spec(cfg, 4, parent=S(2)), spec(cfg, 5, parent=S(900))
    spec(cfg, 6)
    camp(cfg, "c", "PARKED", spec_id="OTHR-0001", project="other")
    got = {r["id"]: r["parent"] for r in flat(RV.build(cfg))}
    assert got[S(3)] == {"id": S(1), "title": "Spec 1"}
    assert got[S(4)] == {"id": S(2), "title": "Spec 2"}
    assert got[S(5)] == {"id": S(900), "title": None}
    assert got[S(6)] is None and got["OTHR-0001"] is None


def test_a_parent_that_cannot_be_read_has_no_title(cfg):
    raw_spec(cfg, 1, f"id: {S(1)}\ntitle: Fix: thing\nstatus: done")          # not YAML
    with open(f"{cfg['specs_dir']}/0002-s2.md", "w", encoding="utf-8") as f:   # filed as 0002
        f.write(f"---\nid: {S(7)}\nstatus: done\n---\n")
    spec(cfg, 3, parent=S(1)), spec(cfg, 4, parent=S(7))
    rows = by_id(RV.build(cfg))
    assert rows[S(3)]["parent"] == {"id": S(1), "title": None}
    assert rows[S(4)]["parent"] == {"id": S(7), "title": None}


# ---- the row's action (SPEC-0637) -------------------------------------------------------------

TICKED = "## Acceptance criteria\n- [x] done\n"


@pytest.fixture
def admit(monkeypatch):
    """`plan_add` admits every spec but those in `refuse`; records what it was asked."""
    asked, refuse = [], {}

    def plan_add(cfg, spec_id, **kw):
        asked.append(spec_id)
        if spec_id in refuse:
            raise refuse[spec_id]
        return {}

    monkeypatch.setattr(Q, "plan_add", plan_add)
    return asked, refuse


def actions(cfg):
    return {r["id"]: r["action"] for r in flat(RV.build(cfg))}


def test_add_is_offered_exactly_where_every_condition_holds(cfg, admit):
    asked, refuse = admit
    spec(cfg, 1)                                    # allowed
    spec(cfg, 2, "draft")
    spec(cfg, 3, "proposed")
    spec(cfg, 4, "in-progress")
    spec(cfg, 5, kind="epic")
    spec(cfg, 6, deps=(2,))
    spec(cfg, 7, deps=(8,))
    spec(cfg, 8, deps=(7,))
    for n, state in ((9, "QUEUED"), (10, "IMPLEMENTING"), (11, "PARKED"), (12, "MERGED"),
                     (13, "HANDED_OFF"), (14, "ABANDONED")):
        spec(cfg, n)
        camp(cfg, f"SPEC-{n:04d}-20261223-a0{n}", state, n)
    spec(cfg, 15)
    spec(cfg, 16)
    refuse[S(15)] = ValueError("no spec review")
    refuse[S(16)] = RuntimeError("boom")            # any error: not allowed, the build goes on
    spec(cfg, 17, body=TICKED)
    with open(f"{cfg['specs_dir']}/0018-bad.md", "w", encoding="utf-8") as f:
        f.write("---\nid: SPEC-0018\nstatus: accepted\ntitle: [\n---\n")
    loose = camp(cfg, "IDEA-7-20261223-b001", "PARKED")

    got = actions(cfg)
    assert {k for k, v in got.items() if v == {"kind": "add"}} == {S(1), S(14)}
    assert got[S(17)]["kind"] == "close"
    assert all(v is None for k, v in got.items() if k not in (S(1), S(14), S(17)))
    assert len(got) == 19                           # 18 specs and the loose campaign's row
    assert sorted(asked) == [S(1), S(14), S(15), S(16)]     # never for a row already excluded
    (row,) = [r for r in flat(RV.build(cfg)) if r["campaign"] == loose]
    assert row["spec_status"] is None and row["action"] is None
    rows = by_id(RV.build(cfg))
    assert RV.action_blocker(cfg, rows[S(15)], "add") == "no spec review"


def test_close_is_offered_on_ticked_specs_and_finished_epics(cfg, admit):
    spec(cfg, 1, body=TICKED)
    spec(cfg, 2, "draft", deps=(9,), body=TICKED)    # status and needs do not matter
    spec(cfg, 3, body="- [x] a\n- [ ] b\n")
    spec(cfg, 4, kind="epic")
    spec(cfg, 5, "done", parent=S(4))
    spec(cfg, 6, kind="epic", body=TICKED)
    spec(cfg, 7, "accepted", parent=S(6))
    spec(cfg, 8, kind="epic", body=TICKED)           # no child
    spec(cfg, 10, body=TICKED)
    camp(cfg, "SPEC-0010-20261223-a010", "IMPLEMENTING", 10)
    got = actions(cfg)
    close = {"kind": "close", "requested_at": None, "answer": None}
    assert [k for k, v in sorted(got.items()) if v == close] == [S(1), S(2), S(4)]
    assert got[S(6)] is None and got[S(8)] is None and got[S(10)] is None


def test_a_request_is_read_from_the_mailbox(cfg, admit, monkeypatch):
    spec(cfg, 1, body=TICKED)
    spec(cfg, 2, body=TICKED)
    spec(cfg, 3, body=TICKED)

    def ask(n, kind="request", frm="human", **kw):
        return MB.send(cfg, to="conductor", frm=frm, kind=kind,
                       text=f"Check and close {S(n)}: title", **kw)

    def reply(msg, text, kind="answer", frm="conductor"):
        return MB.send(cfg, to="human", frm=frm, kind=kind, re=msg["id"], text=text)

    ask(2, kind="info")                             # not a request
    first = ask(1)
    reply(first, "working on it", kind="info")      # another kind leaves it open
    reply(first, "not the conductor", frm="human")  # so does another sender's answer
    ask(2, frm="conductor")                         # not from the human
    ask(3, campaign=camp(cfg, "IDEA-8-20261223-c001", "MERGED"))    # about a campaign
    got = actions(cfg)
    assert got[S(1)] == {"kind": "close", "requested_at": first["ts"], "answer": None}
    untouched = {"kind": "close", "requested_at": None, "answer": None}
    assert got[S(2)] == untouched and got[S(3)] == untouched
    done = reply(first, "two  boxes\nare\tmissing " + "x" * 600)
    got = actions(cfg)[S(1)]
    assert got["requested_at"] is None and got["answer"]["at"] == done["ts"]
    assert got["answer"]["text"].startswith("two boxes are missing x")
    assert len(got["answer"]["text"]) == RV.ANSWER_MAX
    second = ask(1)                                 # only the newest request counts
    assert actions(cfg)[S(1)] == {"kind": "close", "requested_at": second["ts"], "answer": None}

    reads = []
    real = MB.read_inbox
    monkeypatch.setattr(MB, "read_inbox", lambda c, a, *k: reads.append(a) or real(c, a, *k))
    root = cfg["specs_dir"].removesuffix("/repo/docs/specs")

    def tree():
        return {str(p): p.read_bytes() for p in Path(root).rglob("*") if p.is_file()}

    before = tree()
    assert json.dumps(RV.build(cfg)) == json.dumps(RV.build(cfg))
    assert tree() == before
    assert sorted(reads) == ["conductor", "conductor", "human", "human"]    # once per build


# ---- SPEC-0638: the keys of the lanes page ---------------------------------------------------------

@pytest.mark.parametrize("title,short", [
    ("Lanes: more", "Lanes"), ("Lanes; more", "Lanes"), ("Lanes, more", "Lanes"),
    ("Lanes (more)", "Lanes"), ("Lanes [more]", "Lanes"), ("Lanes \u2014 more", "Lanes"),
    ("Lanes\u2013more", "Lanes"), ("Lanes - more", "Lanes"), ("Stat-dirty gates", "Stat-dirty gates"),
    (": odd", ": odd"),
])
def test_short_title_is_the_title_up_to_its_first_cut(cfg, title, short):
    spec(cfg, 1, title=title)
    camp(cfg, "c-loose", "PARKED", kind="merge", merge={"branch": "topic", "note": "Merge: topic"})
    rows = by_id(RV.build(cfg))
    assert rows[S(1)]["short_title"] == short and rows[S(1)]["title"] == title
    assert rows["merge:topic"]["short_title"] == RV._short_title(rows["merge:topic"]["title"])


def test_section_started_progress_and_an_explicit_short_title(cfg):
    spec(cfg, 1, kind="epic", title="Epic: long", short_title="Mine")
    for n, status in ((2, "done"), (3, "in-progress"), (4, "accepted"), (5, "superseded"),
                      (6, "rejected"), (7, "accepted"), (8, "accepted")):
        spec(cfg, n, status, parent=S(1), **({"deps": [3]} if n == 8 else {}))
    camp(cfg, "c-run", "IMPLEMENTING", 4)
    camp(cfg, "c-wait", "QUEUED", 7)
    doc = RV.build(cfg)
    rows = by_id(doc)
    assert rows[S(1)]["short_title"] == "Mine" and rows[S(1)]["section"] == "open_projects"
    assert {S(n): rows[S(n)]["started"] for n in (3, 4, 7, 8)} == {
        S(3): True, S(4): True, S(7): False, S(8): False}
    assert rows[S(8)]["section"] == "blocked" and S(8) not in sections(doc).get("blocked", [])  # nested
    for key, top in sections(doc).items():
        assert all(rows[i]["section"] == key for i in top)
    assert rows[S(1)]["progress"] == {"finished": 1, "started": 2, "not_started": 2, "total": 5,
                                      "rejected": 1}
    assert rows[S(1)]["parts"] == {"finished": 2, "rejected": 1, "total": 7,
        "open_scope": 0, "closable": False}
    assert all(rows[S(n)]["progress"] is None for n in (3, 4, 7, 8))


def test_an_epic_with_every_part_rejected_cannot_be_closed(cfg):
    spec(cfg, 1, kind="epic")
    spec(cfg, 2, "rejected", parent=S(1)), spec(cfg, 3, "rejected", parent=S(1))
    spec(cfg, 4, kind="epic")
    spec(cfg, 5, "superseded", parent=S(4)), spec(cfg, 6, "rejected", parent=S(4))
    doc = RV.build(cfg)
    rows = by_id(doc)
    assert sections(doc) == {"to_close": [S(4)], "open_projects": [S(1)]}
    assert rows[S(1)]["parts"] == {"finished": 0, "rejected": 2, "total": 2,
        "open_scope": 0, "closable": False}
    assert rows[S(1)]["progress"] == {"finished": 0, "started": 0, "not_started": 0, "total": 0,
                                      "rejected": 2}
    assert RV.action_blocker(cfg, rows[S(1)], "close") == f"every part of {S(1)} was rejected"
    assert rows[S(1)]["action"] is None
    assert RV.action_blocker(cfg, rows[S(4)], "close") is None
    assert rows[S(4)]["action"]["kind"] == "close"
    lines = RV.text_lines(doc)
    assert f"  {S(1)}  Spec 1  accepted  0/2 parts finished, 2 rejected" in lines
    assert f"  {S(4)}  Spec 4  accepted  1/2 parts finished, 1 rejected" in lines


def test_open_remainders_keep_an_epic_from_closing(cfg):
    # SPEC-0665: the follow-on spec is finished, found by `source_idea`, and not a child
    none = "## Split remainders\n\nNone.\n"
    spec(cfg, 1, kind="epic", body=none)
    spec(cfg, 2, "done", parent=S(1),
         body="## Split remainders\n\n- IDEA-7 — Unit — the unit\n")
    spec(cfg, 3, "done", source_idea="IDEA-7",
         body="## Split remainders\n\n- Docs — the docs\n- SPEC-0004 — Page\n")
    spec(cfg, 4, "superseded", superseded_by=S(5), body=none)
    spec(cfg, 5, "done", supersedes=[S(4)], body=none)
    rows = by_id(RV.build(cfg))
    assert rows[S(1)]["parts"] == {"finished": 1, "rejected": 0, "total": 1, "open_scope": 1,
                                   "closable": False}
    specs_dir = Path(cfg["specs_dir"])
    linted = open_remainders(S(1), read_spec_map(specs_dir.glob("[0-9]*.md")))
    assert linted == [(S(3), "- Docs — the docs")]
    assert RV.action_blocker(cfg, rows[S(1)], "close") == f"{S(1)} has 1 open remainders"
    assert rows[S(1)]["action"] is None and rows[S(1)]["section"] == "open_projects"
    spec(cfg, 3, "done", source_idea="IDEA-7", body=none)
    rows = by_id(RV.build(cfg))
    assert rows[S(1)]["parts"]["open_scope"] == 0 and rows[S(1)]["parts"]["closable"]
    assert RV.action_blocker(cfg, rows[S(1)], "close") is None


def test_unbuilt_ideas_keep_an_epic_from_closing(cfg):
    """SPEC-0737"""
    def ideas(*rows):
        with open(cfg["org_ideas_file"], "w", encoding="utf-8") as f:
            f.write("#+TODO: IDEA INCUBATE SPECCED | DONE_IDEA\n")
            for n, state, heading, props in rows:
                drawer = "".join(f":{k}: {v}\n" for k, v in {"ID": f"IDEA-{n}", **props}.items())
                f.write(f"* {state} {heading}\n:PROPERTIES:\n{drawer}:END:\n")

    def epic():
        return by_id(RV.build(cfg))[S(1)]

    spec(cfg, 1, kind="epic", body="## Breakdown / sub-specs\n\n- [ ] Page (existing IDEA-7)\n")
    spec(cfg, 2, "done", parent=S(1))
    mine = {"EPIC": S(1)}
    ideas((7, "IDEA", "by the Breakdown", {}), (8, "INCUBATE", "by its epic", mine),
          (9, "IDEA", "leftovers, retitled by hand", {**mine, "ORIGIN": "review-leftover C-1"}),
          (10, "SPECCED", "built", {**mine, "SPEC": S(2)}), (11, "IDEA", "another", {"EPIC": S(5)}))
    row = epic()
    assert row["parts"]["open_ideas"] == ["IDEA-7", "IDEA-8"] and not row["parts"]["closable"]
    assert row["section"] == "open_projects" and row["action"] is None
    assert RV.action_blocker(cfg, row, "close") \
        == f"{S(1)} has ideas that are not built: IDEA-7, IDEA-8"
    follow = (9, "IDEA", "nwfug:C-1 x", {**mine, "ORIGIN": "review-leftover C-1"})
    ideas((7, "DONE_IDEA", "by the Breakdown", {}), follow)
    row = epic()
    assert row["parts"]["closable"] and "open_ideas" not in row["parts"]
    assert row["section"] == "to_close" and row["action"]["kind"] == "close"
    # SPEC-0857: a title marker without `:ORIGIN:` is an ordinary idea
    ideas((7, "DONE_IDEA", "by the Breakdown", {}), follow, (12, "IDEA", "nwfug:C-2 x", mine))
    assert epic()["parts"]["open_ideas"] == ["IDEA-12"]


@pytest.mark.parametrize("link", ["supersedes", "superseded_by"])
def test_open_scope_follows_a_finished_specs_successor_link(cfg, link):
    # SPEC-0665: only one side names the link, and both specs are finished and no child of the epic
    none = "## Split remainders\n\nNone.\n"
    spec(cfg, 1, kind="epic", body=none)
    spec(cfg, 2, "done", parent=S(1), body="## Split remainders\n\n- SPEC-0003 — Old\n")
    spec(cfg, 3, "superseded", body=none,
         **({"superseded_by": S(4)} if link == "superseded_by" else {}))
    # plain lines with an inline list: the form `_closed_fields` reads without full YAML
    extra = f"supersedes: [{S(3)}]\n" if link == "supersedes" else ""
    Path(cfg["specs_dir"], "0004-s4.md").write_text(
        f"---\nid: {S(4)}\nstatus: done\n{extra}---\n## Split remainders\n\n- Left — x\n")
    specs_dir = Path(cfg["specs_dir"])
    linted = open_remainders(S(1), read_spec_map(specs_dir.glob("[0-9]*.md")))
    assert linted == [(S(4), "- Left — x")]
    parts = by_id(RV.build(cfg))[S(1)]["parts"]
    assert parts["open_scope"] == len(linted) and not parts["closable"]


# ---- one row for an add (SPEC-0735) -----------------------------------------------------------

def add_answer(cfg, row):
    """What the dashboard's routes answer for an add: `row_blocker`, then `plan_add`."""
    why = RV.row_blocker(row, "add")
    if why is None:
        try:
            Q.plan_add(cfg, row["id"])
        except (Exception, SystemExit) as e:    # noqa: BLE001
            why = str(e) or type(e).__name__
    return why


def one_row_world(cfg):
    spec(cfg, 0)                                                    # the meta-spec, never listed
    spec(cfg, 1)                                                    # can start
    spec(cfg, 2, "draft")
    spec(cfg, 3, kind="epic")
    spec(cfg, 4, deps=(2,))                                         # unmet dependency
    spec(cfg, 5, "done"), spec(cfg, 6, deps=(5,))                   # met dependency
    spec(cfg, 7, "superseded", superseded_by=S(9))
    spec(cfg, 8, deps=(7,)), spec(cfg, 9)                           # its replacement is pending
    spec(cfg, 10, deps=(11,)), spec(cfg, 11, deps=(10,))            # a cycle
    spec(cfg, 12), camp(cfg, "c-live", "IMPLEMENTING", 12)
    spec(cfg, 13), camp(cfg, "c-merged", "MERGED", 13)
    spec(cfg, 14, source_idea="IDEA-14")                            # one spec claims the idea
    camp(cfg, "c-idea", "QUEUED", kind="idea", idea={"id": "IDEA-14", "heading": "h"})
    spec(cfg, 15, source_idea="IDEA-15"), spec(cfg, 16, source_idea="IDEA-15")     # two claim it
    camp(cfg, "c-shared", "PARKED", kind="idea", idea={"id": "IDEA-15", "heading": "h"})
    raw_spec(cfg, 17, f"id: {S(17)}\ntitle: Fix: thing\nstatus: accepted")
    spec(cfg, 18, body=TICKED)
    spec(cfg, 19)                                                   # no review
    spec(cfg, 20, "rejected")
    spec(cfg, 21, source_idea="IDEA-21")
    camp(cfg, "c-idea-old", "ABANDONED", kind="idea", idea={"id": "IDEA-21", "heading": "h"})
    spec(cfg, 22, deps=(900,))                                      # no such dependency
    spec(cfg, 23, "done", source_idea="IDEA-23")                    # a finished spec's claim
    spec(cfg, 24, source_idea="IDEA-23")                            # does not count
    camp(cfg, "c-idea-done", "QUEUED", kind="idea", idea={"id": "IDEA-23", "heading": "h"})


def test_the_one_row_reader_answers_an_add_as_the_build_does(cfg, admit):
    _, refuse = admit
    one_row_world(cfg)
    refuse[S(19)] = ValueError("no spec review")
    built = {r["id"]: r for r in flat(RV.build(cfg)) if r["spec_status"] is not None}
    assert sorted(built) == [S(n) for n in range(1, 25) if n not in (5, 7, 20, 23)]
    answers = {}
    for sid, full in built.items():
        row = RV.add_row(cfg, sid)
        answers[sid] = add_answer(cfg, row)
        assert answers[sid] == RV.action_blocker(cfg, full, "add"), sid
        for key in ("id", "spec_status", "project", "note", "state", "campaign", "kind",
                    "title", "ticked_not_closed"):
            assert row[key] == full[key], (sid, key)
        if not row["state"] or row["state"] in store.TERMINAL_STATES:
            assert row["needs"] == full["needs"], sid
    assert {sid for sid, why in answers.items() if why is None} == \
        {S(1), S(6), S(9), S(15), S(16), S(21)}
    assert "live campaign c-idea " in answers[S(14)] and "cycle" not in answers[S(10)]
    assert "live campaign c-idea-done " in answers[S(24)]
    for sid in (S(0), S(5), S(20), S(999), "IDEA-14"):
        assert RV.add_row(cfg, sid) is None, sid


def test_the_one_row_reader_reads_only_what_it_needs(cfg, admit, monkeypatch):
    one_row_world(cfg)
    contract = Path(cfg["specs_dir"], "0001-s1.contract.md")
    contract.write_text(f"---\nid: {S(1)}\nstatus: done\n---\n")
    read, real = [], RV._read_spec
    monkeypatch.setattr(RV, "_read_spec", lambda p: (read.append(p.name), real(p))[1])

    def never(*a, **k):
        raise AssertionError("not for one row")

    monkeypatch.setattr(RV, "_read_specs", never)
    monkeypatch.setattr(Q, "backlog_view", never)
    for n, files in ((1, ["0001-s1.md"]), (6, ["0006-s6.md", "0005-s5.md"]),
                     (12, ["0012-s12.md"])):
        read.clear()
        assert RV.add_row(cfg, S(n))
        assert read == files, n


def test_the_one_row_reader_needs_a_specs_directory(cfg, monkeypatch):
    def none(_cfg):
        raise ValueError("cannot locate the internal specs directory")

    monkeypatch.setattr("nightwright.specs._specs_dir", none)
    with pytest.raises(ValueError, match="internal specs directory"):
        RV.add_row(cfg, S(1))


def test_a_parent_in_another_project_has_its_project_and_title(cfg, tmp_path):
    """SPEC-0807: a listed spec under another project's epic, and another project's campaign
    under an epic here."""
    other = tmp_path / "other"
    (other / "docs" / "specs").mkdir(parents=True)
    cfg["outbox_targets"] = {"other": {"repo_path": str(other)}}
    theirs = {**cfg, "specs_dir": str(other / "docs" / "specs")}
    spec(theirs, 7, kind="epic")
    spec(theirs, 8, parent=f"Meta-Tools/{S(1)}")
    spec(cfg, 1, kind="epic")
    spec(cfg, 3, parent=f"other/{S(7)}")
    spec(cfg, 4, parent=f"other/{S(900)}")
    camp(cfg, "c", "PARKED", spec_id=S(8), project="other",
         repo={"root": str(other), "base": "main", "branch": "nw/c"},
         spec={"rel_path": "docs/specs/0008-s8.md"})
    got = {r["id"]: r["parent"] for r in flat(RV.build(cfg))}
    assert got[S(3)] == {"id": S(7), "title": "Spec 7", "project": "other"}
    assert got[S(4)] == {"id": S(900), "title": None, "project": "other"}
    assert [p for k, p in got.items() if k not in (S(1), S(3), S(4))] == [
        {"id": S(1), "title": "Spec 1", "project": "Meta-Tools"}]


# ---- children and ideas of other repos (SPEC-0819) ---------------------------------------------

def board(cfg, tmp_path, **more):
    """Register `boardwright` (and `more` names at their paths); returns its config for `spec`."""
    directory = tmp_path / "boardwright" / "docs" / "specs"
    directory.mkdir(parents=True, exist_ok=True)
    cfg["outbox_targets"] = {name: {"repo_path": str(path)} for name, path in
                             {"boardwright": tmp_path / "boardwright", **more}.items()}
    return {"specs_dir": str(directory)}


FAR = f"Meta-Tools/{S(1)}"


def test_other_repo_children_count_in_tally_progress_and_scope(cfg, tmp_path):
    far = board(cfg, tmp_path)
    spec(cfg, 1, kind="epic")
    spec(cfg, 2, "done", parent=S(1))
    for n, status in ((2, "done"), (3, "in-progress"), (4, "accepted"), (5, "accepted"),
                      (6, "rejected")):
        spec(far, n, status, parent=FAR)
    camp(cfg, "SPEC-0004-far", "IMPLEMENTING", 4, project="boardwright")
    row = by_id(RV.build(cfg))[S(1)]
    assert row["parts"] == {"finished": 2, "rejected": 1, "total": 6, "open_scope": 0,
                            "closable": False}
    assert row["progress"] == {"finished": 2, "started": 2, "not_started": 1, "total": 5,
                               "rejected": 1}


@pytest.mark.parametrize("status, body, open_scope, closable", [
    ("done", "", 0, True),
    ("done", "## Split remainders\n\n- Later — the rest\n", 1, False),
    ("accepted", "", 0, False),
])
def test_other_repo_children_decide_closable(cfg, tmp_path, status, body, open_scope, closable):
    far = board(cfg, tmp_path)
    spec(cfg, 1, kind="epic")
    spec(far, 2, status, parent=FAR, body=body)
    row = by_id(RV.build(cfg))[S(1)]
    assert row["parts"]["total"] == 1
    assert row["parts"]["open_scope"] == open_scope and row["parts"]["closable"] is closable
    assert row["section"] == ("to_close" if closable else "open_projects")


def test_other_repos_are_read_only_for_an_epic(cfg, tmp_path, monkeypatch):
    spec(cfg, 1)

    def load(*_):
        raise AssertionError("other repos read")

    monkeypatch.setattr(RV.OtherRepos, "load", load)
    assert S(1) in by_id(RV.build(cfg))


def _open_ideas_of(cfg, *rows):
    with open(cfg["org_ideas_file"], "w", encoding="utf-8") as f:
        f.write("#+TODO: IDEA INCUBATE SPECCED | DONE_IDEA\n")
        for n, props in rows:
            drawer = "".join(f":{k}: {v}\n" for k, v in {
                "ID": f"IDEA-{n}", "CREATED": "[2026-12-01 Tue 10:00]", "EPIC": S(1),
                **props}.items())
            f.write(f"* SPECCED idea {n}\n:PROPERTIES:\n{drawer}:END:\n")
    return by_id(RV.build(cfg))[S(1)]["parts"].get("open_ideas", [])


def test_an_ideas_spec_is_looked_up_in_its_own_project(cfg, tmp_path):
    far = board(cfg, tmp_path, twin=cfg["specs_dir"].removesuffix("/docs/specs"))
    spec(cfg, 1, kind="epic")
    spec(cfg, 2, "done", parent=S(1))
    spec(cfg, 3, "accepted")
    spec(cfg, 4, "done", source_idea="IDEA-12", created="2026-12-20")
    spec(far, 2, "accepted")
    spec(far, 3, "done")
    spec(far, 4, "accepted")
    theirs = {"PROJECT": "boardwright"}
    assert _open_ideas_of(
        cfg,
        (7, {**theirs, "SPEC": S(2)}),            # open there, done here
        (8, {**theirs, "SPEC": S(3)}),            # done there, open here
        (9, {"SPEC": S(2)}),                      # internal: done here
        (10, {"SPEC": S(3)}),                     # internal: open here
        (12, {**theirs, "SPEC": S(4)}),           # claimed by the internal spec
        (13, {"PROJECT": "twin", "SPEC": S(2)}),  # another name of the internal specs
    ) == ["IDEA-7", "IDEA-10"]


def test_an_idea_in_an_unreadable_project_stays_unfinished(cfg, tmp_path):
    board(cfg, tmp_path, gone=tmp_path / "nowhere")
    spec(cfg, 1, kind="epic")
    spec(cfg, 2, "done", parent=S(1))
    assert _open_ideas_of(cfg, (7, {"PROJECT": "gone", "SPEC": S(2)})) == ["IDEA-7"]
    row = by_id(RV.build(cfg))[S(1)]
    assert not row["parts"]["closable"] and row["section"] == "open_projects"
