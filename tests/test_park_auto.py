"""SPEC-0728: the park judge's `auto` mode. The queue (a tick step) and the conductor apply the
choices listed in `apply`; one undo stops that. Temp config dir, data dir and repo; the persona
runner is the park judge's recording stub."""
import json

import pytest
from click.testing import CliRunner

import test_park_rework as RW
from test_park_apply import BLOCKERS, IMPLEMENT, MARKED, PLAIN, W, _set_record
from test_park_judge import CID, DEFER, ESCALATE, REL, Runner, _commit

from nightwright.agentic import auto_decisions as AD
from nightwright.agentic import decisions as DEC
from nightwright.agentic import escalations as ESC
from nightwright.agentic import park_apply as PA
from nightwright.agentic import park_judge as PJ
from nightwright.agentic import queue as Q
from nightwright.agentic import quiet as QT
from nightwright.agentic import store
from nightwright.cli import cli

pytestmark = pytest.mark.fast

ALL = ["defer", "implement", "rework"]
NEW_CODES = ("mode", "not_listed", "auto_stopped")


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    return W(tmp_path, monkeypatch)


def auto(world, *apply):
    world.configure({"mode": "auto", "apply": list(apply)})


def codes(world, by="queue"):
    st = world.state()
    return PA.apply_blockers(world.cfg, st, PJ.latest(st), by)


def untouched(world):
    st = world.state()
    assert st["state"] == "PARKED" and not PA.entries(st) and "judge_defer" not in st
    assert DEC.read(world.cfg, campaign=CID) == []
    assert not world.events("judgement_applied")


def journaled(world, kind="park_judge_apply_failed"):
    return [r for r in Q.read_journal(world.cfg) if r["kind"] == kind]


def nw(*args):
    return CliRunner().invoke(cli, list(args), catch_exceptions=False)


# ---- settings ---------------------------------------------------------------------------------

def _effective(host, project=None):
    agentic = {"auto_decisions": host}
    if project is not None:
        agentic["project_auto_decisions"] = {"demo": project}
    return AD.effective({"agentic": agentic}, "demo")


@pytest.mark.parametrize("bad", ["defer", None, {"defer": True}, ["defer", "escalate"],
                                 ["Defer"], [1], [["defer"]]])
def test_a_bad_apply_list_reads_as_empty_as_a_whole(bad):
    settings, [problem] = _effective({"mode": "auto", "apply": bad})
    assert settings["apply"] == [] and settings["mode"] == "auto"
    assert "auto_decisions.apply" in problem
    # per project too, and never the host's list
    settings, [problem] = _effective({"apply": ["defer"]}, {"apply": bad})
    assert settings["apply"] == [] and "project_auto_decisions.demo.apply" in problem


def test_apply_defaults_to_empty_and_each_key_is_overridden_alone():
    assert _effective({})[0]["apply"] == []
    assert _effective({"mode": "auto", "apply": ALL}) == ({**AD.DEFAULTS, "mode": "auto",
                                                           "apply": ALL}, [])
    got = _effective({"mode": "suggest", "apply": ["defer"]}, {"mode": "auto"})[0]
    assert (got["mode"], got["apply"]) == ("auto", ["defer"])
    got = _effective({"mode": "auto", "apply": ["defer"]}, {"apply": ["rework"]})[0]
    assert (got["mode"], got["apply"]) == ("auto", ["rework"])
    assert _effective({"mode": False})[0]["mode"] == "off"
    AD.effective({}, "demo")[0]["apply"].append("defer")
    assert AD.DEFAULTS["apply"] == []


@pytest.mark.parametrize("mode,apply,tail", [
    ("off", ["defer"], None), ("suggest", ["defer"], None),
    ("auto", [], "apply (none)"), ("auto", ["defer", "rework"], "apply defer, rework"),
])
def test_the_views_show_the_list_in_auto_only(world, mode, apply, tail):
    world.judged()
    world.configure({"mode": mode, "apply": apply})
    for args in (["queue", "auto-decisions"], ["campaign", "show", CID]):
        got = nw(*args)
        assert got.exit_code == 0, got.output
        text = " ".join(got.output.split())
        assert f"mode {mode}" in text
        if tail:
            assert tail in text
        else:
            assert "· apply " not in text


# ---- judging ----------------------------------------------------------------------------------

def test_auto_judges_and_files_escalations_as_suggest_does(world):
    auto(world, *ALL)
    world.park()
    world.tick(Runner(ESCALATE))
    rec = world.record()
    assert rec["status"] == "suggested" and rec["announced"] and rec["escalation_id"]
    assert [e["id"] for e in world.escalations()] == [rec["escalation_id"]]
    # escalate is never applied
    world.tick(Runner())
    assert world.state()["state"] == "PARKED" and not PA.entries(world.state())


def test_a_failed_escalation_is_refiled_in_auto(world, monkeypatch):
    auto(world, *ALL)
    world.park()

    def boom(*_a):
        raise OSError("disk")

    with monkeypatch.context() as m:
        m.setattr(ESC, "apply_escalate", boom)
        world.tick(Runner(ESCALATE))
    rec = world.record()
    assert "disk" in rec["escalation_error"] and rec["announced"] and not world.escalations()
    runner = world.tick(Runner())                   # no new run
    world.tick(runner)
    [esc] = world.escalations()
    assert world.record()["escalation_id"] == esc["id"] and not runner.requests


def test_a_judgement_of_suggest_mode_is_applied_after_the_switch(world):
    world.judged()
    auto(world, "defer")
    world.tick(Runner())
    assert world.state()["state"] == "CLOSING"


# ---- the tick ---------------------------------------------------------------------------------

@pytest.mark.parametrize("mode,apply,conductor", [
    ("off", [], ["not_human", "mode", "not_listed"]),
    ("off", ["defer"], ["not_human", "mode"]),
    ("suggest", [], ["not_human", "mode", "not_listed"]),
    ("suggest", ["defer"], ["not_human", "mode"]),
    ("auto", [], ["not_listed"]),
    ("auto", ["implement"], ["not_listed"]),
])
def test_a_tick_applies_nothing_without_opt_in(world, mode, apply, conductor):
    world.judged()
    world.configure({"mode": mode, "apply": apply})
    runner = world.tick(Runner())
    world.tick(runner)
    untouched(world)
    assert world.blocked(by="conductor") == conductor


def test_a_tick_applies_nothing_with_no_config(world):
    world.judged()
    world.configure({})
    world.tick(Runner())
    untouched(world)


def _woken(world):
    ev = {"type": "park_judged", "campaign": CID, "data": {}}
    return QT.classify(world.cfg, ev, QT.Ctx(world.cfg, "conductor"))


@pytest.mark.parametrize("override,conductor,woken", [
    ({"mode": "suggest"}, ["not_human", "mode"], "hold"),
    ({"mode": "off"}, ["not_human", "mode"], "hold"),
    ({"apply": []}, ["not_listed"], "wake"),
])
def test_a_project_that_opts_out_is_not_applied(world, override, conductor, woken):
    world.judged()
    world.configure({"mode": "auto", "apply": ["defer"]},
                    project_auto_decisions={"demo": override})
    runner = world.tick(Runner())
    world.tick(runner)
    untouched(world)
    assert world.blocked(by="conductor") == conductor
    assert _woken(world) == woken


@pytest.mark.parametrize("host", [{"mode": "off"}, {"mode": "suggest", "apply": ["defer"]},
                                  {"mode": "auto", "apply": []}])
def test_a_project_that_opts_in_is_applied(world, host):
    world.configure(host, project_auto_decisions={"demo": {"mode": "auto", "apply": ["defer"]}})
    world.judged()
    world.tick(Runner())
    _applied_by_queue(world, "defer", "CLOSING")


def _applied_by_queue(world, choice, to):
    st = world.state()
    assert st["state"] == to, (st["state"], st.get("park"))
    [entry] = PA.entries(st)
    assert (entry["choice"], entry["by"], entry["status"]) == (choice, "queue", "applied")
    [event] = world.events("judgement_applied")
    assert (event["by"], event["choice"]) == ("queue", choice)
    [decision] = DEC.read(world.cfg, campaign=CID)
    assert (decision["rule"], decision["by"]) == (f"park_judge.apply.{choice}", "queue")


@pytest.mark.parametrize("verdict,to", [(DEFER, "CLOSING"), (IMPLEMENT, "IMPLEMENTING")])
def test_one_tick_applies_a_listed_choice_once(world, verdict, to):
    auto(world, *ALL)
    world.judged(verdict)                           # judged in auto, not applied in that tick
    untouched(world)
    runner = world.tick(Runner())
    assert not runner.requests
    _applied_by_queue(world, verdict["choice"], to)
    # a second tick (a restarted runner reads the same state) does not apply again
    PA.auto_apply(world.cfg)
    assert len(PA.entries(world.state())) == 1
    assert len(world.events("judgement_applied")) == 1


def test_one_tick_applies_a_listed_rework(tmp_path, monkeypatch):
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    world = RW.W(tmp_path, monkeypatch)
    world.judged()
    auto(world, "rework")
    world.tick(Runner())
    _applied_by_queue(world, "rework", "SPEC_WRITING")
    assert world.state()["judge_rework"]["acs"] == ["AC2"]


def test_an_unannounced_judgement_waits(world):
    world.judged()
    auto(world, "defer")
    st = world.state()
    st["judgements"][-1].pop("announced")
    store.write_state(world.cfg, CID, st)
    PA.auto_apply(world.cfg)
    untouched(world)


def test_a_flying_campaign_is_left_alone(world):
    world.judged()
    auto(world, "defer")
    PA.auto_apply(world.cfg, {CID})
    untouched(world)


@pytest.mark.parametrize("kw", [{"admit": False}, {"draining": True}])
def test_a_draining_or_non_admitting_tick_applies_nothing(world, kw):
    world.judged()
    auto(world, "defer")
    pool = Q.StepPool()                             # `draining` needs a long-lived pool
    try:
        report = Q.tick(world.cfg, runner=Runner(), pool=pool, **kw)
        assert not report.errors, report.errors
    finally:
        pool.wait_all()
        pool.shutdown()
    untouched(world)
    world.tick(Runner())
    assert world.state()["state"] == "CLOSING"


def test_an_apply_error_is_journaled_and_the_tick_completes(world, monkeypatch):
    world.judged()
    auto(world, "defer")

    def boom(*_a, **_kw):
        raise OSError("disk full")

    with monkeypatch.context() as m:
        m.setattr(Q, "apply_resume", boom)
        world.tick(Runner())
    untouched(world)
    [row] = journaled(world)
    assert row["campaign"] == CID and "disk full" in row["error"]
    world.tick(Runner())
    assert world.state()["state"] == "CLOSING"


def test_a_tick_that_dies_before_the_state_write_applies_later(world, monkeypatch):
    world.judged()
    auto(world, "defer")

    class Died(BaseException):
        pass

    write = store.write_state

    def dying(cfg, cid, state):
        if state.get("applied_judgements"):
            raise Died
        return write(cfg, cid, state)

    with monkeypatch.context() as m:
        m.setattr(store, "write_state", dying)
        with pytest.raises(Died):
            PA.auto_apply(world.cfg)
    assert world.state()["state"] == "PARKED" and not PA.entries(world.state())
    world.tick(Runner())
    assert world.state()["state"] == "CLOSING" and len(PA.entries(world.state())) == 1


def test_a_setting_changed_between_check_and_write_prevents_the_apply(world, monkeypatch):
    world.judged()
    auto(world, "defer")
    write = Q._write_decision

    def during(cfg, cid, request):                  # the last step before the item lock
        cfg["agentic"]["auto_decisions"]["apply"] = []
        write(cfg, cid, request)

    monkeypatch.setattr(Q, "_write_decision", during)
    PA.auto_apply(world.cfg)                        # Blocked is skipped silently
    untouched(world)
    assert journaled(world) == []


# ---- the apply check --------------------------------------------------------------------------

@pytest.mark.parametrize("by", ["queue", "conductor"])
def test_an_unlisted_choice_is_blocked_and_a_person_passes(world, by):
    world.judged()
    auto(world, "implement", "rework")
    assert codes(world, by) == ["not_listed"]
    assert codes(world, "human") == []
    world.configure({"mode": "suggest", "apply": []})
    assert {"not_human", "mode", "not_listed"} == set(codes(world, by))
    world.apply(by="human")
    assert world.state()["state"] == "CLOSING"


def _full_undo(world):
    world.apply(by="queue")
    world.repark()
    world.undo()


def _record_only_undo(world):
    world.apply(by="queue")
    world.write(state="HANDED_OFF")
    assert world.undo()["record_only"]
    world.write(state="PARKED")


@pytest.mark.parametrize("undone", [_full_undo, _record_only_undo])
def test_any_undo_stops_automatic_applying(world, undone):
    world.judged()
    auto(world, *ALL)
    undone(world)
    # another choice, current for the campaign's park
    st = world.state()
    st.update(state="PARKED", park={**(st.get("park") or {}), "reason": "spec_status"})
    st["judgements"][-1].update(choice="implement", acs=[{"ac": "AC2"}],
                                park_key=Q._park_key(world.cfg, st), cause=PJ.cause_key(st))
    store.write_state(world.cfg, CID, st)
    for by in ("queue", "conductor"):
        assert "auto_stopped" in codes(world, by)
        assert "already_applied" not in codes(world, by)
    assert not set(codes(world, "human")) & set(NEW_CODES)
    PA.auto_apply(world.cfg)
    assert len(PA.entries(world.state())) == 1


def test_a_conductor_applies_a_listed_choice_with_no_earlier_decision(world):
    world.judged()
    auto(world, "defer")
    assert DEC.read(world.cfg, campaign=CID) == []
    got = nw("queue", "apply-judgement", CID, "--by", "conductor")
    assert got.exit_code == 0 and "nothing was written" in got.output
    got = nw("queue", "apply-judgement", CID, "--by", "conductor", "--yes")
    assert got.exit_code == 0, got.output
    assert world.state()["state"] == "CLOSING" and PA.entries(world.state())[0]["by"] == "conductor"
    [decision] = DEC.read(world.cfg, campaign=CID)
    assert (decision["rule"], decision["by"]) == ("park_judge.apply.defer", "conductor")


def test_only_human_queue_and_conductor_apply_and_only_a_person_undoes(world):
    world.judged()
    auto(world, "defer")
    assert world.blocked(by="steward:demo") == ["not_human"]
    got = nw("queue", "apply-judgement", CID, "--by", "queue", "--yes")
    assert got.exit_code == 2                       # not a command-line value
    world.apply(by="conductor")
    world.repark()
    for by in ("queue", "conductor"):
        assert world.blocked(world.undo, by=by) == ["not_human"]


def test_the_hints_name_each_new_code():
    assert [h.split(":")[0] for h in PA.blocked_hints(list(NEW_CODES))] == list(NEW_CODES)


def test_the_help_says_when_a_conductor_may_apply():
    applying = " ".join(nw("queue", "apply-judgement", "--help").output.split())
    assert "a conductor may apply only a choice listed" in applying
    assert "For a person only" not in applying
    undoing = " ".join(nw("queue", "undo-judgement", "--help").output.split())
    assert "only a human may" in undoing and "For a person only" in undoing


# ---- every other code binds the queue ---------------------------------------------------------

def _refused(world, code):
    assert code in codes(world, "queue")
    before = (world.state(), world.events("judgement_applied"))
    PA.auto_apply(world.cfg)
    assert (world.state(), world.events("judgement_applied")) == before


@pytest.mark.parametrize("code,change", BLOCKERS)
def test_each_other_code_blocks_the_queue(world, code, change):
    world.judged()
    auto(world, *ALL)
    change(world)
    _refused(world, code)


@pytest.mark.parametrize("code,verdict,old,new", [
    ("defer_unmarked", DEFER, "(post-merge) ", ""),
    ("defer_not_recordable", DEFER, "- [x] Test plan executed.", "- [ ] Test plan executed."),
    ("implement_post_merge_only", IMPLEMENT, "- [ ] a real", "- [ ] (post-merge) a real"),
])
def test_the_criteria_codes_block_the_queue(world, code, verdict, old, new):
    text = (PLAIN if verdict is IMPLEMENT else MARKED).replace(old, new)
    world.judged(verdict, text)
    auto(world, *ALL)
    _refused(world, code)


def test_an_unmarked_criterion_is_never_deferred(world):
    world.judged(DEFER, PLAIN)
    auto(world, "defer")
    world.tick(Runner())
    untouched(world)


@pytest.mark.parametrize("code,change", [
    ("spec_on_base", lambda w: _commit(w.root, "docs/specs/0001-t.md", "x\n")),
    ("rework_no_criteria", _set_record(acs=[])),
    ("spec_drifted", lambda w: _commit(w.wt, REL, w.spec() + "\nmore\n")),
])
def test_the_rework_codes_block_the_queue(tmp_path, monkeypatch, code, change):
    world = RW.W(tmp_path, monkeypatch)
    world.judged()
    auto(world, *ALL)
    change(world)
    _refused(world, code)


def test_the_json_blockers_list_the_new_codes(world):
    world.judged()
    got = nw("queue", "apply-judgement", CID, "--by", "conductor", "--json")
    assert got.exit_code == 1
    assert json.loads(got.output)["blockers"] == ["not_human", "mode", "not_listed"]
