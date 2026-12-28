"""SPEC-0856: automatic repair of a failing main is set per project
(`agentic.red_main.projects`). Real git repo and data dir in tmp_path; the tick is
`queue._red_main_step` with project lookup faked and campaign admission off."""
import datetime as dt
import json
import threading
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from test_agentic_close import _commit, _git_env, world  # noqa: F401
from nightwright.agentic import escalations as ESC
from nightwright.agentic import gitops as git
from nightwright.agentic import persona_gate as PG
from nightwright.agentic import project as P
from nightwright.agentic import queue as Q
from nightwright.agentic import redmain as RM
from nightwright.agentic import store
from nightwright.agentic.dashboard import snapshot as DS
from nightwright.cli import cli

pytestmark = pytest.mark.fast

A, B = "alpha", "beta"
NOW = dt.datetime(2026, 11, 4, 12, 0, tzinfo=dt.timezone.utc).timestamp()
LATE = NOW + 14401
FAIL = "tests/t.py::test_a"
SOURCES = ["sentinel", "cadence:tui"]


@pytest.fixture
def env(world, monkeypatch):
    cfg, root = world["cfg"], world["root"]
    localized = []
    pcfg = {"_root": str(root), "base": "main", "merge": {"policy": "merge", "base": "main"}}
    monkeypatch.setattr(P, "project_config", lambda cfg, project: dict(pcfg))
    monkeypatch.setattr(Q.SN, "projects", lambda cfg: [A, B])
    monkeypatch.setattr(Q, "_cadence_projects", lambda cfg: [])
    monkeypatch.setattr(Q, "_admit_red_fix", lambda *a: None)
    monkeypatch.setattr(RM, "localize", lambda *a, **k: localized.append(1) or
                        {"culprit": None, "why": "nothing"})
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    e = SimpleNamespace(cfg=cfg, root=root, localized=localized)
    _set(e)
    return e


def _set(env, on=(), undo=(), **red):
    """`on`: projects with `repair`; `undo`: projects with `revert`; `red`: global keys."""
    projects = {n: {"repair": n in on, "revert": n in undo} for n in {*on, *undo}}
    env.cfg["agentic"] = {"escalations": {"notify": "none"},
                          "red_main": {**({"projects": projects} if projects else {}), **red}}


def _red(env, project=B, source="sentinel", sha=None):
    return RM.on_red(env.cfg, project, sha or git.rev_parse(env.root), [FAIL],
                     root=str(env.root), now=NOW, source=source)


def _edit(env, project=B, **kw):
    rec = {**RM.read(env.cfg, project), **kw}
    RM._save(env.cfg, project, rec)
    return rec


def _rec(env, project=B):
    return RM.read(env.cfg, project)


def _tick(env):
    ctx = SimpleNamespace(cfg=env.cfg, stop=threading.Event(), progress=lambda: None,
                          hold_config=lambda *a: False)
    pool = SimpleNamespace(red_localize=None, ids=lambda: set(), deferred_noted=set())
    Q._red_main_step(ctx, pool, SimpleNamespace(steps=[], admitted=0), own=True)
    assert not pool.deferred_noted, pool.deferred_noted


def _fixes(env, project=B):
    return [s for s in store.list_campaigns(env.cfg, include_terminal=True, project=project)
            if s.get("kind") in RM.RED_KINDS]


def _set_campaign(env, cid, **kw):
    store.write_state(env.cfg, cid, {**store.read_state(env.cfg, cid), **kw})


def _open_escs(env, project=B):
    return [r for r in ESC.list_all(env.cfg, "open") if r.get("project") == project]


def _cli(*args):
    res = CliRunner().invoke(cli, ["queue", "sentinel", *args])
    assert res.exit_code == 0, res.output
    return res.output


def _step(env, rec=None, now=NOW + 60, active=(), project=B):
    return RM.step(env.cfg, project, now=now, active=active, red=rec or _rec(env, project),
                   project_cfg={})


def _failed(n=2, **kw):
    return [{"campaign": f"F{i}", "kind": "fixforward", "outcome": "failed", **kw}
            for i in range(n)]


# ---- the setting ----------------------------------------------------------------------------

@pytest.mark.parametrize("red,expect", [
    ({}, (False, False)),
    ({"revert": True}, (False, False)),
    ({"projects": {B: {"repair": True}}}, (True, False)),
    ({"projects": {B: {"revert": True}}}, (False, False)),
    ({"projects": {B: {"repair": True, "revert": True}}}, (True, True)),
    ({"projects": {B: {"repair": True, "revert": True}}, "revert": True}, (True, True)),
    ({"projects": {B: {"repair": True, "revert": True}}, "revert": False}, (True, False)),
    ({"projects": {B.upper(): {"repair": True}}}, (False, False)),
    ({"projects": [B]}, (False, False)),
    ({"projects": "all"}, (False, False)),
    ({"projects": {B: True}}, (False, False)),
    ({"projects": {B: {"repair": "true", "revert": "yes"}}}, (False, False)),
    ({"projects": {B: {"repair": 1, "revert": True}}}, (False, False)),
    ({"projects": {B: {"repair": True, "revert": 1}}}, (True, False)),
])
def test_repair_for(red, expect):
    assert RM.repair_for({"agentic": {"red_main": red}}, B) == expect


# ---- what starts ----------------------------------------------------------------------------

@pytest.mark.parametrize("source", SOURCES)
def test_without_an_entry_a_red_holds_merges_and_starts_nothing(env, source):
    _set(env, fixforward_attempts=0)            # exhausted at once, were repair on
    _red(env, source=source)
    _edit(env, merges=[{"campaign": "C-1", "target_sha": "a", "merged_sha": "b"}])
    for _ in range(2):
        _tick(env)
    assert _rec(env)["open"] and _fixes(env) == [] and env.localized == []
    assert "held" in RM.holding(env.cfg, B, {"kind": "implement"})
    assert len(_open_escs(env)) == 1


@pytest.mark.parametrize("source", SOURCES)
def test_only_the_project_with_repair_on_gets_fix_campaigns(env, source):
    _set(env, on=[A])
    _red(env, A, source)
    _red(env, B, source)
    for _ in range(3):
        _tick(env)
    assert [s["kind"] for s in _fixes(env, A)] == ["fixforward"] and _fixes(env, B) == []
    assert _open_escs(env, A) == [] and len(_open_escs(env, B)) == 1


@pytest.mark.parametrize("on,undo,red,reverts", [
    ([B], [B], {}, True),
    ([B], [], {}, False),
    ([B], [B], {"revert": False}, False),
    ([], [B], {}, False),
])
def test_undo_needs_repair_revert_and_no_global_veto(env, on, undo, red, reverts):
    _set(env, on=on, undo=undo, **red)
    _red(env)
    _edit(env, fixes=_failed())
    search = _step(env)[0]
    _edit(env, culprit={"campaign": "C-B", "target_sha": "a", "merged_sha": "b"})
    undoing = _step(env)[0]
    if reverts:
        assert (search, undoing) == ("localize", "open_revert")
    else:
        assert (search, undoing) == ("escalate", "escalate")


# ---- the repair-off escalation --------------------------------------------------------------

def test_the_repair_off_escalation_is_human_only_and_filed_once(env):
    _red(env)
    _edit(env, merges=[{"campaign": "C-OLD"}, {"campaign": "C-NEW"}])
    for _ in range(3):
        _tick(env)
    (esc,) = _open_escs(env)
    q = esc["question"]
    assert "automatic repair is off for this project, so nobody is working on it." in q
    assert "episode 1" in q and "Non-fix merges are held until it is green." in q
    assert "exhausted" not in json.dumps(esc) and "one-time repair" not in q
    labels = [o["label"] for o in esc["options"]]
    assert labels[0] == f"repair it once: nw queue sentinel resume-fix --project {B} --yes"
    assert "by hand" in labels[1] and "--fixes-red" in labels[1] and "C-NEW" in labels[1]
    assert labels[2] == f"accept red for now: nw queue sentinel clear --project {B}"
    assert f"failing: {FAIL}" in esc["facts"]
    assert any(f"agentic.red_main.projects.{B}.repair" in f for f in esc["facts"])
    assert esc["recommendation"] is None and esc["topic"] == "scope"
    assert ESC.human_only(esc) and not ESC.eligible(esc)
    assert _rec(env)["escalation_repair_off"] is True


def test_an_unconfirmed_red_escalates_late_with_the_repair_off_text(env):
    _red(env)
    _edit(env, awaiting_refresh=True)
    assert _step(env)[0] == "none"
    action, why = _step(env, now=LATE)
    assert action == "escalate"
    RM.escalate(env.cfg, B, why)
    (esc,) = _open_escs(env)
    assert "automatic repair is off" in esc["question"] and why not in esc["question"]
    assert esc["recommendation"] is None
    assert _step(env, now=LATE)[0] == "none"


def test_a_handed_off_fix_escalates_late_saying_the_pull_request_awaits_a_merge(env):
    _red(env)
    _edit(env, fixes=[{"campaign": "F1", "kind": "fixforward", "outcome": "merged"}])
    assert _step(env)[0] == "none"
    action, why = _step(env, now=LATE)
    assert action == "escalate"
    RM.escalate(env.cfg, B, why)
    (esc,) = _open_escs(env)
    assert "automatic repair is off" in esc["question"]
    assert "the fix's pull request awaits a merge" in esc["question"]
    assert "nobody" not in esc["question"]
    labels = [o["label"] for o in esc["options"]]
    assert len(labels) == 2 and not any("resume-fix" in x for x in labels)


@pytest.mark.parametrize("parked", [False, True])
def test_a_fix_that_can_still_fail_files_nothing_however_old(env, parked):
    _red(env)
    active = []
    if parked:
        active = [{"id": "F1", "project": B, "kind": "fixforward", "red_episode": 1,
                   "state": "PARKED", "park": {"reason": "cost_cap", "auto": {"rule": "x"}}}]
        _edit(env, fixes=[{"campaign": "F1", "kind": "fixforward", "outcome": None}])
    else:
        _edit(env, fixes=[{"campaign": "F1", "kind": "fixforward", "outcome": "merged",
                           "merged_sha": "a" * 40}])
    assert _step(env, now=NOW + 10 ** 7, active=active)[0] == "none"
    _set(env, on=[B])                   # repair on: as before, it escalates
    assert _step(env, now=LATE, active=active)[0] == "escalate"


# ---- the one-time repair --------------------------------------------------------------------

def test_one_time_repair_opens_one_campaign_and_reports_its_failure(env):
    _set(env, undo=[B], fixforward_attempts=0)
    _red(env)
    _tick(env)
    (first,) = _open_escs(env)

    before = _rec(env)
    out = _cli("resume-fix", "--project", B)
    assert "would ask for one repair attempt" in out and "automatic repair is off" in out
    assert _rec(env) == before and _open_escs(env) == [first]

    out = _cli("resume-fix", "--project", B, "--yes")
    assert "one repair attempt asked for" in out and "fix-forward" not in out
    assert _rec(env)["repair_once"] is True and _rec(env)["escalation"] is None
    assert ESC.read(env.cfg, first["id"])["status"] == "withdrawn"

    for _ in range(3):
        _tick(env)
    (fix,) = _fixes(env)
    assert fix["kind"] == "fixforward" and _open_escs(env) == []
    assert _rec(env)["repair_once"] is False and _rec(env)["fixes"][0]["once"] is True

    _set_campaign(env, fix["id"], state="ABANDONED")
    _edit(env, culprit={"campaign": "C-B", "target_sha": "a", "merged_sha": "b"})
    for _ in range(3):
        _tick(env)
    assert [s["id"] for s in _fixes(env)] == [fix["id"]] and env.localized == []
    (second,) = _open_escs(env)
    assert second["id"] != first["id"]
    assert "The one-time repair" in second["question"] and "failed." in second["question"]
    assert "exhausted" not in second["question"] and second["recommendation"] is None


def test_a_merged_one_time_fix_files_nothing_until_its_run_is_red(env):
    _red(env)                                   # opened at NOW: far older than escalate_after_s
    RM.resume_fix(env.cfg, B)
    _tick(env)
    (fix,) = _fixes(env)
    merged = _commit(env.root, "fix.txt", "fix\n", "fix")
    _set_campaign(env, fix["id"], state="MERGED", close={"merged_sha": merged})
    for _ in range(2):
        _tick(env)
    assert _rec(env)["fixes"][0]["outcome"] == "merged" and _open_escs(env) == []
    _red(env, sha=merged)
    _tick(env)
    (esc,) = _open_escs(env)
    assert "The one-time repair" in esc["question"] and len(_fixes(env)) == 1


def test_an_automatic_fix_that_failed_is_not_named_as_the_one_time_repair(env):
    _red(env)
    _edit(env, fixes=_failed())
    _tick(env)
    (esc,) = _open_escs(env)
    assert "one-time" not in esc["question"] and len(esc["facts"]) == 4


def test_one_time_repair_waits_for_usage_but_the_escalation_does_not(env, monkeypatch):
    monkeypatch.setattr(PG, "usage_until", lambda cfg: "later")
    _red(env)
    assert _step(env)[0] == "escalate"
    RM.resume_fix(env.cfg, B)
    assert _step(env) == ("none", "usage exhausted; fix-forward waits")
    monkeypatch.setattr(PG, "usage_until", lambda cfg: None)
    assert _step(env) == ("open_fixforward", "one-time repair")


def test_resume_fix_without_an_open_episode_refuses(env):
    with pytest.raises(ValueError):
        RM.resume_fix(env.cfg, B)


def test_resume_fix_with_repair_on_adds_a_credit(env):
    _set(env, on=[B])
    _red(env)
    _edit(env, fixes=_failed())
    assert "one more fix-forward attempt" in _cli("resume-fix", "--project", B)
    assert "opens another attempt" in _cli("resume-fix", "--project", B, "--yes")
    assert _rec(env)["resume_credit"] == 1 and _rec(env)["repair_once"] is False


def test_a_new_episode_does_not_inherit_a_one_time_request(env):
    _red(env)
    RM.resume_fix(env.cfg, B)
    _edit(env, escalation_repair_off=True)
    RM.on_green(env.cfg, B, git.rev_parse(env.root), now=NOW)
    rec = _red(env)
    assert rec["episode"] == 2 and not rec["repair_once"] and not rec["escalation_repair_off"]


def test_resume_fix_on_an_unconfirmed_red_does_not_refile_and_reports_the_failure(env):
    _red(env)                                   # opened at NOW: far older than escalate_after_s
    _edit(env, awaiting_refresh=True)
    _tick(env)
    (first,) = _open_escs(env)
    out = _cli("resume-fix", "--project", B, "--yes")
    assert "it has to wait: awaiting a refreshing sentinel run" in out
    assert "next tick opens it" not in out
    assert _step(env, now=LATE)[0] == "none"
    for _ in range(2):
        _tick(env)
    assert _open_escs(env) == [] and _fixes(env) == []

    rec = _rec(env)
    del rec["awaiting_refresh"]                 # a run at the tip confirmed the red
    RM._save(env.cfg, B, rec)
    _tick(env)
    (fix,) = _fixes(env)
    assert _open_escs(env) == []
    _set_campaign(env, fix["id"], state="ABANDONED")
    for _ in range(2):
        _tick(env)
    (second,) = _open_escs(env)
    assert second["id"] != first["id"] and "The one-time repair" in second["question"]


def test_a_request_overtaken_by_a_pull_request_still_escalates_the_hand_off(env):
    _red(env)                                   # opened at NOW: far older than escalate_after_s
    RM.resume_fix(env.cfg, B)
    _tick(env)
    (fix,) = _fixes(env)
    RM.resume_fix(env.cfg, B)                   # asked again while the fix runs
    _set_campaign(env, fix["id"], state="HANDED_OFF")
    for _ in range(2):
        _tick(env)
    (esc,) = _open_escs(env)
    assert "the fix's pull request awaits a merge" in esc["question"]
    assert _rec(env)["repair_once"] is True and len(_fixes(env)) == 1


@pytest.mark.parametrize("yes", [[], ["--yes"]])
def test_resume_fix_refuses_while_a_pull_request_awaits_a_merge(env, yes):
    _red(env)
    _edit(env, fixes=[{"campaign": "F1", "kind": "fixforward", "outcome": "merged"}])
    esc = RM.escalate(env.cfg, B, "x")
    before = _rec(env)
    res = CliRunner().invoke(cli, ["queue", "sentinel", "resume-fix", "--project", B, *yes])
    assert res.exit_code == 1 and "awaits a merge" in res.output, res.output
    assert _rec(env) == before and [r["id"] for r in _open_escs(env)] == [esc["id"]]
    with pytest.raises(ValueError, match="awaits a merge"):
        RM.resume_fix(env.cfg, B)
    _set(env, on=[B])                           # repair on: as before
    assert RM.resume_refusal(env.cfg, B) is None


def test_resume_fix_changes_nothing_when_the_withdraw_fails(env, monkeypatch):
    _red(env)
    _tick(env)
    (esc,) = _open_escs(env)
    before = _rec(env)

    def broken(*a, **k):
        raise OSError("disk")
    monkeypatch.setattr(ESC, "withdraw", broken)
    res = CliRunner().invoke(cli, ["queue", "sentinel", "resume-fix", "--project", B, "--yes"])
    assert res.exit_code == 1 and f"{esc['id']} could not be withdrawn" in res.output, res.output
    assert _rec(env) == before


def test_an_escalation_filed_while_resume_fix_ran_does_not_hide_the_failure(env):
    _red(env)
    RM.resume_fix(env.cfg, B)
    raced = RM.escalate(env.cfg, B, "x")        # the tick's escalate lands after the request
    _tick(env)
    (fix,) = _fixes(env)
    assert ESC.read(env.cfg, raced["id"])["status"] == "withdrawn" and _open_escs(env) == []
    assert _rec(env)["escalation"] is None
    _set_campaign(env, fix["id"], state="ABANDONED")
    _tick(env)
    (esc,) = _open_escs(env)
    assert "The one-time repair" in esc["question"]


def test_asking_twice_before_the_tick_is_one_repair(env):
    _red(env)
    for _ in range(2):
        _cli("resume-fix", "--project", B, "--yes")
    _tick(env)
    (fix,) = _fixes(env)
    _set_campaign(env, fix["id"], state="ABANDONED")
    for _ in range(3):
        _tick(env)
    assert len(_fixes(env)) == 1 and len(_open_escs(env)) == 1


def test_asking_again_while_the_one_time_fix_runs_is_one_more_request(env):
    _red(env)
    RM.resume_fix(env.cfg, B)
    _tick(env)
    (fix,) = _fixes(env)
    out = _cli("resume-fix", "--project", B, "--yes")
    assert f"it has to wait: fix in flight: {fix['id']}" in out
    _tick(env)
    assert len(_fixes(env)) == 1
    _set_campaign(env, fix["id"], state="ABANDONED")
    for _ in range(3):
        _tick(env)
    assert len(_fixes(env)) == 2


# ---- turning repair on or off during an episode ----------------------------------------------

def _filed_with_repair_on(env, *, predates=False):
    _set(env, on=[B])
    _red(env)
    old = RM.escalate(env.cfg, B, "automatic fixing exhausted: x")
    assert old["recommendation"] == 1 and _rec(env)["escalation_repair_off"] is False
    if predates:                                    # a red.json written before SPEC-0856
        raw = json.loads(RM.path(env.cfg, B).read_text())
        del raw["escalation_repair_off"]
        RM.path(env.cfg, B).write_text(json.dumps(raw))
    return old


@pytest.mark.parametrize("predates", [False, True])
def test_turning_repair_off_and_on_replaces_the_escalation(env, predates):
    old = _filed_with_repair_on(env, predates=predates)
    _set(env)
    _tick(env)
    assert ESC.read(env.cfg, old["id"])["status"] == "withdrawn"
    (off,) = _open_escs(env)
    assert off["recommendation"] is None and "nobody is working on it" in off["question"]
    assert _fixes(env) == []

    _set(env, on=[B])
    _tick(env)
    assert ESC.read(env.cfg, off["id"])["status"] == "withdrawn" and _open_escs(env) == []
    assert _rec(env)["escalation"] is None and _rec(env)["escalation_repair_off"] is False
    assert [s["kind"] for s in _fixes(env)] == ["fixforward"]


def test_turning_repair_off_withdraws_while_a_fix_is_in_flight(env):
    old = _filed_with_repair_on(env)
    _tick(env)
    (fix,) = _fixes(env)
    _set(env)
    _tick(env)
    assert ESC.read(env.cfg, old["id"])["status"] == "withdrawn" and _open_escs(env) == []
    assert [s["state"] for s in _fixes(env)] == [fix["state"]], "it runs to its end"


def test_an_escalation_no_longer_open_is_only_cleared(env):
    old = _filed_with_repair_on(env)
    ESC.withdraw(env.cfg, old["id"], "answered", "test")
    _set(env)
    assert RM.sync_escalation(env.cfg, B)["escalation"] is None


def test_a_failed_withdraw_keeps_the_escalation_for_the_next_tick(env, monkeypatch):
    old = _filed_with_repair_on(env)
    _set(env)

    def broken(*a, **k):
        raise OSError("disk")
    monkeypatch.setattr(ESC, "withdraw", broken)
    assert RM.sync_escalation(env.cfg, B)["escalation"] == old["id"]
    assert _rec(env)["escalation"] == old["id"]


def test_an_escalation_replaced_during_the_withdraw_is_kept(env, monkeypatch):
    _filed_with_repair_on(env)
    _set(env)

    def replaced(*a, **k):
        _edit(env, escalation="ESC-9999", escalation_repair_off=True)
        return True
    monkeypatch.setattr(RM, "_withdraw_open", replaced)
    assert RM.sync_escalation(env.cfg, B)["escalation"] == "ESC-9999"
    assert _rec(env)["escalation_repair_off"] is True


def test_turning_repair_on_drops_an_unused_one_time_request(env):
    _red(env)
    RM.resume_fix(env.cfg, B)
    _set(env, on=[B])
    RM.sync_escalation(env.cfg, B)
    assert _rec(env)["repair_once"] is False


# ---- what is shown ---------------------------------------------------------------------------

def _nobody(env):
    info = RM.hold_info(env.cfg, B)
    (row,) = DS._main_red(env.cfg)["red"]
    assert row["nobody"] is info["nobody"]
    cause = RM.hold_cause(info)
    assert cause.endswith("nobody is working on it") is info["nobody"]
    assert ("nobody is working on it" in RM.holding(env.cfg, B, {"kind": "implement"})) \
        is info["nobody"]
    return info["nobody"]


def _campaign(env, cid, **kw):
    store.campaign_dir(env.cfg, cid).mkdir(parents=True, exist_ok=True)
    store.write_state(env.cfg, cid, {"id": cid, "project": B, "state": "IMPLEMENTING",
                                     "created_at": store.now_iso(), **kw})


def test_nobody_is_working_on_it_until_something_is(env):
    _red(env)
    assert _nobody(env) is True
    _set(env, on=[B])
    assert _nobody(env) is False
    _set(env)
    RM.resume_fix(env.cfg, B)
    assert _nobody(env) is False
    _edit(env, repair_once=False,
          fixes=[{"campaign": "F1", "kind": "fixforward", "outcome": "merged",
                  "merged_sha": "a" * 40}])
    assert _nobody(env) is False
    _edit(env, fixes=[{"campaign": "F1", "kind": "fixforward", "outcome": "merged"}])
    assert _nobody(env) is False, "a handed-off pull request awaits a merge"
    _edit(env, fixes=_failed())
    assert _nobody(env) is True


@pytest.mark.parametrize("live", [{"kind": "fixforward", "red_episode": 1},
                                  {"kind": "merge", "fixes_red": True}])
def test_a_fix_in_flight_is_somebody(env, live):
    _red(env)
    _campaign(env, "LIVE-1", **live)
    assert _nobody(env) is False


def test_checking_at_the_tip_drops_the_promise_of_a_fix(env):
    _red(env)
    _edit(env, awaiting_refresh=True)
    assert RM.hold_cause(RM.hold_info(env.cfg, B)).endswith(
        "re-runs at the tip; nobody is working on it")
    _set(env, on=[B])
    assert RM.hold_cause(RM.hold_info(env.cfg, B)).endswith("before a fix opens")


def test_status_shows_the_effective_switches(env):
    out = _cli("status", "--project", B)
    assert "no red episode" in out and "repair: off  revert: off" in out
    _set(env, on=[B], undo=[B], revert=False)
    _red(env)
    assert "repair: on  revert: off" in _cli("status", "--project", B)
    data = json.loads(_cli("status", "--project", B, "--json"))
    assert data["repair"] is True and data["revert"] is False


# ---- red_main off ----------------------------------------------------------------------------

def test_red_main_off_behaves_as_before(env):
    _red(env)
    _set(env, on=[A], enabled=False)
    _tick(env)
    assert _fixes(env) == [] and ESC.list_all(env.cfg, "open") == []
    assert _step(env)[0] == "none" and RM.nobody_working(env.cfg, B) is False
    assert RM.holding(env.cfg, B, {"kind": "implement"}) is None
