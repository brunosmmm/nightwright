"""SPEC-0715: the ideas documents (list, detail, search), their cache and their routes."""
import gzip
import datetime as dt
import hashlib
import http.client
import json
import multiprocessing
import os
import pickle
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
import waits

from nightwright import idea_desk as D
from nightwright import ideas_board as B
from nightwright import org as ORG
from nightwright import report as R
from nightwright.agentic import attachments as ATT
from nightwright.agentic import store
from nightwright.agentic.dashboard import ideas as I
from nightwright.agentic.dashboard import ideas_build as IB
from nightwright.agentic.dashboard import server as DS
from nightwright.agentic.dashboard import snapshot as SNAP
from nightwright.rules import resolve_research_context

pytestmark = pytest.mark.integration

SUMMARY = ('<script>alert("x")</script> <b>bold</b> [[https://example.org/][a link]] '
           "needle & more")
ROW_KEYS = {"id", "title", "project", "epic", "state", "kind", "tags", "priority", "bucket",
            "spec", "rollup", "open_questions", "clock_open", "created", "updated", "after",
            "runs", "explored", "waiting_on", "epic_project", "origin", "care"}


def _idea(state, iid, title, *, project="Meta-Tools", props="", body="", day=1):
    project_line = f"  :PROJECT: {project}\n" if project else ""
    ident = f"  :ID: {iid}\n" if iid else ""
    return (f"* {state} {title}\n  :PROPERTIES:\n{ident}{project_line}{props}"
            f"  :CREATED: [2026-11-0{day} 10:00]\n  :UPDATED: [2026-11-0{day} 11:00]\n"
            f"  :END:\n{body}")


def _spec(directory, name, sid, status, extra=""):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(
        f'---\nid: {sid}\ntitle: "title of {sid}"\nstatus: {status}\nowner: b\n'
        f"created: 2026-11-20\nupdated: 2026-11-21\n{extra}---\n\n## Context\n\nx\n")


def _cfg(tmp_path):
    org, specs, data = tmp_path / "org", tmp_path / "specs", tmp_path / "data"
    for d in (org, specs, data):
        d.mkdir()
    cfg = {
        "org_files": [str(org)],
        "org_todo_keywords": ["TODO", "|", "DONE"],
        "org_idea_keywords": ["IDEA", "INCUBATE", "SPECCED", "|", "PROMOTED", "EXPORTED",
                              "SHIPPED", "DROPPED", "RESEARCHED"],
        "org_question_keywords": ["OPEN", "|", "RESOLVED"],
        "timezone": "America/New_York",
        "_tz": ZoneInfo("America/New_York"),
        "data_dir": str(data),
        "org_capture_file": str(org / "inbox.org"),
        "org_ideas_file": str(org / "ideas.org"),
        "specs_dir": str(specs),
        "develops_nw": True,                    # SPEC-0861: nw's own project is listed
        "config_dir": str(tmp_path / "config"),
        "outbox_targets": {"jerome": {"repo_path": str(tmp_path / "jerome-repo")}},
    }
    (tmp_path / "jerome-repo").mkdir()
    _spec(specs, "0001-epic.md", "SPEC-0001", "accepted", "kind: epic\n")
    _spec(specs, "0002-child.md", "SPEC-0002", "done", "parent: SPEC-0001\n")
    _spec(specs, "0003-other.md", "SPEC-0003", "accepted", "kind: epic\n")
    _spec(specs, "0004-two.md", "SPEC-0004", "in-progress",
          "parent: SPEC-0001\ndepends_on: [SPEC-0002]\n")
    _spec(specs, "0005-old.md", "SPEC-0005", "superseded", "superseded_by: SPEC-0002\n")
    _spec(data / "outbox" / "jerome", "JEROME-0001-x.md", "JEROME-0001", "accepted")
    log = "".join(f"*** [2026-11-05 Thu 10:{n:02d}]\nentry {n} {'long ' * 40}\n"
                  for n in range(59, -1, -1))
    body = (f"** Summary\n{SUMMARY}\n** Open questions\n*** OPEN [#A] why needle?\n"
            f"because of this\n*** RESOLVED how?\n** Log\n{log}")
    work = (":LOGBOOK:\nCLOCK: [2026-11-05 Thu 12:00]\n"
            "CLOCK: [2026-11-05 Thu 09:00]--[2026-11-05 Thu 11:00] =>  2:00\n:END:\n"
            "** Ext Meta-Tools\n   :PROPERTIES:\n   :TICKET: T-7\n   :END:\n")
    worked = ("  :AFTER: IDEA-002\n  :KIND: bug\n  :WORKSTREAM: web\n  :HANDED_OFF: PR-9\n"
              "  :EXPLORED: 2\n  :EXPLORED_AT: [2026-11-04 Wed 10:00]\n")
    closed = ("  :AFTER: none\n  :FOLDED_INTO: IDEA-001\n  :SUPERSEDED_BY: IDEA-002\n"
              "  :CLOSE_REASON: not worth it\n")
    (org / "ideas.org").write_text(
        "#+TODO: IDEA INCUBATE SPECCED | PROMOTED EXPORTED SHIPPED DROPPED RESEARCHED\n\n"
        + _idea("SPECCED", "IDEA-001", "the epic", props="  :SPEC: SPEC-0001\n", body=body)
        + _idea("PROMOTED", "IDEA-002", "the child", props="  :SPEC: SPEC-0002\n", day=2)
        + _idea("IDEA", "IDEA-003", "[#B] a loose needle :ui:web:", props=worked, body=work,
                day=3)
        + _idea("EXPORTED", "IDEA-004", "handed over", project="jerome",
                props="  :SPEC: JEROME-0001\n  :AFTER: IDEA-003\n", day=4)
        + _idea("DROPPED", "IDEA-005", "a dead one", project="jerome", props=closed, day=5)
        + _idea("SPECCED", "IDEA-006", "two epics",
                props="  :SPEC: SPEC-0004\n  :EPIC: SPEC-0003\n", day=6)
        + _idea("IDEA", "IDEA-007", "no epic", project="", props="  :EPIC: none\n", day=7)
        + _idea("IDEA", "", "nobody can address this needle", day=8)
        + _idea("PROMOTED", "IDEA-008", "replaced spec", props="  :SPEC: SPEC-0005\n", day=9))
    run = store.campaigns_dir(cfg) / "IDEA-001-20261105-aaaa"
    run.mkdir(parents=True)
    (run / "state.json").write_text(json.dumps({
        "id": run.name, "state": "MERGED", "idea": {"id": "IDEA-001"}, "project": "Meta-Tools",
        "created_at": "2026-11-05T10:00:00Z", "updated_at": "2026-11-05T12:00:00Z"}))
    return cfg


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _cache(cfg, **kw):
    kw.setdefault("builder", IB.write)
    kw.setdefault("refresh_s", 5)
    return I.IdeasCache(cfg, **kw)


def _join_build(cache):
    """Wait for the cache's running build, if any; fail when it outlives the bound."""
    thread = cache._thread
    if thread is not None:
        waits.join(thread)


def _built(cfg):
    doc = IB.build(cfg)
    return doc, {row["id"]: row for row in doc["list"]["ideas"]}


def _run(cfg, name, idea, state, created, **extra):
    run = store.campaigns_dir(cfg) / name
    run.mkdir(parents=True)
    (run / "state.json").write_text(json.dumps({
        "id": name, "state": state, "idea": {"id": idea}, "project": "Meta-Tools",
        "created_at": created, "updated_at": created, **extra}))


def test_page_facts_in_the_list(tmp_path):
    """SPEC-0780: spec titles, project slots, explored, the awaited idea and why a run stopped."""
    cfg = _cfg(tmp_path)
    _run(cfg, "IDEA-003-20261106-bbbb", "IDEA-003", "PARKED", "2026-11-06T10:00:00Z",
         park={"reason": "cost_cap", "resume_to": "IMPLEMENTING"})
    _run(cfg, "IDEA-004-20261106-cccc", "IDEA-004", "WAITING", "2026-11-06T10:00:00Z",
         waiting={"resume_to": "SPEC_WRITING", "reason": "x"}, park={"reason": "stale"})
    doc, rows = _built(cfg)
    listing = doc["list"]
    assert listing["specs"]["SPEC-0001"] == {
        "title": "title of SPEC-0001", "status": "accepted", "kind": "epic"}
    assert listing["specs"]["JEROME-0001"]["status"] == "accepted"
    assert set(listing["project_slots"]) == {"Meta-Tools", "jerome"}
    assert all(1 <= n <= 8 for n in listing["project_slots"].values())
    assert rows["IDEA-003"]["explored"] == 2 and rows["IDEA-001"]["explored"] == 0
    assert doc["details"]["IDEA-003"]["explored"] == 2
    assert rows["IDEA-004"]["waiting_on"] == "IDEA-003"             # IDEA-003 is not built
    assert rows["IDEA-003"]["waiting_on"] == rows["IDEA-007"]["waiting_on"] == "none"
    run = rows["IDEA-003"]["runs"][0]
    assert (run["reason"], run["resume_to"]) == ("cost_cap", "IMPLEMENTING")
    run = rows["IDEA-004"]["runs"][0]
    assert (run["reason"], run["resume_to"]) == ("none", "SPEC_WRITING")


def test_page_facts_without_colors_or_a_known_prerequisite(tmp_path, monkeypatch):
    """SPEC-0780: project colors never fail a build, and only an unmet prerequisite is awaited."""
    def broken(*a, **kw):
        raise OSError("no colors")

    monkeypatch.setattr(IB.project_colors, "slots", broken)
    cfg = _cfg(tmp_path)
    _run(cfg, "IDEA-003-20261106-bbbb", "IDEA-003", "PARKED", "2026-11-06T10:00:00Z", park="odd")
    doc, rows = _built(cfg)
    assert doc["list"]["project_slots"] == {}
    run = rows["IDEA-003"]["runs"][0]
    assert (run["reason"], run["resume_to"]) == ("none", "none")
    wait = [{"ref": "IDEA-001", "met": True}, {"ref": "IDEA-002", "met": "unknown"},
            {"ref": "IDEA-009", "met": False}]
    assert IB._waiting_on(wait) == "IDEA-009"
    assert [IB._waiting_on(p) for p in (wait[:2], [], "none", "unknown")] == ["none"] * 4


@pytest.mark.parametrize("key", [B.ALL, "jerome"])
def test_rows_are_in_the_terminals_order(tmp_path, key):
    cfg = _cfg(tmp_path)
    doc, _ = _built(cfg)
    want = B.load_board(cfg).buckets(key, show_dropped=True)
    for bucket, items in want:
        got = [r["id"] for r in doc["list"]["ideas"]
               if r["bucket"] == bucket and (key == B.ALL or r["project"] == key)]
        assert got == [i.id for i in items if (i.task.properties or {}).get("ID")], bucket


def test_search_ids_is_every_match_in_the_plain_order(tmp_path):
    cfg = _cfg(tmp_path)
    view = I.View(IB.build(cfg), error=None, restored=False)
    plain = [h["id"] for h in json.loads(view.search("needle", 200)[1])["hits"]]
    got = json.loads(view.search_ids("needle")[1])
    assert (got["query"], got["ids"], got["total"]) == ("needle", plain, len(plain))
    # an id, a spec number (with a word only in the Log) and a superseding spec are found
    assert json.loads(view.search_ids("IDEA-007")[1])["ids"] == ["IDEA-007"]
    assert "IDEA-003" not in json.loads(view.search_ids("SPEC-0001")[1])["ids"]
    assert json.loads(view.search_ids("spec-0001 entry")[1])["ids"] == ["IDEA-001"]
    assert "IDEA-008" in json.loads(view.search_ids("SPEC-0002")[1])["ids"]
    assert json.loads(view.search("spec-0001 entry", 50)[1])["total"] == 0
    assert json.loads(view.search_ids("")[1])["ids"] == []


# --- documents --------------------------------------------------------------------------------

def test_terminal_and_detail_agree_for_every_bucket(tmp_path):
    cfg = _cfg(tmp_path)
    doc, rows = _built(cfg)
    board = B.load_board(cfg)
    assert {i.bucket for i in board.items} == set(B.BUCKET_ORDER)
    for iid, got in doc["details"].items():
        item = board.by_id[iid]
        term = D.load_detail(cfg, item.task)
        assert (got["title"], got["state"], got["bucket"]) == (
            term.heading, term.state, item.bucket)
        assert got["summary"] == (term.summary or "none")
        assert got["log"] == term.log
        assert got["next"] == (term.next_hint or "none")
        assert (got["clocked_hours"], got["clock_open"]) == (term.clocked_hours, term.clock_open)
        for key, shown in (("open_questions", term.open_questions),
                           ("resolved_questions", term.resolved_questions)):
            assert [(f"[#{q['priority']}] " if q["priority"] != "none" else "") + q["text"]
                    for q in got[key]] == shown
        if item.link is None:
            assert got["spec"] == item.spec_text
        else:
            assert (got["spec"]["id"], got["spec"]["status"]) == (item.link.id, item.link.status)
            assert got["spec"]["title"] == f"title of {item.link.via or item.link.id}"
        assert [(r["id"], r["state"], r["day"]) for r in got["runs"]] == [
            (r.id, r.state, r.day) for r in board.campaigns_for(iid)]
        # SPEC-0790: the reader's Built date, spec rows and roll-up
        assert got["built_at"] == (item.built_at.isoformat() if item.built_at else "none")
        assert got["rollup"] == ({"built": item.rollup[0], "total": item.rollup[1]}
                                 if item.rollup else "none")
        if item.link is not None:
            info = item.link.info
            assert (got["spec"]["outbound"], got["spec"]["exported"]) == (
                bool(info.outbound), bool(info.exported))
    built, still_open = doc["details"]["IDEA-002"], doc["details"]["IDEA-003"]
    assert built["bucket"] == "built" and built["built_at"].startswith("2026-11-21")
    assert dt.datetime.fromisoformat(built["built_at"])
    assert still_open["bucket"] != "built" and still_open["built_at"] == "none"
    assert "built_at" not in doc["list"]["ideas"][0]
    assert doc["details"]["IDEA-001"]["runs"] == [
        {"id": "IDEA-001-20261105-aaaa", "state": "MERGED", "day": "2026-11-05",
         "reason": "none", "resume_to": "none"}]
    assert doc["details"]["IDEA-001"]["open_questions"][0]["rationale"] == "because of this"
    assert doc["details"]["IDEA-001"]["spec"]["outbound"] is False
    assert doc["details"]["IDEA-004"]["spec"]["outbound"] is True


def _meta(got):
    """The terminal's meta lines, rebuilt from a detail document."""
    meta = [f"kind {got['kind']}"]
    if got["project"] != "(no project)":
        meta.append(got["project"])
    if isinstance(got["spec"], dict):
        meta.append(got["spec"]["id"])
    if got["workstream"] != "none":
        meta.append(f"workstream {got['workstream']}")
    if got["priority"] != "none":
        meta.append(f"priority {got['priority']}")
    if got["explored"]:
        meta.append(f"explored {got['explored']}× (latest {got['explored_at']})")
    for label, key in (("→ folded into ", "folded_into"), ("→ superseded by ", "superseded_by"),
                       ("close reason: ", "close_reason")):
        if got[key] != "none":
            meta.append(label + got[key])
    research = got["research"]
    meta.append(f"research {research['root']} ({research['source']})"
                if research["root"] != "none" else f"research (none) — {research['note']}")
    return meta


def test_detail_properties_agree_with_the_terminal(tmp_path):
    cfg = _cfg(tmp_path)
    doc, _ = _built(cfg)
    board = B.load_board(cfg)
    details = doc["details"]
    for iid, got in details.items():
        item = board.by_id[iid]
        assert _meta(got) == D.load_detail(cfg, item.task).meta, iid
        assert got["project"] == (item.row.project or "(no project)")
        assert got["priority"] == (item.row.priority or "none")
        assert got["kind"] == item.row.kind
        assert got["rollup"] == ({"built": item.rollup[0], "total": item.rollup[1]}
                                 if item.rollup else "none")
        if item.link is not None:
            assert got["spec"]["via"] == (item.link.via or "none")
        want = resolve_research_context(cfg, item.row.project or None)
        assert got["research"] == {k: v or "none" for k, v in want.items()}

    worked, closed = details["IDEA-003"], details["IDEA-005"]
    assert (worked["priority"], worked["kind"], worked["tags"]) == ("B", "bug", ["ui", "web"])
    assert (worked["workstream"], worked["handed_off"]) == ("web", "PR-9")
    assert (worked["explored"], worked["explored_at"]) == (2, "[2026-11-04 Wed 10:00]")
    assert (worked["clock_open"], worked["clocked_hours"]) == (True, 2.0)
    assert worked["extensions"] == {"Meta-Tools": {"TICKET": "T-7"}}
    assert (closed["folded_into"], closed["superseded_by"], closed["close_reason"]) == (
        "IDEA-001", "IDEA-002", "not worth it")
    assert closed["extensions"] == [] and closed["handed_off"] == "none"
    assert closed["research"]["source"] == "outbox_targets"
    assert details["IDEA-001"]["rollup"] == {"built": 1, "total": 2}
    assert details["IDEA-008"]["spec"]["via"] == "SPEC-0002"


def test_list_has_one_row_per_idea_with_counts_and_no_body(tmp_path):
    cfg = _cfg(tmp_path)
    doc, rows = _built(cfg)
    listing = doc["list"]
    assert sorted(rows) == [f"IDEA-00{n}" for n in range(1, 9)]
    assert listing["unaddressable"] == 1
    for row in rows.values():
        assert set(row) == ROW_KEYS and "" not in row.values()
        assert len(json.dumps(row)) < 1024
    assert rows["IDEA-007"]["project"] == "(no project)"
    assert rows["IDEA-007"]["spec"] == "no spec yet"
    assert rows["IDEA-001"]["open_questions"] == 1
    board = B.load_board(cfg)
    projects = {p["key"]: p for p in listing["projects"]}
    assert set(projects) == {"all", "jerome", "Meta-Tools", "none"}
    assert projects["all"]["sentinel"] and not projects["jerome"]["sentinel"]
    total = board.scoreboard[-1]
    assert (projects["all"]["open"], projects["all"]["new_recent"]) == (
        board.rail[0].open, total.new_recent)
    assert [(a["kind"], a["text"]) for a in listing["activity"]] == [
        (a.kind, a.text) for a in board.activity]
    text = json.dumps(listing)
    assert "alert" not in text and "entry 59" not in text and "why needle" not in text


def test_list_rows_say_where_an_idea_came_from(tmp_path):
    """SPEC-0864: the stored `:ORIGIN:`, `"none"` without one, whatever the title says."""
    cfg = _cfg(tmp_path)
    check = "postmerge-check IDEA-001-20261105-aaaa AC1"
    with open(cfg["org_ideas_file"], "a") as f:
        f.write(_idea("IDEA", "IDEA-009", "a check", props=f"  :ORIGIN: {check}\n")
                + _idea("IDEA", "IDEA-010", "nwfu:0123456789ab [SPEC-0001] r: only a marker"))
    doc, rows = _built(cfg)
    assert {i: r["origin"] for i, r in rows.items() if r["origin"] != "none"} == {"IDEA-009": check}
    assert rows["IDEA-010"]["origin"] == "none" == rows["IDEA-003"]["origin"]
    assert doc["details"]["IDEA-009"]["origin"] == check


def test_list_values_counts_and_activity_are_the_boards(tmp_path):
    cfg = _cfg(tmp_path)
    today = dt.date.today() - dt.timedelta(days=1)
    recent = f"  :CREATED: [{today} 10:00]\n  :UPDATED: [{today} 11:00]\n  :END:\n"
    with open(cfg["org_ideas_file"], "a") as f:
        for state, iid, project in (("SHIPPED", "IDEA-009", "jerome"),
                                    ("IDEA", "IDEA-010", "Meta-Tools"),
                                    ("IDEA", "IDEA-011", "Meta-Tools")):
            f.write(f"* {state} recent\n  :PROPERTIES:\n  :ID: {iid}\n"
                    f"  :PROJECT: {project}\n{recent}")
    doc, rows = _built(cfg)
    board = B.load_board(cfg)
    for iid, row in rows.items():
        item = board.by_id[iid]
        assert row["title"] == item.row.heading
        assert row["project"] == (item.row.project or "(no project)")
        assert (row["state"], row["kind"], row["bucket"]) == (
            item.row.state, item.row.kind, item.bucket)
        assert row["tags"] == sorted(item.task.tags)
        assert row["priority"] == (item.row.priority or "none")
        assert row["rollup"] == ({"built": item.rollup[0], "total": item.rollup[1]}
                                 if item.rollup else "none")
        assert (row["open_questions"], row["clock_open"]) == (
            item.row.open_questions, item.row.clock_open)
        assert (row["created"], row["updated"]) == (
            item.created.isoformat(), item.updated.isoformat())
        assert row["runs"] == [{"id": r.id, "state": r.state, "day": r.day,
                                "reason": "none", "resume_to": "none"}
                               for r in board.campaigns_for(iid)]

    scores = {s.key: s for s in board.scoreboard}
    sentinels = {B.ALL: "all", B.NO_PROJECT: "none"}
    assert doc["list"]["projects"] == [
        {"key": sentinels.get(e.key, e.key), "label": e.label, "sentinel": e.key in sentinels,
         "open": e.open, "in_flight": e.in_flight, "built": e.built, "dropped": e.dropped,
         "new_recent": scores[e.key].new_recent, "built_recent": scores[e.key].built_recent}
        for e in board.rail]
    moved = {p["key"]: (p["new_recent"], p["built_recent"]) for p in doc["list"]["projects"]}
    assert moved == {"all": (3, 1), "jerome": (1, 1), "Meta-Tools": (2, 0), "none": (0, 0)}

    ids = {i.id for i in board.items if i.task.properties.get("ID")}
    assert doc["list"]["activity"] == [
        {"when": a.when.isoformat(), "kind": a.kind,
         "id": a.item.id if a.item.id in ids else "none", "text": a.text}
        for a in board.activity]
    assert {"none", "IDEA-001"} <= {a["id"] for a in doc["list"]["activity"]}


def test_epic_and_prerequisites_are_the_resolvers(tmp_path):
    cfg = _cfg(tmp_path)
    doc, rows = _built(cfg)
    assert rows["IDEA-002"]["epic"] == "SPEC-0001"      # `parent`, no `:EPIC:`
    assert rows["IDEA-006"]["epic"] == "conflict"
    assert rows["IDEA-007"]["epic"] == "none"
    assert rows["IDEA-003"]["epic"] == "not recorded"
    # SPEC-0789: the epic's project, only for an epic that is named
    assert [rows[f"IDEA-00{n}"]["epic_project"] for n in (2, 6, 7, 3)] == [
        "Meta-Tools", "none", "none", "none"]

    details = doc["details"]
    assert details["IDEA-003"]["prerequisites"] == [
        {"ref": "IDEA-002", "ref_kind": "idea", "project": "Meta-Tools", "met": True}]
    assert rows["IDEA-003"]["after"] == ["IDEA-002"]
    assert details["IDEA-004"]["prerequisites"] == [
        {"ref": "IDEA-003", "ref_kind": "idea", "project": "Meta-Tools", "met": False}]
    assert details["IDEA-006"]["prerequisites"] == [
        {"ref": "SPEC-0002", "ref_kind": "spec", "project": "Meta-Tools", "met": True}]
    assert details["IDEA-005"]["prerequisites"] == "none"
    assert details["IDEA-007"]["prerequisites"] == "not recorded"
    assert sorted((w["id"], w["ref"]) for w in details["IDEA-002"]["waited_on_by"]) == [
        ("IDEA-003", "IDEA-002"), ("IDEA-006", "SPEC-0002")]
    assert details["IDEA-003"]["waited_on_by"] == [
        {"id": "IDEA-004", "title": "handed over", "ref": "IDEA-003"}]
    assert details["IDEA-007"]["waited_on_by"] == []


@pytest.mark.parametrize("query", ["needle", "needle why", "entry", "nothing-here", "  ", "a"])
def test_search_is_nw_idea_search(tmp_path, query):
    cfg = _cfg(tmp_path)
    view = I.View(IB.build(cfg), error=None, restored=False)
    got = json.loads(view.search(query, 50)[1])
    want = [(t.properties["ID"], score, snippet)
            for t, score, snippet in R.search_idea_tasks(cfg, query, limit=0)
            if t.properties.get("ID")]
    assert [(h["id"], h["score"], h["snippet"]) for h in got["hits"]] == want
    assert got["total"] == len(want)
    assert len(json.loads(view.search(query, 1)[1])["hits"]) == min(1, len(want))


def test_an_id_held_by_two_headings_appears_once(tmp_path):
    cfg = _cfg(tmp_path)
    (Path(cfg["org_files"][0]) / "ideas-old.org").write_text(
        "#+TODO: IDEA INCUBATE SPECCED | PROMOTED EXPORTED SHIPPED DROPPED RESEARCHED\n\n"
        + _idea("IDEA", "IDEA-003", "an older needle copy, ancientword"))
    assert len([t for t, _, _ in R.search_idea_tasks(cfg, "needle", limit=0)
                if t.properties.get("ID") == "IDEA-003"]) == 2    # the store does hold it twice
    doc, rows = _built(cfg)
    assert [r["id"] for r in doc["list"]["ideas"]].count("IDEA-003") == 1
    assert rows["IDEA-003"]["title"] == doc["details"]["IDEA-003"]["title"] == "a loose needle"
    assert len(doc["details"]) == len(rows) == 8
    view = I.View(doc, error=None, restored=False)
    found = json.loads(view.search("needle", 50)[1])
    assert [h["id"] for h in found["hits"]].count("IDEA-003") == 1
    assert json.loads(view.search("ancientword", 50)[1])["total"] == 0


def test_search_limit_defaults_to_50_and_is_capped_at_200(tmp_path):
    def many(cfg, path):
        texts = {f"IDEA-{n}": {"key": [False, False, -n, "h"], "heading": "needle",
                               "summary": "", "questions": "", "log": ""} for n in range(250)}
        Path(path).write_text(json.dumps({
            "schema": I.BUILD_SCHEMA, "saved_at": 5000.0, "built_at": "t",
            "list": {"schema": I.LIST_SCHEMA, "built_at": "t", "ideas": []},
            "details": {}, "search": texts}))

    s = Served(_cfg(tmp_path), ideas={"builder": many})
    try:
        s.request("/api/ideas")
        _join_build(s.ideas)
        for limit, shown in (("", 50), ("&limit=999", 200), ("&limit=200", 200),
                             ("&limit=201", 200), ("&limit=3", 3)):
            status, _, body = s.request(f"/api/ideas/search?q=needle{limit}")
            found = json.loads(body)
            assert (status, len(found["hits"]), found["total"]) == (200, shown, 250), limit
        status, _, body = s.request("/api/ideas/search?q=needle&ids=1")
        found = json.loads(body)
        assert status == 200 and set(found) == {"schema", "query", "total", "ids", "rev"}
        assert len(found["ids"]) == found["total"] == 250
        assert found["ids"][:200] == [
            h["id"] for h in json.loads(s.request("/api/ideas/search?q=needle&limit=200")[2])["hits"]]
        assert "hits" in json.loads(s.request("/api/ideas/search?q=needle&ids=0")[2])
        assert s.request("/api/ideas/search?ids=1&q=" + "a" * 201)[0] == 400
        assert s.request("/api/ideas/search?q=needle&limit=0")[0] == 400
    finally:
        s.close()


def test_an_idea_moved_during_the_build_is_found_again(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    real, moved = IB.idea_facts, []

    def facts(cfg_, task):
        if not moved:
            moved.append(1)
            path = Path(cfg["org_ideas_file"])
            path.write_text("# written during the build\n" + path.read_text())
        return real(cfg_, task)

    monkeypatch.setattr(IB, "idea_facts", facts)
    doc, _ = _built(cfg)
    assert moved and doc["details"]["IDEA-001"]["summary"] == SUMMARY


# --- cache --------------------------------------------------------------------------------------

class Builder:
    """Writes a minimal build file; `fail` makes the next builds raise."""

    def __init__(self, wall=lambda: 5000.0):
        self.calls, self.fail, self.wall = 0, None, wall

    def __call__(self, cfg, path):
        self.calls += 1
        if self.fail:
            raise RuntimeError(self.fail)
        Path(path).write_text(json.dumps({
            "schema": I.BUILD_SCHEMA, "saved_at": self.wall(), "built_at": "t",
            "list": {"schema": I.LIST_SCHEMA, "built_at": f"t{self.calls}", "ideas": []},
            "details": {}, "search": {}}))


def _get(cache):
    """A request, then wait for whatever build it started."""
    try:
        return cache.get()
    finally:
        _join_build(cache)


def test_cache_builds_on_a_change_no_sooner_than_the_spacing(tmp_path):
    cfg = _cfg(tmp_path)
    clock, builder, wm = Clock(), Builder(), [0]
    cache = _cache(cfg, clock=clock, builder=builder, watermark_fn=lambda c: wm[0])
    assert builder.calls == 0                               # no request, no build
    with pytest.raises(SNAP.Loading):
        _get(cache)
    assert _get(cache).prefix == "" and builder.calls == 1
    wm[0] = 1
    clock.t += 59
    _get(cache)
    assert builder.calls == 1                               # 60 s spacing
    clock.t += 1
    _get(cache)
    assert builder.calls == 2
    clock.t += 100
    _get(cache)
    assert builder.calls == 2                               # nothing moved
    clock.t += 200
    _get(cache)
    assert builder.calls == 3                               # 300 s age
    wm[0] = 2
    cache.expire()
    _get(cache)
    assert builder.calls == 4                               # expired: no spacing


def test_one_build_at_a_time_and_requests_do_not_wait_for_it(tmp_path):
    release = threading.Event()
    release.set()

    class Held(Builder):
        def __call__(self, cfg, path):
            super().__call__(cfg, path)
            release.wait(waits.WAIT_S)

    clock, builder, wm = Clock(), Held(), [0]
    cache = _cache(_cfg(tmp_path), clock=clock, builder=builder, watermark_fn=lambda c: wm[0])
    with pytest.raises(SNAP.Loading):
        _get(cache)
    release.clear()
    try:
        wm[0] = 1
        clock.t += 60
        old = cache.get()
        running = cache._thread
        assert running.is_alive()
        wm[0] = 2
        clock.t += 400                                      # past the spacing and the age
        assert cache.get().rev == old.rev and cache._thread is running
        cache.expire()
        assert cache.get().rev == old.rev and cache._thread is running
        assert running.is_alive()                           # no request waited for it
    finally:
        release.set()
    _join_build(cache)
    assert builder.calls == 2
    _get(cache)                                             # the change made meanwhile
    assert builder.calls == 3


def test_a_failed_build_keeps_the_document_and_changes_the_rev(tmp_path):
    cfg = _cfg(tmp_path)
    clock, builder, wm = Clock(), Builder(), [0]
    cache = _cache(cfg, clock=clock, builder=builder, watermark_fn=lambda c: wm[0])
    with pytest.raises(SNAP.Loading):
        _get(cache)
    old = _get(cache)
    wm[0], builder.fail = 1, "boom"
    clock.t += 60
    _get(cache)
    failed = cache.get()
    doc = json.loads(failed.body)
    assert doc["error"] == "boom" and failed.rev != old.rev and doc["built_at"] == "t1"
    builder.fail = None
    clock.t += 60
    _get(cache)
    assert json.loads(cache.get().body)["error"] == "none"


def test_failed_first_build_is_an_error_until_one_succeeds(tmp_path):
    cfg = _cfg(tmp_path)
    clock, builder = Clock(), Builder()
    builder.fail = "boom"
    cache = _cache(cfg, clock=clock, builder=builder)
    with pytest.raises(SNAP.Loading):
        _get(cache)
    for _ in range(2):
        with pytest.raises(I.BuildFailed, match="boom"):
            _get(cache)
    assert builder.calls == 1
    builder.fail = None
    clock.t += 60
    with pytest.raises(I.BuildFailed):
        _get(cache)
    assert _get(cache) and builder.calls == 2


def test_restart_serves_the_saved_file_marked_restored(tmp_path):
    cfg = _cfg(tmp_path)
    with pytest.raises(SNAP.Loading):
        _get(_cache(cfg, builder=Builder(), wall=lambda: 5000.0))
    builder = Builder()
    builder.fail = "boom"
    cache = _cache(cfg, builder=builder, wall=lambda: 5100.0)
    view = _get(cache)
    doc = json.loads(view.body)
    assert doc["restored"] is True and doc["saved_at"] == 5000.0
    assert view.rev.startswith("last-") and doc["rev"] == view.rev
    assert view.search("x", 5)[0].startswith("last-")
    assert builder.calls == 1
    assert json.loads(cache.get().body)["error"] == "boom"


@pytest.mark.parametrize("damage", ["old", "future", "schema", "garbage"])
def test_restart_ignores_an_unusable_file(tmp_path, damage):
    cfg = _cfg(tmp_path)
    with pytest.raises(SNAP.Loading):
        _get(_cache(cfg, builder=Builder()))
    path = Path(cfg["data_dir"]) / "agentic" / "dashboard" / I.FILE
    if damage == "schema":
        path.write_text(path.read_text().replace(I.BUILD_SCHEMA, "other"))
    elif damage == "garbage":
        path.write_text("{")
    wall = {"old": 5000.0 + 25 * 3600, "future": 4000.0}.get(damage, 5001.0)
    with pytest.raises(SNAP.Loading):
        _get(_cache(cfg, builder=Builder(), wall=lambda: wall))


def test_watermark_sees_org_specs_provenance_and_campaign_state(tmp_path):
    cfg = _cfg(tmp_path)
    seen = {I.watermark(cfg)}
    for path in (Path(cfg["org_ideas_file"]), Path(cfg["specs_dir"]) / "0001-epic.md",
                 Path(cfg["data_dir"]) / "outbox" / "jerome" / "PROVENANCE.md",
                 store.campaigns_dir(cfg) / "IDEA-001-20261105-aaaa" / "state.json"):
        with path.open("a") as f:
            f.write("\n")
        seen.add(I.watermark(cfg))
    assert len(seen) == 5


def test_a_real_spawn_build_and_its_failure(tmp_path):
    cfg = _cfg(tmp_path)
    path = tmp_path / "build.json"
    I.spawn_build(cfg, path)
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert len(json.loads(path.read_text())["details"]) == 8
    with pytest.raises(RuntimeError, match="FileNotFoundError"):
        I.spawn_build(cfg, tmp_path / "missing" / "build.json")


def _hang(cfg, path, conn):
    """A build child that leaves a half-written file and never ends."""
    Path(f"{path}.{os.getpid()}.tmp").write_text("half")
    Path(f"{path}.hung").touch()
    threading.Event().wait(600)


class _HungProcess(multiprocessing.context.SpawnProcess):
    """`start` returns once the child hangs, so the timeout always finds it that far."""

    def start(self):
        hung = Path(f"{self._args[1]}.hung")        # `start` drops the arguments
        super().start()
        assert waits.until(hung.exists)


def test_a_build_over_its_time_is_killed(tmp_path, monkeypatch):
    real = multiprocessing.get_context("spawn")
    monkeypatch.setattr(I.multiprocessing, "get_context",
                        lambda kind: SimpleNamespace(Pipe=real.Pipe, Process=_HungProcess))
    monkeypatch.setattr(IB, "child", _hang)
    path = tmp_path / "build.json"
    path.write_text("previous")
    with pytest.raises(RuntimeError, match="was killed"):
        I.spawn_build(_cfg(tmp_path), path, timeout_s=0.01)
    assert path.read_text() == "previous"
    assert not list(tmp_path.glob("*.tmp"))
    assert not [p for p in multiprocessing.active_children() if p.name.startswith("_Hung")
                or p.name == "nw-ideas-build"]


# --- SPEC-0797: the startup build ---------------------------------------------------------------

class Niced(Builder):
    """A `Builder` that records the keywords of each call; blocked while `release` is clear."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.kws, self.release = [], threading.Event()
        self.release.set()

    def __call__(self, cfg, path, **kw):
        self.kws.append(kw)
        assert self.release.wait(waits.WAIT_S)
        super().__call__(cfg, path)


STARTUP = {"nice": I.STARTUP_NICE}


def _saved(cfg):
    """The file the previous server left."""
    IB.write(cfg, I.dashboard_dir(cfg) / I.FILE)


def _warmed(cache):
    cache.warm()
    _join_build(cache)


def test_the_startup_build_runs_unasked_while_requests_get_the_saved_document(tmp_path):
    cfg = _cfg(tmp_path)
    _saved(cfg)
    with open(cfg["org_ideas_file"], "a") as f:
        f.write(_idea("IDEA", "IDEA-009", "added after the save", day=9))
    release, kws = threading.Event(), []

    def builder(cfg, path, **kw):
        kws.append(kw)
        assert release.wait(waits.WAIT_S)
        IB.write(cfg, path)
    cache = _cache(cfg, clock=Clock(), builder=builder)
    try:
        cache.warm()                                        # returns while the build is blocked
        running = cache._thread
        assert running.is_alive()
        doc = json.loads(cache.get().body)
        assert doc["restored"] is True and "IDEA-009" not in {r["id"] for r in doc["ideas"]}
        assert running.is_alive() and cache._thread is running
    finally:
        release.set()
    _join_build(cache)
    doc = json.loads(_get(cache).body)
    assert doc["restored"] is False and doc["error"] == "none"
    assert "IDEA-009" in {r["id"] for r in doc["ideas"]}
    assert kws == [STARTUP] and I.STARTUP_NICE == 10


def test_a_startup_build_that_ends_first_is_not_replaced_by_a_restored_view(tmp_path):
    cfg = _cfg(tmp_path)
    _saved(cfg)
    cache = _cache(cfg, clock=Clock(), builder=Niced(wall=I.time.time))
    _warmed(cache)
    doc = json.loads(_get(cache).body)
    assert doc["restored"] is False and doc["built_at"] == "t1"


def test_warm_starts_no_build_after_a_request_started_one(tmp_path):
    clock, builder = Clock(), Niced()
    cache = _cache(_cfg(tmp_path), clock=clock, builder=builder)
    builder.release.clear()
    try:
        with pytest.raises(SNAP.Loading):
            cache.get()
        cache.warm()
    finally:
        builder.release.set()
    _join_build(cache)
    clock.t += 400                                          # past the spacing and the age
    _warmed(cache)
    assert builder.kws == [{}]


def test_a_second_warm_starts_no_build(tmp_path):
    clock, builder = Clock(), Niced()
    cache = _cache(_cfg(tmp_path), clock=clock, builder=builder)
    _warmed(cache)
    clock.t += 400
    _warmed(cache)
    assert builder.kws == [STARTUP]


def test_the_startup_build_counts_for_the_spacing(tmp_path):
    clock, builder, wm = Clock(), Niced(), [0]
    cache = _cache(_cfg(tmp_path), clock=clock, builder=builder, watermark_fn=lambda c: wm[0])
    _warmed(cache)
    wm[0] = 1
    clock.t += I.MIN_GAP_S - 1
    _get(cache)
    assert builder.kws == [STARTUP]
    cache.expire()                                          # a dashboard write
    _get(cache)
    assert builder.kws == [STARTUP, {}]


def test_a_failed_startup_build_keeps_the_saved_document_and_is_tried_again(tmp_path):
    cfg = _cfg(tmp_path)
    _saved(cfg)
    clock, builder = Clock(), Niced(wall=I.time.time)
    builder.fail = "boom"
    cache = _cache(cfg, clock=clock, builder=builder)
    _warmed(cache)
    doc = json.loads(_get(cache).body)
    assert doc["restored"] is True and doc["error"] == "boom" and len(doc["ideas"]) == 8
    builder.fail = None
    clock.t += I.MIN_GAP_S - 1
    _get(cache)
    assert builder.kws == [STARTUP]
    clock.t += 1
    _get(cache)
    assert builder.kws == [STARTUP, {}]
    doc = json.loads(cache.get().body)
    assert doc["restored"] is False and doc["error"] == "none"


def _record_priority(cfg, path, conn, *nice):
    """The real build child, in the build process, with a build that only records the priority
    it runs at."""
    IB.write = lambda cfg, path: Path(path).write_text(str(os.getpriority(os.PRIO_PROCESS, 0)))
    IB.child(cfg, path, conn, *nice)


def test_only_a_build_asked_to_be_nice_runs_at_a_lower_priority(tmp_path, monkeypatch):
    monkeypatch.setattr(IB, "child", _record_priority)      # the build process has the real one
    mine = os.getpriority(os.PRIO_PROCESS, 0)
    path = tmp_path / "priority"
    I.spawn_build({}, path, nice=10)
    assert int(path.read_text()) == min(mine + 10, 19)
    I.spawn_build({}, path)
    assert int(path.read_text()) == mine
    assert os.getpriority(os.PRIO_PROCESS, 0) == mine       # never the server


def test_a_refused_niceness_does_not_stop_the_build(monkeypatch):
    built, sent = [], []

    def refused(n):
        raise PermissionError("not allowed")
    monkeypatch.setattr(IB.os, "nice", refused)
    monkeypatch.setattr(IB, "write", lambda cfg, path: built.append(path))
    monkeypatch.setattr(IB.fileindex, "flush", lambda: None)
    IB.child({}, "p", SimpleNamespace(send=sent.append, close=lambda: None), I.STARTUP_NICE)
    assert built == ["p"] and sent == [None]


def test_make_server_starts_no_ideas_build(tmp_path):
    srv = DS.make_server(_cfg(tmp_path), "127.0.0.1:0")
    try:
        assert srv.ideas._thread is None and srv.ideas._last_start is None
    finally:
        srv.server_close()


# --- routes -------------------------------------------------------------------------------------

class Served:
    def __init__(self, cfg, **kw):
        self.clock = Clock()
        cache = SNAP.SnapshotCache(cfg)
        self.ideas = cache.ideas = _cache(cfg, clock=self.clock, **kw.pop("ideas", {}))
        self.srv = DS.make_server(cfg, "127.0.0.1:0", cache=cache, **kw)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def request(self, path, method="GET", **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=30)
        try:
            conn.request(method, path, headers=headers)
            res = conn.getresponse()
            return res.status, dict(res.getheaders()), res.read()
        finally:
            conn.close()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def served(tmp_path):
    s = Served(_cfg(tmp_path))
    yield s
    s.close()


def test_routes_answer_from_memory(served, monkeypatch):
    status, headers, body = served.request("/api/ideas")
    assert status == 503 and json.loads(body)["loading"] and headers["Retry-After"] == "2"
    _join_build(served.ideas)

    def boom(*a, **kw):
        raise AssertionError("the server read org")

    monkeypatch.setattr(ORG, "load_tasks", boom)
    monkeypatch.setattr(R, "load_tasks", boom)
    status, headers, body = served.request("/api/ideas")
    doc = json.loads(body)
    assert status == 200 and doc["schema"] == I.LIST_SCHEMA and doc["error"] == "none"
    assert doc["restored"] is False and doc["saved_at"] == "none"
    assert headers["Content-Type"] == "application/json"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["ETag"] == f'"{doc["rev"]}"' and headers["Vary"] == "Accept-Encoding"
    assert served.request("/api/ideas", **{"If-None-Match": headers["ETag"]})[0] == 304
    status, zipped, data = served.request("/api/ideas", **{"Accept-Encoding": "gzip, br"})
    assert zipped["Content-Encoding"] == "gzip" and gzip.decompress(data) == body

    for ident in ("IDEA-001", "IDEA-1", "IDEA-0001"):
        status, headers, body = served.request(f"/api/ideas/{ident}")
        detail = json.loads(body)
        assert status == 200 and detail["id"] == "IDEA-001" and detail["summary"] == SUMMARY
        assert headers["Content-Type"] == "application/json"
    assert detail["schema"] == I.DETAIL_SCHEMA
    assert served.request("/api/ideas/IDEA-001",
                          **{"If-None-Match": headers["ETag"]})[0] == 304

    status, _, body = served.request("/api/ideas/search?q=needle&limit=1")
    found = json.loads(body)
    assert status == 200 and found["schema"] == I.SEARCH_SCHEMA and len(found["hits"]) == 1
    assert found["total"] > 1 and found["query"] == "needle"
    assert json.loads(served.request("/api/ideas/search?q=")[2])["hits"] == []
    assert served.request("/api/ideas/search?q=" + "a" * 201)[0] == 400
    assert served.request("/api/ideas/search?q=a&limit=x")[0] == 400

    for path in ("/api/ideas/IDEA-999", "/api/ideas/nope", "/api/ideas/IDEA-", "/api/ideas/"):
        assert served.request(path)[0] == 404, path
    for path in ("/api/ideas", "/api/ideas/IDEA-001", "/api/ideas/search?q=a"):
        assert served.request(path, "POST")[0] == 405


def test_old_etag_gets_200_after_a_failed_build(tmp_path):
    builder, wm = Builder(), [0]
    s = Served(_cfg(tmp_path), ideas={"builder": builder, "watermark_fn": lambda c: wm[0]})
    try:
        s.request("/api/ideas")
        _join_build(s.ideas)
        etag = s.request("/api/ideas")[1]["ETag"]
        wm[0], builder.fail = 1, "boom"
        s.clock.t += 60
        s.request("/api/ideas")
        _join_build(s.ideas)
        status, _, body = s.request("/api/ideas", **{"If-None-Match": etag})
        assert status == 200 and json.loads(body)["error"] == "boom"
    finally:
        s.close()


def test_failed_first_build_answers_503_with_the_error(tmp_path):
    builder = Builder()
    builder.fail = "boom"
    s = Served(_cfg(tmp_path), ideas={"builder": builder})
    try:
        s.request("/api/ideas")
        _join_build(s.ideas)
        status, _, body = s.request("/api/ideas/IDEA-001")
        assert status == 503 and json.loads(body) == {"error": "boom"}
    finally:
        s.close()


def test_a_refused_identity_gets_403(tmp_path):
    verdict = SimpleNamespace(allowed=False, reason="not_allowed", login="x", node="n",
                              node_ip="100.0.0.1")
    gate = SimpleNamespace(check=lambda peer: verdict, magic_name=lambda: None)
    builder = Builder()
    s = Served(_cfg(tmp_path), mode="whois", gate=gate, ideas={"builder": builder})
    try:
        for path in ("/api/ideas", "/api/ideas/IDEA-001", "/api/ideas/search?q=a"):
            assert s.request(path)[0] == 403
        assert builder.calls == 0
    finally:
        s.close()


def test_a_dashboard_write_expires_the_ideas_cache(tmp_path):
    cache = SNAP.SnapshotCache(_cfg(tmp_path))
    ideas = I.beside(cache.cfg, cache)
    assert I.beside(cache.cfg, cache) is ideas
    cache.expire()
    assert ideas._expired


# --- imports ------------------------------------------------------------------------------------

def _modules_after(code, *args):
    out = subprocess.run([sys.executable, "-c", code + "\nimport sys; print(chr(10).join("
                          "sys.modules))", *args], capture_output=True, text=True, check=True,
                         timeout=120).stdout
    return set(out.split())


def test_ideas_modules_import_neither_textual_nor_the_tui():
    got = _modules_after(
        "import nightwright.ideas_board, nightwright.ideas_queue, nightwright.idea_desk\n"
        "import nightwright.agentic.dashboard.ideas, nightwright.agentic.dashboard.ideas_build\n"
        "import nightwright.agentic.dashboard.server")
    assert not {m for m in got if m.split(".")[0] == "textual" or m.startswith("nightwright.tui")}
    tui = Path(B.__file__).parent / "tui"
    assert not (tui / "ideas_board.py").exists() and not (tui / "ideas_queue.py").exists()


def test_snapshot_and_roadmap_builds_import_no_ideas_module(tmp_path):
    blob = tmp_path / "cfg.pickle"
    blob.write_bytes(pickle.dumps(_cfg(tmp_path)))
    got = _modules_after(
        "import pickle, sys\n"
        "from nightwright.agentic.dashboard import roadmap, snapshot\n"
        "cfg = pickle.loads(open(sys.argv[1], 'rb').read())\n"
        "snapshot.build(cfg); roadmap.build(cfg)", str(blob))
    ideas = {"nightwright.ideas_board", "nightwright.ideas_queue", "nightwright.idea_desk",
             "nightwright.agentic.dashboard.ideas", "nightwright.agentic.dashboard.ideas_build"}
    assert not got & ideas


# --- SPEC-0787: the picture ---------------------------------------------------------------------

def _block(part):
    return f"```nw-picture\npart: {part}\npicture: none\n```\n"


def _sketch(part):
    return f"** Summary\n#+begin_src nw-picture\npart: {part}\npicture: none\n#+end_src\n"


def _add_block(cfg, sid_file, block, directory="specs_dir"):
    base = (Path(cfg[directory]) if directory == "specs_dir"
            else Path(cfg["data_dir"]) / "outbox" / "jerome")
    with open(base / sid_file, "a") as f:
        f.write("\n" + block)


def test_detail_picture_comes_from_the_spec_else_the_sketch(tmp_path):
    cfg = _cfg(tmp_path)
    specs = Path(cfg["specs_dir"])
    _spec(specs, "0006-rejected.md", "SPEC-0006", "rejected")
    _spec(specs, "0007-broken.md", "SPEC-0007", "accepted")
    _spec(specs, "0008-plain.md", "SPEC-0008", "accepted")
    _add_block(cfg, "0001-epic.md", _block("Planned"))
    _add_block(cfg, "0002-child.md", _block("Built"))
    _add_block(cfg, "0006-rejected.md", _block("Rejected"))
    _add_block(cfg, "0007-broken.md", "```nw-picture\npart: Broken\n```\n")
    _add_block(cfg, "JEROME-0001-x.md", _block("Outbound"), "data_dir")
    _spec(Path(cfg["data_dir"]) / "outbox" / "jerome", "JEROME-0002-y.md", "JEROME-0002",
          "shipped")
    _add_block(cfg, "JEROME-0002-y.md", _block("Shipped"), "data_dir")
    org = Path(cfg["org_ideas_file"])
    more = [("IDEA-021", "  :SPEC: SPEC-0006\n", _sketch("Own"), "jerome"),
            ("IDEA-022", "  :SPEC: SPEC-0007\n", _sketch("Hidden"), "Meta-Tools"),
            ("IDEA-023", "  :SPEC: SPEC-0008\n", _sketch("Fallback"), "Meta-Tools"),
            ("IDEA-024", "", _sketch("Lonely"), "Meta-Tools"),
            ("IDEA-025", "", "** Summary\n#+begin_src nw-picture\npart: x\n#+end_src\n",
             "Meta-Tools"),
            ("IDEA-026", "  :SPEC: JEROME-0002\n", "", "jerome")]
    with open(org, "a") as f:
        for iid, props, body, project in more:
            f.write(_idea("IDEA", iid, iid, props=props, body=body, project=project))
    details = IB.build(cfg)["details"]

    def got(iid):
        picture = details[iid].get("picture")
        return picture and (picture["source"], picture["stage"], picture["part"],
                            picture["pictures"])

    assert got("IDEA-001") == ("spec", "planned", "Planned", [])
    assert got("IDEA-002") == ("spec", "built", "Built", [])
    assert got("IDEA-004") == ("spec", "planned", "Outbound", [])
    assert got("IDEA-008") == ("spec", "built", "Built", [])     # the live successor's block
    assert got("IDEA-026") == ("spec", "built", "Shipped", [])
    assert got("IDEA-021") == ("sketch", "sketch", "Own", [])    # a rejected spec is no spec
    assert got("IDEA-023") == ("sketch", "sketch", "Fallback", [])
    assert got("IDEA-024") == ("sketch", "sketch", "Lonely", [])
    for iid in ("IDEA-003", "IDEA-022", "IDEA-025"):
        assert "picture" not in details[iid], iid


def test_a_spec_file_that_cannot_be_read_gives_no_picture(tmp_path):
    info = B.SpecInfo(id="SPEC-0009", status="accepted", path=tmp_path / "gone.md")
    item = SimpleNamespace(link=B.SpecLink("SPEC-0009", "accepted", info=info))
    assert IB._picture(item, "#+begin_src nw-picture\npart: Q\npicture: none\n#+end_src") is None


# --- SPEC-0800: the system map --------------------------------------------------------------------

def _sketch(part):
    return f"** Summary\n#+begin_src nw-picture\npart: {part}\npicture: none\n#+end_src\n"


def _map_file(folder, stem, **keys):
    (folder / f"{stem}.yaml").write_text(json.dumps(keys))          # JSON is YAML


def _map_cfg(tmp_path):
    """`jerome` has a map (a repository, so it has unplaced files); `plain` has none."""
    cfg = _cfg(tmp_path)
    checkout = tmp_path / "checkout"                              # Meta-Tools, without a map
    (checkout / "src" / "nightwright").mkdir(parents=True)
    (checkout / "pyproject.toml").write_text("")
    cfg["nw_checkout"] = str(checkout)
    (tmp_path / "plain-repo").mkdir()
    cfg["outbox_targets"]["plain"] = {"repo_path": str(tmp_path / "plain-repo")}
    repo = tmp_path / "jerome-repo"
    folder = repo / "docs" / "specs" / "map"
    folder.mkdir(parents=True)
    _map_file(folder, "_map", title="Jerome's parts", covers=["src/**"])
    _map_file(folder, "queue", name="Queue", does="holds work",
              uses={"Store": "writes", "Git": ""})
    _map_file(folder, "runner", name="Runner", does="runs it", owns=["src/runner.py"],
              **{"in": "Queue"})
    _map_file(folder, "store", name="Store", does="keeps it", kind="store", owns=["src/db/**"])
    _map_file(folder, "git", name="Git", does="elsewhere", kind="outside")
    (repo / "src").mkdir()
    for name, data in (("runner.py", b"x\n"), ("small.py", b"a\n"), ("large.py", b"a\n" * 9),
                       ("blob.bin", b"\0\1")):
        (repo / "src" / name).write_bytes(data)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    ideas = Path(cfg["org_ideas_file"])
    with ideas.open("a") as f:
        for iid, state, project, part, day in (
                ("IDEA-021", "IDEA", "jerome", "Queue", 1),
                ("IDEA-022", "IDEA", "jerome", "Runner", 2),
                ("IDEA-023", "SHIPPED", "jerome", "Queue", 3),
                ("IDEA-024", "DROPPED", "jerome", "Queue", 4),
                ("IDEA-025", "IDEA", "Meta-Tools", "Queue", 5),
                ("IDEA-026", "SHIPPED", "jerome", "Runner", 6)):
            f.write(_idea(state, iid, f"map {iid}", project=project, body=_sketch(part), day=day))
    return cfg


def test_the_map_documents(tmp_path):
    cfg = _map_cfg(tmp_path)
    doc = IB.build(cfg)
    assert doc["list"]["maps"] == {
        "jerome": {"title": "Jerome's parts", "parts": ["Git", "Queue", "Runner", "Store"]}}
    found = doc["maps"]["jerome"]
    assert (found["schema"], found["project"], found["title"], found["problems"]) == (
        I.MAP_SCHEMA, "jerome", "Jerome's parts", [])
    entries = {e["name"]: e for e in found["entries"]}
    assert entries["Queue"]["uses"] == {"Store": "writes", "Git": ""}
    assert {n: (e["in"], e["kind"], e["file"]) for n, e in entries.items()} == {
        "Queue": ("none", "part", "none"), "Runner": ("Queue", "part", "runner.py"),
        "Store": ("none", "store", "none"), "Git": ("none", "outside", "none")}
    assert entries["Queue"]["does"] == "holds work"
    # built first, newest first; then the rest in list order; no dropped or other-project idea
    order = [r["id"] for r in doc["list"]["ideas"]]
    queue = entries["Queue"]["ideas"]
    assert set(queue) == {"IDEA-021", "IDEA-022", "IDEA-023", "IDEA-026"}
    when = {i: doc["details"][i]["built_at"] for i in ("IDEA-023", "IDEA-026")}
    assert queue[:2] == sorted(when, key=lambda i: IB._built_time(when[i]), reverse=True)
    assert queue[2:] == sorted(queue[2:], key=order.index)
    assert entries["Runner"]["ideas"] == [i for i in queue if i in ("IDEA-022", "IDEA-026")]
    assert entries["Store"]["ideas"] == []
    assert found["unplaced"] == {"total": 3, "files": [
        {"path": "src/large.py", "lines": 9}, {"path": "src/small.py", "lines": 1},
        {"path": "src/blob.bin", "lines": "none"}]}
    assert (found["rows"], found["quiet"]) == ({}, [])          # SPEC-0805: a map without them


def test_the_map_document_carries_rows_and_quiet(tmp_path):
    cfg = _map_cfg(tmp_path)
    _map_file(tmp_path / "jerome-repo" / "docs" / "specs" / "map", "_map", title="Jerome's parts",
              covers=["src/**"], rows={"system": [["Store", None, "Queue"]]},
              quiet=[["Queue", "Store"]])
    found = IB.build(cfg)["maps"]["jerome"]
    assert found["problems"] == []
    assert found["rows"] == {"system": [["Store", "", "Queue"]]}
    assert found["quiet"] == [["Queue", "Store"]]


def test_the_map_document_carries_the_stored_data(tmp_path):
    """SPEC-0808: `data`, "none" without the list; a part may be named `data`."""
    cfg = _map_cfg(tmp_path)
    folder = tmp_path / "jerome-repo" / "docs" / "specs" / "map"
    _map_file(folder, "data", name="data", does="a part", kind="outside")
    found = IB.build(cfg)["maps"]["jerome"]
    assert found["data"] == "none" and "data" in [e["name"] for e in found["entries"]]
    _map_file(folder, "_records", records=[{"name": "Idea"},
                                           {"name": "Spec", "where": "docs", "fields": ["design"]}],
              links=[["Idea", "Spec"]])
    found = IB.build(cfg)["maps"]["jerome"]
    assert found["problems"] == [] and "data" in [e["name"] for e in found["entries"]]
    assert found["data"] == {
        "title": "jerome: what is stored", "says": "none",
        "records": [{"name": "Idea", "where": "none", "fields": []},
                    {"name": "Spec", "where": "docs", "fields": ["design"]}],
        "links": [["Idea", "Spec", ""]], "rows": []}
    _map_file(folder, "_records", title="Kept", says="Files.", records=[{"name": "Idea"}],
              rows=[[None, "Idea"]])
    data = IB.build(cfg)["maps"]["jerome"]["data"]
    assert (data["title"], data["says"], data["links"], data["rows"]) == (
        "Kept", "Files.", [], [["", "Idea"]])


def test_the_watermark_moves_with_the_list_of_records(tmp_path):
    cfg = _map_cfg(tmp_path)
    path = tmp_path / "jerome-repo" / "docs" / "specs" / "map" / "_records.yaml"
    marks = [I.watermark(cfg)]
    path.write_text("records: [{name: Idea}]\n")
    marks.append(I.watermark(cfg))
    path.write_text("records: [{name: Idea}, {name: Spec}]\n")
    marks.append(I.watermark(cfg))
    assert marks[0] != marks[1] != marks[2]
    path.unlink()
    assert I.watermark(cfg) != marks[2]


@pytest.mark.parametrize("owns,file", [
    (["a/b.py"], "b.py"), (["b.py"], "b.py"), ([], "none"), (["a/b.py", "c.py"], "none"),
    (["tools/x/**"], "none"), (["tools/x/"], "none"), (["a/*.py"], "none"), (["a/b?.py"], "none")])
def test_the_file_of_a_map_entry(owns, file):
    assert IB._owned_file(owns) == file


def _entry(name, inside=None, uses=None):
    return {"name": name, "does": None, "in": inside, "kind": "part", "uses": uses or {},
            "owns": []}


def test_a_broken_map_is_tidied_in_its_document():
    entries = [_entry("A", "A", {"A": "self", "Ghost": "no", "B": ""}), _entry("B", "Ghost"),
               _entry("C", "B"), _entry("D", "C"), _entry(None),
               _entry("A", uses={"C": "second"})]
    doc = IB._map_doc("p", {"title": None, "entries": entries, "problems": ["bad"]},
                      [(f"f{n:03d}", n) for n in range(203)], [], {})
    assert doc["title"] == "p: the system map" and doc["problems"] == ["bad"]
    assert [e["name"] for e in doc["entries"]] == ["A", "B", "C", "D"]
    assert {e["name"]: e["in"] for e in doc["entries"]} == {
        "A": "none", "B": "none", "C": "none", "D": "none"}
    assert doc["entries"][0]["uses"] == {"B": ""} and doc["entries"][0]["does"] == "none"
    assert doc["unplaced"]["total"] == 203 and len(doc["unplaced"]["files"]) == 200
    assert doc["unplaced"]["files"][0] == {"path": "f202", "lines": 202}


def test_a_map_that_cannot_be_read_or_reached_is_left_out(tmp_path, caplog):
    cfg = _map_cfg(tmp_path)
    bad = tmp_path / "plain-repo" / "docs" / "specs" / "map"
    bad.mkdir(parents=True)
    (bad / "_map.yaml").write_text("covers: ['**']\n")
    (bad / "locked.yaml").write_text("name: x\n")
    real = Path.read_bytes

    def read_bytes(self):
        if self.name == "locked.yaml":
            raise PermissionError("locked")
        return real(self)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(Path, "read_bytes", read_bytes)
        doc = IB.build(cfg)
    assert sorted(doc["maps"]) == ["jerome"] and "plain" in caplog.text


def test_an_unresolvable_root_fails_neither_the_build_nor_the_watermark(tmp_path, monkeypatch,
                                                                       caplog):
    from nightwright import rules

    cfg = _map_cfg(tmp_path)
    real = rules.resolve_research_context

    def resolve(cfg, project=None):
        if project == "plain":
            raise ValueError("bad nw_checkout")
        return real(cfg, project)

    monkeypatch.setattr(rules, "resolve_research_context", resolve)
    assert I.watermark(cfg)
    assert sorted(IB.build(cfg)["maps"]) == ["jerome"]
    assert "bad nw_checkout" in caplog.text


def test_watermark_sees_a_map_file_edited_added_and_removed(tmp_path):
    cfg = _map_cfg(tmp_path)
    folder = tmp_path / "jerome-repo" / "docs" / "specs" / "map"
    seen = [I.watermark(cfg)]
    with (folder / "queue.yaml").open("a") as f:
        f.write("\n")
    seen.append(I.watermark(cfg))
    _map_file(folder, "new", name="New")
    seen.append(I.watermark(cfg))
    (folder / "git.yaml").unlink()
    seen.append(I.watermark(cfg))
    assert len(set(seen)) == 4


def test_the_map_route(tmp_path):
    cfg = _map_cfg(tmp_path)
    s = Served(cfg)
    try:
        status, headers, body = s.request("/api/ideas/map/jerome")
        assert status == 503 and json.loads(body)["loading"]
        _join_build(s.ideas)
        status, headers, body = s.request("/api/ideas/map/jerome")
        doc = json.loads(body)
        assert status == 200 and doc["schema"] == I.MAP_SCHEMA and doc["project"] == "jerome"
        assert headers["ETag"] == f'"{doc["rev"]}"'
        assert s.request("/api/ideas/map/jerome", **{"If-None-Match": headers["ETag"]})[0] == 304
        assert s.request("/api/ideas/map/j%65rome")[0] == 200       # decoded once
        for name in ("plain", "nobody", "", "j%2565rome", "jerome/x", "..%2Fjerome", "%2Fetc"):
            assert s.request(f"/api/ideas/map/{name}")[0] == 404, name
        assert s.request("/api/ideas/map/jerome", "POST")[0] == 405
    finally:
        s.close()


def test_a_saved_build_without_maps_has_none(tmp_path):
    doc = IB.build(_cfg(tmp_path))
    del doc["maps"]
    assert I.View(doc, error=None, restored=True).map_doc("jerome") is None
    doc["maps"] = ["damaged"]
    assert I.View(doc, error=None, restored=True).map_doc("jerome") is None


def test_map_problems_are_in_the_document(tmp_path):
    cfg = _map_cfg(tmp_path)
    _map_file(tmp_path / "jerome-repo" / "docs" / "specs" / "map", "odd", name="Odd", does="x",
              uses={"Ghost": ""}, owns=["src/runner.py"])
    found = IB.build(cfg)["maps"]["jerome"]
    assert any("'uses' names no entry: 'Ghost'" in p for p in found["problems"])
    assert {e["name"]: e["uses"] for e in found["entries"]}["Odd"] == {}


def test_built_ideas_come_first_newest_first_and_an_undated_one_last():
    rows = [{"id": i, "project": "p", "bucket": b} for i, b in
            (("open", "open"), ("undated", "built"), ("old", "built"), ("new", "built"))]
    built = {"open": "none", "undated": "none", "old": "2026-01-01T00:00:00+00:00",
             "new": "2026-02-01T00:00:00+00:00"}
    details = {i: {"built_at": at, "picture": {"part": "A"}} for i, at in built.items()}
    doc = IB._map_doc("p", {"title": "t", "entries": [_entry("A")], "problems": []}, [], rows,
                      details)
    assert doc["entries"][0]["ideas"] == ["new", "old", "undated", "open"]


def test_the_watermark_passes_over_a_map_folder_it_cannot_list(tmp_path, monkeypatch):
    cfg = _map_cfg(tmp_path)
    real = Path.glob

    def glob(self, pattern, *a, **kw):
        if self.name == "map":
            raise PermissionError("locked")
        return real(self, pattern, *a, **kw)

    monkeypatch.setattr(Path, "glob", glob)
    assert not [p for p, *_ in I.watermark(cfg) if "docs/specs/map" in p]


# ---- stored pictures and decisions (SPEC-1000) ------------------------------------------------

def _keep(cfg, tmp_path, cid, *titles, project="Meta-Tools", idea=None, spec=None, **more):
    """Store one decision per title as campaign `cid`, through the store's own writer."""
    wt = tmp_path / "wt"
    wt.mkdir(exist_ok=True)
    (wt / "a.png").write_bytes(b"\x89PNG\r\n\x1a\nbody")
    state = {"id": cid, "project": project, "spec_id": spec, "repo": {"worktree": str(wt)}}
    answer = {"decisions": [{"title": t, **more} for t in titles]}
    _decisions, note = ATT.record(cfg, state, "implementer", "001", answer, idea=idea)
    assert note is None, note


def _kept_titles(doc, iid):
    return [d["title"] for d in doc["details"][iid].get("attachments", {}).get("decisions", [])]


def test_detail_attachments_are_the_ideas_and_its_specs_records(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _keep(cfg, tmp_path, "C-1", "by idea", idea="IDEA-2")
    _keep(cfg, tmp_path, "C-2", "by spec", spec="spec-0002",
          attachments=[{"path": "a.png", "caption": "seen", "role": "before"}],
          metadata={"net": ["VBUS"]})
    _keep(cfg, tmp_path, "C-3", "by both", idea="IDEA-002", spec="SPEC-0002")
    _keep(cfg, tmp_path, "C-4", "by old spec", spec="SPEC-0005")
    given, real = [], ATT.grouped

    def grouped(recs):
        recs = list(recs)
        given.append([r["campaign"] for r in recs])
        return real(recs)

    monkeypatch.setattr(ATT, "grouped", grouped)
    doc = IB.build(cfg)
    assert _kept_titles(doc, "IDEA-002") == ["by idea", "by spec", "by both"]
    # IDEA-008 names SPEC-0005, superseded by SPEC-0002: both ids are its spec
    assert _kept_titles(doc, "IDEA-008") == ["by spec", "by both", "by old spec"]
    assert ["C-1", "C-2", "C-3"] in given                       # each record once, oldest first
    entry = doc["details"]["IDEA-002"]["attachments"]["decisions"][1]
    assert entry["metadata"] == {"net": ["VBUS"]}
    assert entry["files"] == [{"sha256": hashlib.sha256(b"\x89PNG\r\n\x1a\nbody").hexdigest(),
                               "caption": "seen", "role": "before"}]


def test_detail_attachments_leave_out_other_projects_and_foreign_links(tmp_path):
    cfg = _cfg(tmp_path)
    with Path(cfg["org_ideas_file"]).open("a") as f:
        f.write(_idea("IDEA", "IDEA-009", "another's number", project="jerome",
                      props="  :SPEC: SPEC-0002\n"))
    _keep(cfg, tmp_path, "C-1", "their idea id", project="jerome", idea="IDEA-002")
    _keep(cfg, tmp_path, "C-2", "their spec id", project="jerome", spec="SPEC-0002")
    _keep(cfg, tmp_path, "C-3", "named", project="jerome", idea="IDEA-009")
    doc = IB.build(cfg)
    assert doc["details"]["IDEA-009"]["spec"]["status"] == "foreign"
    assert _kept_titles(doc, "IDEA-009") == ["named"]
    assert "attachments" not in doc["details"]["IDEA-002"]


@pytest.mark.parametrize("status,found", [("done", True), ("?", False), ("foreign", False)])
def test_an_unsure_spec_link_adds_nothing_by_spec_id(tmp_path, status, found):
    cfg = {"data_dir": str(tmp_path / "data")}
    _keep(cfg, tmp_path, "C-1", "by spec", spec="SPEC-0002")
    link = {"id": "SPEC-0005", "status": status, "via": "SPEC-0002"}
    details = {"IDEA-001": {"project": "Meta-Tools", "spec": link}}
    IB._attachments(cfg, details)
    assert ("attachments" in details["IDEA-001"]) is found


def test_no_records_no_key_and_the_list_has_none(tmp_path):
    cfg = _cfg(tmp_path)
    assert all("attachments" not in d for d in IB.build(cfg)["details"].values())
    _keep(cfg, tmp_path, "C-1", "kept", idea="IDEA-002")
    doc = IB.build(cfg)
    assert [i for i, d in doc["details"].items() if "attachments" in d] == ["IDEA-002"]
    assert "attachments" not in json.dumps(doc["list"])


def test_detail_attachment_strings_are_cleaned(tmp_path):
    cfg = _cfg(tmp_path)
    pdir = ATT.project_dir(cfg, "Meta-Tools")
    pdir.mkdir(parents=True)
    (pdir / "index.jsonl").write_text(json.dumps({       # not through the writer, which cleans
        "owner": "decision", "project": "Meta-Tools", "idea": "IDEA-002", "title": "a\x1b[31mb",
        "reason": "c\x00d", "metadata": {"k": ["e\x07f"]},
        "files": [{"sha256": "0" * 64, "caption": "g\x7fh", "role": "evidence"}]}) + "\n")
    (entry,) = IB.build(cfg)["details"]["IDEA-002"]["attachments"]["decisions"]
    assert (entry["title"], entry["reason"]) == ("a[31mb", "cd")
    assert entry["metadata"] == {"k": ["ef"]} and entry["files"][0]["caption"] == "gh"


@pytest.mark.parametrize("reader", ["records", "grouped"])
def test_a_store_that_cannot_be_read_leaves_the_build_finished(tmp_path, monkeypatch, reader):
    def broken(*a):
        raise OSError("no\x1b store")

    monkeypatch.setattr(ATT, reader, broken)
    doc = IB.build(_cfg(tmp_path))
    assert doc["details"] and all(d["attachments"] == {"error": "OSError: no store"}
                                  for d in doc["details"].values())


def test_watermark_sees_a_new_and_a_grown_attachment_index(tmp_path):
    cfg = _cfg(tmp_path)
    seen = [I.watermark(cfg)]
    _keep(cfg, tmp_path, "C-1", "one")
    seen.append(I.watermark(cfg))
    _keep(cfg, tmp_path, "C-2", "two")
    seen.append(I.watermark(cfg))
    assert len(set(seen)) == 3
