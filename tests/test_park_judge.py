"""SPEC-0710: the park judge in suggest mode. Temp config dir, data dir and repo; the persona
runner is a stub that records each request."""
import hashlib
import json
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from click.testing import CliRunner

import waits
from test_agentic_e2e import run_update

from nightwright.agentic import auto_decisions as AD
from nightwright.agentic import decisions as DEC
from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as E
from nightwright.agentic import gitops as G
from nightwright.agentic import park_judge as PJ
from nightwright.agentic import persona_gate as PG
from nightwright.agentic import personas as PS
from nightwright.agentic import profiles as PR
from nightwright.agentic import project as P
from nightwright.agentic import queue as Q
from nightwright.agentic import remote_personas as RPS
from nightwright.agentic import runner as R
from nightwright.agentic import store
from nightwright.agentic import tiers as T
from nightwright.agentic.dashboard import campaign as DC
from nightwright.agentic.runner import RunResult
from nightwright.cli import cli
from nightwright.config import load_config

pytestmark = pytest.mark.fast

REL = "docs/specs/0001-t.md"
CID = "SPEC-0001-20261226-abcd"
TAIL = "AC2 is not ticked\n" + "x" * 900 + "\nEND-OF-TAIL"
SPEC = """---
id: SPEC-0001
title: "Feature"
status: in-progress
---

## Acceptance criteria

- [x] the file exists
- [ ] a real merge works.

## Definition of done

- [ ] Acceptance criteria all met.
"""
DEFER = {"choice": "defer", "reason": "only after merge", "human": None,
         "acs": [{"ac": "AC2", "how_to_check": "watch a merge",
                  "why_not_before_merge": "no merge yet"}]}
HUMAN = {"topic": "scope", "question": "Keep the second criterion?", "options": ["keep", "cut"],
         "recommend": 2}
ESCALATE = {"choice": "escalate", "reason": "a choice", "acs": [], "human": HUMAN}


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def _commit(repo, name, text):
    path = Path(repo) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", name)


class Runner:
    detachable = False

    def __init__(self, verdict=DEFER, *, during=None, **result):
        self.requests, self.verdict, self.during, self.result = [], verdict, during, result

    def run(self, req, **_kw):
        self.requests.append(req)
        if self.during:
            self.during()
        kw = {"exit_code": 0, "timed_out": False, "interrupted": False, "duration_s": 1.0,
              "is_error": False, "cost_usd": 0.25, "usage": {}, "session_id": "s",
              "verdict": self.verdict, "verdict_ok": True, "result_text": "",
              "raw_path": None, **self.result}
        return RunResult(**kw)


class World:
    def __init__(self, tmp_path, monkeypatch):
        for name in ("CONFIG", "DATA", "CACHE"):
            monkeypatch.setenv(f"NW_{name}_DIR", str(tmp_path / name.lower()))
        (tmp_path / "config").mkdir()
        self.tmp = tmp_path
        self.cfg = self.configure({"mode": "suggest"})
        self.root, self.wt = tmp_path / "root", tmp_path / "wt"
        self.root.mkdir()
        _git(self.root, "init", "-q", "-b", "main")
        _commit(self.root, ".nw/project.yaml",
                "schema: nw.project.v1\nproject: demo\nbase: main\n"
                "gates:\n  - {name: g, cmd: 'true', timeout_s: 30, required: true}\n"
                "merge: {policy: merge}\n")
        G.worktree_add(self.root, self.wt, "nw/c1", "main")
        _commit(self.wt, REL, SPEC)

    def configure(self, auto=None, **agentic):
        if auto is not None:
            agentic["auto_decisions"] = auto
        (self.tmp / "script.json").write_text("[]")
        agentic.update(runner="fake", fake_script=str(self.tmp / "script.json"))
        (self.tmp / "config" / "config.yaml").write_text(yaml.safe_dump(
            {"agentic": agentic, "org_files": [str(self.tmp / "ideas.org")],
             "org_ideas_file": str(self.tmp / "ideas.org"),
             "specs_dir": str(self.tmp / "root" / "docs" / "specs"),
             "outbox_targets": {"demo": {"repo_path": str(self.tmp / "root")}}}))
        self.cfg = load_config()
        return self.cfg

    def park(self, reason="spec_status", *, extra=None, **state):
        st = {"id": CID, "spec_id": "SPEC-0001", "project": "demo", "state": "CLOSING",
              "repo": {"root": str(self.root), "base": "main", "branch": "nw/c1",
                       "worktree": str(self.wt)},
              "spec": {"rel_path": REL}, "counters": {}, "cost": {}, **state}
        store.campaign_dir(self.cfg, CID).mkdir(parents=True, exist_ok=True)
        store.write_state(self.cfg, CID, st)
        Q._park(self.cfg, st, reason, "only spec-dod failed", "CLOSING",
                extra={"dod_tail": TAIL, **(extra or {})})
        return st

    def tick(self, runner, **kw):
        run_update(self.cfg, CID)              # SPEC-0775: planned by a judgement's resume
        report = Q.tick(self.cfg, runner=runner, **kw)
        assert not report.errors, report.errors
        return runner

    def state(self):
        return store.read_state(self.cfg, CID)

    def record(self):
        return self.state()["judgements"][-1]

    def events(self, kind="park_judged"):
        return store.read_ledger(self.cfg, CID, types=[kind])

    def escalations(self):
        return [ESC.read(self.cfg, f"ESC-{n:04d}") for n in ESC._ids(self.cfg)]


@pytest.fixture
def world(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


# ---- settings ---------------------------------------------------------------------------------

@pytest.mark.parametrize("key,good,bad,fallback", [
    ("accept_postmerge", True, "yes", False),
    ("mode", "suggest", "apply", "off"),
    ("tier", "judge", "huge", "deep"),
    ("model", "claude-x", "", None),
    ("budget_usd", 3.5, 0, 2.0),
    ("budget_usd", 1, True, 2.0),
    ("budget_usd", 4.0, float("inf"), 2.0),
])
def test_settings_table(key, good, bad, fallback):
    def got(host, project=None):
        agentic = {"auto_decisions": {key: host}}
        if project is not None:
            agentic["project_auto_decisions"] = {"demo": {key: project}}
        return AD.effective({"agentic": agentic}, "demo")

    assert got(good) == ({**AD.DEFAULTS, key: good}, [])
    settings, [problem] = got(bad)
    assert settings[key] == fallback and f"auto_decisions.{key}" in problem
    assert got(good, bad)[0][key] == fallback                   # not the host's value
    assert got(bad, good)[0][key] == good


def test_unquoted_off_is_off():
    cfg = {"agentic": yaml.safe_load("auto_decisions: {mode: off}")}
    assert AD.effective(cfg, "demo") == (AD.DEFAULTS, [])


@pytest.mark.parametrize("auto", [None, {"mode": "off"}, {"mode": False}])
def test_off_starts_nothing(world, auto):
    world.configure(auto if auto is not None else {})
    world.park()
    runner = world.tick(Runner())
    assert not runner.requests and "judgements" not in world.state() and not world.events()


def test_live_enable_and_project_file_is_ignored(world):
    world.configure({})
    world.park()
    path = world.root / ".nw/project.yaml"
    original = path.read_text()
    path.write_text(original + "auto_decisions: {mode: suggest}\n")
    assert not world.tick(Runner(), admit=True).requests
    path.write_text(original)
    world.configure(project_auto_decisions={"demo": {"mode": "suggest"}})
    assert len(world.tick(Runner()).requests) == 1


# ---- the run ----------------------------------------------------------------------------------

@pytest.mark.parametrize("model", [None, "claude-opus-5-0"])
def test_request(world, model):
    world.configure({"mode": "suggest", "tier": "marshal", "model": model, "budget_usd": 1.5})
    world.park(last_review={"loop": 0, "verdicts": {"conformance_reviewer": {
        "loop": 0, "run": "001-x", "verdict": "approve",
        "findings": [{"severity": "minor", "title": "a tiny nit"}]}}})
    [req] = world.tick(Runner()).requests
    row = T.tier_model(world.cfg, "claude", "marshal")
    assert req.model == (model or row["model"])
    assert req.max_budget_usd == 1.5 and req.read_only and req.persona == "park_judge"
    for text in ("a real merge works", "- AC2: ", "a tiny nit", "END-OF-TAIL", "## Acceptance"):
        assert text in req.prompt
    assert "- AC1: " not in req.prompt
    [start] = world.events("run.start")
    assert start["step"]["kind"] == "judge" and world.record()["run_id"] == start["run_id"]


def test_one_cause_is_judged_once(world):
    world.park()
    runner = Runner()
    for _ in range(2):
        world.tick(runner)                       # each tick is a new pool: a restart too
    world.park(judgements=world.state()["judgements"])          # resumed, nothing changed
    world.tick(runner)
    assert len(runner.requests) == 1
    _commit(world.wt, REL, SPEC + "\nchanged\n")
    world.tick(runner)
    assert len(runner.requests) == 2
    st = world.state()
    st["last_gate"] = {"gate_seq": 7, "ok": True}
    store.write_state(world.cfg, CID, st)
    world.tick(runner)
    st = world.state()
    st["last_review"] = {"loop": 0, "verdicts": {"conformance_reviewer": {"run": "9"}}}
    store.write_state(world.cfg, CID, st)
    world.tick(runner)
    assert len(runner.requests) == 4 and len(world.state()["judgements"]) == 4


@pytest.mark.parametrize("case", ["other_reason", "hold", "pending_hold", "escalation",
                                  "red_main", "not_admitting", "cost_cap"])
def test_not_eligible(world, case):
    hold = {"reason": "human", "detail": "wait", "by": "human"}
    if case == "other_reason":
        world.park("gates_failed")
    elif case == "hold":
        world.park(extra={"park_request": hold})
    elif case == "red_main":
        world.park(extra={"red_main": 1})
    elif case == "cost_cap":
        world.park(cost={"cap_usd": 1.0, "total_usd": 0.0})
    else:
        st = world.park()
        if case == "pending_hold":
            st["park_requested"] = hold
            store.write_state(world.cfg, CID, st)
        if case == "escalation":
            ESC.apply_escalate(world.cfg, ESC.plan_escalate(
                world.cfg, CID, question="q?", topic="scope"))
    before = world.state()
    runner = world.tick(Runner(), admit=case != "not_admitting")
    assert not runner.requests
    after = world.state()
    assert "judgements" not in after and after["park"] == before["park"]


def test_a_real_close_stores_the_whole_dod_tail(world):
    status = "open-" + "z" * 600 + "-tail-end"
    spec = SPEC.replace("status: in-progress", f"status: {status}")
    _commit(world.wt, REL, spec)
    cdir = store.campaign_dir(world.cfg, CID)
    cdir.mkdir(parents=True)
    accepted = SPEC.replace("status: in-progress", "status: accepted").replace("- [x]", "- [ ]")
    (cdir / "spec_at_open.md").write_text(accepted)
    store.write_state(world.cfg, CID, {
        "id": CID, "spec_id": "SPEC-0001", "project": "demo", "state": "CLOSING",
        "repo": {"root": str(world.root), "base": "main", "branch": "nw/c1",
                 "worktree": str(world.wt)},
        "spec": {"rel_path": REL, "sha256_at_open": hashlib.sha256(accepted.encode()).hexdigest()},
        "counters": {}, "cost": {}})
    runner = world.tick(Runner())                              # the close parks
    park = world.state()["park"]
    assert park["reason"] == "spec_status", park
    assert len(park["dod_tail"]) > 500 and "-tail-end (must be done)" in park["dod_tail"]
    assert "-tail-end (must be done)" not in park["detail"]
    world.tick(runner)
    [req] = runner.requests
    assert "-tail-end (must be done)" in req.prompt


def test_a_park_without_dod_tail_is_judged_from_its_detail(world):
    world.park()
    st = world.state()
    del st["park"]["dod_tail"]
    store.write_state(world.cfg, CID, st)
    other = {**st, "park": {**st["park"], "detail": "something else"}}
    assert PJ.cause_key(st) != PJ.cause_key(other)
    [req] = world.tick(Runner()).requests
    assert "### Failing spec-dod lines\n\nonly spec-dod failed" in req.prompt
    assert world.record()["cause"] == PJ.cause_key(st)


def _review(loop, severity="major"):
    return {"loop": 0, "verdicts": {"conformance_reviewer": {
        "loop": loop, "run": "001-x", "verdict": "approve",
        "findings": [{"severity": severity, "title": "Broken", "files": []}]}}}


@pytest.mark.parametrize("state,problems", [
    ({"counters": {"loops": 1}, "last_review": _review(1)}, ["defer_open_finding"]),
    ({"last_gate": {"ok": False, "gate_seq": 1}}, ["defer_open_finding"]),
    ({"counters": {"loops": 1}, "last_review": _review(0)}, []),          # an earlier loop
])
def test_a_defer_is_checked_against_the_campaign(world, state, problems):
    world.park(**state)
    world.tick(Runner())
    rec = world.record()
    assert (rec["status"], rec["problems"]) == ("refused" if problems else "suggested", problems)


@pytest.mark.parametrize("case", ["rate_limit", "max_personas"])
def test_the_dispatch_gate_holds_the_judge(world, monkeypatch, case):
    world.park()
    if case == "rate_limit":
        PG.rate_limit_path(world.cfg).parent.mkdir(parents=True, exist_ok=True)
        PG.rate_limit_path(world.cfg).write_text(json.dumps(
            {"until": "2999-01-01T00:00:00+00:00", "backoff_s": 60}))
    else:
        world.configure({"mode": "suggest"}, workers={"max_personas": 1})
        monkeypatch.setattr(PG, "live_persona_runs", lambda *_a: 1)
    runner = world.tick(Runner())
    assert not runner.requests and "judgements" not in world.state()
    assert not world.events("run.start")


def test_a_backoff_begun_after_admission_holds_the_judge_at_dispatch(world):
    PG.rate_limit_path(world.cfg).parent.mkdir(parents=True, exist_ok=True)
    PG.rate_limit_path(world.cfg).write_text(json.dumps(
        {"until": "2999-01-01T00:00:00+00:00", "backoff_s": 60}))
    held = RPS.dispatch(world.cfg, world.park(), PJ.STEP, SimpleNamespace(persona=PJ.NAME))
    assert type(held).__name__ == "HeldRunner"


def test_a_judge_in_flight_takes_no_slot_and_its_campaign_gets_no_other_run(world):
    world.configure({"mode": "suggest"}, profiles={"balanced": {"slots": 1}})
    release = threading.Event()

    class Blocking(Runner):
        def run(self, req, **kw):
            got = super().run(req, **kw)
            release.wait(waits.WAIT_S)
            return got

    runner, pool, other = Blocking(), Q.StepPool(), "SPEC-0002-20261226-abcd"
    world.park()
    try:
        Q.tick(world.cfg, runner=runner, pool=pool)
        waits.until(lambda: runner.requests)
        assert pool.ids() == {CID} and pool.slot_flights() == set()
        assert Q._SlotWatch(world.cfg, pool).count() == 0
        store.campaign_dir(world.cfg, other).mkdir(parents=True)
        store.write_state(world.cfg, other, {
            **world.state(), "id": other, "state": "WAITING", "park": None, "judgements": [],
            "waiting": {"resume_to": "GATING"}})
        report = Q.tick(world.cfg, runner=runner, pool=pool)
        assert [s["reason"] for s in report.steps if s["campaign"] == other][0] == "slot_free"
        resumed = world.state()                             # resumed under the flying judge
        resumed.update(state="IMPLEMENTING", park=None)
        store.write_state(world.cfg, CID, resumed)
        Q.tick(world.cfg, runner=runner, pool=pool)
        assert [r.persona for r in runner.requests if r.env["NW_CAMPAIGN"] == CID] \
            == ["park_judge"]
        assert [e["persona"] for e in world.events("run.start")] == ["park_judge"]
    finally:
        release.set()
        pool.wait_all()
        pool.shutdown()


@pytest.mark.parametrize("cap,runs", [(None, 1), (1.0, 0)])
def test_the_settings_win_over_a_profiles_park_judge(world, cap, runs):
    # the profile would allow the run under a $1 cap; `budget_usd` (2.0) does not
    world.configure({"mode": "suggest"}, profiles={"balanced": {"personas": {"park_judge": {
        "model": "haiku", "max_budget_usd": 0.1 if cap else 9.0, "read_only": False}}}})
    world.park(cost={"cap_usd": cap, "total_usd": 0.0} if cap else {})
    requests = world.tick(Runner()).requests
    assert len(requests) == runs
    for req in requests:
        assert req.max_budget_usd == 2.0 and req.read_only and req.allowed_tools == ()
        assert req.model == T.tier_model(world.cfg, "claude", "deep")["model"]


@pytest.mark.parametrize("model,want", [
    ("openai/gpt-x", "openai/gpt-x"), ("claude-opus-5-0", "anthropic/claude-opus-5-0"),
    ("opus", None)])
def test_a_set_model_without_a_provider_on_pi(world, monkeypatch, model, want):
    monkeypatch.delenv("NW_AGENTIC_RUNNER", raising=False)
    world.configure({"mode": "suggest", "model": model})
    world.cfg["agentic"]["runner"] = "pi"
    st = world.park()
    world.cfg["agentic"]["pi_consent"] = {st["project"]: ["openai"]}            # SPEC-0891
    req = PS.build_request(world.cfg, PR.resolve_profile(world.cfg, "balanced"),
                           P.load_project_config(world.root / ".nw" / "project.yaml"), st,
                           "park_judge", run_dir=world.tmp / "runs" / "001-park_judge")
    want = want or R.map_pi_model("opus", req.effort, world.cfg)["model"]
    assert req.model == want and f"{req.pi_provider}/{req.pi_id}" == want


def test_an_unpermitted_set_model_on_pi_takes_the_claude_row(world, monkeypatch):   # SPEC-0891
    monkeypatch.delenv("NW_AGENTIC_RUNNER", raising=False)
    world.configure({"mode": "suggest", "model": "openai/gpt-x"})
    world.cfg["agentic"]["runner"] = "pi"
    st = world.park()
    req = PS.build_request(world.cfg, PR.resolve_profile(world.cfg, "balanced"),
                           P.load_project_config(world.root / ".nw" / "project.yaml"), st,
                           "park_judge", run_dir=world.tmp / "runs" / "001-park_judge")
    assert (req.runner, req.pi_provider) == ("claude", None)
    assert req.model == T.tier_model(world.cfg, "claude", "deep")["model"]


# ---- the verdict check ------------------------------------------------------------------------

CRITERIA = PJ.criteria(SPEC)
_AC2 = DEFER["acs"][0]


@pytest.mark.parametrize("verdict,kw,code", [
    ({**DEFER, "reason": " "}, {}, "schema"),
    ("nope", {}, "schema"),
    ({**DEFER, "acs": [_AC2, {"ac": "AC9"}]}, {}, "unknown_ac"),
    ({"choice": "implement", "reason": "r", "acs": [{"ac": "AC1"}]}, {}, "unknown_ac"),
    (DEFER, {"spec_criteria": []}, "defer_nothing_open"),
    ({**DEFER, "acs": []}, {}, "defer_incomplete"),
    ({**DEFER, "acs": [{"ac": "AC2", "how_to_check": "x"}]}, {}, "defer_incomplete"),
    (DEFER, {"has_open_finding": True}, "defer_open_finding"),
    (DEFER, {"gate_ok": False}, "defer_open_finding"),
    ({"choice": "implement", "reason": "r", "acs": []}, {}, "implement_no_ac"),
    ({**ESCALATE, "human": None}, {}, "escalate_no_question"),
    ({**ESCALATE, "human": {**HUMAN, "options": ["one"]}}, {}, "escalate_no_question"),
])
def test_verdict_check(verdict, kw, code):
    args = {"spec_criteria": CRITERIA, "has_open_finding": False, "gate_ok": True, **kw}
    assert code in PJ.check_verdict(verdict, **args)


@pytest.mark.parametrize("verdict", [DEFER, ESCALATE,
                                     {"choice": "rework", "reason": "r", "acs": []},
                                     {"choice": "implement", "reason": "r",
                                      "acs": [{"ac": "AC2"}]}])
def test_verdict_accepted(verdict):
    assert PJ.check_verdict(verdict, spec_criteria=CRITERIA, has_open_finding=False,
                            gate_ok=True) == []


@pytest.mark.parametrize("extra,open_", [
    ({}, True),
    ({"waived": [{"id": "r#0", "title": "Broken"}]}, False),
    ({"scope": "out"}, False),
    ({"human": True}, False),
])
def test_open_finding(extra, open_):
    finding = {"severity": "major", "title": "Broken", "files": ["a"]}
    if extra.get("scope"):
        finding["scope"] = "out"
    state = {"last_review": {"verdicts": {"r": {"loop": 0, "findings": [finding]}},
                             "waived": extra.get("waived")}}
    if extra.get("human"):
        state["human_overrides"] = {"waive": [{"id": "r#0", "title": "Broken"}]}
    assert PJ.open_finding(state) is open_


def test_a_null_string_is_no_question(world):
    world.park()
    world.tick(Runner({**DEFER, "human": "null"}))
    rec = world.record()
    assert (rec["status"], rec["human"], rec["problems"]) == ("suggested", None, [])


# ---- outcomes ---------------------------------------------------------------------------------

def _loops(st):
    return {k: v for k, v in Q._counters(dict(st)).items() if k != "runs"}


def _unchanged(world, before, spec):
    st, park = world.state(), before["park"]
    assert (world.wt / REL).read_text() == spec
    assert _git(world.wt, "status", "--porcelain") == ""
    assert st["state"] == "PARKED" and st["park"] == park
    assert _loops(st) == _loops(before)


@pytest.mark.parametrize("runner,status,problems", [
    (Runner(), "suggested", []),
    (Runner({**DEFER, "acs": []}), "refused", ["defer_incomplete"]),
    (Runner(None, verdict_ok=False), "failed", []),
    (Runner(None, is_error=True, exit_code=1, verdict_ok=False), "failed", []),
    (Runner(None, timed_out=True, verdict_ok=False), "failed", []),
])
def test_outcomes_change_nothing_and_are_not_retried(world, runner, status, problems):
    world.park()
    before = world.state()
    runner.requests = []
    world.tick(runner)
    world.tick(runner)
    assert len(runner.requests) == 1 and not world.events("apply_error")
    rec = world.record()
    assert (rec["status"], rec["problems"]) == (status, problems)
    assert world.state()["cost"]["by_persona"]["park_judge"] == 0.25
    [ev] = world.events()
    assert {k: ev[k] for k in PJ.event_payload(rec)} == PJ.event_payload(rec)
    E.sync(world.cfg)
    [public] = [e for e in E.read_since(world.cfg, 0) if e["type"] == "park_judged"]
    assert public["data"]["status"] == status
    _unchanged(world, before, SPEC)


def test_apply_error_fails_the_record_without_a_park(world, monkeypatch):
    world.park()
    before = world.state()

    def boom(*_a):
        raise RuntimeError("boom")

    monkeypatch.setattr(PJ, "_fill", boom)
    Q.tick(world.cfg, runner=Runner())
    assert world.record()["status"] == "failed"
    assert not Q._open_runs(world.cfg, CID)
    _unchanged(world, before, SPEC)


@pytest.mark.parametrize("result", [
    {"interrupted": True},
    {"is_error": True, "exit_code": 1, "result_text": "API Error: 429 rate limit"},
])
def test_interrupted_and_rate_limited_run_again(world, result):
    world.park()
    before = world.state()
    world.tick(Runner(None, verdict_ok=False, **result))
    assert world.state()["judgements"] == [] and not world.events()
    _unchanged(world, before, SPEC)
    (store.agentic_dir(world.cfg) / "rate-limit.json").unlink(missing_ok=True)
    world.tick(Runner())
    assert world.record()["status"] == "suggested"


def test_a_lost_run_is_failed(world):
    st = world.park()
    st = world.state()
    st["judgements"] = [PJ.new_record(world.cfg, st, "c") | {"run_id": "001-park_judge"},
                        PJ.new_record(world.cfg, st, "never") | {"run_id": "002-park_judge"}]
    store.write_state(world.cfg, CID, st)
    store.append_event(world.cfg, CID, "run.start", {
        "persona": "park_judge", "run_id": "001-park_judge", "model": "m", "effort": None,
        "max_budget_usd": 1.0, "timeout_s": 1, "permission_mode": "dontAsk",
        "prompt_sha256": "x"})
    store.append_event(world.cfg, CID, "run.end", Q._record_run(
        world.state(), "park_judge", "001-park_judge", Q._synthetic_failure("x"), 1.0)[0][1])
    assert PJ.settle(world.cfg) == []
    [rec] = world.state()["judgements"]
    assert (rec["cause"], rec["status"]) == ("c", "failed") and len(world.events()) == 1


def test_a_restarted_runner_adopts_an_open_judge_run(world):
    world.park()
    st = world.state()
    rid = "001-park_judge"
    st["judgements"] = [PJ.new_record(world.cfg, st, PJ.cause_key(st)) | {"run_id": rid}]
    store.write_state(world.cfg, CID, st)
    run_dir = store.runs_dir(world.cfg, CID) / rid
    run_dir.mkdir(parents=True)
    (run_dir / "request.json").write_text(json.dumps({"persona": "park_judge"}))
    (run_dir / "prompt.md").write_text("p")
    store.append_event(world.cfg, CID, "run.start", {
        "persona": "park_judge", "run_id": rid, "model": "m", "effort": None,
        "max_budget_usd": 1.0, "timeout_s": 60, "permission_mode": "dontAsk",
        "prompt_sha256": "x", "state": "PARKED", "step": {"kind": "judge", "personas": []}})

    class Detachable(Runner):
        detachable = True

    runner = world.tick(Detachable())
    assert len(runner.requests) == 1 and not Q._open_runs(world.cfg, CID)
    assert world.record()["status"] == "suggested" and len(world.state()["judgements"]) == 1


# ---- escalation -------------------------------------------------------------------------------

def _decisions(world):
    return [d for d in DEC.read(world.cfg) if d.get("rule") == PJ.RULE]


@pytest.mark.parametrize("verdict", [ESCALATE, {**DEFER, "acs": [], "human": HUMAN}])
def test_a_scope_choice_opens_one_human_only_escalation(world, verdict):
    world.park()
    runner = Runner(verdict)
    world.tick(runner)
    world.tick(runner)
    [esc] = world.escalations()
    assert esc["recommendation"] is None and esc["topic"] == "scope"
    assert [o["label"] for o in esc["options"]] == ["keep", "cut"]
    assert any("recommended option: 2. cut" in f for f in esc["facts"])
    before = world.state()
    park = world.state()["park"]
    assert (park["reason"], park["escalated_from"], park["resume_to"]) == \
        ("human_decision", "spec_status", "CLOSING")
    assert world.record()["escalation_id"] == esc["id"]
    assert world.events()[0]["escalation_id"] == esc["id"] and len(world.events()) == 1
    [fact] = [f for f in esc["facts"] if f.startswith("park judge ") and "option" not in f]
    if verdict["choice"] == "defer":        # refused: not a suggestion, problems named
        assert "suggests" not in " ".join(esc["facts"]) and "defer_incomplete" in fact
        assert PJ.ASSERTION in fact
    else:
        assert fact == "park judge suggests: escalate: a choice"
    [decision] = _decisions(world)
    assert decision["kind"] == "escalate"
    ESC.withdraw(world.cfg, esc["id"], "no", "conductor")
    world.tick(runner)
    assert len(world.escalations()) == 1 and len(runner.requests) == 1


def test_a_filing_error_is_retried_from_the_record(world, monkeypatch):
    world.park()
    runner = Runner(ESCALATE)
    real = ESC.apply_escalate
    monkeypatch.setattr(ESC, "apply_escalate",
                        lambda *a: (_ for _ in ()).throw(OSError("disk")))
    world.tick(runner)
    rec = world.record()
    assert "disk" in rec["escalation_error"] and rec["human"] == HUMAN
    assert world.events()[0]["escalation_id"] is None
    monkeypatch.setattr(ESC, "apply_escalate", real)
    world.tick(Runner())                                   # a restarted runner: no new run
    [esc] = world.escalations()
    assert esc["question"] == HUMAN["question"] and len(esc["options"]) == 2
    assert any("2. cut" in f for f in esc["facts"])
    assert world.record()["escalation_id"] == esc["id"] and len(world.events()) == 1
    assert len(runner.requests) == 1


def test_a_stale_result_files_nothing(world):
    world.park()

    def reparked():
        st = world.state()
        Q._park(world.cfg, st, "spec_status", "again", "CLOSING")

    world.tick(Runner(ESCALATE, during=reparked))
    assert world.record()["status"] == "stale" and not world.escalations()


def test_a_suggested_defer_carries_the_assertion_on_its_escalation(world):
    world.park()
    world.tick(Runner({**DEFER, "human": HUMAN}))
    assert world.record()["status"] == "suggested"
    [esc] = world.escalations()
    assert f"park judge suggests: defer: only after merge ({PJ.ASSERTION})" in esc["facts"]


def _fail_filing(world, monkeypatch):
    world.park()
    real = ESC.apply_escalate

    def disk(*_a):
        raise OSError("disk")

    monkeypatch.setattr(ESC, "apply_escalate", disk)
    world.tick(Runner(ESCALATE))
    assert world.record()["escalation_error"]
    monkeypatch.setattr(ESC, "apply_escalate", real)


@pytest.mark.parametrize("case", ["reparked", "other_escalation", "open_for_only"])
def test_a_filing_retry_files_nothing_once_the_park_moved(world, monkeypatch, case):
    _fail_filing(world, monkeypatch)
    if case == "reparked":             # the same cause, another park
        Q._park(world.cfg, world.state(), "spec_status", "again", "CLOSING",
                extra={"dod_tail": TAIL})
    elif case == "other_escalation":
        ESC.apply_escalate(world.cfg, ESC.plan_escalate(world.cfg, CID, question="other?",
                                                        topic="scope"))
    else:                              # an open record while the park key still matches
        monkeypatch.setattr(ESC, "open_for", lambda *_a: {"id": "ESC-9999"})
        monkeypatch.setattr(ESC, "plan_escalate",
                            lambda *_a, **_k: pytest.fail("planned a second escalation"))
    before = len(world.escalations())
    runner = world.tick(Runner())
    assert not runner.requests and len(world.escalations()) == before
    assert world.record()["escalation_id"] is None


# ---- surfaces ---------------------------------------------------------------------------------

def test_surfaces(world):
    world.park()
    world.tick(Runner())
    lines = "\n".join(AD.show_lines(world.cfg, world.state()))
    assert PJ.ASSERTION in lines and "mode suggest · tier deep" in lines and "AC2" in lines
    doc = DC.build(world.cfg, CID)["judgement"]
    assert doc["choice"] == "defer" and doc["note"] == PJ.ASSERTION
    run = CliRunner().invoke(cli, ["queue", "auto-decisions"], obj=None)
    assert run.exit_code == 0, run.output
    assert PJ.ASSERTION in run.output and CID in run.output
    run = CliRunner().invoke(cli, ["queue", "auto-decisions", "--json"])
    view = json.loads(run.output)
    assert view["host"]["settings"]["mode"] == "suggest"
    assert view["campaigns"][0]["judgements"][0]["status"] == "suggested"
    run = CliRunner().invoke(cli, ["campaign", "show", CID, "--json"])
    shown = json.loads(run.output)
    assert shown["auto_decisions"]["budget_usd"] == 2.0 and shown["judgements"]
    run = CliRunner().invoke(cli, ["campaign", "show", CID])
    assert PJ.ASSERTION in run.output, run.output
