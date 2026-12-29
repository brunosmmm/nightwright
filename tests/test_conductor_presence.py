"""SPEC-0874: the runner checks that the conductor is alive."""
import datetime as dt
import json
import subprocess

import pytest

from nightwright.agentic import conductor_cost as CC
from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as E
from nightwright.agentic import herdr_watch as HW
from nightwright.agentic import mailbox as M
from nightwright.agentic import queue as Q
from nightwright.agentic import store
from nightwright.agentic import usage_limits as UL
from test_agentic_escalations import calls  # noqa: F401 (autouse: nothing real is notified)
from test_agentic_events import _campaign, _cfg, _ev, _set_state

pytestmark = pytest.mark.fast

T0 = dt.datetime(2026, 12, 28, 10, 0, 0).astimezone()


def at(seconds):
    return T0 + dt.timedelta(seconds=seconds)


def iso(seconds):
    return store.now_iso(at(seconds))


def cfg_for(tmp_path):
    cfg = _cfg(tmp_path)
    cfg["escalations"] = {"notify": "none"}
    return cfg


def register(cfg, **extra):
    CC.record_session(cfg, "conductor", {}, source="manual", session_id="s1",
                      extra=extra or None)


def check(cfg, seconds):
    return [e for e in E.sync(cfg, now=at(seconds), runner=True)
            if e["type"] == "conductor_unresponsive"]


def of_type(cfg, type_):
    return [e for e in E.read_since(cfg, 0) if e["type"] == type_]


def human_mail(cfg):
    return M.read_inbox(cfg, "human")


def projector(cfg):
    return E._load_projector(cfg)


def patch_projector(cfg, **values):
    proj = {**projector(cfg), **values}
    E._projector_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    E._projector_path(cfg).write_text(json.dumps(proj) + "\n")


def limit(cfg, *, backend="claude", kind="weekly", model=None, until=20000, end=None):
    UL._append(cfg, {"id": f"{backend}:{kind}:{model}:{until}", "backend": backend, "kind": kind,
                     "model": model, "until": iso(until), "end": end, "cut_runs": []})


def wake(cfg):
    """A delivered, unacked wake."""
    ev = E.append(cfg, "runner_dead", data={"active": 0, "queued": 0})
    E.cursor_note_pending(cfg, "conductor", ev["id"])
    return ev


def absent(cfg):
    """A registered conductor nobody follows, a live campaign, and the episode opened at 1800."""
    register(cfg)
    _campaign(cfg)
    assert check(cfg, 0) == []
    (ev,) = check(cfg, 1800)
    return ev


# ---- the runner loop ----------------------------------------------------------------------

def test_the_loop_runs_the_checks_with_no_follower(tmp_path):
    cfg = cfg_for(tmp_path)
    register(cfg)
    cid = _campaign(cfg, state="PARKED")
    _set_state(cfg, cid, park={"reason": "gate_failed"})
    _ev(cfg, cid, "park", {"reason": "gate_failed", "detail": "red"})
    patch_projector(cfg, last_ping="2020-01-01T00:00:00+00:00")     # a ping is due

    def esc(**kw):
        return ESC.apply_escalate(cfg, ESC.plan_escalate(
            cfg, None, question=kw.pop("question"), options=["yes", "no"], **kw))

    old = "2020-01-01T00:00:00+00:00"
    due = esc(question="timeout?", recommend=1, topic="recovery")
    ESC._mutate(cfg, due["id"], lambda r: r["auto"].update(due_at=old))
    stale = esc(question="still open?")
    ESC._mutate(cfg, stale["id"], lambda r: r.update(created=old, reminded_at=old))
    answered = esc(question="apply me?")
    ESC.apply_answer(cfg, ESC.plan_answer(cfg, answered["id"], choose=1))
    ESC._mutate(cfg, answered["id"],
                lambda r: r.update(answered_at=old, reminded_at=old, created=old))
    assert E.reader_holder(cfg, "conductor") is None
    mail_before = len(M.read_inbox(cfg, "conductor"))

    assert Q.run(cfg, max_ticks=1) == 1

    assert len(of_type(cfg, "conductor_ping")) == 1
    assert [e["data"]["escalation_id"] for e in of_type(cfg, "escalation_timeout")] == [due["id"]]
    assert ESC.read(cfg, stale["id"])["reminded_at"] != old               # the answer reminder
    told = M.read_inbox(cfg, "conductor")[mail_before:]                   # the apply reminder
    assert any(answered["id"] in m["text"] and "not yet applied" in m["text"] for m in told)
    assert [e["campaign"] for e in of_type(cfg, "parked")] == [cid]       # the projection


def test_the_loop_never_sweeps_pull_requests(tmp_path, monkeypatch):
    cfg = cfg_for(tmp_path)
    swept = []
    monkeypatch.setattr(E, "_maybe_sweep_prs", lambda *a, **k: swept.append(1) or [])
    Q.run(cfg, max_ticks=1)
    assert swept == []
    E.sync(cfg, ping=True)                                          # a follower still does
    assert swept == [1]


@pytest.mark.parametrize("error", [RuntimeError("boom"), E.EventsLocked("held"), SystemExit(2)])
def test_an_error_in_the_checks_is_journalled_and_the_loop_goes_on(tmp_path, monkeypatch, error):
    cfg = cfg_for(tmp_path)

    def broken(*a, **k):
        assert k == {"runner": True}
        raise error

    monkeypatch.setattr(E, "sync", broken)
    assert Q.run(cfg, max_ticks=2, poll_interval_s=0.01) == 2
    failed = [r for r in Q.read_journal(cfg) if r["kind"] == "conductor_checks_failed"]
    assert len(failed) == 2 and type(error).__name__ in failed[0]["error"]


def test_the_loop_checks_after_the_tick_also_while_draining(tmp_path, monkeypatch):
    cfg = cfg_for(tmp_path)
    order = []
    real_tick = Q.tick

    def tick(*a, **k):
        order.append("tick")
        return real_tick(*a, **k)

    monkeypatch.setattr(Q, "tick", tick)
    monkeypatch.setattr(E, "sync", lambda *a, **k: order.append("checks") or [])
    monkeypatch.setattr(Q, "code_changes", lambda root, sha: ("b" * 40, None))   # it drains
    monkeypatch.setattr(Q, "_exec_held", lambda *a: True)
    monkeypatch.setattr(Q, "_git_out", lambda *a: "a" * 40)
    Q.run(cfg, max_ticks=2, poll_interval_s=0.01, reexec=True, code_root=tmp_path)
    assert order == ["tick", "checks", "tick", "checks"]
    assert [r for r in Q.read_journal(cfg) if r["kind"] == "draining"]


# ---- no session, one ping -----------------------------------------------------------------

def test_without_a_registered_session_no_ping_and_no_unfollowed_alarm(tmp_path):
    cfg = cfg_for(tmp_path)
    _campaign(cfg)
    patch_projector(cfg, last_ping=iso(0))
    for s in (0, 1800, 7200):
        assert check(cfg, s) == []
    assert of_type(cfg, "conductor_ping") == [] and human_mail(cfg) == []
    assert "conductor_unfollowed_since" not in projector(cfg)
    assert E.conductor_absence(cfg, at(7200)) is None


def test_one_unread_ping_while_nobody_follows(tmp_path):
    cfg = cfg_for(tmp_path)
    register(cfg)
    for s in (0, 600, 1200, 1800, 2400):
        E.sync(cfg, now=at(s), runner=True)
    (ping,) = of_type(cfg, "conductor_ping")
    E.cursor_set(cfg, "conductor", ping["id"])                      # read: the next one
    E.sync(cfg, now=at(3000), runner=True)
    E.sync(cfg, now=at(3600), runner=True)
    assert len(of_type(cfg, "conductor_ping")) == 2
    with E.reader_lock(cfg, "conductor"):                           # followed: every interval
        E.sync(cfg, now=at(4200), runner=True)
        E.sync(cfg, now=at(4800), runner=True)
    assert len(of_type(cfg, "conductor_ping")) == 4


# ---- the unfollowed alarm -----------------------------------------------------------------

def test_a_conductor_nobody_follows_is_raised_after_the_limit(tmp_path):
    cfg = cfg_for(tmp_path)
    register(cfg)
    cid = _campaign(cfg)
    ev = E.append(cfg, "runner_dead", data={"active": 0, "queued": 0})
    E.cursor_set(cfg, "conductor", ev["id"])                        # everything acked
    assert check(cfg, 0) == []
    assert check(cfg, 1799) == []
    (raised,) = check(cfg, 1800)
    d = raised["data"]
    assert d["state"] == "not_following" and d["unacked_s"] == 1800 and d["until"] is None
    assert d["since"] == iso(0) and d["ping_id"] == projector(cfg).get("last_ping_id")
    assert d["cursor_after"] == ev["id"] and d["follower_pid"] is None
    assert d["waiting"] == {"parks": [], "mail": 0, "answers": []}
    assert projector(cfg)["conductor_episode"] == {"since": iso(0), "after": ev["id"]}
    (mail,) = human_mail(cfg)
    assert mail["noticed"] == ["phone", "desktop"]
    assert "nobody follows" in mail["text"] and "Waiting on it: nothing." in mail["text"]
    assert "has not acked" not in mail["text"] and d["relaunch"] in mail["text"]
    assert cid not in mail["text"]                                  # it is no park of its own


@pytest.mark.parametrize("live", ["nothing", "escalation", "mail", "steward_mail"])
def test_the_alarm_needs_something_live(tmp_path, live):
    cfg = cfg_for(tmp_path)
    register(cfg)
    if live == "escalation":
        ESC.apply_escalate(cfg, ESC.plan_escalate(cfg, None, question="q", options=["a"]))
    elif live == "mail":
        M.send(cfg, to="conductor", frm="human", text="hello")
    elif live == "steward_mail":
        E.append(cfg, "message", data={"msg_id": "steward:X:1", "from": "human", "kind": "info",
                                       "text": "hi", "to": "steward:X"})
    check(cfg, 0)
    assert len(check(cfg, 1800)) == (1 if live in ("escalation", "mail") else 0)


def test_no_unfollowed_timer_while_followed_or_when_off(tmp_path):
    cfg = cfg_for(tmp_path)
    register(cfg)
    _campaign(cfg)
    with E.reader_lock(cfg, "conductor"):
        for s in (0, 1800, 3600):
            assert check(cfg, s) == []
    assert "conductor_unfollowed_since" not in projector(cfg)
    cfg["agentic"]["events"] = {"conductor_unacked_after_s": 0}
    for s in (4000, 8000):
        assert check(cfg, s) == []
    assert "conductor_unfollowed_since" not in projector(cfg) and human_mail(cfg) == []


def test_zero_drops_an_open_episode(tmp_path):
    cfg = cfg_for(tmp_path)
    absent(cfg)
    cfg["agentic"]["events"] = {"conductor_unacked_after_s": 0}
    assert check(cfg, 1900) == []
    assert E.conductor_episode(cfg) is None and E.conductor_absence(cfg, at(1900)) is None


# ---- one absence, one episode -------------------------------------------------------------

def test_one_episode_one_event_one_mail(tmp_path):
    cfg = cfg_for(tmp_path)
    absent(cfg)
    wake(cfg)                                       # a newer wake
    for s in (1900, 3600, 7200):
        assert check(cfg, s) == []
    with E.reader_lock(cfg, "conductor"):           # armed again, the wake still unacked
        assert check(cfg, 7300) == []
        assert E.conductor_absence(cfg, at(7300))["state"] == "unresponsive"
    assert check(cfg, 11000) == []                  # and lost again
    assert len(of_type(cfg, "conductor_unresponsive")) == 1 and len(human_mail(cfg)) == 1


def test_a_follower_with_nothing_unacked_closes_and_a_new_absence_raises_again(tmp_path):
    cfg = cfg_for(tmp_path)
    absent(cfg)
    with E.reader_lock(cfg, "conductor"):
        check(cfg, 1900)
    assert E.conductor_episode(cfg) is None
    assert check(cfg, 2000) == []
    assert len(check(cfg, 3800)) == 1 and len(human_mail(cfg)) == 2


def test_nothing_live_closes_the_episode(tmp_path):
    cfg = cfg_for(tmp_path)
    absent(cfg)
    _set_state(cfg, "SPEC-0900-20261025-aaaa", state="MERGED")
    check(cfg, 1900)
    assert E.conductor_episode(cfg) is None
    assert "conductor_unfollowed_since" not in projector(cfg)


def test_an_ack_with_no_follower_restarts_the_timer(tmp_path):
    cfg = cfg_for(tmp_path)
    ev = absent(cfg)
    E.cursor_set(cfg, "conductor", ev["id"])
    assert check(cfg, 1900) == []                   # closes
    assert E.conductor_episode(cfg) is None
    assert check(cfg, 1901) == []                   # and no second one at the next sync
    assert check(cfg, 3699) == []
    (again,) = check(cfg, 3700)
    assert again["data"]["since"] == iso(1900) and len(human_mail(cfg)) == 2


def test_a_partial_ack_restarts_the_unacked_timer(tmp_path):
    cfg = cfg_for(tmp_path)
    first = E.append(cfg, "runner_dead", data={"active": 0, "queued": 0})
    second = wake(cfg)
    check(cfg, 0)
    assert len(check(cfg, 1800)) == 1
    E.commit_ack(cfg, "conductor", first["id"])     # the timed wake stays unacked
    assert second["id"] > first["id"]
    assert check(cfg, 1900) == [] and check(cfg, 2000) == []
    assert len(check(cfg, 3700)) == 1


# ---- what waits ---------------------------------------------------------------------------

def test_the_event_and_mail_say_what_waits(tmp_path):
    cfg = cfg_for(tmp_path)
    register(cfg)
    mine = _campaign(cfg, "SPEC-0901-20261025-aaaa", state="PARKED")
    _set_state(cfg, mine, park={"reason": "gate_failed"})
    theirs = _campaign(cfg, "SPEC-0902-20261025-bbbb", state="PARKED")
    _set_state(cfg, theirs, park={"reason": "main_not_on_base"})
    rec = ESC.apply_escalate(cfg, ESC.plan_escalate(cfg, None, question="q", options=["a"]))
    ESC.apply_answer(cfg, ESC.plan_answer(cfg, rec["id"], choose=1))
    seen = E.append(cfg, "runner_dead", data={"active": 0, "queued": 0})
    M.send(cfg, to="conductor", frm="human", text="one")
    M.send(cfg, to="conductor", frm="human", text="two")
    E.cursor_set(cfg, "conductor", seen["id"])
    check(cfg, 0)
    (raised,) = check(cfg, 1800)
    waiting = raised["data"]["waiting"]
    assert waiting["parks"] == [mine] and waiting["answers"] == [rec["id"]]
    assert waiting["mail"] == len([e for e in E.read_since(cfg, seen["id"], types=["message"])
                                   if not E.steward_mail(e)]) >= 2
    (mail,) = [m for m in human_mail(cfg) if "nobody follows" in m["text"]]
    for word in (mine, rec["id"], f"{waiting['mail']} unread message(s)"):
        assert word in mail["text"] and word in E.summary_line(raised)
    assert theirs not in mail["text"]


def test_an_unacked_wake_keeps_its_own_words(tmp_path):
    cfg = cfg_for(tmp_path)
    ev = wake(cfg)
    check(cfg, 0)
    (raised,) = check(cfg, 1800)
    d = raised["data"]
    assert d["state"] == "not_following" and d["unacked_s"] == 1800 and d["ping_id"] == ev["id"]
    (mail,) = human_mail(cfg)
    assert "has not acked past event 0" in mail["text"] and "Waiting on it" in mail["text"]
    line = E.summary_line(raised)
    assert "conductor not watching since" in line and "unacked_s=1800" in line


# ---- usage limits -------------------------------------------------------------------------

@pytest.mark.parametrize("period,session,covered", [
    ({}, {}, True),
    ({"backend": "cursor"}, {}, False),
    ({"backend": "cursor"}, {"runner": "cursor"}, True),
    ({}, {"runner": "cursor"}, False),
    ({"kind": "model", "model": "sonnet"}, {}, True),
    ({"kind": "model", "model": "opus"}, {}, False),
    ({"end": "2026-12-28T10:00:00+00:00"}, {}, False),
    ({"until": -60}, {}, False),
])
def test_which_limit_covers_the_conductor(tmp_path, period, session, covered):
    cfg = cfg_for(tmp_path)
    register(cfg, **session)
    limit(cfg, **period)
    found = E.conductor_absence(cfg, at(0))
    if not covered:
        assert found is None
        return
    assert found["state"] == "out_of_usage" and found["since"] is None
    assert found["until"] == iso(20000)
    assert found["text"] == f"conductor out of usage until {at(20000):%H:%M}"


def test_the_latest_covering_limit_wins_and_a_later_day_has_its_date(tmp_path):
    cfg = cfg_for(tmp_path)
    register(cfg)
    limit(cfg, kind="five_hour", until=100)
    limit(cfg, kind="weekly", until=3 * 86400)
    found = E.conductor_absence(cfg, at(0))
    assert found["text"] == f"conductor out of usage until {at(3 * 86400):%Y-%m-%d %H:%M}"


def test_out_of_usage_words_in_line_mail_and_notice(tmp_path):
    cfg = cfg_for(tmp_path)
    limit(cfg)
    ev = absent(cfg)
    assert ev["data"]["state"] == "out_of_usage" and ev["data"]["until"] == iso(20000)
    line = E.summary_line(ev)
    (mail,) = human_mail(cfg)
    title, body, _ = HW.notification_for(ev)
    # the mail is worded at the injected time; the line and the notice when they are printed
    until = "conductor out of usage until "
    assert until + UL.clock_words(at(20000), at(1800)) in mail["text"]
    words = until + UL.clock_words(at(20000), dt.datetime.now().astimezone())
    for text in (line, body):
        assert words in text
    for text in (line, mail["text"], body, title):
        assert "unresponsive" not in text and "stop" not in text.lower()
    with E.reader_lock(cfg, "conductor"):
        assert E.conductor_absence(cfg, at(1900))["state"] == "out_of_usage"


@pytest.mark.parametrize("state,words", [("not_following", "conductor not watching since"),
                                         ("unresponsive", "conductor unresponsive since")])
def test_the_herdr_notice_uses_the_words(state, words):
    title, body, _ = HW.notification_for({"type": "conductor_unresponsive", "data": {
        "state": state, "since": iso(0), "until": None, "relaunch": "nw x",
        "waiting": {"parks": ["C-1"], "mail": 0, "answers": []}}})
    assert title == "nw: conductor absent"
    assert words in body and "parked C-1" in body and "nw x" in body


# ---- no model -----------------------------------------------------------------------------

def test_the_checks_start_no_agent_run(tmp_path, monkeypatch):
    cfg = cfg_for(tmp_path)
    limit(cfg, kind="model", model="sonnet")
    register(cfg)
    _campaign(cfg)
    spawned = []
    real = subprocess.Popen

    class Spy(real):
        def __init__(self, argv, *a, **k):
            spawned.append(" ".join(map(str, argv)) if not isinstance(argv, str) else argv)
            super().__init__(argv, *a, **k)

    monkeypatch.setattr(subprocess, "Popen", Spy)
    check(cfg, 0)
    assert len(check(cfg, 1800)) == 1
    E.conductor_absence(cfg, at(1800))
    assert not [c for c in spawned if "claude" in c.split()[0] or "cursor" in c.split()[0]]


def test_an_unacked_wake_with_a_follower_is_unresponsive(tmp_path):
    cfg = cfg_for(tmp_path)
    wake(cfg)
    with E.reader_lock(cfg, "conductor"):
        check(cfg, 0)
        (raised,) = check(cfg, 1800)
        found = E.conductor_absence(cfg, at(1800))
    assert raised["data"]["state"] == found["state"] == "unresponsive"
    assert found["since"] == iso(0) and found["text"] == f"conductor unresponsive since {at(0):%H:%M}"
    assert "conductor unresponsive since" in E.summary_line(raised)
    (mail,) = human_mail(cfg)
    assert "stop that session" in mail["text"]


def test_an_unreadable_time_is_not_a_crash_and_covers_nothing(tmp_path):
    cfg = cfg_for(tmp_path)
    register(cfg)
    UL._append(cfg, {"id": "bad", "backend": "claude", "kind": "weekly", "model": None,
                     "until": "soon", "end": None, "cut_runs": []})
    assert UL.covering(cfg, "conductor", "conductor", at(0)) is None
    assert UL.clock_words("soon", at(0)) == UL.clock_words(None, at(0)) == "?"
