"""SPEC-0702: split-off parts of a merged spec are filed and queued. Temp config dir, data dir,
repos, ideas file and queue store; the notifier is a fake."""
import hashlib
import importlib.util
import subprocess
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

from nightwright import explore as EX
from nightwright import org as ORG
from nightwright import specmeta as SM
from nightwright.agentic import close as CL
from nightwright.agentic import escalations as ES
from nightwright.agentic import gitops as G
from nightwright.agentic import project as P
from nightwright.agentic import queue as Q
from nightwright.agentic import remainders as RM
from nightwright.agentic import store
from nightwright.cli import cli
from nightwright.config import load_config

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
REL = "docs/specs/0681-t.md"
CID = "SPEC-0681-20261226-abcd"
PAGE = "The visible roadmap page"
LANES = "Lane layout"
GROUP = "Ideas group"
THREE = (f"- {PAGE} — the page (all of it)\n"
         f"- {LANES} — the layout (needs: none)\n"
         f"- {GROUP} — the group (needs: {PAGE.lower()})")


def _spec(lines, *, status="done", tick="x"):
    return f"""---
id: SPEC-0681
title: "Feature"
status: {status}
owner: t
created: 2026-12-26
parent: SPEC-0600
supersedes: [SPEC-0500]
---

## Context

c

## Decision

d

## Acceptance criteria

- [{tick}] the file exists

## Test plan

- run the gates

## Split remainders

{lines}

## Definition of done

- [{tick}] Acceptance criteria all met.
"""


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def _commit(repo, name, text):
    path = Path(repo) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "--allow-empty", "-m", name)
    return _git(repo, "rev-parse", "HEAD")


def _repo(path, project):
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    _commit(path, ".nw/project.yaml",
            f"schema: nw.project.v1\nproject: {project}\nbase: main\n"
            "gates:\n  - {name: g, cmd: 'true', timeout_s: 30, required: true}\n"
            "merge: {policy: merge}\n")
    return path


class World:
    def __init__(self, tmp_path, monkeypatch, lines=THREE, state="IMPLEMENTING"):
        for name in ("CONFIG", "DATA", "CACHE"):
            monkeypatch.setenv(f"NW_{name}_DIR", str(tmp_path / name.lower()))
        monkeypatch.delenv("NW_PERSONA_RUN", raising=False)
        self.tmp = tmp_path
        self.root = _repo(tmp_path / "root", "demo")
        other = _repo(tmp_path / "other", "other")
        (tmp_path / "config").mkdir()
        (tmp_path / "config" / "config.yaml").write_text(yaml.safe_dump({
            "agentic": {"escalations": {"notify": ["fake", "{question}"]}},
            "org_files": [str(tmp_path / "ideas.org")],
            "org_ideas_file": str(tmp_path / "ideas.org"),
            "specs_dir": str(self.root / "docs" / "specs"),
            "outbox_targets": {"demo": {"repo_path": str(self.root)},
                               "other": {"repo_path": str(other)}}}))
        self.cfg = load_config()
        self.sent = []

        def run(argv):
            self.sent.append(argv[-1])
            return subprocess.CompletedProcess(argv, 0, "", "")

        monkeypatch.setattr(ES, "_run_notify", run)
        self.wt = tmp_path / "wt"
        G.worktree_add(self.root, self.wt, "nw/c1", "main")
        self.text = _spec(lines)
        _commit(self.wt, REL, self.text)
        accepted = _spec(lines, status="accepted", tick=" ")
        cdir = store.campaign_dir(self.cfg, CID)
        cdir.mkdir(parents=True)
        (cdir / "spec_at_open.md").write_text(accepted)
        store.write_state(self.cfg, CID, {
            "id": CID, "spec_id": "SPEC-0681", "project": "demo", "state": state,
            "priority": 4, "priority_set": {"by": "human"}, "cohort": "c1", "lean_request": ["packet"],
            "repo": {"root": str(self.root), "base": "main", "branch": "nw/c1",
                     "worktree": str(self.wt)},
            "spec": {"rel_path": REL, "sha256_at_open":
                     hashlib.sha256(accepted.encode()).hexdigest()},
            "counters": {}, "cost": {}})

    def state(self, cid=CID):
        return store.read_state(self.cfg, cid)

    def set_state(self, value, **extra):
        store.write_state(self.cfg, CID, {**self.state(), "state": value, **extra})

    def start(self):
        assert RM.settle_remainders(self.cfg) == []

    def prepare(self):
        return CL.prepare_close(self.cfg, self.state(),
                                P.load_project_config(self.root / ".nw" / "project.yaml"))

    def merge(self, text=None):
        """What both paths to MERGED run, with `text` (else the worktree spec) on the base."""
        sha = _commit(self.root, REL, text or (self.wt / REL).read_text())
        state = self.state()
        state["close"] = {"merged_sha": sha}
        events = []
        Q._queue_remainders(self.cfg, state, events)
        for etype, payload in events:
            store.append_event(self.cfg, CID, etype, payload)
        state["state"] = "MERGED"
        store.write_state(self.cfg, CID, state)
        return events

    def ideas(self):
        ORG.invalidate_tasks_cache()
        return {t.heading: t for t in ORG.load_tasks(self.cfg) if t.is_idea}

    def parts(self):
        """`{title: campaign state}` of the queued parts."""
        by_id = {t.properties["ID"]: title for title, t in self.ideas().items()}
        return {by_id[c["idea"]["id"]]: c
                for c in store.list_campaigns(self.cfg, include_terminal=True)
                if c.get("kind") == "idea"}

    def ready(self, title):
        return Q.backlog_readiness(self.cfg, self.parts()[title])

    def events(self, etype):
        lines = (store.campaign_dir(self.cfg, CID) / "ledger.jsonl").read_text()
        import json
        rows = [json.loads(line) for line in lines.splitlines()]
        return [r for r in rows if r.get("type") == etype]


@pytest.fixture
def world(tmp_path, monkeypatch):
    return lambda **kw: World(tmp_path, monkeypatch, **kw)


def _after(campaign):
    return [e["ref"] for e in campaign.get("after") or []]


# ---- the notes ----------------------------------------------------------------------------------

@pytest.mark.parametrize("scope,needs,problem", [
    ("s", ["this"], None),
    ("s (needs: this)", ["this"], None),
    ("s (needs: none)", [], None),
    ("s (needs: idea-7; SPEC-0001)", ["IDEA-7", "SPEC-0001"], None),
    ("s (needs:  the  PAGE (v2) ; this)", ["The page (v2)", "this"], None),
    ("s `(needs: none)` is quoted", ["this"], None),
    ("s (needs: nothing known)", [], "names nothing known"),
    ("s (needs: none; this)", ["this"], "cannot be mixed"),
    ("s (needs: Loop)", ["Loop"], "cycle"),
    ("s (needs: a; b)", [], "names nothing known"),
    ("s (needs: x; y)", [], "`;`"),
    ("s (needs: this", [], "not closed"),
])
def test_remainder_notes(scope, needs, problem):
    body = (f"## Split remainders\n\n- Mine — {scope}\n- The page (v2) — p\n"
            "- Loop — l (needs: Mine)\n- x; y — z\n")
    entries = SM.parse_remainders(body)[0]
    got = SM.remainder_notes(entries[0], entries)
    assert got["needs"] == needs and got["project"] is None
    assert problem in got["problem"] if problem else got["problem"] is None


def test_project_note():
    entry = SM.parse_remainders("## Split remainders\n\n- T — s (project: other)\n")[0][0]
    assert SM.remainder_notes(entry)["project"] == "other"


# ---- the SPEC-0681 replay -----------------------------------------------------------------------

def test_replay(world):
    w = world()
    w.start()
    assert list(w.parts()) == [LANES] and _after(w.parts()[LANES]) == []
    assert (w.wt / REL).read_text() == w.text                    # no spec edit at start
    assert [e["when"] for e in w.events("remainders_queued")] == ["start"]
    assert w.ready(LANES) == (True, [])

    w.set_state("CLOSING")
    assert w.prepare().outcome is None
    merged = (w.wt / REL).read_text()
    ideas = w.ideas()
    for title, scope in ((PAGE, "the page (all of it)"), (LANES, "the layout (needs: none)")):
        assert f"- {ideas[title].properties['ID']} — {title} — {scope}" in merged
    spec = importlib.util.spec_from_file_location("_lint_702", ROOT / "tools/spec_lint.py")
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    body = SM.split_frontmatter(merged)[1]
    assert lint.parse_remainders(body)[1] == [] and SM.parse_remainders(body)[1] == []

    w.merge()
    parts = w.parts()
    page_id = ideas[PAGE].properties["ID"]
    assert set(parts) == {PAGE, LANES, GROUP}
    assert _after(parts[PAGE]) == [CID] and _after(parts[GROUP]) == [page_id]
    assert w.ready(PAGE) == (True, [])
    ready, why = w.ready(GROUP)
    assert not ready and page_id in why[0]
    for part in parts.values():
        assert (part["priority"], part["priority_set"], part["cohort"]) == (4, {"by": "human"}, "c1")
        assert part["lean_request"] == ["packet"]
    told = w.events("remainders_queued")[-1]
    assert told["when"] == "merge" and told["failed"] == []
    assert [q["campaign"] for q in told["queued"]] == [parts[PAGE]["id"], parts[GROUP]["id"]]
    idea = w.ideas()[GROUP]
    assert idea.state == "IDEA" and idea.properties["PROJECT"] == "demo"
    assert idea.properties["EPIC"] == "SPEC-0600"
    assert idea.properties["REMAINDER"] == "SPEC-0681 ideas group"
    assert idea.properties["AFTER"] == page_id
    summary = EX.idea_summary_text(w.cfg, idea)
    assert "the group" in summary and f"Split from SPEC-0681 (campaign {CID})." in summary
    assert len(w.sent) == 2 and page_id in w.sent[-1] and f"after {CID}" in w.sent[-1]
    shown = CliRunner().invoke(cli, ["campaign", "show", CID])
    assert shown.exit_code == 0 and "remainder" in shown.output and PAGE in shown.output

    w.merge()                                                    # twice adds nothing
    w.start()
    assert len(w.ideas()) == 3 and len(w.parts()) == 3 and len(w.sent) == 2


def test_the_record_survives_a_state_write_from_a_step_in_flight(world):
    w = world()
    stale = w.state()
    w.start()
    Q._transition(w.cfg, stale, "REVIEWING", "step_done")
    assert RM.load(w.cfg, CID)["early_done"] and RM.show_lines(w.cfg, w.state())


# ---- the close ----------------------------------------------------------------------------------

def test_redone_close_passes_and_other_edits_are_drift(world):
    w = world(state="CLOSING")
    assert w.prepare().outcome is None                           # the result is discarded
    stamped = (w.wt / REL).read_text()
    assert stamped != w.text and w.prepare().outcome is None
    assert CL.spec_guard(w.cfg, w.state())[0] and len(w.ideas()) == 3
    page = w.ideas()[PAGE].properties["ID"]
    for bad in (stamped.replace(f"- {page} — ", "- IDEA-999 — "),
                stamped.replace("the page (all of it)", "less"),
                stamped.replace(f"- {page} — {PAGE} — the page (all of it)",
                                f"- dropped: no — {PAGE}")):
        assert bad != stamped
        (w.wt / REL).write_text(bad)
        assert not CL.spec_guard(w.cfg, w.state())[0]


def test_a_filing_failure_never_blocks_the_close(world, monkeypatch):
    w = world(state="CLOSING")

    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(RM.OW, "add_idea", boom)
    assert w.prepare().outcome is None and (w.wt / REL).read_text() == w.text
    events = w.merge()
    assert [e[0] for e in events] == ["finding"] * 3 + ["remainders_queued"]
    assert "disk full" in w.sent[-1]


# ---- reuse, projects, abandonment ---------------------------------------------------------------

def test_reuse_through_supersedes_and_an_abandoned_part_stays_so(world):
    w = world()
    RM.OW.add_idea(w.cfg, "older", extra_props=[("REMAINDER", "SPEC-0500 lane layout")])
    w.start()
    assert list(w.parts()) == ["older"] and len(w.ideas()) == 1
    cid = w.parts()["older"]["id"]
    store.write_state(w.cfg, cid, {**w.state(cid), "state": "ABANDONED"})
    (store.campaign_dir(w.cfg, CID) / RM.RECORD).unlink()
    w.start()
    assert len(w.ideas()) == 1 and len(w.parts()) == 1
    assert RM.load(w.cfg, CID)["parts"]["lane layout"]["skipped"]


def _hand(w, heading, **props):
    """An idea a person filed, with no `:REMAINDER:`."""
    extra = [(k.upper(), v) for k, v in props.items() if k not in ("project", "epic")]
    return RM.OW.add_idea(w.cfg, heading, project=props.get("project", "demo"),
                          epic=props.get("epic"), extra_props=extra)[2]


@pytest.mark.parametrize("link", ["after", "epic"])
def test_an_idea_a_person_filed_for_a_part_is_used(world, link):
    """SPEC-0734"""
    w = world()
    own = _hand(w, "This work")
    w.set_state("IMPLEMENTING", idea={"id": own})
    iid = _hand(w, f"{LANES}: with an undo (part 2)", **{link: own if link == "after" else "SPEC-0600"})
    w.start()
    assert {i.properties["ID"] for i in w.ideas().values()} == {own, iid}
    assert RM.load(w.cfg, CID)["parts"]["lane layout"]["idea_id"] == iid
    w.start()
    assert len(w.ideas()) == 2 and len(w.parts()) == 1


@pytest.mark.parametrize("heading,props", [
    (f"{LANES}: x", {}),                                            # linked to nothing here
    (f"{LANES}: x", {"epic": "SPEC-0601"}),                         # another epic
    (f"{LANES}: x", {"epic": "SPEC-0600", "project": "other"}),     # another project
    (f"{LANES} and more", {"epic": "SPEC-0600"}),                   # another title
    (f"{LANES}: x", {"epic": "SPEC-0600", "remainder": "SPEC-0400 lane layout"}),
])
def test_an_unrelated_idea_is_not_taken_for_the_part(world, heading, props):
    w = world()
    _hand(w, heading, **props)
    w.start()
    assert set(w.ideas()) == {heading, LANES}


def test_two_ideas_for_one_part_are_not_guessed_between(world):
    w = world()
    for tail in ("a", "b"):
        _hand(w, f"{LANES}: {tail}", epic="SPEC-0600")
    w.start()
    assert LANES in w.ideas() and len(w.ideas()) == 3


def test_a_part_listed_by_an_epic_gets_that_epic(world, monkeypatch):
    """SPEC-0730: a Breakdown line is an epic link, so the queue does not record `none` over it."""
    from nightwright import spec_links
    monkeypatch.setattr(spec_links, "LINKS_REQUIRED_FROM", "2000-01-01")      # every idea is new
    w = world()
    (w.tmp / "internal").mkdir()
    w.cfg["specs_dir"] = str(w.tmp / "internal")            # so the epic below is demo's
    own = _hand(w, "This work")
    w.set_state("IMPLEMENTING", idea={"id": own})
    iid = _hand(w, f"{LANES}: with an undo", after=own)
    _commit(w.root, "docs/specs/0600-e.md", "---\nid: SPEC-0600\nkind: epic\n---\n\n"
            f"## Breakdown / sub-specs\n\n- [ ] existing {iid}\n")
    w.start()
    [part] = w.parts().values()
    assert (part["idea"]["id"], part["idea"]["epic"]) == (iid, "SPEC-0600")


def test_the_writer_sees_the_ideas_filed_next_to_its_own(world):
    w = world()
    own = _hand(w, "This work", epic="SPEC-0600")
    near = _hand(w, "Same epic", epic="SPEC-0600")
    waits = _hand(w, "Waits on this work", after=own)
    built = _hand(w, "Being built", epic="SPEC-0600", spec="SPEC-0700")
    _hand(w, "Another epic", epic="SPEC-0601")
    _hand(w, "leftovers, retitled by hand", epic="SPEC-0600", origin="review-leftover C-1")
    titled = _hand(w, "nwfug:C-2 [SPEC-0001] a title only", epic="SPEC-0600")     # SPEC-0857
    ORG.invalidate_tasks_cache()
    state = {"kind": "idea", "project": "demo", "idea": {"id": own, "epic": "SPEC-0600"}}
    lines = [ln for ln in RM.planned_text(w.cfg, state).splitlines() if ln.startswith("- ")]
    assert lines == [f"- {waits} — Waits on this work",
                     f"- {titled} — nwfug:C-2 [SPEC-0001] a title only",
                     f"- {built} — Being built (SPEC-0700)", f"- {near} — Same epic"]
    state["idea"]["source_request"] = "REQ-1"                       # a public spec: nothing private
    assert RM.planned_text(w.cfg, state) is None
    assert RM.planned_text(w.cfg, {"project": "demo", "idea": {"id": near, "epic": "none"}}) is None


def test_needs_across_projects(world):
    lines = ("- First — a (needs: none)\n"
             "- Second — b (project: other) (needs: First)\n"
             "- Done dep — c (project: other) (needs: SPEC-0001)\n"
             "- Live dep — d (project: other) (needs: SPEC-0002)\n"
             "- Bad dep — e (project: other) (needs: SPEC-0003)")
    w = world(lines=lines)
    for num, status in (("0001", "done"), ("0002", "accepted"), ("0003", "accepted")):
        _commit(w.root, f"docs/specs/{num}-d.md",
                f"---\nid: SPEC-{num}\nstatus: {status}\n---\n")
    live = "SPEC-0002-20261226-aaaa"
    store.campaign_dir(w.cfg, live).mkdir(parents=True)
    store.write_state(w.cfg, live, {"id": live, "spec_id": "SPEC-0002", "project": "demo",
                                    "state": "QUEUED", "repo": {"root": str(w.root)}})
    w.start()
    parts = w.parts()
    first = parts["First"]
    assert set(parts) == {"First", "Second", "Done dep", "Live dep"}
    assert parts["Second"]["project"] == "other"
    assert w.ideas()["Second"].properties["EPIC"] == "none"       # SPEC-0726: recorded at queue
    assert _after(parts["Done dep"]) == [] and _after(parts["Live dep"]) == [live]
    assert "AFTER" not in w.ideas()["Live dep"].properties
    assert "SPEC-0003" in RM.load(w.cfg, CID)["parts"]["bad dep"]["error"]
    assert not w.ready("Second")[0]
    store.write_state(w.cfg, first["id"], {**first, "state": "MERGED"})
    assert w.ready("Second") == (True, [])


def test_an_abandoned_parent_queues_no_dependent_part(world):
    w = world()
    w.start()
    w.set_state("ABANDONED")
    w.start()
    assert list(w.parts()) == [LANES]


# ---- the PR path --------------------------------------------------------------------------------

def test_the_pr_sweep_reads_the_merged_spec(world):
    w = world(state="CLOSING")
    assert w.prepare().outcome is None
    w.set_state("HANDED_OFF", close={"pr_url": "https://example.test/pr/1"})
    w.start()
    assert list(w.parts()) == [LANES]       # the independent part, once the close filed it
    page = w.ideas()[PAGE].properties["ID"]
    merged = (w.wt / REL).read_text().replace(
        f"- {page} — {PAGE} — the page (all of it)", f"- dropped: no — {PAGE}").replace(
        f" (needs: {PAGE.lower()})", "")
    sha = _commit(w.root, REL, merged)
    Q.sweep_handed_off(w.cfg, apply=True, view=lambda _url: {
        "state": "MERGED", "merge_sha": sha, "merged_at": "2026-12-26T00:00:00Z"})
    assert w.state()["state"] == "MERGED"
    assert set(w.parts()) == {LANES, GROUP} and _after(w.parts()[GROUP]) == [CID]
    assert RM.load(w.cfg, CID)["parts"][PAGE.lower()]["skipped"]


def test_an_unreadable_blob_is_one_finding_and_retried(world):
    w = world(state="MERGED")
    w.set_state("MERGED", close={"merged_sha": "0" * 40})
    events = []
    Q._queue_remainders(w.cfg, w.state(), events)
    assert [e[0] for e in events] == ["finding", "remainders_queued"]
    for etype, payload in events:
        store.append_event(w.cfg, CID, etype, payload)
    for _ in range(3):
        w.start()
    assert RM.load(w.cfg, CID)["merge_pending"] and w.parts() == {}
    (finding,) = w.events("finding")
    assert finding["severity"] == "major" and len(w.sent) == 1
    w.set_state("MERGED", close={"merged_sha": _commit(w.root, REL, w.text)})
    w.start()
    assert set(w.parts()) == {PAGE, LANES, GROUP}
    assert not RM.load(w.cfg, CID)["merge_pending"]
    assert "Write the id on the line" in w.sent[-1]


# ---- failures -----------------------------------------------------------------------------------

def test_a_lasting_failure_is_told_once(world):
    w = world(lines="- Far — f (project: nowhere) (needs: none)")
    for _ in range(10):
        w.start()
    assert len(w.sent) == 1 and len(w.events("remainders_queued")) == 1
    assert len(w.events("finding")) == 1 and "nowhere" in w.sent[0]
    idea = w.ideas()["Far"]
    RM.OW.set_property(w.cfg, idea, "SPEC", "SPEC-0009")         # skipped from now on
    w.start()
    w.start()
    assert RM.load(w.cfg, CID)["parts"]["far"]["skipped"] and len(w.sent) == 1


def test_a_changed_error_and_a_later_success_are_told(world, monkeypatch):
    w = world(lines="- Solo — s (needs: none)")
    real = Q.plan_add_idea
    why = ["one"]

    def plan(*a, **k):
        if why[0]:
            raise ValueError(why[0])
        return real(*a, **k)

    monkeypatch.setattr(Q, "plan_add_idea", plan)
    for error in ("one", "one", "two", "two", "", ""):
        why[0] = error
        w.start()
    assert [e["when"] for e in w.events("remainders_queued")] == [
        "start", "retry", "retry"]
    assert len(w.sent) == 3 and list(w.parts()) == ["Solo"]


def test_notify_none_sends_nothing(world):
    w = world()
    w.cfg["agentic"]["escalations"]["notify"] = "none"
    w.start()
    assert w.sent == [] and len(w.events("remainders_queued")) == 1


# ---- what does nothing --------------------------------------------------------------------------

@pytest.mark.parametrize("lines", [
    "None.",
    "- IDEA-5 — T — s\n- SPEC-0009 — U\n- dropped: no — V\n- deferred: IDEA-6 — later",
])
def test_tracked_lines_file_and_queue_nothing(world, lines):
    w = world(lines=lines)
    w.start()
    w.set_state("CLOSING")
    assert w.prepare().outcome is None
    assert w.merge() == [] and w.ideas() == {} and w.sent == []


@pytest.mark.parametrize("change", [
    {"kind": "split"}, {"kind": "merge"}, {"kind": "fixforward"}, {"spec_id": "PROJ-0001"},
    {"kind": "idea", "spec_id": None, "spec": {}},
])
def test_other_campaigns_do_nothing(world, change):
    w = world()
    store.write_state(w.cfg, CID, {**w.state(), **change})
    w.start()
    assert not RM.eligible(w.state()) and w.ideas() == {}


def test_the_writer_is_told_about_the_note():
    text = (ROOT / "src/nightwright/agentic/personas/spec_writer.md").read_text()
    assert "(needs: REF; REF)" in text and "(needs: none)" in text


# ---- the queue's own wiring ---------------------------------------------------------------------

def test_a_queue_merge_in_a_tick_queues_the_parts(world, monkeypatch):
    w = world(state="CLOSING")
    monkeypatch.setattr(RM, "settle_remainders", lambda _cfg: [])    # only the merge path
    Q.tick(w.cfg, admit=False)
    assert w.state()["state"] == "MERGED"
    assert set(w.parts()) == {PAGE, LANES, GROUP}


def test_a_tick_retries_a_part_that_failed_at_the_merge(world, monkeypatch):
    w = world(state="CLOSING")
    assert w.prepare().outcome is None
    real = Q.plan_add_idea
    page = w.ideas()[PAGE].properties["ID"]

    def plan(cfg, idea_id, **kw):
        if idea_id == page:
            raise ValueError("busy")
        return real(cfg, idea_id, **kw)

    monkeypatch.setattr(Q, "plan_add_idea", plan)
    w.merge()
    assert PAGE not in w.parts() and not RM.load(w.cfg, CID)["merge_pending"]
    monkeypatch.setattr(Q, "plan_add_idea", real)
    Q.tick(w.cfg, admit=False)
    assert _after(w.parts()[PAGE]) == [CID]
    assert w.events("remainders_queued")[-1]["when"] == "retry"


def test_the_notification_is_normal_urgency(world, monkeypatch):
    w = world()
    w.cfg["agentic"]["escalations"]["notify"] = "auto"
    seen = []

    def auto_argv(_title, body, *, urgency="normal", **_kw):
        seen.append(urgency)
        return "fake", ["fake", body], None

    monkeypatch.setattr(ES._notify_mod, "auto_argv", auto_argv)
    w.start()
    assert seen == ["normal"] and len(w.sent) == 1


def test_a_bad_note_and_its_dependent_are_filed_but_not_queued(world):
    w = world(lines="- Bad — b (needs: Nope)\n- Dep — d (needs: Bad)", state="CLOSING")
    w.start()
    assert w.prepare().outcome is None
    w.merge()
    for _ in range(3):
        w.start()
    assert set(w.ideas()) == {"Bad", "Dep"} and w.parts() == {}
    (told,) = w.events("remainders_queued")
    assert {f["title"] for f in told["failed"]} == {"Bad", "Dep"}
    assert "Nope" in w.sent[0] and "needs Bad" in w.sent[0]


def test_a_skipped_part_stays_unqueued_after_its_cause_is_gone(world):
    w = world(lines="- Solo — s (needs: none)")
    RM.OW.add_idea(w.cfg, "Solo", extra_props=[("REMAINDER", "SPEC-0681 solo"),
                                               ("SPEC", "SPEC-0009")])
    w.start()
    assert RM.load(w.cfg, CID)["parts"]["solo"]["skipped"]
    RM.OW.clear_property(w.cfg, w.ideas()["Solo"], "SPEC")
    w.start()
    assert w.parts() == {}


def test_one_campaigns_broken_record_does_not_stop_the_others(world):
    w = world()
    other = "SPEC-0001-20261226-zzzz"
    store.campaign_dir(w.cfg, other).mkdir(parents=True)
    store.write_state(w.cfg, other, {**w.state(), "id": other})
    (store.campaign_dir(w.cfg, other) / RM.RECORD).write_text("{")
    assert [cid for cid, _error in RM.settle_remainders(w.cfg)] == [other]
    assert list(w.parts()) == [LANES]


# ---- a merged spec that cannot be used ------------------------------------------------------------

@pytest.mark.parametrize("blob", [b"---\nid: [\n---\n\n## Split remainders\n\n- T - s\n", b"\xff\xfe"])
def test_a_broken_merged_spec_is_told_once(world, blob):
    w = world(state="MERGED")
    (w.root / REL).parent.mkdir(parents=True, exist_ok=True)
    (w.root / REL).write_bytes(blob)
    _git(w.root, "add", "-A")
    _git(w.root, "commit", "-q", "-m", "broken")
    w.set_state("MERGED", close={"merged_sha": _git(w.root, "rev-parse", "HEAD")})
    events = []
    Q._queue_remainders(w.cfg, w.state(), events)
    for etype, payload in events:
        store.append_event(w.cfg, CID, etype, payload)
    for _ in range(4):
        w.start()
    (finding,) = w.events("finding")
    assert finding["severity"] == "major" and len(w.sent) == 1
    assert RM.load(w.cfg, CID)["merge_pending"]
    w.set_state("MERGED", close={"merged_sha": _commit(w.root, REL, w.text)})
    w.start()
    record = RM.load(w.cfg, CID)
    assert set(w.parts()) == {PAGE, LANES, GROUP} and "read_error" not in record


def test_a_merged_commit_that_is_not_here_is_fetched(world):
    w = world(state="MERGED")
    up = w.tmp / "up"
    _git(w.tmp, "clone", "-q", str(w.root), str(up))
    _git(up, "config", "user.email", "t@example.test")
    _git(up, "config", "user.name", "t")
    _git(w.root, "remote", "add", "origin", str(up))
    w.set_state("MERGED", close={"merged_sha": _commit(up, REL, w.text)})
    events = []
    Q._queue_remainders(w.cfg, w.state(), events)
    assert set(w.parts()) == {PAGE, LANES, GROUP}


# ---- the close step's own edit ------------------------------------------------------------------

def test_a_stamped_accepted_copy_is_not_drift(world):
    w = world(state="CLOSING")
    assert w.prepare().outcome is None
    stamped = (w.wt / REL).read_text()
    lines = RM.stamped_lines(w.cfg, w.state())
    assert CL.spec_drift(stamped, stamped, stamped=lines) == []
    assert CL.spec_drift(stamped, w.text, stamped=lines) == []
    assert CL.spec_drift(stamped, stamped.replace("- IDEA-", "- IDEA-9"), stamped=lines)
    (store.campaign_dir(w.cfg, CID) / CL.SPEC_AT_OPEN).write_text(stamped)     # re-snapshot
    state = w.state()
    state["spec"]["sha256_at_open"] = hashlib.sha256(stamped.encode()).hexdigest()
    assert CL.spec_guard(w.cfg, state)[0]


@pytest.mark.parametrize("written", [True, False])
def test_an_interrupted_or_failed_spec_write(world, monkeypatch, written):
    w = world(state="CLOSING")
    real = Path.write_bytes

    def write_bytes(path, data):
        if path != w.wt / REL:
            return real(path, data)
        if written:
            real(path, data)
            raise RuntimeError("interrupted")
        raise OSError("read-only")

    monkeypatch.setattr(Path, "write_bytes", write_bytes)
    assert w.prepare().outcome is None
    assert ((w.wt / REL).read_text() != w.text) is written
    assert CL.spec_guard(w.cfg, w.state())[0]
    if not written:
        assert "line not written" in RM.load(w.cfg, CID)["parts"][LANES.lower()]["error"]


@pytest.mark.parametrize("hand_edited", [False, True])
def test_after_follows_the_merged_needs_unless_a_person_changed_it(world, hand_edited):
    w = world(lines="- Part — p (needs: IDEA-001; IDEA-002)", state="CLOSING")
    for title in ("first", "second", "third"):
        RM.OW.add_idea(w.cfg, title)
    assert w.prepare().outcome is None
    part = w.ideas()["Part"]
    assert part.properties["AFTER"] == "IDEA-001 IDEA-002"
    if hand_edited:
        RM.OW.set_property(w.cfg, part, "AFTER", "IDEA-003")
    w.merge((w.wt / REL).read_text().replace("IDEA-001; IDEA-002", "IDEA-001"))
    want = "IDEA-003" if hand_edited else "IDEA-001"
    assert w.ideas()["Part"].properties["AFTER"] == want
    assert _after(w.parts()["Part"]) == (["IDEA-001", "IDEA-003"] if hand_edited
                                         else ["IDEA-001"])


# ---- SPEC-0807: the `:EPIC:` copied from a qualified `parent` -------------------------------------

@pytest.mark.parametrize("child_epic,owner,want", [
    (False, "Meta-Tools", "SPEC-0785"),     # the bare id means the same epic in the child's repo
    (True, "Meta-Tools", "none"),           # the child's repo has its own epic with that number
    (False, "third", "none"),               # a third project's epic: a bare id cannot reach it
])
def test_a_part_and_a_follow_up_of_a_qualified_parent(tmp_path, child_epic, owner, want):
    from identity_fixtures import Store
    from nightwright.agentic import followups as FU
    ORG.invalidate_tasks_cache()
    s = Store(tmp_path)
    s.cfg["org_todo_keywords"] = ["TODO", "IDEA", "|", "DONE"]
    board = s.board / "docs" / "specs"
    s.cfg["outbox_targets"]["third"] = {"repo_path": str(tmp_path / "third")}
    s.epic("SPEC-0785", where=None if owner == "Meta-Tools" else
           tmp_path / "third" / "docs" / "specs")
    if child_epic:
        s.epic("SPEC-0785", where=board)
    s.spec("SPEC-0002", where=board, parent=f"{owner}/SPEC-0785")
    state = {"id": "c", "project": "boardwright", "spec_id": "SPEC-0002",
             "repo": {"root": str(s.board)}, "spec": {"rel_path": "docs/specs/0002-s.md"}}

    def epic_of(iid):
        ORG.invalidate_tasks_cache()
        return Q._idea_task(s.cfg, iid).properties.get("EPIC") or "none"

    part = {"key": "the rest", "title": "The rest", "scope": "more", "project": "boardwright"}
    iid = RM._file_one(s.cfg, state, {"parent": f"{owner}/SPEC-0785"}, part, "")
    assert epic_of(iid) == want
    _events, summary = FU.file_out_of_scope(s.cfg, state, {}, [
        {"severity": "major", "title": "A later thing", "origin": "later", "key": "k1",
         "detail": "d", "reviewer": "r", "file": "f"}])
    assert epic_of(summary["idea_id"]) == want, (_events, summary)
