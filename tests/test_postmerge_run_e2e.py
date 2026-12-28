"""SPEC-0827: the queue runs post-merge checks. Temp config and data dirs, temp repos, the fake
runner or a stub runner."""
import datetime as dt
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import waits
import yaml
from test_postmerge_checks import (CID, REL, SPEC, _commit, _git, _idea, _prepare, _record,
                                   _world)

from nightwright import org as ORG
from nightwright import postmerge as PM
from nightwright.agentic import git_net as GN
from nightwright.agentic import git_net as GN
from nightwright.agentic import auto_decisions as AD
from nightwright.agentic import gitops as G
from nightwright.agentic import lease as L
from nightwright.agentic import persona_gate as PG
from nightwright.agentic import postcheck as PC
from nightwright.agentic import project as P
from nightwright.agentic import queue as Q
from nightwright.agentic import runner as R
from nightwright.agentic import runproc as RP
from nightwright.agentic import store
from nightwright.agentic.dashboard import campaign as DC
from nightwright.agentic.dashboard import ideas_build as IB
from nightwright.config import load_config

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parent.parent
YAML = ("schema: nw.project.v1\nproject: demo\nbase: main\n"
        "gates:\n  - {name: g, cmd: 'true', timeout_s: 30, required: true}\n"
        "merge:\n  policy: merge\n  regenerate:\n"
        f"    - {{path: docs/LEDGER.md, cmd: 'cp {REL} docs/LEDGER.md'}}\n")


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A MERGED campaign with one pending check (no `check` key) and its follow-up idea."""
    for name in ("CONFIG", "DATA", "CACHE"):
        monkeypatch.setenv(f"NW_{name}_DIR", str(tmp_path / name.lower()))
    (tmp_path / "config").mkdir()
    script = tmp_path / "script.json"
    monkeypatch.setenv("NW_AGENTIC_RUNNER", "fake")
    monkeypatch.setenv("NW_AGENTIC_FAKE_SCRIPT", str(script))
    root = tmp_path / "root"

    class World:
        def configure(self, checks=None, **agentic):
            agentic.setdefault("auto_decisions", {"accept_postmerge": True})
            agentic["post_merge_checks"] = {"enabled": True, **(checks or {})}
            (tmp_path / "config" / "config.yaml").write_text(yaml.safe_dump({
                "agentic": agentic, "org_files": [str(tmp_path)],
                "org_ideas_file": str(tmp_path / "ideas.org"),
                "specs_dir": str(root / "docs" / "specs"),
                "outbox_targets": {"demo": {"repo_path": str(root)}}}))
            self.cfg = load_config()
            return self.cfg

        def script(self, *entries):
            script.write_text(json.dumps([{"persona": PC.PERSONA, "cost_usd": 0.2, **e}
                                          for e in entries]))

        def state(self):
            return store.read_state(self.cfg, CID)

        def check(self):
            return _record(self.cfg).get("check") or {}

        def set(self, **fields):
            st = self.state()
            st.update(fields)
            store.write_state(self.cfg, CID, st)

        def set_check(self, **check):
            st = self.state()
            st["deferrals"][0]["check"] = check
            store.write_state(self.cfg, CID, st)

        def spec(self):
            return _git(root, "show", f"main:{REL}")

        def line(self):
            [entry] = PM.entries(self.spec())
            return entry

        def due(self, **kw):
            return PC.due(self.cfg, **{"code_sha": None, "code_root": None, **kw})

    w = World()
    w.tmp, w.root = tmp_path, root
    cfg = w.configure()
    _world(tmp_path, cfg)
    _commit(root, ".nw/project.yaml", YAML)
    _commit(root, "docs/LEDGER.md", "old\n")
    wt = tmp_path / "wt"
    _git(wt, "rebase", "main")
    st = store.read_state(cfg, CID)
    assert _prepare(cfg, root, st).outcome is None
    w.before_merge = _git(root, "rev-parse", "HEAD")
    _git(root, "merge", "--ff-only", "nw/c1")
    w.merged = _git(root, "rev-parse", "HEAD")
    st = {**store.read_state(cfg, CID), "state": "MERGED", "close": {"merged_sha": w.merged}}
    store.write_state(cfg, CID, st)
    assert AD.settle_followups(cfg) == []
    w.idea = _record(cfg)["idea_id"]
    assert w.line()["state"] == "pending" and "check" not in _record(cfg)
    return w


def _says(outcome, evidence="run 12 passed", reason="seen", **extra):
    return {"verdict": {"outcome": outcome, "evidence": evidence, "reason": reason, **extra}}


def _result(verdict=None, **fields):
    return R.RunResult(**{"exit_code": 0, "timed_out": False, "interrupted": False,
                          "duration_s": 0.0, "is_error": False, "cost_usd": 0.2,
                          "verdict": verdict, "verdict_ok": verdict is not None, **fields})


class Stub:
    """A runner that returns `result`; with `block`, only once it is signalled."""
    detachable = False

    def __init__(self, result=None, block=False, launched=True):
        self.result, self.reqs, self.signals = result, [], []
        self.launched = launched                    # whether `claude` itself ever ran
        self.signalled = threading.Event()
        if not block:
            self.signalled.set()

    def run(self, req, *, hooks=None):
        self.reqs.append(req)
        self.cwd_existed = (req.cwd / REL).is_file()
        self.head = _git(req.cwd, "rev-parse", "HEAD")     # what the checker reads
        if self.launched:
            (req.run_dir / "child.json").write_text("{}")
        assert self.signalled.wait(30)
        return self.result or _result(interrupted=True, is_error=True, cost_usd=None)

    def signal(self, run_dir, *, kill):
        self.signals.append(kill)
        self.signalled.set()


def _spent(cfg):
    return PC.spent(cfg, dt.date.today().isoformat())


def _bugs(w):
    ORG.invalidate_tasks_cache()
    return [t for t in ORG.load_tasks(w.cfg)
            if t.is_idea and f"[checkfail {CID} AC2]" in t.heading]


def _notes(w):
    return [e["text"] for e in store.read_ledger(w.cfg, CID, types=["note"])
            if e["text"].startswith("post-merge check")]


def _journal(w, kind):
    path = Path(w.cfg["data_dir"])
    return [r for p in path.rglob("runner.jsonl") for r in map(json.loads, p.read_text()
                                                               .splitlines())
            if r.get("kind") == kind or r.get("event") == kind or r.get("type") == kind]


# ---- results ----------------------------------------------------------------------------------

def test_passed_is_committed_on_base_and_closes_the_idea(world):
    world.script(_says("passed"))
    Q.tick(world.cfg)
    entry = world.line()
    assert (entry["state"], entry["evidence"]) == ("passed", "run 12 passed")
    assert "- [x] (post-merge)" in world.spec()
    assert "run 12 passed" in _git(world.root, "show", "main:docs/LEDGER.md")
    assert _git(world.root, "log", "-1", "--format=%s") == f"nw({CID}): post-merge check AC2 passed"
    assert "nw/postcheck" not in _git(world.root, "branch")
    assert len(_git(world.root, "worktree", "list").splitlines()) == 2      # root and `wt`
    assert (world.check()["state"], world.check()["attempts"], world.check()["cost_usd"]) == \
        ("recorded", 1, 0.2)
    assert _spent(world.cfg) == 0.2
    assert any("AC2: passed" in n for n in _notes(world))
    assert len(_journal(world, "postmerge_check")) == 1
    Q.tick(world.cfg)                                       # the script has no second run
    assert _idea(world.cfg, world.idea).state == "RESEARCHED"
    assert not store.list_campaigns(world.cfg) and not _bugs(world)


def test_failed_files_one_unqueued_bug(world):
    world.script(_says("failed", evidence="it broke"))
    for _ in range(3):
        Q.tick(world.cfg)
    assert world.line()["state"] == "failed" and "- [ ] (post-merge)" in world.spec()
    [bug] = _bugs(world)
    assert not store.list_campaigns(world.cfg, idea_id=bug.id)
    assert world.state()["state"] == "MERGED" and world.state().get("park") is None


@pytest.mark.parametrize("why", ["closing", "dirty", "off_base"])
def test_recording_waits_then_runs_no_second_agent(world, why):
    world.script(_says("passed"))                       # one entry: a second run would raise
    other = "SPEC-0002-20261226-beef"
    store.campaign_dir(world.cfg, other).mkdir(parents=True)

    def block(on):
        if why == "closing":
            store.write_state(world.cfg, other, {
                "id": other, "state": "CLOSING" if on else "MERGED", "project": "demo",
                "repo": {"root": str(world.root)}})
        elif why == "dirty":
            (world.root / REL).write_text(world.spec() + ("\nx\n" if on else "\n"))
        else:
            _git(world.root, "checkout", "-q", "-B" if on else "-q",
                 *(["side"] if on else ["main"]))

    block(True)
    head = _git(world.root, "rev-parse", "main")
    pool = Q.StepPool()
    stub = Stub(_result(_says("passed")["verdict"]))
    PC.step(world.cfg, pool, may_start=True, wait=True, runner=stub)
    PC.step(world.cfg, pool, may_start=True, wait=True, runner=stub)
    assert world.check()["state"] == "recording" and world.check()["reason"]
    assert _git(world.root, "rev-parse", "main") == head and len(stub.reqs) == 1
    block(False)
    if why == "dirty":
        _git(world.root, "checkout", "--", REL)
    PC.step(world.cfg, pool, may_start=True, wait=True, runner=stub)
    assert world.line()["state"] == "passed" and len(stub.reqs) == 1
    pool.shutdown()


def test_a_line_recorded_meanwhile_drops_the_result(world):
    world.set_check(state="recording", attempts=1,
                    result={"outcome": "failed", "evidence": "e", "date": "2026-12-28"})
    text = PM.record_result(world.spec() + "\n", "AC2", passed=True, date="2026-12-28",
                            evidence="by hand")
    _commit(world.root, REL, text)
    head = _git(world.root, "rev-parse", "HEAD")
    PC.record(world.cfg)
    assert world.check()["result"] is None and world.check()["state"] == "recorded"
    assert _git(world.root, "rev-parse", "HEAD") == head
    assert world.line()["evidence"] == "by hand"


@pytest.mark.parametrize("blocked", [False, True])
def test_push_after_merge_and_a_failed_push(world, monkeypatch, blocked):
    origin = world.tmp / "origin.git"
    _git(world.tmp, "init", "-q", "--bare", "-b", "main", str(origin))
    _git(world.root, "remote", "add", "origin", str(origin))
    _commit(world.root, ".nw/project.yaml",
            YAML.replace("  policy: merge\n", "  policy: merge\n  push_after_merge: true\n"))
    world.script(_says("passed"))
    Q.tick(world.cfg)
    assert _git(origin, "rev-parse", "main") == _git(world.root, "rev-parse", "main")
    shutil.rmtree(origin)                                   # the next push fails
    if blocked:                                 # SPEC-0859: nothing more is journalled
        def refused(*a, **k):
            raise GN.SignInBlocked(["git", "push"], 1, "could not sign in")
        monkeypatch.setattr(GN, "push_branch", refused)
    state = world.state()
    _commit(world.root, REL, world.spec().replace("- [x] (post-merge)", "- [ ] (post-merge)")
            .replace("AC2 — passed " + world.line()["date"], "AC2 — pending")
            .replace(" — evidence: run 12 passed", "") + "\n")
    world.set(deferrals=state["deferrals"])
    world.set_check(state="recording",
                    result={"outcome": "passed", "evidence": "e", "date": "2026-12-28"})
    PC.record(world.cfg)
    assert world.check()["state"] == "recorded" and world.line()["state"] == "passed"
    assert len(_journal(world, "postmerge_check_push_failed")) == (0 if blocked else 1)


def test_a_failing_ledger_command_keeps_the_result(world):
    _commit(world.root, ".nw/project.yaml", YAML.replace(f"cp {REL} docs/LEDGER.md", "false"))
    world.script(_says("passed"))                           # one run only
    Q.tick(world.cfg)
    assert world.check()["state"] == "recording" and world.check()["reason"]
    assert world.line()["state"] == "pending" and "nw/postcheck" not in _git(world.root, "branch")
    _commit(world.root, ".nw/project.yaml", YAML)
    Q.tick(world.cfg)
    assert world.line()["state"] == "passed"


# ---- when it is due and when it starts ---------------------------------------------------------

def test_due_rules(world, monkeypatch):
    cfg = world.cfg
    assert [r["key"] for _s, r, _c in world.due()] == ["AC2"]
    first = _git(world.root, "rev-list", "--max-parents=0", "HEAD")
    assert world.due(code_root=world.root, code_sha=first) == []          # not in running code
    assert world.due(code_root=world.root, code_sha=None) == []
    assert world.due(code_root=world.root, code_sha=world.merged)
    _git(world.root, "checkout", "-q", "-b", "side")
    _commit(world.root, "side.txt", "x")
    side = _git(world.root, "rev-parse", "HEAD")
    _git(world.root, "checkout", "-q", "main")
    world.set(close={"merged_sha": side})                                 # not in the base
    assert world.due() == [] and PC.view(cfg, world.state())[0]["reason"] == "not live"
    world.set(close={"merged_sha": world.merged})

    store.campaign_dir(cfg, "SPEC-0003-20261226-c9c9").mkdir(parents=True)
    live = {"id": "SPEC-0003-20261226-c9c9", "idea": {"id": world.idea}}
    store.write_state(cfg, live["id"], {**live, "state": "QUEUED"})
    assert world.due() == []
    assert PC.view(cfg, world.state())[0]["reason"] == "idea has a live campaign"
    store.write_state(cfg, live["id"], {**live, "state": "MERGED"})

    world.cfg = world.configure({"enabled": False})
    assert world.due() == [] and PC.view(world.cfg, world.state())[0]["reason"] == "feature off"
    world.cfg = world.configure()
    _commit(world.root, ".nw/project.yaml", YAML.replace("policy: merge", "policy: pr"))
    # SPEC-0852: a pull request project reads the remote base, which this repository lacks
    assert world.due() == [] and PC.view(world.cfg, world.state())[0]["reason"] == "not live"
    _commit(world.root, ".nw/project.yaml", YAML)
    assert world.due()
    _commit(world.root, REL, world.spec().replace("status: ", "status: superseded #") + "\n")
    assert world.due() == []


def test_order_is_by_next_time_and_skips_the_future(world):
    future = (dt.datetime.now().astimezone() + dt.timedelta(hours=1)).isoformat()
    world.set_check(state="not_yet", next_at=future)
    assert world.due() == []
    world.set_check(state="not_yet", next_at="2026-01-01T00:00:00+00:00")
    assert world.due()


def test_room_for_a_check():
    idle = {"id": "a", "state": "MERGED"}
    wanting = {"id": "b", "state": "IMPLEMENTING"}
    holding = {**wanting, "slot": {"since": "x"}}
    queued = {"id": "q", "state": "QUEUED"}
    assert Q._post_merge_room([idle], [], set(), 1)
    assert not Q._post_merge_room([wanting], [], set(), 3)          # it wants a slot
    assert not Q._post_merge_room([holding], [], set(), 1)          # no slot free
    assert Q._post_merge_room([holding], [], set(), 2)
    assert not Q._post_merge_room([queued], ["q"], set(), 3)        # ready, still queued
    assert Q._post_merge_room([queued], [], set(), 3)               # blocked: wants nothing
    held = {**queued, "park_requested": {"by": "human", "reason": "x"}}
    assert Q.hold_of(held) and Q._post_merge_room([held], ["q"], set(), 3)


@pytest.mark.parametrize("why", ["no_slot", "not_admitting", "usage", "code", "running"])
def test_a_tick_that_may_not_start(world, monkeypatch, why):
    world.script()                                          # any run would fail the check
    pool = None
    if why == "no_slot":
        monkeypatch.setattr(Q, "slots_for", lambda cfg: 0)
    elif why == "usage":
        PG.note_usage(world.cfg, spec_review=True)
    elif why == "code":
        monkeypatch.setattr(PC.CW, "code_checkout", lambda: world.root)
        first = _git(world.root, "rev-list", "--max-parents=0", "HEAD")
        monkeypatch.setattr(PC.git, "rev_parse", lambda *a, **k: first)
    if why == "running":
        pool = Q.StepPool()
        stub = Stub(block=True)
        PC.step(world.cfg, pool, may_start=True, runner=stub)
        PC.step(world.cfg, pool, may_start=True, runner=stub)
        assert pool.check and len(stub.reqs) <= 1
        assert pool.slot_flights() == set() and pool.ids() == set()     # no campaign slot
        assert Q._active_count(world.cfg) == 0
        stub.signalled.set()
        pool.check["future"].exception()
        assert len(stub.reqs) == 1
        pool.shutdown()
        return
    Q.tick(world.cfg, admit=why != "not_admitting")
    assert world.check() == {} and world.line()["state"] == "pending"


def test_a_cursor_only_usage_pause_does_not_hold_checks(world):
    PG.note_usage(world.cfg)
    world.script(_says("passed"))
    Q.tick(world.cfg)
    assert world.line()["state"] == "passed"


# ---- other outcomes, state and limits ----------------------------------------------------------

def _hours_until(stamp):
    return (dt.datetime.fromisoformat(stamp)
            - dt.datetime.now().astimezone()).total_seconds() / 3600


def test_not_yet_backs_off_and_stops(world):
    world.cfg = world.configure({"attempts": 3, "retry_hours": 6})
    for attempts, hint, hours in ((1, 0, 6), (2, 2000, 720)):
        world.script(_says("not_yet", reason="needs time", retry_after_hours=hint))
        shutil.rmtree(Path(world.cfg["data_dir"]) / "postcheck" / "runs", ignore_errors=True)
        Q.tick(world.cfg)
        check = world.check()
        assert (check["state"], check["reason"], check["attempts"]) == \
            ("not_yet", "needs time", attempts)
        assert hours - 0.1 < _hours_until(check["next_at"]) <= hours
        world.set_check(**{**check, "next_at": None})
    world.script(_says("not_yet", reason="still"))
    shutil.rmtree(Path(world.cfg["data_dir"]) / "postcheck" / "runs")
    Q.tick(world.cfg)
    assert (world.check()["state"], world.check()["attempts"]) == ("stopped", 3)
    assert world.due() == [] and world.line()["state"] == "pending"


def test_person_only_never_runs_again(world):
    world.script(_says("person_only", reason="needs a login"))
    Q.tick(world.cfg)
    Q.tick(world.cfg)
    check = world.check()
    assert (check["state"], check["reason"], check["attempts"], check["next_at"]) == \
        ("person_only", "needs a login", 1, None)
    assert world.due() == [] and world.line()["state"] == "pending"


@pytest.mark.parametrize("entry, reason", [
    ({"timed_out": True, **_says("failed")}, "timed out"),
    ({"exit_code": 1, **_says("failed")}, "failed"),
    ({"verdict": {"outcome": "maybe"}}, "schema"),
    (_says("failed", evidence="  "), "without evidence"),
    (_says("passed", evidence=""), "without evidence")])
def test_an_error_records_no_result(world, entry, reason):
    world.script(entry)
    head = _git(world.root, "rev-parse", "HEAD")
    Q.tick(world.cfg)
    check = world.check()
    assert (check["state"], check["attempts"], check["result"]) == ("error", 1, None)
    assert reason in check["reason"] and check["next_at"]
    assert world.state()["state"] == "MERGED" and not world.state().get("park")
    assert _git(world.root, "rev-parse", "HEAD") == head and not _bugs(world)


def _step(world, stub):
    pool = Q.StepPool()
    PC.step(world.cfg, pool, may_start=True, wait=True, runner=stub)
    pool.shutdown()


def test_an_unreported_cost_counts_the_reservation(world):
    world.cfg = world.configure({"check_usd": 1.5})
    stub = Stub(_result(timed_out=True, cost_usd=None))
    _step(world, stub)
    assert (world.check()["cost_usd"], world.check()["reserved_usd"], _spent(world.cfg)) == \
        (1.0, 0.0, 1.0)
    assert stub.reqs[0].max_budget_usd == 1.0
    world.set_check(**{**world.check(), "next_at": None})
    stub = Stub(_result(timed_out=True, cost_usd=None))
    _step(world, stub)
    assert stub.reqs[0].max_budget_usd == 0.5                      # what is left of check_usd
    assert (world.check()["state"], world.check()["cost_usd"]) == ("stopped", 1.5)
    assert world.due() == []


@pytest.mark.parametrize("result, reason", [
    (_result(exit_code=-1, is_error=True, cost_usd=None, result_text="no claude"),
     "did not start"),
    (_result(exit_code=1, is_error=True, cost_usd=None,
             result_text="You've hit your 5-hour limit"), "usage limit"),
    (_result(interrupted=True, is_error=True, cost_usd=0.3), "ended the run")])
def test_runs_that_count_no_attempt(world, result, reason):
    _step(world, Stub(result, launched=reason != "did not start"))
    check = world.check()
    assert (check["state"], check["attempts"], check["reserved_usd"]) == ("waiting", 0, 0.0)
    assert reason in check["reason"]
    want = {"did not start": 0.0, "usage limit": 1.0, "ended the run": 0.3}[reason]
    assert (check["cost_usd"], _spent(world.cfg)) == (want, want)


def test_a_backend_that_raises_releases_the_reservation(world):
    class Broken(Stub):
        def run(self, req, *, hooks=None):
            raise FileNotFoundError("claude")

    _step(world, Broken())
    check = world.check()
    assert (check["state"], check["attempts"], check["cost_usd"], _spent(world.cfg)) == \
        ("waiting", 0, 0.0, 0.0)
    assert "claude" in check["reason"] and check["next_at"]


@pytest.mark.parametrize("result", [
    _result(interrupted=True, is_error=True, cost_usd=None),
    _result(exit_code=1, is_error=True, cost_usd=1.0,
            result_text="You've hit your 5-hour limit")], ids=["cut", "usage_limit"])
def test_uncounted_runs_that_use_up_check_usd_stop_the_check(world, result):
    world.set_check(attempts=1, cost_usd=2.0)
    _step(world, Stub(result))
    check = world.check()
    assert (check["state"], check["attempts"], check["cost_usd"], check["next_at"]) == \
        ("stopped", 1, 3.0, None)
    [line] = [x for x in AD.show_lines(world.cfg, world.state()) if x.startswith("check AC2")]
    assert line.startswith("check AC2: stopped — ") and check["reason"] in line


@pytest.mark.parametrize("launched, charged", [(False, 0.0), (True, 1.0)])
def test_a_run_cut_before_claude_ran_costs_nothing(world, monkeypatch, launched, charged):
    stub = Stub(block=True, launched=launched)
    monkeypatch.setattr(PC, "_signal", stub.signal)
    pool = Q.StepPool()
    PC.step(world.cfg, pool, may_start=True, runner=stub)
    deadline = time.monotonic() + 20
    while not stub.reqs:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    PC.terminate(world.cfg, pool)
    pool.shutdown()
    check = world.check()
    assert (check["state"], check["attempts"], check["cost_usd"], _spent(world.cfg)) == \
        ("waiting", 0, charged, charged)


def test_a_launched_run_that_vanished_is_charged(world):
    _step(world, Stub(_result(exit_code=-1, is_error=True, cost_usd=None)))
    check = world.check()
    assert (check["state"], check["attempts"], check["cost_usd"]) == ("error", 1, 1.0)


def _second(world, cid, keys, merged_at, **check):
    """Another MERGED campaign with a pending line per key."""
    rel = f"docs/specs/{cid[:9]}.md"
    lines = "\n".join(PM.render_line(k, cid, "look") for k in keys)
    _commit(world.root, rel, f"---\nstatus: done\n---\n\n## Post-merge checks\n\n{lines}\n")
    store.campaign_dir(world.cfg, cid).mkdir(parents=True)
    store.write_state(world.cfg, cid, {
        "id": cid, "state": "MERGED", "project": "demo", "spec": {"rel_path": rel},
        "repo": {"root": str(world.root), "base": "main"},
        "close": {"merged_sha": world.merged, "at": merged_at},
        "deferrals": [{"key": k, "text": "t", "how_to_check": "look", "idea_id": None,
                       **({"check": dict(check)} if check else {})} for k in keys]})


def test_two_due_records_start_one_run(world):
    other = "SPEC-0002-20261226-beef"
    _second(world, other, ["AC1"], "2026-01-01T00:00:00+00:00")
    assert len(world.due()) == 2
    pool, stub = Q.StepPool(), Stub(block=True)
    PC.step(world.cfg, pool, may_start=True, runner=stub)
    PC.step(world.cfg, pool, may_start=True, runner=stub)
    running = pool.check["cid"]
    stub.signalled.set()
    pool.check["future"].exception()
    pool.shutdown()
    assert len(stub.reqs) == 1 and running == other
    assert world.check() == {}


def test_due_order_is_next_time_else_merge_time_then_number(world):
    world.set(close={"merged_sha": world.merged, "at": "2026-01-09T00:00:00+00:00"})
    _second(world, "SPEC-0002-20261226-beef", ["AC10", "AC2"], "2026-01-05T00:00:00+00:00")
    _second(world, "SPEC-0003-20261226-cafe", ["AC1"], "2026-01-01T00:00:00+00:00",
            next_at="2026-01-07T00:00:00+00:00")
    _second(world, "SPEC-0004-20261226-f00d", ["AC1"], "2026-01-08T00:00:00+00:00",
            next_at="2026-01-03T00:00:00+00:00")
    assert [(s["id"][:9], r["key"]) for s, r, _c in world.due()] == [
        ("SPEC-0004", "AC1"), ("SPEC-0002", "AC2"), ("SPEC-0002", "AC10"),
        ("SPEC-0003", "AC1"), ("SPEC-0001", "AC2")]


def test_a_broken_record_is_skipped_and_journaled(world):
    bad = "SPEC-0002-20261226-beef"
    _second(world, bad, ["AC1"], "2026-01-01T00:00:00+00:00", attempts="many")
    assert [s["id"] for s, _r, _c in world.due()] == [CID]
    [row] = _journal(world, "postmerge_check_skipped")
    assert row["campaign"] == bad and "ValueError" in row["error"]


def test_the_view_shows_a_result_over_an_older_state(world):
    world.set_check(state="not_yet", reason="needs time", next_at="2027-01-01T00:00:00+00:00",
                    attempts=1)
    st = world.state()
    st["deferrals"][0]["passed"] = {"date": "2026-12-28", "ref": "main"}
    [fact] = PC.view(world.cfg, st)
    assert (fact["state"], fact["reason"], fact["next_at"], fact["attempts"]) == \
        ("recorded", "passed", None, 1)


def test_the_view_uses_the_watched_code(world, monkeypatch):
    monkeypatch.setattr(PC.CW, "code_checkout", lambda: world.root)
    first = _git(world.root, "rev-list", "--max-parents=0", "HEAD")
    lease = {"code_sha": first}
    monkeypatch.setattr(PC.L, "lease_status", lambda cfg: lease)
    assert PC.view(world.cfg, world.state())[0]["reason"] == "not live"
    lease["watched_sha"] = world.merged
    assert PC.view(world.cfg, world.state())[0]["reason"] == ""


def test_a_reexec_drops_the_old_images_watched_code(world, monkeypatch):
    monkeypatch.setattr(PC.CW, "code_checkout", lambda: world.root)
    first = _git(world.root, "rev-list", "--max-parents=0", "HEAD")
    old = L.acquire(world.cfg)
    old.update_info(code_sha=first, watched_sha=first)       # before the merge
    monkeypatch.setenv(L.HANDOVER_ENV, old.handover()[L.HANDOVER_ENV])
    seen = []

    def on_tick(report):
        lease = L.lease_status(world.cfg)
        seen.append((lease["watched_sha"], lease["code_sha"],
                     PC.view(world.cfg, world.state())[0]["reason"]))

    Q.run(world.cfg, once=True, code_root=world.root, on_tick=on_tick)
    assert seen == [(None, _git(world.root, "rev-parse", "HEAD"), "")]


@pytest.mark.parametrize("moved, runs", [("src/nightwright/a.py", 0), ("notes.md", 1),
                                         (None, 0)], ids=["code", "docs", "diff_failed"])
def test_no_check_starts_once_the_runners_code_has_moved(world, moved, runs):
    code = world.tmp / "code"
    code.mkdir()
    _git(code, "init", "-q", "-b", "main")
    _commit(code, "src/nightwright/a.py", "1\n")
    pool, stub = Q.StepPool(), Stub(_result(_says("not_yet")["verdict"]))
    pool.watch_root, pool.code_sha = code, _git(code, "rev-parse", "HEAD")
    if moved:
        _commit(code, moved, "2\n")
    else:
        pool.code_sha = "0" * 40                            # a sha git cannot diff from
    PC.step(world.cfg, pool, may_start=True, wait=True, runner=stub)
    pool.shutdown()
    assert len(stub.reqs) == runs and _spent(world.cfg) == 0.2 * runs


def test_the_loop_starts_no_check_in_the_tick_that_moved_its_code(world, monkeypatch):
    code = world.tmp / "code"
    code.mkdir()
    _git(code, "init", "-q", "-b", "main")
    _commit(code, "src/nightwright/a.py", "1\n")
    settle, moved = Q.AD.settle_postmerge, []

    def merge_during_the_tick(cfg):
        if not moved:
            _commit(code, "src/nightwright/a.py", "2\n")
            moved.append(True)
        return settle(cfg)

    monkeypatch.setattr(Q.AD, "settle_postmerge", merge_during_the_tick)
    monkeypatch.setattr(Q, "_EXEC", lambda *a: None)
    stub = Stub(block=True)
    Q.run(world.cfg, max_ticks=50, poll_interval_s=0.05, runner=stub, reexec=True,
          code_root=code)
    assert moved and not stub.reqs
    assert world.check() == {} and _spent(world.cfg) == 0.0


def test_the_daily_cap_is_one_for_all_projects(world):
    world.cfg = world.configure({"daily_usd": 1.5}, project_post_merge_checks={
        "demo": {"daily_usd": 100}})
    settings, problems = PC.effective(world.cfg, "demo")
    assert settings["daily_usd"] == 1.5 and "one cap" in problems[0]
    PC._add_spend(world.cfg, dt.date.today().isoformat(), 0.6)        # another project's
    stub = Stub(_result(_says("passed")["verdict"]))
    _step(world, stub)
    assert not stub.reqs and world.check() == {} and _spent(world.cfg) == 0.6
    PC._add_spend(world.cfg, dt.date.today().isoformat(), -0.1)
    _step(world, stub)
    assert len(stub.reqs) == 1


def test_a_running_record_of_a_dead_runner_is_reset(world, monkeypatch):
    signals = []
    monkeypatch.setattr(PC, "_signal", lambda run_dir, *, kill: signals.append(kill))
    run_dir = world.tmp / "lost"
    run_dir.mkdir()
    world.set_check(state="running", attempts=1, cost_usd=0.5, reserved_usd=1.0,
                    run_dir=str(run_dir))
    PC.step(world.cfg, Q.StepPool(), may_start=False)
    check = world.check()
    assert (check["state"], check["attempts"], check["cost_usd"], check["reserved_usd"]) == \
        ("waiting", 2, 1.5, 0.0)
    assert check["next_at"] and signals == [True]


def test_an_exception_in_the_step_costs_the_tick_nothing(world, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(PC, "due", boom)
    before = world.state()
    report = Q.tick(world.cfg)
    assert report.errors == [] and world.state() == before
    [row] = _journal(world, "postmerge_check_failed")
    assert "boom" in row["error"]


# ---- the run's request -------------------------------------------------------------------------

# the Design's list, spelled out: a rule added to the code fails the test
RULES = [
    "Read", "Grep", "Glob", "Bash(git log:*)", "Bash(git show:*)", "Bash(git diff:*)",
    "Bash(git status:*)", "Bash(git merge-base:*)", "Bash(nw campaign show:*)",
    "Bash(nw campaign list:*)", "Bash(nw campaign export --stdout:*)", "Bash(nw queue list:*)",
    "Bash(nw queue events:*)", "Bash(nw idea show:*)", "Bash(nw idea list:*)",
    "Bash(nw spec lint:*)", "Bash(nw workers list:*)", "Bash(nw doctor:*)",
    "Bash(journalctl --user:*)", "Bash(systemctl --user status:*)",
    "Bash(uv run pytest tests/*)", "Bash(uv run pytest -q tests/*)"]


def test_the_request_is_limited_and_its_worktree_removed(world):
    world.cfg = world.configure({"allowed_tools": ["Bash(ls:*)"]})
    stub = Stub(_result(_says("not_yet")["verdict"]))
    _step(world, stub)
    [req] = stub.reqs
    assert stub.cwd_existed and not req.cwd.exists()
    assert str(req.cwd) not in _git(world.root, "worktree", "list")
    argv = R.build_argv(req)
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert "--restricted" not in argv and "--strict-mcp-config" in argv
    assert argv[argv.index("--tools") + 1] == "Read,Grep,Glob,Bash"
    assert argv[argv.index("--setting-sources") + 1] == ""
    allowed = [argv[i + 1] for i, a in enumerate(argv) if a == "--allowedTools"]
    assert allowed == [*RULES, "Bash(ls:*)"]
    denied = [argv[i + 1] for i, a in enumerate(argv) if a == "--disallowedTools"]
    assert denied == [
        "Bash(git *--output*)", "Bash(journalctl *--vac*)", "Bash(journalctl *--rot*)",
        "Bash(uv run pytest *--junit*)", "Bash(uv run pytest *--basetemp*)",
        "Bash(uv run pytest *--log-file*)", "Bash(journalctl *--cursor-*)",
        "Bash(uv run pytest *--debug*)", "Bash(uv run pytest *--pastebin*)",
        "Bash(uv run pytest *log_file=*)", "Bash(uv run pytest *cache_dir=*)"]
    for text in (REL, "AC2", world.merged, "watch the next cadence job", "no dashboard runs"):
        assert text in req.prompt
    req.run_dir.mkdir(parents=True, exist_ok=True)
    (req.run_dir / "request.json").write_text(json.dumps(R._request_doc(req, "now")))
    again = R.rebuild_request(req.run_dir)
    assert (again.tools, again.setting_sources, again.strict_mcp) == (PC.TOOLS, "", True)
    assert list(again.disallowed_tools) == denied


def test_a_default_request_has_none_of_the_new_flags(tmp_path):
    req = R.RunRequest(persona="p", prompt="x", system_append="s", cwd=tmp_path, model="m",
                       effort=None, max_budget_usd=1, timeout_s=1, permission_mode="dontAsk",
                       read_only=False, allowed_tools=(), add_dirs=(), json_schema={}, env={},
                       run_dir=tmp_path)
    argv = R.build_argv(req)
    assert not {"--tools", "--setting-sources", "--strict-mcp-config",
                "--disallowedTools"} & set(argv)
    assert not {"tools", "setting_sources", "strict_mcp", "disallowed_tools"} \
        & set(R._request_doc(req, "now"))


# ---- the runner loop ---------------------------------------------------------------------------

def test_a_stopping_runner_terminates_the_run(world, monkeypatch):
    stub = Stub(block=True)
    monkeypatch.setattr(PC, "_signal", stub.signal)

    def on_tick(report):
        if stub.reqs:
            os.kill(os.getpid(), signal.SIGTERM)

    Q.run(world.cfg, max_ticks=50, poll_interval_s=0.05, runner=stub, on_tick=on_tick)
    assert stub.signals and len(stub.reqs) == 1
    check = world.check()
    assert (check["state"], check["attempts"], check["reserved_usd"]) == ("waiting", 0, 0.0)
    assert "ended the run" in check["reason"] and world.line()["state"] == "pending"


def test_a_run_that_exits_after_its_tick_starts_no_check(world):
    stub = Stub(block=True)
    Q.run(world.cfg, once=True, runner=stub)
    assert not stub.reqs and world.check() == {}


def test_a_draining_runner_terminates_the_run_before_the_exec(world, monkeypatch):
    code = world.tmp / "code"
    code.mkdir()
    _git(code, "init", "-q", "-b", "main")
    _commit(code, "src/nightwright/a.py", "1\n")
    stub = Stub(block=True)
    monkeypatch.setattr(PC, "_signal", stub.signal)
    seen = []
    monkeypatch.setattr(Q, "_EXEC", lambda *a: seen.append(world.check()["state"]))
    changed = []

    def on_tick(report):
        if stub.reqs and not changed:
            changed.append(_commit(code, "src/nightwright/a.py", "2\n"))

    Q.run(world.cfg, max_ticks=50, poll_interval_s=0.05, runner=stub, reexec=True,
          code_root=code, on_tick=on_tick)
    assert seen == ["waiting"] and stub.signals
    assert world.check()["attempts"] == 0 and len(stub.reqs) == 1


def test_docs_only_commits_advance_the_running_code(world):
    code = world.tmp / "code"
    code.mkdir()
    _git(code, "init", "-q", "-b", "main")
    _commit(code, "src/nightwright/a.py", "1\n")
    world.cfg = world.configure({"enabled": False})
    head = []

    published = []

    def on_tick(report):
        if not head:
            _commit(code, "notes.md", "x")
            head.append(_git(code, "rev-parse", "HEAD"))
        elif Q._LAST_POOL.code_sha == head[0]:
            published.append(L.lease_status(world.cfg).get("watched_sha"))
            os.kill(os.getpid(), signal.SIGTERM)

    Q.run(world.cfg, max_ticks=50, poll_interval_s=0.05, reexec=True, code_root=code,
          on_tick=on_tick)
    assert Q._LAST_POOL.code_sha == head[0] and published[0] == head[0]


def test_the_prompt_names_the_dashboards_code(world):
    from nightwright.agentic.dashboard import lifecycle as LC
    LC.dashboard_dir(world.cfg)
    LC.write_server_record(world.cfg, {"pid": os.getpid(), "code_sha": "abc123"})
    stub = Stub(_result(_says("not_yet")["verdict"]))
    _step(world, stub)
    assert "dashboard runs (code_sha): abc123" in stub.reqs[0].prompt


# ---- settings ----------------------------------------------------------------------------------

def test_settings_precedence():
    default, problems = PC.effective({}, "demo")
    assert default == PC.DEFAULTS and not problems and default["enabled"] is False
    on = {"post_merge_checks": {"enabled": True}}
    assert PC.effective({}, "demo", on)[0]["enabled"] is True
    cfg = {"agentic": {"post_merge_checks": {"enabled": False, "attempts": 2, "run_usd": "x"},
                       "project_post_merge_checks": {"demo": {"attempts": 7, "nope": 1}}}}
    got, problems = PC.effective(cfg, "demo", on)
    assert (got["enabled"], got["attempts"], got["run_usd"]) == (False, 7, 1.0)
    assert len(problems) == 2
    bad = {"agentic": {"post_merge_checks": [1], "project_post_merge_checks": "x"}}
    got, problems = PC.effective(bad, "demo")
    assert got == PC.DEFAULTS and len(problems) == 2


@pytest.mark.parametrize("value", ["{enabled: true, run_usd: 9}", "{allowed_tools: [Bash]}",
                                   "{enabled: yes please}", "[1]"])
def test_the_project_file_sets_only_enabled(tmp_path, value):
    path = tmp_path / "project.yaml"
    path.write_text(YAML + f"post_merge_checks: {value}\n")
    with pytest.raises(ValueError, match="post_merge_checks"):
        P.load_project_config(path)


def test_this_repo_turns_it_on_and_the_default_is_off(tmp_path):
    assert P.load_project_config(ROOT / ".nw" / "project.yaml")["post_merge_checks"] == \
        {"enabled": True}
    path = tmp_path / "project.yaml"
    path.write_text(YAML)
    assert PC.effective({}, "demo", P.load_project_config(path))[0]["enabled"] is False


@pytest.mark.parametrize("key, value", [
    ("run_usd", -0.5), ("check_usd", -1), ("check_usd", "0"), ("daily_usd", float("inf")), ("daily_usd", float("nan")),
    ("timeout_s", True), ("retry_hours", "6"), ("attempts", 1.5), ("attempts", 0),
    ("enabled", "yes"), ("allowed_tools", "Bash"), ("allowed_tools", [""]),
    ("allowed_tools", [1]), ("model", ""), ("model", 3)])
def test_a_bad_value_is_reported_and_counts_as_the_default(key, value):
    got, problems = PC.effective({"agentic": {"post_merge_checks": {key: value}}}, "demo")
    assert got[key] == PC.DEFAULTS[key] and len(problems) == 1 and key in problems[0]


# ---- what people see ---------------------------------------------------------------------------

def test_show_and_dashboard_carry_the_facts(world):
    assert "check AC2: waiting; attempts 0, cost $0.00" in AD.show_lines(world.cfg, world.state())
    world.set_check(state="not_yet", reason="needs time", attempts=2, cost_usd=0.4,
                    next_at="2027-01-01T00:00:00+00:00")
    assert ("check AC2: not_yet — needs time; attempts 2, cost $0.40, next "
            "2027-01-01T00:00:00+00:00") in AD.show_lines(world.cfg, world.state())
    [fact] = DC.build(world.cfg, CID)["postmerge_check"]
    assert (fact["state"], fact["reason"], fact["attempts"]) == ("not_yet", "needs time", 2)
    details = IB.build(world.cfg)["details"]
    assert details[world.idea]["postmerge_check"] == [fact]


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_pages_print_the_facts():
    static = ROOT / "src/nightwright/agentic/dashboard/static"
    fact = [{"key": "AC2", "state": "not_yet", "reason": "needs time"}]
    js = (f"var r = require({json.dumps(str(static / 'runpage.js'))});"
          f"var i = require({json.dumps(str(static / 'ideas_reader.js'))});"
          f"var f = {json.dumps(fact)};"
          "var rows = i.details({postmerge_check: f, spec: null}, {}, new Date());"
          "console.log(JSON.stringify([r.runModel({postmerge_check: f}).identity.checks,"
          "rows.filter(function (x) { return x[0] === 'Post-merge check'; })]));")
    out = subprocess.run(["node", "-e", js], cwd=static, capture_output=True, text=True,
                         check=True)
    lines, rows = json.loads(out.stdout)
    assert lines == ["Post-merge check AC2 not yet: needs time"]
    assert rows == [["Post-merge check", "AC2 not yet: needs time"]]
    assert "i.checks" in (static / "app.js").read_text()


# ---- a run that raises, state in flight, backoff ----------------------------------------------

def test_a_launched_run_that_raises_counts_and_keeps_the_reservation(world):
    class Broken(Stub):
        def run(self, req, *, hooks=None):
            self.reqs.append(req)
            (req.run_dir / "child.json").write_text("{}")
            raise OSError("lost the pipe")

    stub = Broken()
    _step(world, stub)
    check = world.check()
    assert (check["state"], check["attempts"], check["cost_usd"], check["reserved_usd"]) == \
        ("error", 1, 1.0, 0.0)
    assert "lost the pipe" in check["reason"] and check["next_at"] and _spent(world.cfg) == 1.0
    [req] = stub.reqs
    assert str(req.cwd) not in _git(world.root, "worktree", "list")
    assert not req.cwd.exists() and not (req.run_dir / "tmp").exists()


def test_the_record_holds_the_reservation_while_the_run_is_in_flight(world):
    pool, stub = Q.StepPool(), Stub(block=True)
    PC.step(world.cfg, pool, may_start=True, runner=stub)
    check = world.check()
    assert (check["state"], check["reserved_usd"], check["run_dir"]) == \
        ("running", 1.0, str(pool.check["run_dir"]))
    assert _spent(world.cfg) == 1.0
    stub.signalled.set()
    pool.check["future"].exception()
    pool.shutdown()


def test_the_retry_delay_doubles(world):
    world.set_check(state="not_yet", attempts=1, cost_usd=0.2)
    world.script(_says("not_yet", reason="needs time"))
    Q.tick(world.cfg)
    check = world.check()
    assert check["attempts"] == 2 and 11.9 < _hours_until(check["next_at"]) <= 12


def test_a_usage_limit_is_not_retried_in_the_next_tick(world):
    _step(world, Stub(_result(exit_code=1, is_error=True, cost_usd=None,
                              result_text="You've hit your 5-hour limit")))
    assert 5.9 < _hours_until(world.check()["next_at"]) <= 6 and world.due() == []


def test_committed_evidence_is_capped(world):
    world.script(_says("passed", evidence="y" * 5000))
    Q.tick(world.cfg)
    assert world.line()["evidence"] == "y" * PC.MAX_EVIDENCE


# ---- settings that are wrong or zero ----------------------------------------------------------

def test_config_problems_are_shown_and_journaled_once(world):
    world.cfg = world.configure({"daily_usd": "2"},
                                project_post_merge_checks={"demo": {"enable": False}})
    lines = [x for x in AD.show_lines(world.cfg, world.state()) if "post_merge_checks" in x]
    assert len(lines) == 2 and all(x.startswith("config problem: ") for x in lines)
    assert "daily_usd: '2'" in lines[0] and "demo.enable: unknown setting" in lines[1]
    pool = Q.StepPool()
    PC.step(world.cfg, pool, may_start=False)
    PC.step(world.cfg, pool, may_start=False)
    rows = _journal(world, "postmerge_check_config")
    assert ["config problem: " + r["problem"] for r in rows] == lines


@pytest.mark.parametrize("key", PC.MONEY)
def test_a_money_cap_of_zero_spends_nothing(world, key):
    world.cfg = world.configure({key: 0})
    assert PC.effective(world.cfg, "demo") == ({**PC.DEFAULTS, "enabled": True, key: 0}, [])
    stub = Stub(_result(_says("passed")["verdict"]))
    _step(world, stub)
    assert not stub.reqs and world.check() == {} and _spent(world.cfg) == 0.0


def test_a_bad_overlay_value_keeps_the_base_value():
    cfg = {"agentic": {"post_merge_checks": {"check_usd": 0.5, "attempts": "x", "enabled": False},
                       "project_post_merge_checks": {"demo": {
                           "check_usd": "9", "attempts": 0, "enabled": "yes"}}}}
    got, problems = PC.effective(cfg, "demo", {"post_merge_checks": {"enabled": True}})
    assert (got["check_usd"], got["attempts"], got["enabled"]) == (0.5, 5, False)
    assert len(problems) == 4 and "using 0.5" in "".join(problems)


# ---- smaller paths ----------------------------------------------------------------------------

def test_a_check_that_cannot_start_does_not_block_the_next(world, monkeypatch):
    other = "SPEC-0002-20261226-beef"
    _second(world, other, ["AC1"], "2026-01-01T00:00:00+00:00")
    real = PC.request

    def request(cfg, state, *a, **k):
        if state["id"] == other:
            raise KeyError("how_to_check")
        return real(cfg, state, *a, **k)

    monkeypatch.setattr(PC, "request", request)
    stub = Stub(_result(_says("not_yet")["verdict"]))
    _step(world, stub)
    assert len(stub.reqs) == 1 and world.check()["state"] == "not_yet"
    [row] = _journal(world, "postmerge_check_skipped")
    assert row["campaign"] == other


def test_the_timeout_and_model_reach_the_request(world):
    world.cfg = world.configure({"timeout_s": 77, "model": "some-model"})
    stub = Stub(_result(_says("not_yet")["verdict"]))
    _step(world, stub)
    assert (stub.reqs[0].timeout_s, stub.reqs[0].model) == (77, "some-model")


def test_a_damaged_spend_file_counts_as_nothing_and_is_rewritten(world):
    path = PC._spend_path(world.cfg)
    path.parent.mkdir(parents=True)
    path.write_text("[not json")
    assert _spent(world.cfg) == 0.0
    world.script(_says("not_yet"))
    Q.tick(world.cfg)
    assert _spent(world.cfg) == 0.2


def test_a_lost_runs_worktree_is_removed(world, monkeypatch):
    monkeypatch.setattr(PC, "_signal", lambda run_dir, *, kill: None)
    run_dir = world.tmp / "lost"
    _git(world.root, "worktree", "add", "--detach", str(run_dir / "repo"), "main")
    world.set_check(state="running", reserved_usd=1.0, run_dir=str(run_dir))
    PC.step(world.cfg, Q.StepPool(), may_start=False)
    assert not (run_dir / "repo").exists()
    assert str(run_dir) not in _git(world.root, "worktree", "list")


def test_a_run_that_ignores_the_stop_is_killed(world, monkeypatch):
    class Stubborn(Stub):
        def signal(self, run_dir, *, kill):
            self.signals.append(kill)
            if kill:
                self.signalled.set()

    stub = Stubborn(block=True)
    monkeypatch.setattr(PC, "_signal", stub.signal)
    monkeypatch.setattr(PC, "STOP_WAIT_S", 0.3)
    pool = Q.StepPool()
    PC.step(world.cfg, pool, may_start=True, runner=stub)
    PC.terminate(world.cfg, pool)
    pool.shutdown()
    assert stub.signals[0] is False and stub.signals[-1] is True
    assert world.check()["state"] == "waiting" and pool.check is None


def test_a_crashing_runner_terminates_the_run(world, monkeypatch):
    stub = Stub(block=True)
    monkeypatch.setattr(PC, "_signal", stub.signal)

    def on_tick(report):
        if stub.reqs:
            raise RuntimeError("crash")

    with pytest.raises(RuntimeError, match="crash"):
        Q.run(world.cfg, max_ticks=50, poll_interval_s=0.05, runner=stub, on_tick=on_tick)
    assert stub.signals and world.check()["state"] == "waiting"
    assert world.check()["reserved_usd"] == 0.0


# ---- pull request projects (SPEC-0852) ----------------------------------------------------------

REL2 = "docs/specs/0002-u.md"
CID2 = "SPEC-0002-20261226-beef"
BRANCH = "nw/postcheck-results/main"
URL = "https://example.invalid/pull/"
PR_YAML = (YAML.replace("  policy: merge\n", "  policy: pr\n  remote: upstream\n")
           .replace(f"cp {REL} docs/LEDGER.md", "cat docs/specs/*.md > docs/LEDGER.md"))


class Hub:
    """`gh`, replaced: the pull requests, the calls made and their timeouts."""

    def __init__(self):
        self.states, self.created, self.viewed, self.timeouts = {}, [], [], []
        self.fail: set = set()
        self.merge_sha = None

    def view(self, url, *, timeout_s=30):
        self.viewed.append(url)
        self.timeouts.append(("view", timeout_s))
        if "view" in self.fail:
            raise G.GitError(["gh", "pr", "view"], 1, "view refused")
        return {"state": self.states.get(url, "OPEN"), "merged_at": "2026-12-28T10:00:00Z",
                "merge_sha": self.merge_sha}

    def create(self, worktree, *, base, head, title, body_file, draft=False, labels=(),
               timeout_s=1800):
        self.timeouts.append(("create", timeout_s))
        if "create" in self.fail:
            raise G.GitError(["gh", "pr", "create"], 1, "create refused")
        self.created.append({"base": base, "head": head, "title": title, "draft": draft,
                             "labels": labels, "body": Path(body_file).read_text()})
        return f"{URL}{len(self.created)}"


@pytest.fixture
def pr(world, monkeypatch):
    """The work is merged on the remote base (not named origin); the local base is old."""
    w, root = world, world.root
    w.remote = w.tmp / "remote.git"
    _git(w.tmp, "init", "-q", "--bare", "-b", "main", str(w.remote))
    _git(root, "remote", "add", "upstream", str(w.remote))
    _commit(root, ".nw/project.yaml", PR_YAML)
    _git(root, "push", "-q", "upstream", "main")
    _git(root, "reset", "-q", "--hard", w.before_merge)
    _commit(root, ".nw/project.yaml", PR_YAML)
    w.local = _git(root, "rev-parse", "main")
    w.person = w.tmp / "person"
    _git(w.tmp, "clone", "-q", str(w.remote), str(w.person))
    w.hub = Hub()
    monkeypatch.setattr(PC.git, "gh_pr_view", w.hub.view)
    monkeypatch.setattr(PC.git, "gh_pr_create", w.hub.create)
    return w


def _at(w, ref):
    return _git(w.remote, "rev-parse", ref)


def _shown(w, ref, path=REL):
    return _git(w.remote, "show", f"{ref}:{path}")


def _lines(w, ref, path=REL):
    return [e["state"] for e in PM.entries(_shown(w, ref, path))]


def _person_commits(w, name, text, branch="main"):
    """Someone else commits on the remote."""
    _git(w.person, "fetch", "-q", "origin")
    _git(w.person, "checkout", "-q", "-B", branch, f"origin/{branch}")
    _commit(w.person, name, text)
    _git(w.person, "push", "-q", "origin", branch)
    return _at(w, branch)


def _remote_base_is(w, sha):
    _git(w.remote, "update-ref", "refs/heads/main", sha)
    _git(w.root, "update-ref", "refs/remotes/upstream/main", sha)


def _verdict_for(w, cid=CID, outcome="passed", evidence="run 12 passed"):
    st = store.read_state(w.cfg, cid)
    st["deferrals"][0]["check"] = {"state": "recording", "result": {
        "outcome": outcome, "evidence": evidence, "date": "2026-12-28"}}
    store.write_state(w.cfg, cid, st)


def _pr_second(w):
    """A second MERGED campaign whose spec has its own pending line on the remote base."""
    text = _shown(w, "main").replace(CID, CID2).replace("SPEC-0001", "SPEC-0002")
    _person_commits(w, REL2, text + "\n")
    st = w.state()
    record = {**st["deferrals"][0], "idea_id": None}
    record.pop("check", None)
    other = {**st, "id": CID2, "spec_id": "SPEC-0002", "spec": {"rel_path": REL2},
             "deferrals": [record]}
    store.campaign_dir(w.cfg, CID2).mkdir(parents=True)
    store.write_state(w.cfg, CID2, other)


def _propose(w, cid=CID, **verdict):
    """One verdict through `record` and the publish that follows it."""
    _verdict_for(w, cid, **verdict)
    PC.follow_remotes(w.cfg, PC.record(w.cfg))


def _later(w):
    """The next interval."""
    PC._save_entry(w.cfg, PC._slot(str(w.root), "main"), fetched_at=None)
    (store.agentic_dir(w.cfg) / "pr_sweep.json").unlink(missing_ok=True)
    PC.follow_remotes(w.cfg)


def _reason(w, cid=CID):
    [fact] = PC.view(w.cfg, store.read_state(w.cfg, cid))
    return fact["reason"]


def _untouched(w, base=None):
    """The local base branch and main checkout are as they were; no worktree is left."""
    assert _git(w.root, "rev-parse", "main") == w.local
    assert _git(w.root, "status", "--porcelain", "--untracked-files=no") == ""
    assert _git(w.root, "symbolic-ref", "--short", "HEAD") == "main"
    assert "nw/postcheck" not in _git(w.root, "branch")
    assert len(_git(w.root, "worktree", "list").splitlines()) == 2
    if base:
        assert _at(w, "main") == base


def _net_spy(monkeypatch):
    """The `git` network calls and their timeouts."""
    seen, real = [], G.git

    def git(repo, *args, **kw):
        op = args[2] if args[:1] == ("-c",) else args[0]       # SPEC-0859: `-c …` first
        if op in ("fetch", "ls-remote", "push"):
            seen.append((op, kw.get("timeout")))
        return real(repo, *args, **kw)

    monkeypatch.setattr(PC.git, "git", git)
    return seen


def test_pr_tick_sweeps_fetches_and_checks_the_remote_base(pr):
    work = URL + "work"
    pr.set(state="HANDED_OFF", close={"pr_url": work, "merged_sha": None})
    _git(pr.root, "update-ref", "refs/remotes/upstream/main", pr.before_merge)  # not fetched
    pr.hub.states[work], pr.hub.merge_sha = "MERGED", pr.merged
    stub = Stub(_result(_says("passed")["verdict"]))
    Q.tick(pr.cfg, runner=stub)
    assert pr.state()["state"] == "MERGED" and pr.state()["close"]["merged_sha"] == pr.merged
    assert len(stub.reqs) == 1
    # the run's worktree is the remote base, which holds the merged commit; the local one does not
    assert stub.head == _git(pr.root, "rev-parse", "refs/remotes/upstream/main") != pr.local
    assert G.is_ancestor(pr.root, pr.merged, stub.head)
    assert not G.is_ancestor(pr.root, pr.merged, pr.local)
    assert _lines(pr, BRANCH) == ["passed"]
    _untouched(pr)


def test_pr_no_check_until_the_fetched_base_holds_the_commit(pr, monkeypatch):
    seen = _net_spy(monkeypatch)
    _remote_base_is(pr, pr.before_merge)
    pr.script()                                             # any run would fail the check
    Q.tick(pr.cfg)
    assert pr.check() == {} and _reason(pr) == "not live"
    _git(pr.remote, "update-ref", "refs/heads/main", pr.merged)
    Q.tick(pr.cfg)                                          # within the interval: no fetch
    assert pr.check() == {} and [c for c, _t in seen] == ["fetch"]
    pr.script(_says("passed"))
    PC._save_entry(pr.cfg, PC._slot(str(pr.root), "main"),
                   fetched_at="2026-01-01T00:00:00+00:00")
    Q.tick(pr.cfg)
    assert pr.check()["state"] == "recorded" and _lines(pr, BRANCH) == ["passed"]


def test_pr_sweep_and_fetch_once_per_interval_and_never_at_zero(pr, monkeypatch):
    seen = _net_spy(monkeypatch)
    work = URL + "work"
    store.campaign_dir(pr.cfg, CID2).mkdir(parents=True)
    store.write_state(pr.cfg, CID2, {**pr.state(), "id": CID2, "state": "HANDED_OFF",
                                     "close": {"pr_url": work}})
    off = pr.configure({"enabled": False})
    PC.follow_remotes(off)
    assert pr.hub.viewed == [] and seen == []
    zero = pr.configure(pr_sweep={"interval_s": 0})
    PC.follow_remotes(zero)
    assert pr.hub.viewed == [] and seen == []
    on = pr.configure()
    handed = store.read_state(on, CID2)
    store.write_state(on, CID2, {**handed, "deferrals": []})
    PC.follow_remotes(on)
    assert pr.hub.viewed == []                              # nothing deferred: no sweep
    store.write_state(on, CID2, handed)
    seen.clear()
    PC._save_entry(on, PC._slot(str(pr.root), "main"), fetched_at=None)
    PC.follow_remotes(on)
    PC.follow_remotes(on)
    assert pr.hub.viewed == [work] and [c for c, _t in seen] == ["fetch"]
    assert store.read_state(on, CID2)["state"] == "HANDED_OFF"      # still open
    # interval 0: a verdict still publishes, with its own fetch
    pr.cfg = zero
    seen.clear()
    _propose(pr)
    assert _lines(pr, BRANCH) == ["passed"] and seen[0][0] == "fetch"


@pytest.mark.parametrize("state, fetched", [("person_only", False), ("stopped", False),
                                            ("not_yet", True)])
def test_pr_fetches_only_for_a_check_that_may_still_run(pr, monkeypatch, state, fetched):
    seen = _net_spy(monkeypatch)
    pr.set_check(state=state)
    PC.follow_remotes(pr.cfg)
    assert bool(seen) is fetched


def test_pr_a_tick_that_may_not_sync_does_nothing(pr, monkeypatch):
    seen = _net_spy(monkeypatch)
    pool = Q.StepPool()
    _verdict_for(pr)
    PC.step(pr.cfg, pool, may_start=False, may_sync=False)
    assert seen == [] and pr.hub.created == [] and pr.check()["propose"] is True
    PC.step(pr.cfg, pool, may_start=False)                  # no free slot: published anyway
    assert len(pr.hub.created) == 1
    pool.shutdown()


def test_pr_a_stopping_tick_passes_no_sync(world, monkeypatch):
    got = []
    monkeypatch.setattr(PC, "step", lambda cfg, pool, **kw: got.append(kw["may_sync"]))
    Q.tick(world.cfg)
    stop = threading.Event()
    stop.set()
    Q.tick(world.cfg, stop=stop)
    assert got == [True, False]


@pytest.mark.parametrize("outcome", ["passed", "failed"])
@pytest.mark.parametrize("publishing", ["works", "fails"])
def test_pr_verdict_takes_effect_before_the_results_merge(pr, outcome, publishing):
    if publishing == "fails":
        pr.hub.fail.add("create")
    pr.script(_says(outcome, evidence="seen it"))           # one run only
    base = _at(pr, "main")
    for _ in range(3):
        Q.tick(pr.cfg)
    record = _record(pr.cfg)
    assert record[outcome]["ref"] == "the queue's record (not yet merged into main)"
    if outcome == "passed":
        assert _idea(pr.cfg, pr.idea).state == "RESEARCHED" and not _bugs(pr)
        assert "not yet merged into main" in \
            _idea(pr.cfg, pr.idea).properties["CLOSE_REASON"]
    else:
        [bug] = _bugs(pr)
        assert not store.list_campaigns(pr.cfg, idea_id=bug.id)
    assert _lines(pr, BRANCH) == [outcome] and _lines(pr, "main") == ["pending"]
    ticked = "- [x] (post-merge)" if outcome == "passed" else "- [ ] (post-merge)"
    assert ticked in _shown(pr, BRANCH)
    assert "seen it" in _shown(pr, BRANCH, "docs/LEDGER.md")
    assert _git(pr.remote, "log", "-1", "--format=%s", BRANCH) == "nw: post-merge check results"
    assert pr.state()["state"] == "MERGED" and pr.state().get("park") is None
    _untouched(pr, base)
    if publishing == "fails":
        assert "result not proposed yet: create refused" in _reason(pr)
        return
    [made] = pr.hub.created
    assert (made["base"], made["head"], made["draft"], made["title"]) == \
        ("main", BRANCH, False, "post-merge check results")
    for part in ("SPEC-0001", "AC2", outcome, "seen it", "a real merge works",
                 "Later results are added"):
        assert part in made["body"]
    assert _reason(pr) == f"{outcome}: seen it; result pull request {URL}1"
    assert any(f"result pull request {URL}1" in line
               for line in AD.show_lines(pr.cfg, pr.state()))
    [fact] = DC.build(pr.cfg, CID)["postmerge_check"]
    assert f"{URL}1" in fact["reason"]
    assert IB.build(pr.cfg)["details"][pr.idea]["postmerge_check"] == [fact]


def test_pr_draft_takes_the_projects_prefix_and_labels(pr):
    _commit(pr.root, ".nw/project.yaml", PR_YAML.replace(
        "policy: pr\n", "policy: draft-pr\n  pr:\n    title_prefix: 'nw: '\n"
                        "    labels: [auto]\n"))
    _propose(pr)
    [made] = pr.hub.created
    assert (made["draft"], made["title"], tuple(made["labels"])) == \
        (True, "nw: post-merge check results", ("auto",))


def test_pr_a_later_result_joins_and_a_moved_base_rebuilds(pr):
    _pr_second(pr)
    _propose(pr)
    assert _lines(pr, BRANCH, REL2) == ["pending"]
    _propose(pr, CID2, evidence="second")
    assert len(pr.hub.created) == 1
    assert (_lines(pr, BRANCH), _lines(pr, BRANCH, REL2)) == (["passed"], ["passed"])
    assert _reason(pr, CID2).endswith(f"result pull request {URL}1")
    tip = _at(pr, BRANCH)
    _later(pr)                                              # nothing changed: nothing built
    assert _at(pr, BRANCH) == tip
    moved = _person_commits(pr, "other.txt", "x")
    _later(pr)
    assert _at(pr, f"{BRANCH}~1") == moved and len(pr.hub.created) == 1
    assert (_lines(pr, BRANCH), _lines(pr, BRANCH, REL2)) == (["passed"], ["passed"])
    _untouched(pr, moved)


def test_pr_a_verdict_after_a_merged_result_proposes_only_the_new_one(pr):
    _pr_second(pr)
    _propose(pr)
    merged = _at(pr, BRANCH)
    _git(pr.remote, "update-ref", "refs/heads/main", merged)        # nothing fetches it
    pr.hub.states[URL + "1"] = "MERGED"
    _propose(pr, CID2, evidence="second")
    assert len(pr.hub.created) == 2 and _at(pr, f"{BRANCH}~1") == merged
    body = pr.hub.created[1]["body"]
    assert "SPEC-0002" in body and "SPEC-0001" not in body
    assert pr.check()["propose"] is False and "pull request" not in _reason(pr)


def test_pr_a_merged_result_branch_tip_counts_as_the_queues_own(pr):
    _pr_second(pr)
    _propose(pr)
    merged = _person_commits(pr, "review.txt", "x", branch=BRANCH)  # then merged as it is
    _git(pr.remote, "update-ref", "refs/heads/main", merged)
    pr.hub.states[URL + "1"] = "MERGED"
    _propose(pr, CID2)
    assert len(pr.hub.created) == 2 and _lines(pr, BRANCH, REL2) == ["passed"]


def test_pr_a_closed_result_is_not_proposed_again(pr):
    _pr_second(pr)
    _propose(pr)
    tip = _at(pr, BRANCH)
    pr.hub.states[URL + "1"] = "CLOSED"
    _later(pr)
    _later(pr)
    check = pr.check()
    assert (check["declined"], check["propose"]) == (True, False)
    assert len(pr.hub.created) == 1 and _at(pr, BRANCH) == tip
    assert _reason(pr).endswith("; result pull request closed unmerged")
    assert "post-merge check AC2: result pull request closed unmerged" in _notes(pr)
    entry = PC._entry(pr.cfg, PC._slot(str(pr.root), "main"))
    assert entry["pr_url"] is None and entry["keys"] == []
    _propose(pr, CID2)                                      # a new result opens a new one
    assert len(pr.hub.created) == 2 and "SPEC-0001" not in pr.hub.created[1]["body"]
    assert _lines(pr, BRANCH) == ["pending"] and _lines(pr, BRANCH, REL2) == ["passed"]


def _by_hand(pr):
    return _person_commits(pr, REL, PM.record_result(
        _shown(pr, "main") + "\n", "AC2", passed=True, date="2026-12-28", evidence="by hand"))


def test_pr_a_line_recorded_by_hand_drops_the_result(pr):
    _by_hand(pr)
    _git(pr.root, "fetch", "-q", "upstream")
    _verdict_for(pr, outcome="failed")
    assert PC.record(pr.cfg) == set()
    check = pr.check()
    assert (check["state"], check["result"], check["reason"]) == \
        ("recorded", None, "the line was already recorded or is gone")
    assert "failed" not in _record(pr.cfg) and pr.hub.created == []


def test_pr_a_proposed_result_recorded_by_hand_loses_the_flag(pr):
    pr.hub.fail.add("create")
    _propose(pr)
    pr.hub.fail.clear()
    _by_hand(pr)
    _later(pr)
    assert pr.check()["propose"] is False and pr.hub.created == []


def test_pr_a_result_recorded_by_hand_is_read_from_the_configured_remote(pr):
    _by_hand(pr)
    _later(pr)                                              # fetches `upstream`
    assert AD.settle_postmerge(pr.cfg) == []
    assert _record(pr.cfg)["passed"]["ref"] == "upstream/main"
    assert _idea(pr.cfg, pr.idea).state == "RESEARCHED" and pr.hub.created == []


def test_pr_a_foreign_commit_on_the_results_branch_survives(pr):
    _pr_second(pr)
    _propose(pr)
    foreign = _person_commits(pr, "review.txt", "x", branch=BRANCH)
    _propose(pr, CID2)
    _later(pr)
    assert _at(pr, BRANCH) == foreign
    assert "result not proposed yet: the branch nw/postcheck-results/main has a commit" \
        in _reason(pr, CID2)
    assert _reason(pr).endswith(f"result pull request {URL}1")
    assert _journal(pr, "postmerge_check_publish_failed")
    _git(pr.remote, "update-ref", "-d", f"refs/heads/{BRANCH}")     # the person removes it
    _later(pr)
    assert _lines(pr, BRANCH, REL2) == ["passed"]
    assert _reason(pr, CID2).endswith(f"result pull request {URL}1")


@pytest.mark.parametrize("what", ["fetch", "push", "view", "create", "timeout"])
def test_pr_a_failed_call_is_journaled_and_retried_without_a_run(pr, monkeypatch, what):
    pr.script(_says("passed"))                              # one entry: a second run would raise
    if what == "view":                                      # only an existing request is viewed
        PC._save_entry(pr.cfg, PC._slot(str(pr.root), "main"), pr_url=URL + "old")
        pr.hub.states[URL + "old"] = "MERGED"
    real, broken = G.subprocess.run, []

    def run(cmd, *a, **kw):
        if broken and {"fetch": "fetch", "push": "push", "timeout": "fetch"}.get(what) in cmd:
            if what == "timeout":
                raise subprocess.TimeoutExpired(cmd, kw["timeout"])
            return subprocess.CompletedProcess(cmd, 1, "", "no route")
        return real(cmd, *a, **kw)

    monkeypatch.setattr(G.subprocess, "run", run)
    pr.hub.fail.add(what)
    _verdict_for(pr)
    broken.append(True)
    Q.tick(pr.cfg)
    [row, *_] = _journal(pr, "postmerge_check_publish_failed")
    assert {"fetch": "no route", "push": "no route", "view": "view refused",
            "create": "create refused", "timeout": "timed out after 60s"}[what] in row["error"]
    assert "result not proposed yet: " in _reason(pr)
    assert pr.state()["state"] == "MERGED" and pr.state().get("park") is None
    assert pr.check()["propose"] is True and pr.hub.created == []
    broken.clear()
    pr.hub.fail.clear()
    _later(pr)
    assert len(pr.hub.created) == 1 and _lines(pr, BRANCH) == ["passed"]
    assert _reason(pr).endswith(f"result pull request {URL}1")


def test_pr_a_failed_fetch_of_a_waiting_check_is_journaled(pr):
    shutil.rmtree(pr.remote)
    pr.script(_says("passed"))
    report = Q.tick(pr.cfg)                                 # the tick goes on to the check
    assert report.errors == [] and len(_journal(pr, "postmerge_check_fetch_failed")) == 1
    assert pr.check()["state"] == "recorded"


@pytest.mark.parametrize("how", ["view", "sweep"])
def test_pr_a_failed_sweep_is_journaled_and_changes_nothing(pr, monkeypatch, how):
    seen = []
    pr.set(state="HANDED_OFF", close={"pr_url": URL + "work"})
    if how == "view":
        pr.hub.fail.add("view")
    else:
        def boom(cfg, **kw):
            seen.append(kw)
            raise RuntimeError("view refused")
        monkeypatch.setattr(Q, "sweep_handed_off", boom)
    PC.follow_remotes(pr.cfg)
    [row] = _journal(pr, "postmerge_check_sweep_failed")
    assert "view refused" in row["error"] and pr.state()["state"] == "HANDED_OFF"
    if how == "sweep":
        assert seen == [{"apply": True, "budget_s": 30}]


def test_pr_every_network_call_has_a_short_timeout(pr, monkeypatch):
    seen = _net_spy(monkeypatch)
    _pr_second(pr)
    work = URL + "work"
    pr.set(state="HANDED_OFF", close={"pr_url": work})
    pr.hub.states[work], pr.hub.merge_sha = "MERGED", pr.merged
    PC.follow_remotes(pr.cfg)
    _propose(pr)
    _propose(pr, CID2)                                      # views the open request
    pr.hub.states[URL + "1"] = "MERGED"
    _later(pr)                                              # and reads the tip
    assert {c for c, _t in seen} == {"fetch", "ls-remote", "push"}
    assert {c for c, _t in pr.hub.timeouts} == {"view", "create"}
    assert all(0 < t <= 60 for _c, t in seen + pr.hub.timeouts)


def test_pr_a_record_the_spec_refuses_is_skipped(pr):
    _pr_second(pr)
    text = _shown(pr, "main").replace("(post-merge) a real merge", "a real merge")
    _person_commits(pr, REL, text + "\n")
    _git(pr.root, "fetch", "-q", "upstream")               # as before any check ran
    _verdict_for(pr)
    _verdict_for(pr, CID2)
    PC.follow_remotes(pr.cfg, PC.record(pr.cfg))
    assert _lines(pr, BRANCH) == ["pending"] and _lines(pr, BRANCH, REL2) == ["passed"]
    assert "result not proposed yet: AC2 is not a (post-merge) criterion" in _reason(pr)
    assert _journal(pr, "postmerge_check_publish_skipped")
    tip = _at(pr, BRANCH)
    _later(pr)                                              # not rebuilt for the refused one
    assert _at(pr, BRANCH) == tip


def test_pr_when_every_record_is_refused_nothing_is_pushed(pr):
    text = _shown(pr, "main").replace("(post-merge) a real merge", "a real merge")
    _person_commits(pr, REL, text + "\n")
    _propose(pr)
    assert pr.hub.created == [] and BRANCH not in _git(pr.remote, "branch")
    assert "result not proposed yet: AC2 is not a (post-merge) criterion" in _reason(pr)


def test_pr_an_unreadable_project_file_never_commits_on_the_base(pr):
    _verdict_for(pr)
    (pr.root / ".nw" / "project.yaml").write_text("{")
    assert PC.record(pr.cfg) == set()
    assert pr.check()["state"] == "recording" and pr.check()["reason"]
    assert _git(pr.root, "rev-parse", "main") == pr.local


def test_pr_a_failing_gh_does_not_hold_the_fetch_of_a_waiting_check(pr, monkeypatch):
    seen = _net_spy(monkeypatch)
    _pr_second(pr)
    record = store.read_state(pr.cfg, CID2)["deferrals"][0]     # it still waits for its check
    _git(pr.root, "fetch", "-q", "upstream")
    pr.hub.fail.add("view")
    PC._save_entry(pr.cfg, PC._slot(str(pr.root), "main"), pr_url=URL + "1")
    _verdict_for(pr)
    PC.record(pr.cfg)
    seen.clear()
    PC.follow_remotes(pr.cfg)
    assert "check" not in record and [c for c, _t in seen] == ["fetch"]
    assert pr.hub.created == []


def test_pr_a_missing_remote_ref_drops_no_result(pr):
    _git(pr.root, "update-ref", "-d", "refs/remotes/upstream/main")
    _verdict_for(pr)
    assert PC.record(pr.cfg) == set()
    assert pr.check()["state"] == "recording" and pr.check()["result"]


def test_pr_damaged_bookkeeping_and_interval_count_as_nothing(pr, monkeypatch):
    seen = _net_spy(monkeypatch)
    PC._results_path(pr.cfg).parent.mkdir(parents=True, exist_ok=True)
    for text in ("{", "[]", json.dumps({PC._slot(str(pr.root), "main"): 3})):
        PC._results_path(pr.cfg).write_text(text)
        assert PC._entry(pr.cfg, PC._slot(str(pr.root), "main")) == {}
    PC.follow_remotes(pr.configure(pr_sweep={"interval_s": "soon"}))
    assert seen == []


@pytest.mark.parametrize("broken, kind", [("_sweep", "postmerge_check_sweep_failed"),
                                          ("_pr_repos", "postmerge_check_fetch_failed")])
def test_pr_an_error_in_following_the_remotes_is_journaled(pr, monkeypatch, broken, kind):
    def boom(cfg):
        raise RuntimeError("boom")

    monkeypatch.setattr(PC, broken, boom)
    PC.follow_remotes(pr.cfg)
    [row] = _journal(pr, kind)
    assert "boom" in row["error"]


def test_pr_a_verdict_ignores_a_close_and_the_main_checkout(pr):
    store.campaign_dir(pr.cfg, CID2).mkdir(parents=True)
    store.write_state(pr.cfg, CID2, {"id": CID2, "state": "CLOSING", "project": "demo",
                                     "repo": {"root": str(pr.root)}})
    _git(pr.root, "checkout", "-q", "-b", "side")
    (pr.root / "docs" / "LEDGER.md").write_text("dirty\n")
    before = _git(pr.root, "status", "--porcelain")
    _propose(pr)
    assert pr.check()["state"] == "recorded" and _record(pr.cfg)["passed"]
    assert _lines(pr, BRANCH) == ["passed"]
    assert _git(pr.root, "status", "--porcelain") == before
    assert _git(pr.root, "symbolic-ref", "--short", "HEAD") == "side"
    assert _git(pr.root, "rev-parse", "main") == pr.local


def test_a_merge_project_makes_no_sweep_or_fetch(world, monkeypatch):
    seen = _net_spy(monkeypatch)
    viewed = []
    monkeypatch.setattr(PC.git, "gh_pr_view", lambda url, **kw: viewed.append(url))
    store.campaign_dir(world.cfg, CID2).mkdir(parents=True)
    store.write_state(world.cfg, CID2, {**world.state(), "id": CID2, "state": "HANDED_OFF",
                                        "close": {"pr_url": URL + "work"}})
    world.script(_says("passed"))
    Q.tick(world.cfg)
    assert world.line()["state"] == "passed"
    assert seen == [] and viewed == [] and not PC._results_path(world.cfg).exists()


def test_pr_a_local_branch_of_the_results_name_is_left_alone(pr):
    _git(pr.root, "checkout", "-q", "-b", BRANCH)          # a person's, and checked out
    _commit(pr.root, "mine.txt", "not pushed")
    mine = _git(pr.root, "rev-parse", "HEAD")
    _pr_second(pr)
    _propose(pr)
    _propose(pr, CID2)                                      # and a rebuild
    assert _git(pr.root, "rev-parse", BRANCH) == mine
    assert _git(pr.root, "symbolic-ref", "--short", "HEAD") == BRANCH
    assert len(pr.hub.created) == 1 and _lines(pr, BRANCH) == ["passed"]
    assert _lines(pr, BRANCH, REL2) == ["passed"]
    assert len(_git(pr.root, "worktree", "list").splitlines()) == 2


def test_push_leased_creates_and_overwrites_only_its_own_tip(pr, monkeypatch):
    root = pr.root
    first = GN.push_leased(pr.cfg, root, "upstream", "topic", None)
    assert _at(pr, "topic") == first == pr.local
    _git(root, "checkout", "-q", "-b", "side", pr.before_merge)
    _commit(root, "side.txt", "x")
    for expect in (None, pr.before_merge):
        with pytest.raises(G.GitError, match="did not push"):
            GN.push_leased(pr.cfg, root, "upstream", "topic", expect)
    # the tip moves after it was read: the lease refuses the push
    monkeypatch.setattr(GN, "remote_tip", lambda *a, **k: pr.before_merge)
    with pytest.raises(G.GitError):
        GN.push_leased(pr.cfg, root, "upstream", "topic", pr.before_merge)
    assert _at(pr, "topic") == first
    monkeypatch.undo()
    assert GN.push_leased(pr.cfg, root, "upstream", "topic", first) == _at(pr, "topic") != first


def test_fetch_and_pr_create_take_a_timeout_and_keep_the_default(monkeypatch, tmp_path):
    got, cfg = [], {"data_dir": str(tmp_path)}

    def run(cmd, **kw):
        got.append(kw["timeout"])
        return subprocess.CompletedProcess(cmd, 0, "url\n", "")

    monkeypatch.setattr(G, "_run", run)
    monkeypatch.setattr(G.shutil, "which", lambda name: "gh")
    args = {"base": "main", "head": "h", "title": "t", "body_file": "b"}
    GN.fetch(cfg, tmp_path, "origin", "main", foreground=True)
    GN.fetch(cfg, tmp_path, "origin", "main", foreground=True, timeout_s=60)
    G.gh_pr_create(".", **args)
    G.gh_pr_create(".", **args, timeout_s=60)
    assert got == [1800, 60, 1800, 60]


# ---- command checks (SPEC-0858) ---------------------------------------------------------------

class Boom:
    """A runner that no command check may reach."""
    detachable = False

    def run(self, req, *, hooks=None):
        raise AssertionError("a command check called a runner")


@pytest.fixture
def cmd(world, monkeypatch):
    """`world`, its record given as a command check, with every way to an agent cut."""
    def no_backend(*a, **k):
        raise AssertionError("a command check asked for a backend")

    monkeypatch.setattr(R, "select_runner", no_backend)

    def use(command, expects="exit 0"):
        st = world.state()
        st["deferrals"][0]["how_to_check"] = f"command `{command}` expects {expects}"
        store.write_state(world.cfg, CID, st)
        return world

    world.use = use
    world.tick = lambda **kw: Q.tick(world.cfg, **{"runner": Boom(), **kw})
    return world


def _runs(w):
    return sorted((Path(w.cfg["data_dir"]) / "postcheck" / "runs").glob("*"))


def test_a_passing_command_is_recorded_on_the_base(cmd):
    _commit(cmd.root, "later.txt", "x")                     # the check reads the base branch
    head = _git(cmd.root, "rev-parse", "HEAD")
    cmd.use("git log -1 --format=merged:%H", f"output contains `merged:{head}`")
    cmd.tick()
    line = cmd.line()
    assert line["state"] == "passed" and f"output: merged:{head}" in line["evidence"]
    assert "- [x] (post-merge)" in cmd.spec() and "post-merge check AC2 passed" in _git(
        cmd.root, "log", "-1", "--format=%s", "main")
    assert _git(cmd.root, "show", "main:docs/LEDGER.md") == cmd.spec()
    check = cmd.check()
    assert (check["state"], check["attempts"], check["cost_usd"], check["reserved_usd"]) == \
        ("recorded", 1, 0.0, 0.0)
    assert _spent(cmd.cfg) == 0
    [row] = _journal(cmd, "postmerge_check")
    assert (row["form"], row["outcome"], row["cost_usd"]) == ("command", "passed", 0.0)
    [run_dir] = _runs(cmd)
    assert row["run_dir"] == str(run_dir) and (run_dir / "stdout.log").read_text().strip() \
        == f"merged:{head}"
    assert not (run_dir / "repo").exists() and not (run_dir / "tmp").exists()


def test_a_failing_command_is_recorded_and_files_a_bug(cmd):
    cmd.use("git merge-base --is-ancestor HEAD HEAD~1")
    for _ in range(3):                                      # the bug is filed by a later tick
        cmd.tick()
    assert len(_runs(cmd)) == 1
    assert cmd.line()["state"] == "failed" and "exit 1, expected exit 0" in cmd.line()["evidence"]
    assert len(_bugs(cmd)) == 1 and cmd.check()["cost_usd"] == 0


def test_an_agent_check_journals_its_form_and_request(world):
    how = _record(world.cfg)["how_to_check"]
    spec = world.spec()
    stub = Stub(_result(_says("passed")["verdict"]))
    Q.tick(world.cfg, runner=stub)
    [req] = stub.reqs
    assert f"Check: {how}" in req.prompt and req.persona == PC.PERSONA
    assert req.allowed_tools == PM.ALLOWED and req.disallowed_tools == PM.DENIED
    assert _journal(world, "postmerge_check")[0]["form"] == "agent"
    assert world.line()["how"] == PM.entries(spec)[0]["how"]


@pytest.mark.parametrize("command,expects,outcome", [
    ("git log --grep=nothing-like-this", "output contains `x`", "not_yet"),
    ("git log -1 --format=--%x20No%x20entries%x20--", "exit 0", "not_yet"),
    ("git show no-such-ref", "exit 0", "error"),
])
def test_no_data_stays_pending_until_the_attempts_are_used(cmd, command, expects, outcome):
    cmd.cfg = cmd.configure({"attempts": 2, "retry_hours": 4})
    cmd.use(command, expects)
    cmd.tick()
    check = cmd.check()
    assert (check["state"], check["attempts"]) == (outcome, 1)
    assert 3.9 < _hours_until(check["next_at"]) <= 4 and cmd.line()["state"] == "pending"
    cmd.set_check(**{**check, "next_at": None})
    cmd.tick()
    assert (cmd.check()["state"], cmd.check()["attempts"], cmd.check()["next_at"]) == \
        ("stopped", 2, None)
    assert cmd.line()["state"] == "pending" and cmd.due() == []


def test_a_missing_program_counts_an_attempt(cmd, monkeypatch):
    monkeypatch.setattr(PC.RP, "_resolve_binary", lambda name, env: str(cmd.tmp / "absent"))
    cmd.use("git log")
    cmd.tick()
    check = cmd.check()
    assert (check["state"], check["attempts"]) == ("error", 1) and check["next_at"]
    assert "did not start" in check["reason"] and cmd.line()["state"] == "pending"


@pytest.mark.parametrize("money", [{"check_usd": 0}, {"daily_usd": 0}, {"run_usd": 0}])
def test_money_limits_never_hold_a_command_check(cmd, money):
    cmd.cfg = cmd.configure({"attempts": 3, **money})
    cmd.use("git log --grep=nothing-like-this", "output contains `x`")
    for attempt in (1, 2, 3):
        cmd.tick()
        check = cmd.check()
        assert check["attempts"] == attempt and check["cost_usd"] == 0
        assert check["state"] == ("stopped" if attempt == 3 else "not_yet")
        cmd.set_check(**{**check, "next_at": None})


def test_a_command_check_starts_behind_a_blocked_agent_check(cmd):
    cmd.cfg = cmd.configure({"daily_usd": 0})
    _second(cmd, "SPEC-0002-20261226-beef", ["AC1"], "2020-01-01T00:00:00+00:00")
    cmd.use("git log -1")
    assert cmd.due()[0][1]["how_to_check"] == "look"        # the older one, first in line
    cmd.tick()
    assert cmd.line()["state"] == "passed"


@pytest.mark.parametrize("why", ["item_waiting", "usage", "running", "off"])
def test_what_still_holds_a_command_check(cmd, monkeypatch, why):
    cmd.use("git log -1")
    pool = None
    if why == "item_waiting":
        queued = {"id": "q", "state": "QUEUED"}
        PC.step(cmd.cfg, Q.StepPool(), runner=Boom(),
                may_start=Q._post_merge_room([queued], ["q"], set(), 3))
        assert cmd.check() == {} and _runs(cmd) == []
        return
    if why == "usage":
        PG.note_usage(cmd.cfg, spec_review=True)
    elif why == "off":
        cmd.cfg = cmd.configure({"enabled": False})
    elif why == "running":
        pool = Q.StepPool()
        monkeypatch.setattr(PC, "_command_argv", lambda *a: ["sleep", "30"])
        PC.step(cmd.cfg, pool, may_start=True, runner=Boom())
        first = pool.check
        PC.step(cmd.cfg, pool, may_start=True, runner=Boom())
        assert pool.check is first and len(_runs(cmd)) == 1
        PC.terminate(cmd.cfg, pool)
        pool.shutdown()
        return
    cmd.tick()
    assert cmd.check() == {} and _runs(cmd) == []


def test_the_process_has_no_shell_no_stdin_and_its_own_group(cmd, monkeypatch):
    probe = ("import json, os, sys; print(json.dumps({'stdin': sys.stdin.read(), "
             "'leader': os.getpgid(0) == os.getpid(), 'spec': os.path.isfile(sys.argv[1]), "
             "**{k: os.environ.get(k) for k in ('NW_PERSONA_RUN', 'GIT_PAGER', 'COLUMNS')}}))")
    monkeypatch.setattr(PC, "_command_argv", lambda *a: [sys.executable, "-c", probe, REL])
    cmd.use("git log")
    cmd.tick()
    [run_dir] = _runs(cmd)
    assert json.loads((run_dir / "stdout.log").read_text()) == {
        "stdin": "", "leader": True, "spec": True, "NW_PERSONA_RUN": "1", "GIT_PAGER": "cat",
        "COLUMNS": "10000"}
    assert json.loads((run_dir / "child.json").read_text())["pgid"]


def test_words_reach_the_program_unexpanded(cmd):
    cmd.use("git log -1 '--format=tformat:$HOME;*'", "output contains `$HOME;*`")
    cmd.tick()
    assert cmd.line()["state"] == "passed"


def test_nw_is_the_runners_own_not_the_checkouts(cmd):
    _commit(cmd.root, "nightwright/__init__.py", "raise SystemExit(9)\n")
    cmd.use("nw queue list --all", f"output contains `{CID}`")
    assert PC._command_argv("nw doctor", {})[:4] == [sys.executable, "-P", "-m", "nightwright"]
    cmd.tick()
    assert cmd.line()["state"] == "passed", cmd.check()


def test_a_command_that_runs_too_long_is_ended(cmd, monkeypatch):
    cmd.cfg = cmd.configure({"timeout_s": 1})
    monkeypatch.setattr(PC, "_command_argv", lambda *a: ["sleep", "30"])
    cmd.use("git log")
    started = time.monotonic()
    cmd.tick()
    assert time.monotonic() - started < 25
    check = cmd.check()
    assert (check["state"], check["attempts"]) == ("error", 1) and "timed out" in check["reason"]
    [run_dir] = _runs(cmd)
    assert not RP.group_alive(json.loads((run_dir / "child.json").read_text()))


def test_a_stopping_runner_ends_the_command_and_counts_nothing(cmd, monkeypatch):
    monkeypatch.setattr(PC, "_command_argv", lambda *a: ["sleep", "30"])
    cmd.use("git log")
    sent = []

    def on_tick(report):
        if not sent and any((d / "child.json").is_file() for d in _runs(cmd)):
            sent.append(os.kill(os.getpid(), signal.SIGTERM))

    Q.run(cmd.cfg, max_ticks=200, poll_interval_s=0.05, runner=Boom(), on_tick=on_tick)
    check = cmd.check()
    assert sent and (check["state"], check["attempts"], check["next_at"]) == ("waiting", 0, None)
    assert "ended the run" in check["reason"] and cmd.line()["state"] == "pending"
    [run_dir] = _runs(cmd)
    assert not RP.group_alive(json.loads((run_dir / "child.json").read_text()))


def test_a_command_cut_before_it_started_is_not_spawned(cmd):
    cmd.use("git log")
    run_dir = cmd.tmp / "cut"
    run_dir.mkdir()
    RP.write_json_atomic(run_dir / "command.json", {})
    PC._signal(run_dir, kill=False)
    got = PC._spawn(run_dir, ["sleep", "30"], {}, 1)
    assert got["interrupted"] and not (run_dir / "child.json").exists()


def test_a_dead_runners_command_check_is_reset_despite_the_money_cap(cmd):
    cmd.cfg = cmd.configure({"check_usd": 0})
    cmd.use("git log")
    cmd.set_check(state="running", attempts=0, run_dir=str(cmd.tmp / "gone"))
    PC._reset_lost(cmd.cfg, Q.StepPool())
    check = cmd.check()
    assert (check["state"], check["attempts"]) == ("waiting", 1) and check["next_at"]


@pytest.mark.parametrize("how,word", [
    ("command `git push` expects exit 0", "refused"),
    ("command `git log` expects nothing", "malformed"),
    ("command `git rev-parse HEAD` expects exit 0", "refused"),     # only `allowed_tools`
])
def test_a_bad_command_stops_the_check_and_runs_nothing(cmd, how, word):
    cmd.cfg = cmd.configure({"allowed_tools": ["Bash(git rev-parse:*)"]})
    st = cmd.state()
    st["deferrals"][0]["how_to_check"] = how
    store.write_state(cmd.cfg, CID, st)
    cmd.tick()
    check = cmd.check()
    assert (check["state"], check["attempts"], check["cost_usd"]) == ("stopped", 0, 0.0)
    assert word in check["reason"] and _runs(cmd) == [] and cmd.line()["state"] == "pending"
    assert _journal(cmd, "postmerge_check")[0]["outcome"] == "stopped"
    assert any(word in note for note in _notes(cmd))


def test_only_the_first_part_of_a_long_output_is_read(cmd, monkeypatch):
    monkeypatch.setattr(PC, "MAX_STDOUT", 8)
    cmd.use("git log -1 --format=tformat:0123456789-end", "output contains `-end`")
    cmd.tick()
    assert cmd.check()["state"] == "not_yet" and cmd.line()["state"] == "pending"


def test_a_worktree_that_cannot_be_made_is_an_error_with_an_attempt(cmd, monkeypatch):
    def broken(*a, **k):
        raise OSError("no room")

    monkeypatch.setattr(PC, "_spawn", broken)
    cmd.use("git log")
    cmd.tick()
    check = cmd.check()
    assert (check["state"], check["attempts"], check["reserved_usd"]) == ("error", 1, 0.0)
    assert "no room" in check["reason"] and check["next_at"]


def test_a_stop_kills_a_command_that_ignores_term(cmd, monkeypatch):
    monkeypatch.setattr(PC, "STOP_WAIT_S", 0.3)
    deaf = ("import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "print('up', flush=True); time.sleep(30)")
    monkeypatch.setattr(PC, "_command_argv", lambda *a: [sys.executable, "-c", deaf])
    cmd.use("git log")
    pool = Q.StepPool()
    PC.step(cmd.cfg, pool, may_start=True, runner=Boom())
    out = pool.check["run_dir"] / "stdout.log"
    waits.until(lambda: out.is_file() and out.read_text())
    started = time.monotonic()
    PC.terminate(cmd.cfg, pool)
    pool.shutdown()
    assert time.monotonic() - started < 20 and pool.check is None
    assert (cmd.check()["state"], cmd.check()["attempts"]) == ("waiting", 0)
