"""SPEC-0181: the queue event stream — append/validate/ids, projection from campaign ledgers
(exactly once), watchdog signals (once per condition), cursors and the reader lock, and the
`nw queue events` / `nw queue conduct-status` CLI."""
import datetime as dt
import io
import json
import os
import threading

import pytest
from click.testing import CliRunner

from nightwright.agentic import events as E
from nightwright.agentic import lease as L
from nightwright.agentic import store
from nightwright.cli import cli
from nightwright.agentic import schemas as SC
from nightwright import render as R

pytestmark = pytest.mark.fast

def _ev(cfg, cid, etype, payload=None, **kw):
    """append_event with the schema's required keys defaulted (SPEC-0192 fixtures)."""
    return store.append_event(cfg, cid, etype, SC.with_defaults(etype, payload), **kw)


def _cfg(tmp_path):
    return {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "config"),
            "agentic": {"lease_ttl_s": 120}, "outbox_targets": {}, "specs_dir": str(tmp_path)}


def _campaign(cfg, cid="SPEC-0900-20261025-aaaa", state="IMPLEMENTING"):
    store.create_campaign(cfg, {"id": cid, "spec_id": cid[:9], "project": "Meta-Tools",
                                "profile": "balanced", "state": state,
                                "repo": {"base": "main"}, "cost": {"total_usd": 0.0,
                                                                   "cap_usd": 10.0}})
    return cid


def _set_state(cfg, cid, **kw):
    st = store.read_state(cfg, cid)
    st.update(kw)
    store.write_state(cfg, cid, st)


# ---- append / read ------------------------------------------------------------------------

def test_append_validates_and_assigns_ids(tmp_path):
    cfg = _cfg(tmp_path)
    with pytest.raises(ValueError, match="unknown event type"):
        E.append(cfg, "nope", data={})
    with pytest.raises(ValueError, match="missing data keys"):
        E.append(cfg, "parked", data={"reason": "x"})
    a = E.append(cfg, "admitted", campaign="c1")
    b = E.append(cfg, "merged", campaign="c1", data={"merged_sha": "abc"})
    assert (a["id"], b["id"]) == (1, 2)
    assert a["schema"] == "nw.event.v1"
    assert [e["type"] for e in E.read_since(cfg, 1)] == ["merged"]


def test_concurrent_appends_have_unique_increasing_ids(tmp_path):
    cfg = _cfg(tmp_path)

    def worker():
        for _ in range(30):
            E.append(cfg, "admitted", campaign="c")

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    ids = [e["id"] for e in E.read_since(cfg, 0)]
    assert ids == list(range(1, 181))


# ---- projection ---------------------------------------------------------------------------

def test_projection_maps_ledger_events_exactly_once(tmp_path):
    cfg = _cfg(tmp_path)
    cid = _campaign(cfg)
    _ev(cfg, cid, "transition", {"from": "QUEUED", "to": "OPENING",
                                                "reason": "admitted"})
    _ev(cfg, cid, "run.end", {"persona": "implementer", "run_id": "001",
                                             "is_error": True, "timed_out": False,
                                             "result_tail": "You've hit your session limit"})
    _ev(cfg, cid, "run.end", {"persona": "implementer", "run_id": "002",
                                             "is_error": True, "timed_out": False,
                                             "result_tail": "SyntaxError in foo.py"})
    _ev(cfg, cid, "cost", {"total_usd": 8.5, "cap_usd": 10.0})
    _ev(cfg, cid, "cost", {"total_usd": 9.0, "cap_usd": 10.0})
    _ev(cfg, cid, "park", {"reason": "cost_cap", "detail": "d",
                                          "resume_to": "IMPLEMENTING"})
    _set_state(cfg, cid, state="PARKED")
    E.sync(cfg)
    E.sync(cfg)                                  # second sync adds nothing
    evs = E.read_since(cfg, 0)
    types = [e["type"] for e in evs]
    assert types.count("admitted") == 1
    assert types.count("cost_warning") == 1      # once per campaign
    assert types.count("parked") == 1
    failed = [e for e in evs if e["type"] == "run_failed"]
    assert [f["data"]["transient"] for f in failed] == [True, False]
    assert all(e["campaign"] == cid and e["spec_id"] == "SPEC-0900" for e in evs
               if e["by"] != "watchdog")


@pytest.mark.parametrize("extra", [{"gate_head": "deadbeef", "gate_worker": "box"}, {}],
                         ids=["with-gate-fields", "older-record"])
def test_merged_event_carries_sha(tmp_path, extra):
    cfg = _cfg(tmp_path)
    cid = _campaign(cfg, state="CLOSING")
    _set_state(cfg, cid, state="MERGED",
               close={"mode": "merge", "merged_sha": "deadbeef", **extra})
    _ev(cfg, cid, "transition", {"from": "CLOSING", "to": "MERGED",
                                                "reason": "closed"})
    E.sync(cfg)
    merged = [e for e in E.read_since(cfg, 0) if e["type"] == "merged"]
    assert merged and merged[0]["data"] == {"merged_sha": "deadbeef", "gate_head": None,
                                            "gate_worker": None, **extra}
    E.validate("merged", {"merged_sha": "deadbeef"})     # SPEC-0670: the new keys are optional


# ---- watchdog -----------------------------------------------------------------------------

def test_runner_dead_fires_once_and_again_after_clearing(tmp_path):
    cfg = _cfg(tmp_path)
    cid = _campaign(cfg)
    E.sync(cfg)
    E.sync(cfg)
    dead = [e for e in E.read_since(cfg, 0) if e["type"] == "runner_dead"]
    assert len(dead) == 1 and dead[0]["by"] == "watchdog"
    lease = L.acquire(cfg, ["test"])            # runner alive → condition clears
    try:
        E.sync(cfg)
    finally:
        lease.release()
    E.sync(cfg)                                  # dead again → fires again
    assert len([e for e in E.read_since(cfg, 0) if e["type"] == "runner_dead"]) == 2
    _set_state(cfg, cid, state="MERGED")         # nothing pending → no more alarms
    E.sync(cfg)
    assert len([e for e in E.read_since(cfg, 0) if e["type"] == "runner_dead"]) == 2


def test_run_overdue_and_silent(tmp_path):
    cfg = _cfg(tmp_path)
    a = _campaign(cfg, "SPEC-0901-20261025-aaaa")
    b = _campaign(cfg, "SPEC-0902-20261025-bbbb", state="GATING")
    _ev(cfg, a, "run.start", {"persona": "implementer", "run_id": "001",
                                             "timeout_s": 60})
    lease = L.acquire(cfg, ["test"])
    try:
        later = dt.datetime.now().astimezone() + dt.timedelta(seconds=2000)
        found = {t: (c, d) for _k, t, c, d in E.watchdog_checks(cfg, now=later)}
        assert found["run_overdue"][0] == a
        assert found["run_overdue"][1]["run_id"] == "001"
        assert found["campaign_silent"][0] == b
        # in-flight run within budget: lease not stale even with an old heartbeat
        soon = dt.datetime.now().astimezone() + dt.timedelta(seconds=30)
        assert "run_overdue" not in {t for _k, t, _c, _d in E.watchdog_checks(cfg, now=soon)}
    finally:
        lease.release()


def _marker(cfg, cid, pid):
    from nightwright.agentic import gate_slots as GS
    GS.slots_dir(cfg).mkdir(parents=True, exist_ok=True)
    (GS.slots_dir(cfg) / f"waiting-{cid}.json").write_text(
        json.dumps({"campaign": cid, "pid": pid, "since": store.now_iso()}))


def _dead_pid():
    import subprocess
    import sys
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


@pytest.mark.parametrize("state", ["GATING", "CLOSING"])
def test_gate_slot_wait_marker_silences_silent_and_stuck(tmp_path, state):
    """SPEC-0309: a live waiter marker keeps `campaign_silent` and `state_stuck` quiet for a
    GATING or CLOSING campaign; a marker with a dead pid does not."""
    import os
    cfg = _cfg(tmp_path)
    cid = _campaign(cfg, "SPEC-0903-20261025-cccc", state=state)
    later = dt.datetime.now().astimezone() + dt.timedelta(seconds=9000)
    sett = E.settings(cfg)

    def found():
        return {t for _k, t, c, _d in E.watchdog_checks(cfg, now=later) if c == cid}

    assert {"campaign_silent", "state_stuck"} <= found()
    _marker(cfg, cid, _dead_pid())
    assert {"campaign_silent", "state_stuck"} <= found()
    _marker(cfg, cid, os.getpid())
    assert found() == set()
    assert cid not in [i["campaign"] for i in E.stuck_items(cfg, later, sett)]


@pytest.mark.parametrize("state", ["GATING", "CLOSING"])
def test_recorded_gate_wait_is_not_forgiven_twice_and_run_overdue_never_fires(tmp_path, state):
    """The `gate` entry lands after the wait, so the stuck clock taken from it already excludes
    the wait: its `slot_wait_s` does not extend the limit a second time."""
    cfg = _cfg(tmp_path)
    cid = _campaign(cfg, "SPEC-0904-20261025-dddd", state=state)
    sett = E.settings(cfg)
    limit = max(sett["stuck_after_s"], sett["gate_budget_s"])
    _ev(cfg, cid, "gate", {"gate_seq": 1, "ok": True, "slot_wait_s": 3000.0})
    now = dt.datetime.now().astimezone()
    st = store.read_state(cfg, cid)
    st["updated_at"] = (now - dt.timedelta(seconds=limit + 5000)).isoformat()
    store.write_state(cfg, cid, st)
    at = now + dt.timedelta(seconds=limit - 100)
    assert E.stuck_items(cfg, at, sett) == []
    at = now + dt.timedelta(seconds=limit + 100)         # not limit + 3000
    assert [i["campaign"] for i in E.stuck_items(cfg, at, sett)] == [cid]
    # gate runs write no `run.start`: nothing for `run_overdue` to measure
    assert "run_overdue" not in {t for _k, t, _c, _d in E.watchdog_checks(cfg, now=at)}


@pytest.mark.parametrize("state", ["GATING", "CLOSING"])
def test_finished_wait_in_a_live_hold_extends_the_limit_with_no_gate_entry(tmp_path, state):
    """The wait is over, the marker is gone and the gate is still running, so there is no `gate`
    entry for this run yet: the live hold's `waited_s` carries the extension."""
    import os
    from nightwright.agentic import gate_slots as GS
    cfg = _cfg(tmp_path)
    cid = _campaign(cfg, "SPEC-0906-20261025-ffff", state=state)
    sett = E.settings(cfg)
    limit = max(sett["stuck_after_s"], sett["gate_budget_s"])
    now = dt.datetime.now().astimezone()
    at = now + dt.timedelta(seconds=limit + 100)
    assert [i["campaign"] for i in E.stuck_items(cfg, at, sett)] == [cid]    # no hold: stuck
    GS.slots_dir(cfg).mkdir(parents=True, exist_ok=True)
    (GS.slots_dir(cfg) / "slot-0.lock").write_text(json.dumps(
        {"campaign": cid, "pid": os.getpid(), "since": store.now_iso(), "waited_s": 2800.0}))
    assert GS.waiting(cfg, cid) is None                               # the marker is gone
    assert E.stuck_items(cfg, at, sett) == []                         # 2800 s of wait forgiven
    late = now + dt.timedelta(seconds=limit + 3000)
    assert [i["campaign"] for i in E.stuck_items(cfg, late, sett)] == [cid]   # but not forever
    dead = _dead_pid()
    (GS.slots_dir(cfg) / "slot-0.lock").write_text(json.dumps(
        {"campaign": cid, "pid": dead, "since": store.now_iso(), "waited_s": 2800.0}))
    assert GS.holding(cfg, cid) is None                               # a dead holder: no hold
    assert [i["campaign"] for i in E.stuck_items(cfg, at, sett)] == [cid]


@pytest.mark.parametrize("state", ["GATING", "CLOSING"])
def test_remote_hold_extends_the_limit_like_a_local_one(tmp_path, state):
    """SPEC-0337: a hold on a worker pool (`gate-slots/w-<W>/`) is seen by the stuck detector,
    also after the worker left the registry."""
    import os
    from nightwright.agentic import gate_slots as GS
    cfg = _cfg(tmp_path)
    cid = _campaign(cfg, "SPEC-0907-20261025-abab", state=state)
    sett = E.settings(cfg)
    limit = max(sett["stuck_after_s"], sett["gate_budget_s"])
    at = dt.datetime.now().astimezone() + dt.timedelta(seconds=limit + 100)
    assert [i["campaign"] for i in E.stuck_items(cfg, at, sett)] == [cid]    # no hold: stuck
    d = GS.slots_dir(cfg) / "w-box"                      # "box" is not registered
    d.mkdir(parents=True)
    (d / "slot-0.lock").write_text(json.dumps(
        {"campaign": cid, "pid": os.getpid(), "since": store.now_iso(), "waited_s": 2800.0,
         "pool": "box"}))
    assert GS.holding(cfg, cid)["pool"] == "box"
    assert E.stuck_items(cfg, at, sett) == []


@pytest.mark.parametrize("state", ["GATING", "CLOSING"])
def test_finished_wait_in_a_live_hold_is_not_silence(tmp_path, state):
    """The wait is over, the gate runs and the ledger has no new entry: silence starts at the
    later of the newest entry and the hold's start, so the wait is forgiven once, not twice."""
    import os
    from nightwright.agentic import gate_slots as GS
    cfg = _cfg(tmp_path)
    cid = _campaign(cfg, "SPEC-0907-20261025-aaab", state=state)
    silent_after = E.settings(cfg)["silent_after_s"]
    later = dt.datetime.now().astimezone() + dt.timedelta(seconds=silent_after + 500)

    def silent():
        return "campaign_silent" in {t for _k, t, c, _d in E.watchdog_checks(cfg, now=later)
                                      if c == cid}

    def hold(held_s, pid=None):
        GS.slots_dir(cfg).mkdir(parents=True, exist_ok=True)
        since = (later - dt.timedelta(seconds=held_s)).isoformat()
        (GS.slots_dir(cfg) / "slot-0.lock").write_text(json.dumps(
            {"campaign": cid, "pid": pid or os.getpid(), "since": since, "waited_s": 900.0}))

    assert silent()                                   # no hold: silent
    hold(silent_after + 100)
    assert silent()                                   # held (gate running) longer than the limit
    hold(100)
    assert GS.waiting(cfg, cid) is None               # the marker is gone
    assert not silent()                               # the gate has run only 100 s
    hold(silent_after + 100, pid=_dead_pid())
    assert silent()                                   # a dead holder forgives nothing


@pytest.mark.parametrize("state", ["GATING", "CLOSING"])
def test_gate_entry_from_an_earlier_state_does_not_extend_the_stuck_limit(tmp_path, state,
                                                                          monkeypatch):
    cfg = _cfg(tmp_path)
    cid = _campaign(cfg, "SPEC-0908-20261025-aaac", state=state)
    sett = E.settings(cfg)
    limit = max(sett["stuck_after_s"], sett["gate_budget_s"])
    _ev(cfg, cid, "gate", {"gate_seq": 1, "ok": False, "slot_wait_s": 1500.0})
    later = dt.datetime.now().astimezone() + dt.timedelta(seconds=10)
    monkeypatch.setattr(store, "now_iso", lambda now=None: later.isoformat(timespec="seconds"))
    _ev(cfg, cid, "transition", {"from": "GATING", "to": state, "reason": "re-entered"})
    at = dt.datetime.now().astimezone() + dt.timedelta(seconds=10 + limit + 1)
    assert [i["campaign"] for i in E.stuck_items(cfg, at, sett)] == [cid]   # not limit + 1500


def test_gate_waiting_is_projected_into_the_event_stream(tmp_path):
    cfg = _cfg(tmp_path)
    cid = _campaign(cfg, "SPEC-0905-20261025-eeee", state="GATING")
    _ev(cfg, cid, "gate_waiting", {"slots": 2, "held": [{"slot": 0}], "waited_s": 31.0})
    E.sync(cfg)
    ev = [e for e in E.read_since(cfg, 0) if e["type"] == "gate_waiting"]
    assert len(ev) == 1 and ev[0]["data"]["waited_s"] == 31.0 and ev[0]["data"]["slots"] == 2


# ---- cursors, reader lock, follow -----------------------------------------------------------

def test_follow_resumes_after_cursor_and_new_reader_starts_at_now(tmp_path):
    cfg = _cfg(tmp_path)
    E.append(cfg, "admitted", campaign="old")       # history before the reader exists
    out = io.StringIO()
    calls = {"n": 0}

    def stop():
        calls["n"] += 1
        if calls["n"] == 1:
            E.append(cfg, "merged", campaign="c", data={"merged_sha": "s1"})
            return False
        return True

    E.follow(cfg, "conductor", poll_s=0, out=out, stop=stop)
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    assert [e["type"] for e in lines] == ["merged"]   # not the pre-existing history
    E.append(cfg, "abandoned", campaign="c")
    out2 = io.StringIO()
    E.follow(cfg, "conductor", poll_s=0, out=out2, max_events=1)
    assert json.loads(out2.getvalue())["type"] == "abandoned"


def test_reader_lock_allows_one_follower(tmp_path):
    cfg = _cfg(tmp_path)
    with E.reader_lock(cfg, "conductor"):
        assert E.reader_holder(cfg, "conductor") is not None
        with pytest.raises(ValueError, match="already followed"):
            with E.reader_lock(cfg, "conductor"):
                pass
    assert E.reader_holder(cfg, "conductor") is None


def _code_follow(cfg, repo, out, **kw):
    return E.follow(cfg, "conductor", poll_s=0.01, code_root=repo.root, code_check_s=0.01,
                    out=out, **kw)


def test_follow_exits_with_code_changed_and_resumes(tmp_path, code_repo):
    cfg = _cfg(tmp_path)
    E.cursor_set(cfg, "conductor", 0)
    e1 = E.append(cfg, "admitted", campaign="a")
    e2 = E.append(cfg, "admitted", campaign="b")
    out, calls = io.StringIO(), {"n": 0, "late": None}
    start = code_repo.head()

    def stop():
        calls["n"] += 1
        if calls["n"] == 1:
            # an event and a code commit land together: the event must still come first
            calls["late"] = E.append(cfg, "admitted", campaign="late")
            code_repo.commit({"skills/nw-conduct/SKILL.md": "new\n"})
        return False

    assert _code_follow(cfg, code_repo, out, stop=stop) == 3
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    late = calls["late"]
    assert [x["id"] for x in lines] == [e1["id"], e2["id"], late["id"], None]
    cc = lines[-1]
    assert cc["data"]["from_sha"] == start
    assert cc["type"] == "code_changed" and cc["by"] == "follower" and cc["schema"] == E.SCHEMA
    assert cc["campaign"] is None and cc["spec_id"] is None and cc["project"] is None
    assert cc["data"]["reader"] == "conductor"
    assert cc["data"]["skills_changed"] == ["nw-conduct"]
    assert cc["data"]["paths"] == ["skills/nw-conduct/SKILL.md"]
    assert cc["data"]["to_sha"] == code_repo.head()
    assert E.cursor_get(cfg, "conductor") == late["id"]
    assert all(e["type"] != "code_changed" for e in E.read_since(cfg, 0))
    # restart: the next event is delivered once, nothing repeated
    e3 = E.append(cfg, "abandoned", campaign="c")
    out2 = io.StringIO()
    assert _code_follow(cfg, code_repo, out2, max_events=1) == 1
    assert [json.loads(x)["id"] for x in out2.getvalue().splitlines()] == [e3["id"]]


def test_follow_code_changed_text_mode(tmp_path, code_repo):
    cfg = _cfg(tmp_path)
    E.cursor_set(cfg, "conductor", 0)
    out, calls = io.StringIO(), {"n": 0}

    def stop():
        calls["n"] += 1
        if calls["n"] == 1:
            code_repo.commit({"src/nightwright/x.py": "x = 2\n"})
        return False

    _code_follow(cfg, code_repo, out, stop=stop, as_json=False)
    to = code_repo.head()[:7]
    assert out.getvalue().splitlines()[-1].endswith(f"..{to} skills=- (re-arm)")
    assert out.getvalue().startswith("code_changed ")


def test_follow_without_code_watch_keeps_looping(tmp_path, code_repo):
    cfg = _cfg(tmp_path)
    E.cursor_set(cfg, "conductor", 0)
    out, calls = io.StringIO(), {"n": 0, "commits": 10}

    def stop():
        calls["n"] += 1
        if calls["n"] == 1:
            calls["commits"] += 1
            code_repo.commit({"src/nightwright/x.py": f"x = {calls['commits']}\n"})
        return calls["n"] >= 5

    assert E.follow(cfg, "conductor", poll_s=0, code_root=None, code_check_s=0.01, out=out,
                    stop=stop) == 0
    assert calls["n"] == 5 and out.getvalue() == ""
    # check_s 0 (agentic.events.code_check_s: 0) disables it too
    calls["n"] = 0
    assert E.follow(cfg, "conductor", poll_s=0, code_root=code_repo.root, code_check_s=0,
                    out=out, stop=stop) == 0
    assert calls["n"] == 5 and out.getvalue() == ""


def _watch_exits(follow_kw, cfg, code_repo, **kw):
    """Run E.follow with a code commit on the first stop(); return (printed lines, stop calls)."""
    out, calls = io.StringIO(), {"n": 0}

    def stop():
        calls["n"] += 1
        if calls["n"] == 1:
            code_repo.commit({"src/nightwright/x.py": f"x = {code_repo.head()}\n"})
        return calls["n"] >= 6

    E.follow(cfg, "conductor", poll_s=0.01, out=out, stop=stop, **follow_kw, **kw)
    return out.getvalue().splitlines(), calls["n"]


def test_code_check_s_default_and_config_key(tmp_path, code_repo, monkeypatch):
    assert E.DEFAULTS["code_check_s"] == 10
    assert E.settings(_cfg(tmp_path))["code_check_s"] == 10
    monkeypatch.setattr(E.CW, "code_checkout", lambda: code_repo.root)
    cfg = _cfg(tmp_path)
    E.cursor_set(cfg, "conductor", 0)
    # default 10 s: the follower is still running after a few fast iterations
    lines, n = _watch_exits({}, cfg, code_repo)
    assert lines == [] and n == 6
    # the config key is what the follower reads
    cfg["agentic"]["events"] = {"code_check_s": 0.01}
    lines, n = _watch_exits({}, cfg, code_repo)
    assert len(lines) == 1 and json.loads(lines[0])["type"] == "code_changed"
    # 0 turns it off
    cfg["agentic"]["events"] = {"code_check_s": 0}
    lines, n = _watch_exits({}, cfg, code_repo)
    assert lines == [] and n == 6


def test_follow_auto_code_root_uses_code_checkout(tmp_path, code_repo, monkeypatch):
    cfg = _cfg(tmp_path)
    cfg["agentic"]["events"] = {"code_check_s": 0.01}
    E.cursor_set(cfg, "conductor", 0)
    monkeypatch.setattr(E.CW, "code_checkout", lambda: code_repo.root)
    lines, _ = _watch_exits({}, cfg, code_repo)
    assert json.loads(lines[-1])["type"] == "code_changed"
    # a non-checkout install (code_checkout() is None): the follower keeps running
    monkeypatch.setattr(E.CW, "code_checkout", lambda: None)
    lines, n = _watch_exits({}, cfg, code_repo)
    assert lines == [] and n == 6


def test_summary_line_null_id():
    line = E.summary_line({"id": None, "type": "admitted", "campaign": None, "data": {}})
    assert line.startswith("#- admitted")


# ---- CLI ----------------------------------------------------------------------------------

def test_cli_events_follow_no_code_watch(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    seen = []
    monkeypatch.setattr(E, "follow", lambda *a, **kw: seen.append(kw) or 0)
    r = CliRunner().invoke(cli, ["queue", "events", "--follow", "--for", "x"])
    assert r.exit_code == 0, r.output
    assert "code_root" not in seen[-1]
    r = CliRunner().invoke(cli, ["queue", "events", "--follow", "--for", "x",
                                 "--no-code-watch"])
    assert r.exit_code == 0, r.output
    assert seen[-1]["code_root"] is None
    assert seen[-1]["uncommitted"] is False and seen[-1]["ack"] is None
    r = CliRunner().invoke(cli, ["queue", "events", "--follow", "--for", "conductor",
                                 "--ack", "12"])
    assert r.exit_code == 0, r.output
    assert seen[-1]["uncommitted"] is True and seen[-1]["ack"] == 12
    assert seen[-1]["replay_s"] == 5


def test_uncommitted_follow_replays_until_ack(tmp_path):
    cfg = _cfg(tmp_path)
    E.cursor_set(cfg, "conductor", 0)
    first = E.append(cfg, "admitted", campaign="a")
    out = io.StringIO()
    assert E.follow(cfg, "conductor", poll_s=0, code_root=None, out=out,
                    uncommitted=True, replay_s=0, stop=lambda: True) == 1
    assert json.loads(out.getvalue())["id"] == first["id"]
    assert E.cursor_get(cfg, "conductor") == 0
    assert E.cursor_pending(cfg, "conductor") == first["id"]
    out2 = io.StringIO()
    assert E.follow(cfg, "conductor", poll_s=0, code_root=None, out=out2,
                    uncommitted=True, replay_s=0, stop=lambda: True) == 1
    assert json.loads(out2.getvalue())["id"] == first["id"]
    assert E.cursor_get(cfg, "conductor") == 0
    out3 = io.StringIO()
    assert E.follow(cfg, "conductor", poll_s=0, code_root=None, out=out3,
                    uncommitted=True, ack=10**9, stop=lambda: True) == 0
    assert E.cursor_get(cfg, "conductor") == first["id"]
    assert E.cursor_pending(cfg, "conductor") is None
    second = E.append(cfg, "abandoned", campaign="b")
    out4 = io.StringIO()
    assert E.follow(cfg, "conductor", poll_s=0, code_root=None, out=out4,
                    uncommitted=True, replay_s=0, stop=lambda: True) == 1
    assert json.loads(out4.getvalue())["id"] == second["id"]
    assert E.cursor_get(cfg, "conductor") == first["id"]


def test_uncommitted_follow_stays_up_across_wakes(tmp_path):
    cfg = _cfg(tmp_path)
    E.cursor_set(cfg, "conductor", 0)
    first = E.append(cfg, "admitted", campaign="a")
    second = E.append(cfg, "abandoned", campaign="b")
    calls = {"n": 0}

    def stop():
        calls["n"] += 1
        return calls["n"] >= 2

    out = io.StringIO()
    assert E.follow(cfg, "conductor", poll_s=0, code_root=None, out=out,
                    uncommitted=True, replay_s=0, stop=stop) == 2
    assert calls["n"] == 2
    ids = [json.loads(line)["id"] for line in out.getvalue().splitlines()]
    assert ids == [first["id"], second["id"]]
    assert E.cursor_get(cfg, "conductor") == 0
    assert E.cursor_pending(cfg, "conductor") == second["id"]
    with E.reader_lock(cfg, "conductor"):
        assert E.commit_ack(cfg, "conductor", second["id"]) == second["id"]
    assert E.cursor_pending(cfg, "conductor") is None
    assert E.cursor_get(cfg, "conductor") == second["id"]


def test_cli_ack_without_follow(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    ev = E.append(cfg, "admitted", campaign="a")
    E.cursor_set(cfg, "conductor", 0)
    E.cursor_note_pending(cfg, "conductor", ev["id"])
    r = CliRunner().invoke(cli, ["queue", "events", "--for", "conductor",
                                 "--ack", str(ev["id"])])
    assert r.exit_code == 0, r.output
    assert json.loads(r.output) == {"schema": "nw.events.ack.v1", "reader": "conductor",
                                    "after": ev["id"]}
    assert E.cursor_pending(cfg, "conductor") is None
    r = CliRunner().invoke(cli, ["queue", "events", "--ack", "1"])
    assert r.exit_code != 0


def test_follow_returns_when_its_parent_dies(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    E.cursor_set(cfg, "conductor", 0)
    calls = {"n": 0}

    def ppid():
        calls["n"] += 1
        return 10 if calls["n"] == 1 else 11

    monkeypatch.setattr(os, "getppid", ppid)
    assert E.follow(cfg, "conductor", poll_s=30, code_root=None, out=io.StringIO()) == 0
    assert E.reader_holder(cfg, "conductor") is None
    assert E.cursor_get(cfg, "conductor") == 0


def test_cli_events_history_and_conduct_status(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    cid = _campaign(cfg, state="PARKED")
    _set_state(cfg, cid, park={"reason": "cost_cap", "detail": "over",
                               "resume_to": "IMPLEMENTING"})
    _ev(cfg, cid, "park", {"reason": "cost_cap", "detail": "over",
                                          "resume_to": "IMPLEMENTING"})
    r = CliRunner().invoke(cli, ["queue", "events"])
    assert r.exit_code == 0, r.output
    payload = json.loads(r.output)
    assert payload["schema"] == "nw.events.v1"
    assert "parked" in [e["type"] for e in payload["events"]]
    r = CliRunner().invoke(cli, ["queue", "conduct-status", "--json"])
    assert r.exit_code == 0, r.output
    st = json.loads(r.output)
    assert st["schema"] == "nw.conduct.status.v1"
    assert st["counts"]["parked"] == 1
    assert st["parked"][0]["park"]["reason"] == "cost_cap"
    # SPEC-0863: without --for, --follow is the helper watch, which has no cursor to ack
    r = CliRunner().invoke(cli, ["queue", "events", "--follow", "--ack", "1"])
    assert r.exit_code != 0 and "--for" in r.output


@pytest.mark.parametrize("text", [[], ["--text"]])
def test_cli_events_tail(tmp_path, monkeypatch, text):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    for cid in ("c-one", "c-two", "c-three"):
        E.append(cfg, "admitted", campaign=cid)

    def run(*args):
        r = CliRunner().invoke(cli, ["queue", "events", "--all-projects", *args, *text])
        assert r.exit_code == 0, r.output
        if text:
            return [ln.split()[2] for ln in r.output.splitlines()]
        payload = json.loads(r.output)
        assert payload["schema"] == "nw.events.v1"
        return [e["campaign"] for e in payload["events"]]

    assert run() == ["c-one", "c-two", "c-three"]
    assert run("--tail", "2") == ["c-two", "c-three"]
    assert run("--tail", "0") == []
    r = CliRunner().invoke(cli, ["queue", "events", "--tail", "-1", *text])
    assert r.exit_code == 2 and "--tail" in r.output


def test_cli_events_tail_zero_with_one_campaign_and_without_a_cursor(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    E.append(cfg, "admitted", campaign="c-one")
    r = CliRunner().invoke(cli, ["queue", "events", "--campaign", "c-one", "--tail", "0"])
    assert r.exit_code == 0, r.output
    assert json.loads(r.output) == {"schema": "nw.events.v1", "events": []}
    r = CliRunner().invoke(cli, ["queue", "events", "--follow", "--tail", "0"])
    assert r.exit_code == 2 and "--tail and --ack do not apply" in r.output


@pytest.mark.parametrize("mode", [[], ["--text"], ["--follow"], ["--ack", "1"],
                                  ["--follow", "--ack", "1"]])
def test_cli_events_refuses_campaign_with_for(tmp_path, monkeypatch, mode):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    ev = E.append(cfg, "admitted", campaign="a")
    E.cursor_set(cfg, "conductor", 0)
    E.cursor_note_pending(cfg, "conductor", ev["id"])
    monkeypatch.setattr(E, "follow", lambda *a, **k: pytest.fail("followed"))
    r = CliRunner().invoke(cli, ["queue", "events", "--campaign", "a", "--for", "conductor",
                                 *mode])
    assert r.exit_code == 2 and "--campaign does not apply with --for" in r.output, r.output
    assert "nw.events" not in r.output
    assert E.cursor_get(cfg, "conductor") == 0
    assert E.cursor_pending(cfg, "conductor") == ev["id"]


@pytest.mark.parametrize("sep,shown", [("\n", "\\n"), ("\r\n", "\\r\\n"), ("\u2028", "\\u2028"),
                                       ("\x0b", "\\x0b"), ("\x0c", "\\x0c"),
                                       ("\x1c", "\\x1c"), ("\x1d", "\\x1d"),
                                       ("\x1e", "\\x1e"), ("\x85", "\\x85"),
                                       ("\r", "\\r"), ("\u2029", "\\u2029")])
def test_one_event_is_one_text_line(sep, shown):
    two = f"first{sep}second"
    names = {"project": f"Meta{sep}Tools", "idea_id": "IDEA-1", "spec_id": "SPEC-1"}
    base = {"id": 7, "type": "mail", "campaign": "c1"}
    events = [
        {**base, "data": {"text": two, "from": "steward:x"}},
        {**base, "type": "code_changed",
         "data": {"from_sha": "a", "to_sha": "b", "skills_changed": [two]}},
        {**base, "type": "conductor_digest",
         "data": {"first_id": 1, "last_id": 2, "merged": [{"label": two}]}},
    ]
    for ev in events:
        line = E.summary_line(ev, names)
        assert len(line.splitlines()) == 1 and f"first{shown}second" in line, line
        assert len(R.queue_event(ev, names).plain.splitlines()) == 1
    shaped = R.queue_event(events[0], names).plain
    assert shaped == E.summary_line(events[0], names)
    assert f"text=first{shown}second" in shaped and f"Meta{shown}Tools" in shaped


def test_text_lines_keep_other_text_and_trim_the_end(tmp_path):
    ev = {"id": 1, "type": "mail", "campaign": None,
          "data": {"text": "tab\there \\n é\n"}}
    want = "#1 mail - text=tab\there \\n é"
    assert E.summary_line(ev) == want
    assert R.queue_event(ev).plain.expandtabs() == want.expandtabs()


def test_lease_not_stale_while_gates_run(tmp_path):
    """A GATING/CLOSING item runs gates in the loop's process; its stale heartbeat is not a
    hung runner within the gate budget (false positive seen on the first live conductor)."""
    cfg = _cfg(tmp_path)
    _campaign(cfg, state="CLOSING")
    lease = L.acquire(cfg, ["test"])
    try:
        soon = dt.datetime.now().astimezone() + dt.timedelta(seconds=300)
        assert "lease_stale" not in {t for _k, t, _c, _d in E.watchdog_checks(cfg, now=soon)}
        late = dt.datetime.now().astimezone() + dt.timedelta(seconds=4000)
        assert "lease_stale" in {t for _k, t, _c, _d in E.watchdog_checks(cfg, now=late)}
    finally:
        lease.release()


# ---- SPEC-0222: park_undecided --------------------------------------------------------------

def _park_at(cfg, cid, reason, ago_s):
    """Park `cid` (state + ledger event) `ago_s` before now."""
    from test_agentic_dashboard import ev_at
    park = {"reason": reason, "detail": "d", "resume_to": "GATING"}
    ev_at(cfg, cid, "park", park, ago_s=ago_s)
    _set_state(cfg, cid, state="PARKED", park={**park, "since": store.now_iso()})


def _undecided(cfg, **kw):
    return [e for e in E.sync(cfg, **kw) if e["type"] == "park_undecided"]


def test_park_undecided_fires_once_per_park_and_stops_on_a_note(tmp_path):
    from test_agentic_dashboard import ev_at
    cfg = _cfg(tmp_path)
    cid = _campaign(cfg, "SPEC-0910-20261025-aaaa")
    dirty = _campaign(cfg, "SPEC-0911-20261025-aaaa")
    _park_at(cfg, cid, "rebase_conflict", 400)
    _park_at(cfg, dirty, "main_not_on_base", 400)       # human-owned: never fires
    fired = _undecided(cfg)
    assert len(fired) == 1
    e = fired[0]
    assert e["campaign"] == cid and e["by"] == "watchdog" and e["project"] == "Meta-Tools"
    assert e["data"]["reason"] == "rebase_conflict" and e["data"]["owner"] == "conductor"
    assert e["data"]["parked_for_s"] >= 400
    assert _undecided(cfg) == []                         # a re-sync does not repeat it
    ev_at(cfg, cid, "note", {"text": "decided", "author": "conductor"})
    assert _undecided(cfg) == []                         # a note clears the condition
    _set_state(cfg, cid, state="IMPLEMENTING")           # resume ...
    _park_at(cfg, cid, "rebase_conflict", 400)           # ... and re-park: new seq fires again
    assert len(_undecided(cfg)) == 1


def test_main_dirty_park_is_undecided_once_then_decided(tmp_path):                 # SPEC-0547 AC2
    """`main_dirty` is conductor-owned: overdue, one `park_undecided`, cleared by a decision."""
    from test_agentic_dashboard import ev_at
    cfg = _cfg(tmp_path)
    cid = _campaign(cfg, "SPEC-0918-20261025-aaaa")
    _park_at(cfg, cid, "main_dirty", 400)
    d = E.ping_digest(cfg)
    (row,) = d["parked"]
    assert row["owner"] == "conductor" and row["overdue"] is True
    assert d["counts"]["needs_you"] == 0 and d["counts"]["undecided_parks"] == 1
    fired = _undecided(cfg)
    assert len(fired) == 1 and fired[0]["campaign"] == cid
    assert fired[0]["data"]["reason"] == "main_dirty" and fired[0]["data"]["owner"] == "conductor"
    assert _undecided(cfg) == []                         # a re-sync does not repeat it
    ev_at(cfg, cid, "note", {"text": "escalated ESC-0001", "author": "conductor"})
    assert E.ping_digest(cfg)["parked"][0]["overdue"] is False
    assert _undecided(cfg) == []


def test_park_undecided_never_fires_for_a_park_that_has_a_note(tmp_path):
    """The note is on the park before the watchdog first sees it overdue, so fire-once cannot
    be what suppresses the event."""
    from test_agentic_dashboard import ev_at
    cfg = _cfg(tmp_path)
    cid = _campaign(cfg, "SPEC-0916-20261025-aaaa")
    _park_at(cfg, cid, "rebase_conflict", 400)
    ev_at(cfg, cid, "note", {"text": "decided", "author": "conductor"}, ago_s=350)
    assert _undecided(cfg) == []


def test_park_undecided_reparks_fire_again_without_a_note_between(tmp_path):
    cfg = _cfg(tmp_path)
    cid = _campaign(cfg, "SPEC-0917-20261025-aaaa")
    _park_at(cfg, cid, "rebase_conflict", 400)
    assert len(_undecided(cfg)) == 1
    _set_state(cfg, cid, state="IMPLEMENTING")           # resume (condition clears) ...
    assert _undecided(cfg) == []
    _park_at(cfg, cid, "rebase_conflict", 400)           # ... re-park: the new seq is a new key
    assert len(_undecided(cfg)) == 1


def test_park_undecided_not_before_threshold_or_for_human_reason(tmp_path):
    cfg = _cfg(tmp_path)
    young = _campaign(cfg, "SPEC-0912-20261025-aaaa")
    held = _campaign(cfg, "SPEC-0913-20261025-aaaa")
    _park_at(cfg, young, "base_moving", 100)
    _park_at(cfg, held, "human", 4000)                   # a deliberate hold is decided
    assert _undecided(cfg) == []


def test_conductor_park_view_unchanged(tmp_path):                                  # SPEC-0315
    """`nw queue park` parks `human` (decided by construction), `nw queue escalate` parks
    `human_decision` (human-owned): neither is ever a `park_undecided`, held `parked` or not."""
    cfg = _cfg(tmp_path)
    held = _campaign(cfg, "SPEC-0916-20261025-aaaa")
    asked = _campaign(cfg, "SPEC-0917-20261025-aaaa")
    _park_at(cfg, held, "human", 4000)
    _park_at(cfg, asked, "human_decision", 4000)
    by = {p["campaign"]: p for p in E.ping_digest(cfg)["parked"]}
    assert by[held]["owner"] == "conductor" and by[held]["decided"] is True
    assert by[asked]["owner"] == "human" and by[asked]["overdue"] is False
    assert _undecided(cfg) == []


def test_ping_digest_owner_overdue_and_counts(tmp_path):
    cfg = _cfg(tmp_path)
    a = _campaign(cfg, "SPEC-0914-20261025-aaaa")
    b = _campaign(cfg, "SPEC-0915-20261025-aaaa")
    _park_at(cfg, a, "base_moving", 400)
    _park_at(cfg, b, "main_not_on_base", 400)
    d = E.ping_digest(cfg)
    by = {p["campaign"]: p for p in d["parked"]}
    assert by[a]["owner"] == "conductor" and by[a]["overdue"] is True
    assert by[b]["owner"] == "human" and by[b]["overdue"] is False
    assert d["counts"]["needs_you"] == 1 and d["counts"]["undecided_parks"] == 1
    assert d["counts"]["parked"] == 2


def test_rebase_resolved_is_projected(tmp_path):                                   # SPEC-0221
    cfg = _cfg(tmp_path)
    cid = _campaign(cfg, state="CLOSING")
    _ev(cfg, cid, "rebase_resolved", {"conflicts": ["src/app.py"], "summary": "merged both",
                                      "resolutions": [{"path": "src/app.py", "strategy": "both",
                                                       "how": "x"}]})
    E.sync(cfg)
    hit = [e for e in E.read_since(cfg, 0) if e["type"] == "rebase_resolved"]
    assert len(hit) == 1 and hit[0]["data"]["conflicts"] == ["src/app.py"]
    E.sync(cfg)
    assert len([e for e in E.read_since(cfg, 0) if e["type"] == "rebase_resolved"]) == 1


def test_park_judged_is_projected(tmp_path):                                       # SPEC-0710
    cfg = _cfg(tmp_path)
    cid = _campaign(cfg, state="CLOSING")
    data = {"cause": "c", "run_id": "001-park_judge", "choice": "defer", "status": "suggested",
            "reason": "r", "problems": [], "topic": None, "escalation_id": None}
    _ev(cfg, cid, "park_judged", data)
    E.sync(cfg)
    [hit] = [e for e in E.read_since(cfg, 0) if e["type"] == "park_judged"]
    assert hit["data"] == data


@pytest.mark.parametrize("kind,data", [                                          # SPEC-0719
    ("judgement_applied", {"choice": "defer", "cause": "c", "run_id": "r", "by": "human",
                           "to": "CLOSING", "undo": "u"}),
    ("judgement_undone", {"choice": "defer", "cause": "c", "run_id": "r", "by": "human",
                          "manual_step": None}),
])
def test_judgement_events_are_projected(tmp_path, kind, data):
    cfg = _cfg(tmp_path)
    cid = _campaign(cfg, state="CLOSING")
    _ev(cfg, cid, kind, data)
    E.sync(cfg)
    [hit] = [e for e in E.read_since(cfg, 0) if e["type"] == kind]
    assert hit["data"] == data


def test_cadence_event_keys_need_failing_only_when_red():
    """SPEC-0493: the `cadence` queue event carries `failing` when (and only when) ok is false."""
    from nightwright.agentic import schemas as SC
    base = {"project": "p", "job": "tui", "sha": "a", "reason": "hours", "duration_s": 1.0}
    E.validate("cadence", {**base, "ok": True})
    E.validate("cadence", {**base, "ok": None, "error": "ssh"})
    with pytest.raises(ValueError, match="failing"):
        E.validate("cadence", {**base, "ok": False})
    E.validate("cadence", {**base, "ok": False, "failing": []})
    assert "failing" in SC.required_keys("cadence", {"ok": False})
    with pytest.raises(ValueError, match="job"):
        E.validate("cadence", {k: v for k, v in base.items() if k != "job"} | {"ok": True})


def test_conduct_skill_holds_cadence_events():
    from pathlib import Path
    text = (Path(__file__).resolve().parent.parent / "skills" / "nw-conduct" / "SKILL.md").read_text()
    held = next(line for line in text.splitlines() if "Always held" in line)
    assert "`cadence`" in held
