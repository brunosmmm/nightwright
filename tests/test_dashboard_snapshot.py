"""SPEC-0401: `nw.dashboard.v1` — `snapshot.build` on the seeded fixture, a failing section,
`rev` stability, the stat-only watermark (including a ledger-only change), `recent_events`
over the tail of a large `events.jsonl`, and `settings`."""
import datetime as dt
import json
import os
import subprocess
import sys
import threading

import pytest

from fixtures.dashboard_data import (ACTIVE, DIRTY, DECISION, OFF_BASE, _campaign,
                                     seed)
from nightwright.agentic import conductor_cost as CC
from nightwright.agentic import order_hand as OH
from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as E
from nightwright.agentic import gate_slots as GS
from nightwright.agentic import herdr_autowatch as AW
from nightwright.agentic import lease as L
from nightwright.agentic import mailbox as M
from nightwright.agentic import ordering as O
from nightwright.agentic import ordering_facts as OF
from nightwright.agentic import ordering_store as OS
from nightwright.agentic import queue as Q
from nightwright.agentic import schemas as SC
from nightwright.agentic import store as S
from nightwright.agentic import usage_limits as UL
from nightwright.agentic import waits as WT
from nightwright.agentic.dashboard import settings
from nightwright.agentic.dashboard import snapshot as SN
from waits import WAIT_S, join

pytestmark = pytest.mark.fast


@pytest.fixture
def fx(tmp_path):
    return seed(tmp_path)


def check_schema(doc):
    assert set(SN.TOP_KEYS) <= set(doc), set(SN.TOP_KEYS) - set(doc)
    assert doc["schema"] == "nw.dashboard.v1"
    assert set(doc["health"]) == {"develops_nw", "config", "runner", "conductor", "stewards",
                                  "herdr_watch", "temp"}
    assert set(doc["inbox"]) == {"escalations", "parks", "auto_applied", "awaiting_apply"}
    assert set(doc["backlog"]) in ({"count", "top", "rows", "moves"}, {"error"})
    assert isinstance(doc["rev"], str) and len(doc["rev"]) == 16


def ledger_run_end(cfg, cid, cost):
    return S.append_event(cfg, cid, "run.end", SC.with_defaults("run.end", {
        "persona": "implementer", "run_id": "009-implementer", "exit_code": 0,
        "is_error": False, "timed_out": False, "interrupted": False, "cost_usd": cost}))


# ---- build -------------------------------------------------------------------------------

def test_build_has_every_section_and_matches_the_payload(fx):
    cfg = fx["cfg"]
    doc = SN.build(cfg)
    check_schema(doc)
    dp = Q.dashboard_payload(cfg)
    assert doc["totals"]["spend_today_usd"] == dp["totals"]["spend_today_usd"] > 0
    # exactly the open records: the answered ESC-0002 and withdrawn ESC-0003 are left out
    assert {r["id"]: r["status"] for r in ESC.list_all(cfg)} == {
        "ESC-0001": "open", "ESC-0002": "answered", "ESC-0003": "withdrawn"}
    assert [e["id"] for e in doc["inbox"]["escalations"]] == ["ESC-0001"]
    esc = doc["inbox"]["escalations"][0]
    assert esc["question"] == "ship it?" and esc["campaign"] == DECISION and esc["by"] == "conductor"
    # SPEC-0403: the full entry; `question` keeps the first line
    assert esc["question_text"] == "ship it?\nmore context"
    assert {"options", "recommendation", "facts", "spec_title", "park", "answerable", "pending",
            "why_not", "forms", "findings", "unmet_acs", "effects"} <= set(esc)
    assert esc["answerable"] is True and esc["forms"] == ["choose", "text", "override"]
    assert esc["unmet_acs"] == ["AC 4 output is sorted"] and esc["findings"]
    # exactly the main_not_on_base park: the human_decision park is left out and main_dirty is
    # the conductor's since SPEC-0547
    assert {r["campaign"] for r in doc["needs_you"]} == {DECISION, OFF_BASE}
    assert sorted((p["campaign"], p["park"]["reason"]) for p in doc["inbox"]["parks"]) == [
        (OFF_BASE, "main_not_on_base")]
    assert [r["campaign"] for r in doc["active"]] == [ACTIVE]
    # SPEC-0610: the flow keys (their content is pinned in test_dashboard_flow_cards)
    assert doc["flow_definition"]["layout"]["compact"] and doc["active"][0]["flow"]["current"]
    assert doc["health"]["runner"]["lease"]["held"] is False
    assert doc["health"]["conductor"] == {"pid": None, "lag": None, "cursor_age_s": None,
                                             "absence": None}
    dt.datetime.fromisoformat(doc["generated_at"])
    assert doc["generated_at"].endswith("+00:00")


def test_one_failing_builder_is_one_error_section(fx, monkeypatch):
    cfg = fx["cfg"]
    # one clock for both builds: the parks' ages are whole seconds, and some rows call `_age`
    # without the build's `now`
    now, real_age = dt.datetime.now().astimezone(), Q._age
    monkeypatch.setattr(Q, "_age", lambda ts, at=None: real_age(ts, at or now))
    good = SN.build(cfg, now=now)

    real = ESC.list_all

    def boom(cfg_, status=None):
        # SPEC-0403: the parks read every record (to leave out a campaign with an open one), so
        # only the open-records read of the escalations section fails here
        if status == "open":
            raise OSError("disk on fire")
        return real(cfg_, status)
    monkeypatch.setattr(ESC, "list_all", boom)
    doc = SN.build(cfg, now=now)
    check_schema(doc)
    assert doc["inbox"]["escalations"] == {"error": "OSError: disk on fire"}
    assert doc["inbox"]["parks"] == good["inbox"]["parks"]
    for k in ("totals", "slots", "active", "needs_you", "delivered", "recent_events", "backlog"):
        assert SN._strip(doc[k]) == SN._strip(good[k]), k


def test_a_failing_payload_marks_its_sections_only(fx, monkeypatch):
    def boom(*a, **k):
        raise ValueError("bad")
    monkeypatch.setattr(Q, "dashboard_payload", boom)
    doc = SN.build(fx["cfg"])
    check_schema(doc)
    assert doc["active"] == doc["totals"] == doc["inbox"]["parks"] == {"error": "ValueError: bad"}
    assert doc["inbox"]["escalations"][0]["id"] == "ESC-0001" and doc["recent_events"]


# ---- rev ---------------------------------------------------------------------------------

def _payload(age):
    return {"lease": {"held": True, "heartbeat_age_s": age}, "runner_code": None,
            "slots": {"total": 2}, "gate_pools": None, "totals": {"spend_today_usd": 1.0},
            "active": [{"campaign": "C", "state_age_s": age, "age_s": age,
                        "activity": {"kind": "run", "elapsed_s": age},
                        "nested": [{"park_age_s": age, "x": 1}]}],
            "needs_you": [], "conductor_handling": [], "waiting": [], "backlog": [],
            "delivered": [{"campaign": "D", "finished_age_s": age}]}


def _still_waits(monkeypatch):
    """`waits.today` moves with the minute (SPEC-0794); these `rev` tests must not."""
    monkeypatch.setattr(WT, "today", lambda cfg, evidence, now: {
        "day_start": "d", "until": now.isoformat(), "projects": []})


def test_rev_ignores_ages_and_generated_at(fx, monkeypatch):
    cfg = fx["cfg"]
    _still_waits(monkeypatch)
    monkeypatch.setattr(Q, "dashboard_payload", lambda cfg, now=None, recent=5: _payload(3))
    a = SN.build(cfg, now=fx["now"])
    monkeypatch.setattr(Q, "dashboard_payload", lambda cfg, now=None, recent=5: _payload(900))
    b = SN.build(cfg, now=fx["now"] + dt.timedelta(minutes=15))
    assert a["generated_at"] != b["generated_at"]
    assert a["rev"] == b["rev"] == SN.compute_rev(b)


def test_rev_changes_when_an_escalations_options_change(fx):
    cfg = fx["cfg"]
    first = SN.build(cfg)
    ESC._mutate(cfg, "ESC-0001", lambda r: r.update(options=[{"n": 1, "label": "yes"}]))
    again = SN.build(cfg)
    assert again["inbox"]["escalations"][0]["options"] == [{"n": 1, "label": "yes"}]
    assert again["rev"] != first["rev"]


def test_rev_changes_with_cost(fx, monkeypatch):
    cfg = fx["cfg"]
    _still_waits(monkeypatch)
    r0 = SN.build(cfg)["rev"]
    assert SN.build(cfg)["rev"] == r0
    st = S.read_state(cfg, ACTIVE)
    st["cost"]["total_usd"] = 3.5
    S.write_state(cfg, ACTIVE, st)
    r1 = SN.build(cfg)["rev"]
    assert r1 != r0
    ledger_run_end(cfg, ACTIVE, 0.75)                 # a ledger-only cost record
    assert SN.build(cfg)["rev"] != r1


def _lease_payload(**lease):
    pl = _payload(3)
    pl["lease"] = {"held": True, "pid": 42, "host": "h", "stale": False, "draining": None,
                   "heartbeat_at": "2026-11-03T10:00:00-05:00", "heartbeat_age_s": 1.0,
                   "tick_at": "2026-11-03T10:00:00-05:00", "ticks": 7, "last_tick_s": 0.4,
                   "slot_freed_at": None, "busy_ended_at": None, "slots_full_at": None,
                   "progress_at": None, "busy": False, "in_flight": 1, **lease}
    return pl


def test_rev_ignores_runner_heartbeat_and_tick_stamps(fx, monkeypatch):
    """A live runner rewrites `heartbeat_at` / `tick_at` / `ticks` every tick: same rev."""
    cfg = fx["cfg"]

    def rev(**lease):
        monkeypatch.setattr(Q, "dashboard_payload", lambda cfg, now=None, recent=5: _lease_payload(**lease))
        return SN.build(cfg, now=fx["now"])["rev"]
    r0 = rev()
    assert rev(heartbeat_at="2026-11-03T10:00:09-05:00", tick_at="2026-11-03T10:00:08-05:00",
               ticks=9, last_tick_s=0.7, slot_freed_at="2026-11-03T10:00:05-05:00",
               busy_ended_at="x", slots_full_at="y", progress_at="z") == r0
    assert rev(held=False) != r0 and rev(pid=43) != r0 and rev(stale=True) != r0
    assert rev(draining={"since": "t"}) != r0 and rev(in_flight=2) != r0


def test_rev_ignores_estimated_gate_percent_only():
    def doc(pct, est):
        prog = {"percent": pct, "estimated": est}
        return {"schema": SN.SCHEMA, "active": [{"campaign": "C", "gate_hold": {
            "progress": prog}}], "gate_pools": {"campaigns": [{"campaign": "C",
                                                                "progress": dict(prog)}]}}
    assert SN.compute_rev(doc(10, True)) == SN.compute_rev(doc(40, True))     # elapsed-time guess
    assert SN.compute_rev(doc(10, False)) != SN.compute_rev(doc(40, False))   # real progress
    assert SN.compute_rev(doc(10, True)) != SN.compute_rev(doc(10, False))


# ---- health ------------------------------------------------------------------------------

def test_health_maps_conductor_and_held_stewards(fx, monkeypatch):
    cfg = fx["cfg"]
    last = SN._last_id(SN._tail_events(cfg))
    E.cursor_set(cfg, "conductor", last - 3)
    E.cursor_set(cfg, "mailbox:steward:Meta-Tools", 0)
    E.cursor_set(cfg, "mailbox:human", 0)                          # not held: listed with no pid
    M.send(cfg, to="steward:Meta-Tools", frm="conductor", text="hi")

    def no_full_read(*a, **k):
        raise AssertionError("read_since over the log")
    monkeypatch.setattr(E, "read_since", no_full_read)
    with E.reader_lock(cfg, "conductor"), E.reader_lock(cfg, "mailbox:steward:Meta-Tools"):
        h = SN.build(cfg)["health"]
    # SPEC-0863: the message to steward:Meta-Tools above, sent after the cursor, is itself an event
    assert h["conductor"]["pid"] == os.getpid() and h["conductor"]["lag"] == 4
    assert isinstance(h["conductor"]["cursor_age_s"], int)
    assert h["stewards"] == [{"address": "human", "pid": None, "lag": 0},
                             {"address": "steward:Meta-Tools", "pid": os.getpid(), "lag": 1}]


def test_health_rows_from_patched_followers(fx, monkeypatch):
    cfg = fx["cfg"]
    rows = [{"reader": "conductor", "kind": "events", "pid": 11, "held": True, "lag": 4,
             "cursor_age_s": 9},
            {"reader": "mailbox:steward-x", "kind": "mailbox", "pid": 12, "held": True, "lag": 2},
            {"reader": "mailbox:steward-y", "kind": "mailbox", "pid": None, "held": False,
             "lag": 5}]
    monkeypatch.setattr(E, "followers", lambda cfg, **k: rows)
    monkeypatch.setattr(E, "reader_holder", lambda cfg, r: 99)
    h = SN.build(cfg)["health"]
    assert h["conductor"] == {"pid": 11, "lag": 4, "cursor_age_s": 9, "absence": None}
    assert h["stewards"] == [{"address": "steward-x", "pid": 12, "lag": 2}]
    monkeypatch.setattr(E, "followers", lambda cfg, **k: [])
    assert SN.build(cfg)["health"]["conductor"] == {"pid": 99, "lag": None, "cursor_age_s": None,
                                             "absence": None}


def test_failing_followers_stewards_and_herdr_are_error_sections(fx, monkeypatch):
    cfg = fx["cfg"]
    monkeypatch.setattr(E, "followers", lambda cfg, **k: [{"kind": "mailbox", "held": True}])
    doc = SN.build(cfg)
    assert doc["health"]["stewards"] == {"error": "KeyError: 'reader'"}
    check_schema(doc)

    def boom(*a, **k):
        raise RuntimeError("no cursors")
    monkeypatch.setattr(E, "followers", boom)

    def hboom(cfg):
        raise RuntimeError("no herdr")
    monkeypatch.setattr(SN, "_herdr_watch", hboom)
    doc = SN.build(cfg)
    check_schema(doc)
    assert doc["health"]["stewards"] == {"error": "RuntimeError: no cursors"}
    assert doc["health"]["conductor"]["lag"] is None
    assert doc["health"]["herdr_watch"] == {"error": "RuntimeError: no herdr"}
    assert doc["inbox"]["escalations"][0]["id"] == "ESC-0001" and doc["active"]


# ---- watermark ---------------------------------------------------------------------------

def _bump(path):
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))


def test_watermark_is_stable_without_change(fx):
    cfg = fx["cfg"]
    assert SN.watermark(cfg) == SN.watermark(cfg)
    names = {(c, f) for c, f, *_ in SN.watermark(cfg)[3]}
    assert (ACTIVE, "ledger.jsonl") in names and (ACTIVE, "state.json") in names


def test_ledger_append_without_events_moves_watermark(fx):
    cfg = fx["cfg"]
    ev = E.events_path(cfg).stat()
    w0 = SN.watermark(cfg)
    ledger_run_end(cfg, ACTIVE, 0.5)
    w1 = SN.watermark(cfg)
    assert E.events_path(cfg).stat().st_mtime_ns == ev.st_mtime_ns     # projection untouched
    assert w1 != w0 and w1[0] == w0[0] and w1[3] != w0[3]


def test_state_replace_new_campaign_escalation_and_lease_move_watermark(fx):
    cfg = fx["cfg"]
    w = SN.watermark(cfg)
    p = S.campaign_dir(cfg, DIRTY) / "state.json"
    tmp = p.with_name("state.json.tmp")
    tmp.write_text(p.read_text().replace("CLOSING", "CLOSING "))
    os.replace(tmp, p)
    assert SN.watermark(cfg) != w
    w = SN.watermark(cfg)
    (S.campaigns_dir(cfg) / "SPEC-0999-20261103-eeee").mkdir()
    assert SN.watermark(cfg) != w
    w = SN.watermark(cfg)
    ESC._create(cfg, {"by": "conductor", "campaign": None, "question": "q"})
    assert SN.watermark(cfg) != w
    w = SN.watermark(cfg)
    _bump(L.lease_path(cfg))
    assert SN.watermark(cfg) != w
    assert SN.watermark(cfg) == SN.watermark(cfg)


def test_watermark_on_an_empty_data_dir(tmp_path):
    cfg = {"data_dir": str(tmp_path / "nothing")}
    assert SN.watermark(cfg) == (None, (), None, (), ((), (), (), None, ()), (), None, None, None, None, (), 0, (), None)  # SPEC-0893, SPEC-0901
    assert not (tmp_path / "nothing").exists()


def test_follower_gate_mailbox_and_herdr_files_move_watermark(fx):
    cfg = fx["cfg"]
    w = SN.watermark(cfg)
    E.cursor_set(cfg, "conductor", 3)                           # a follower advanced
    assert SN.watermark(cfg) != w
    w = SN.watermark(cfg)
    GS.slots_dir(cfg).mkdir(parents=True)
    (GS.slots_dir(cfg) / "slot-0.lock").write_text(json.dumps({"campaign": ACTIVE, "pid": 1}))
    assert SN.watermark(cfg) != w                               # a gate slot taken
    w = SN.watermark(cfg)
    M.mailbox_dir(cfg).mkdir(parents=True)
    (M.mailbox_dir(cfg) / "steward_P.jsonl").write_text("{}\n")
    assert SN.watermark(cfg) != w                               # steward inbox moved
    w = SN.watermark(cfg)
    AW.state_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    AW.state_path(cfg).write_text(json.dumps({"pid": os.getpid()}))
    assert SN.watermark(cfg) != w                               # herdr watch state
    assert SN.watermark(cfg) == SN.watermark(cfg)


def test_a_dead_follower_moves_watermark_without_any_write(fx, monkeypatch):
    """A follower that dies releases its flock and writes nothing: its pid's liveness moves.
    Liveness is a controlled `_pid_alive`, so no real pid can be reused under the test."""
    cfg = fx["cfg"]
    pid, live = 4_000_001, {4_000_001}
    monkeypatch.setattr(GS, "_pid_alive", lambda p: p in live)
    E.cursors_dir(cfg).mkdir(parents=True, exist_ok=True)
    (E.cursors_dir(cfg) / "conductor.pid").write_text(str(pid))
    w = SN.watermark(cfg)
    assert ("cursors/conductor.pid", str(pid), True) in w[4][4]
    files = {p: p.stat().st_mtime_ns for p in fx["data"].rglob("*") if p.is_file()}
    live.clear()                                    # the follower dies, writing nothing
    w1 = SN.watermark(cfg)
    assert {p: p.stat().st_mtime_ns for p in fx["data"].rglob("*") if p.is_file()} == files
    assert w1 != w and ("cursors/conductor.pid", str(pid), False) in w1[4][4]


def test_pid_alive_is_the_real_kill_probe():
    """The real `kill(pid, 0)` behind the liveness signature, without a reaped-pid race."""
    assert GS._pid_alive(os.getpid())
    assert not any(GS._pid_alive(p) for p in (0, -1, True, None, "12"))


def test_unreadable_pid_files_do_not_fail_the_watermark(fx):
    """A torn or binary `.pid` / `waiting-*.json` (invalid UTF-8) counts as no pid."""
    cfg = fx["cfg"]
    E.cursors_dir(cfg).mkdir(parents=True, exist_ok=True)
    (E.cursors_dir(cfg) / "conductor.pid").write_bytes(b"\xff\xfe\x00")
    GS.slots_dir(cfg).mkdir(parents=True, exist_ok=True)
    (GS.slots_dir(cfg) / "waiting-x.json").write_bytes(b"{\"pid\": \xc3\x28}")
    L.lease_path(cfg).write_bytes(b"\x80garbage")
    w = SN.watermark(cfg)
    names = {r[0] for r in w[4][4]}
    assert not names & {"cursors/conductor.pid", "gate-slots/waiting-x.json"}
    assert SN.watermark(cfg) == w


# ---- recent events -----------------------------------------------------------------------

class _Spy:
    def __init__(self, f, log):
        self.f, self.log = f, log

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.f.close()

    def seek(self, off, whence=0):
        self.log.append(("seek", off, whence))
        return self.f.seek(off, whence)

    def read(self, *a):
        self.log.append(("read", self.f.tell()))
        return self.f.read(*a)


def test_recent_events_reads_only_the_tail(fx, monkeypatch):
    cfg = fx["cfg"]
    path = E.events_path(cfg)
    with open(path, "a") as f:                            # a garbage line, then one more event
        f.write("{not json\n")
        f.write(json.dumps({"id": 10_000, "type": "resumed", "campaign": DIRTY,
                            "spec_id": "SPEC-0903", "data": {"to": "CLOSING"}}) + "\n")
    size = path.stat().st_size
    assert size > SN.RECENT_WINDOW
    log = []
    monkeypatch.setattr(SN, "open", lambda p, mode="r", *a, **k: _Spy(open(p, mode, *a, **k), log),
                        raising=False)
    got = SN.recent_events(cfg)
    floor = size - SN.RECENT_WINDOW
    assert all(off >= floor for kind, off, *rest in log if kind == "seek" and rest == [0])
    assert all(pos >= floor for kind, pos in (x[:2] for x in log) if kind == "read")
    assert any(x[0] == "read" for x in log)
    assert 0 < len(got) <= 20
    assert all(e["type"] in SN.RECENT_TYPES for e in got)
    assert [e["id"] for e in got] == sorted(e["id"] for e in got)
    assert "old0000" not in json.dumps(got) and got[0]["id"] != 1     # the early merge is outside
    assert [e["type"] for e in got] == ["parked", "escalation", "cost_warning", "merged",
                                        "run_failed", "parked", "resumed"]
    assert got[0]["summary"] == "parked SPEC-0903 main_dirty"
    assert set(got[0]) == {"id", "ts", "type", "campaign", "spec_id", "project", "by", "summary"}


def test_recent_events_caps_at_n(fx):
    cfg = fx["cfg"]
    with open(E.events_path(cfg), "a") as f:
        for i in range(30):
            f.write(json.dumps({"id": 20_000 + i, "type": "merged", "campaign": "X",
                                "label": "merge:feat", "data": {}}) + "\n")
    got = SN.recent_events(cfg)
    assert len(got) == 20 and got[-1]["id"] == 20_029 and got[0]["summary"] == "merged merge:feat"


def test_recent_events_without_a_log(tmp_path):
    assert SN.recent_events({"data_dir": str(tmp_path / "none")}) == []


def _write_events(cfg, evs, prefix=b""):
    path = E.events_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(prefix + b"".join(json.dumps(e).encode() + b"\n" for e in evs))
    return path


def _ev(i, t="merged"):
    return {"schema": E.SCHEMA, "id": i, "ts": "2026-11-03T00:00:00+00:00", "type": t,
            "campaign": "C", "spec_id": None, "project": "P", "by": "queue", "data": {}}


def test_recent_events_keeps_the_first_line_of_a_small_log(tmp_path):
    cfg = {"data_dir": str(tmp_path / "d")}
    _write_events(cfg, [_ev(1), _ev(2, "note"), _ev(3, "parked")])
    assert [e["id"] for e in SN.recent_events(cfg)] == [1, 3]


def test_recent_events_keeps_a_whole_line_at_the_window_start(tmp_path):
    """A line that starts exactly at `size - 256 KiB` is whole and kept; a cut one is not."""
    cfg = {"data_dir": str(tmp_path / "d")}
    first, last = json.dumps(_ev(2)).encode() + b"\n", json.dumps(_ev(3)).encode() + b"\n"
    pad = b"x" * (SN.RECENT_WINDOW - len(first) - len(last) - 1) + b"\n"
    head = json.dumps(_ev(1)).encode() + b"\n"
    path = E.events_path(cfg)
    path.parent.mkdir(parents=True)
    path.write_bytes(head + first + pad + last)
    assert path.stat().st_size - SN.RECENT_WINDOW == len(head)        # window starts at ev 2
    assert [e["id"] for e in SN.recent_events(cfg)] == [2, 3]
    path.write_bytes(b"y" + head + first + pad + last)                 # now ev 1 is cut
    assert [e["id"] for e in SN.recent_events(cfg)] == [2, 3]
    path.write_bytes(head[:-1] + b"z\n" + first[5:] + pad + last)     # ev 2 cut mid-line
    assert [e["id"] for e in SN.recent_events(cfg)] == [3]


def test_recent_types_are_event_types():
    assert set(SN.RECENT_TYPES) <= set(E.EVENT_TYPES)


# ---- settings ----------------------------------------------------------------------------

def test_settings_defaults_fallback_and_later_keys():
    assert settings({}) == {"bind": "tailscale:8791", "allowed_logins": [], "refresh_s": 5,
                            "max_stale_s": 30}
    got = settings({"agentic": {"dashboard": {
        "refresh_s": "soon", "max_stale_s": 12, "allowed_logins": ["a@b"], "bind": "",
        "max_clients": 4, "tail_poll_s": 2, "push": {"x": 1}}}})
    assert got == {"bind": "tailscale:8791", "allowed_logins": ["a@b"], "refresh_s": 5,
                   "max_stale_s": 12}
    assert settings({"agentic": {"dashboard": {"refresh_s": -1, "max_stale_s": True}}})[
        "refresh_s"] == 5
    assert settings({"agentic": {"dashboard": "junk"}})["max_stale_s"] == 30
    inf = settings({"agentic": {"dashboard": {"refresh_s": float("inf"),
                                              "max_stale_s": float("nan")}}})
    assert (inf["refresh_s"], inf["max_stale_s"]) == (5, 30)


def test_build_without_a_data_dir_raises(tmp_path):
    with pytest.raises(ValueError, match="no data_dir"):
        SN.build({"agentic": {}})
    with pytest.raises(FileNotFoundError, match="does not exist"):
        SN.build({"data_dir": str(tmp_path / "missing"), "agentic": {}})
    assert not (tmp_path / "missing").exists()


# ---- SPEC-0673: an old document is never served as current --------------------------------

class Held:
    """A cache with hand-moved clocks and a builder that can block or fail."""

    def __init__(self, max_stale_s=40):
        self.t, self.w, self.fail, self.built = 1000.0, 5000.0, None, 0
        self.open = threading.Event()
        self.open.set()
        self.cache = SN.SnapshotCache({}, clock=lambda: self.t, wall=lambda: self.w,
                                      builder=self.build, refresh_s=5, max_stale_s=max_stale_s,
                                      watermark_fn=lambda cfg: "same")

    def build(self, cfg):
        assert self.open.wait(WAIT_S)
        if self.fail:
            raise self.fail
        self.built += 1
        return {"rev": str(self.built)}

    def pass_time(self, s):
        self.t += s
        self.w += s

    def settle(self):
        self.cache._refresh.thread.join(WAIT_S)


def age(h, s, suspended):
    """`s` seconds pass; `suspended`, only the wall clock sees them."""
    if suspended:
        h.w += s
    else:
        h.pass_time(s)


@pytest.mark.parametrize("suspended", [False, True])
def test_peek_serves_a_document_over_the_hold_limit_only_marked(suspended):
    h = Held()
    first = h.cache.peek()
    built_at = h.w
    h.open.clear()
    h.pass_time(80)                                          # the limit: max(60, 2 * 40)
    assert h.cache.peek(wait_s=0) is first
    assert h.cache.held() is None
    age(h, 3600 if suspended else 1, suspended)
    for doc in (h.cache.peek(wait_s=0), h.cache.peek(wait_s=0), h.cache.held()):
        assert doc == {"rev": f"held-{int(built_at)}-1", "held": True, "saved_at": built_at}
    assert first == {"rev": "1"} and h.cache._cached is first       # the held one is untouched
    h.open.set()
    h.settle()
    assert h.cache.peek() == {"rev": "2"} and h.cache.held() is None


@pytest.mark.parametrize("suspended", [False, True])
def test_a_document_over_a_day_old_is_never_served(suspended):
    h = Held()
    h.cache.peek()
    h.open.clear()
    age(h, SN.MAX_AGE_S, suspended)
    assert h.cache.peek(wait_s=0)["held"] is True            # a day old is still served
    age(h, 1, suspended)
    with pytest.raises(SN.Loading):
        h.cache.peek(wait_s=0)
    with pytest.raises(SN.Loading):
        h.cache.held()
    got = []
    waiter = threading.Thread(target=lambda: got.append(h.cache.get()), daemon=True)
    waiter.start()
    waiter.join(0.2)
    assert waiter.is_alive() and not got                     # it waits for the running build
    h.open.set()
    join(waiter)
    h.settle()
    assert got == [{"rev": "2"}]


def test_a_refresh_that_fails_slowly_gives_the_marked_document_once_then_its_error():
    h = Held()
    h.cache.peek()
    h.fail = RuntimeError("broken")
    h.open.clear()
    h.pass_time(100)
    assert h.cache.peek(wait_s=0)["held"] is True
    h.open.set()
    h.settle()
    h.open.clear()
    h.pass_time(10)
    for _ in range(2):
        with pytest.raises(RuntimeError):
            h.cache.peek(wait_s=0)
    h.open.set()
    h.settle()                                               # the second one fails too
    h.open.clear()
    h.pass_time(10)
    with pytest.raises(RuntimeError):
        h.cache.peek(wait_s=0)
    h.fail = None
    h.open.set()
    h.settle()
    assert h.cache.peek() == {"rev": "2"}


def test_one_failure_hours_old_does_not_hide_the_last_document():
    h = Held()
    h.cache.peek()
    h.fail = RuntimeError("broken")
    h.pass_time(50)
    with pytest.raises(RuntimeError):
        h.cache.peek(wait_s=WAIT_S)
    h.fail = None
    h.open.clear()
    h.pass_time(3600)                                        # nobody looked
    assert h.cache.peek(wait_s=0)["held"] is True
    h.open.set()
    h.settle()
    assert h.cache.peek() == {"rev": "2"}


def test_peek_rebuilds_a_document_only_the_wall_clock_calls_old():
    h = Held()
    h.cache.peek()
    h.w += 3600                                              # nothing is due by the monotonic one
    assert h.cache.peek(wait_s=WAIT_S)["rev"] == "2"


def test_peek_over_the_hold_limit_raises_the_builders_error():
    h = Held()
    h.cache.peek()
    h.fail = RuntimeError("broken")
    h.pass_time(100)
    with pytest.raises(RuntimeError):
        h.cache.peek(wait_s=WAIT_S)
    h.open.clear()
    h.pass_time(10)
    with pytest.raises(RuntimeError):                        # not "loading" while it retries
        h.cache.peek(wait_s=0)
    h.fail = None
    h.open.set()
    h.settle()
    assert h.cache.peek()["rev"] == "2"


def test_get_returns_an_old_document_only_marked_while_another_thread_builds():
    h = Held()
    h.cache.get()
    h.pass_time(80)
    with h.cache._lock:
        assert h.cache.get() == {"rev": "1"}
        h.pass_time(3600)
        assert h.cache.get()["held"] is True


def test_get_rebuilds_a_document_only_the_wall_clock_calls_old():
    h = Held()
    h.cache.get()
    h.w += 3600
    assert h.cache.get() == {"rev": "2"}


def test_the_hold_limit_is_never_under_a_minute():
    h = Held(max_stale_s=5)
    h.cache.peek()
    h.open.clear()
    h.pass_time(60)                                          # far over 2 * max_stale_s
    assert h.cache.peek(wait_s=0)["rev"] == "1"
    h.pass_time(1)
    assert h.cache.peek(wait_s=0)["held"] is True
    h.open.set()
    h.settle()


def test_an_error_before_a_successful_build_is_not_raised_again():
    h = Held()
    h.cache.peek()
    h.fail = RuntimeError("broken")
    h.pass_time(50)
    with pytest.raises(RuntimeError):
        h.cache.peek(wait_s=WAIT_S)
    h.fail = None
    assert h.cache.get()["rev"] == "2"                       # the stream's or warm-up's build
    h.pass_time(100)
    h.open.clear()
    for _ in range(2):
        assert h.cache.peek(wait_s=0)["rev"].startswith("held-")
    h.open.set()
    h.settle()


def test_a_build_that_exits_is_raised_as_an_error():
    h = Held()
    h.cache.peek()
    h.fail = SystemExit(1)
    h.pass_time(100)
    with pytest.raises(RuntimeError, match="the build exited"):
        h.cache.peek(wait_s=WAIT_S)
    h.open.clear()
    with pytest.raises(RuntimeError):                        # not "loading" while it retries
        h.cache.peek(wait_s=0)
    h.open.set()
    h.settle()


# ---- SPEC-0794: today's waiting time and the wait fields --------------------------------------

def test_waits_today_is_a_section_that_fails_alone(fx, monkeypatch):
    doc = SN.build(fx["cfg"], now=fx["now"])
    assert set(doc["waits_today"]) == {"day_start", "until", "projects", "limit_labels"}
    assert "waits_today" in SN.TOP_KEYS

    def boom(*a, **k):
        raise ValueError("no day")
    monkeypatch.setattr(WT, "today", boom)
    doc = SN.build(fx["cfg"], now=fx["now"])
    assert doc["waits_today"] == {"error": "ValueError: no day"}
    assert doc["active"] and doc["backlog"]["rows"] is not None

    monkeypatch.setattr(WT, "load_evidence", boom)
    doc = SN.build(fx["cfg"], now=fx["now"])
    assert doc["waits_today"] == {"error": "ValueError: no day"}
    assert doc["active"][0]["work_since"] is None


def test_every_backlog_row_has_the_wait_fields(fx, monkeypatch):
    payload = _payload(3)
    payload["backlog"] = [{"campaign": ACTIVE, "n": i} for i in range(SN.BACKLOG_TOP + 2)]
    monkeypatch.setattr(Q, "dashboard_payload", lambda cfg, now=None, recent=5: payload)
    doc = SN.build(fx["cfg"], now=fx["now"])
    rows = doc["backlog"]["rows"]
    assert len(rows) == SN.BACKLOG_TOP + 2 == doc["backlog"]["count"]
    assert doc["backlog"]["top"] == rows[:SN.BACKLOG_TOP]
    for row in rows:
        assert {"wait_now", "wait_totals", "work_since"} <= set(row)
        assert row["wait_totals"] is not None


def test_rev_counts_the_days_seconds_and_not_until():
    def rev(day="d1", until="u1", work=1, turn=1, cause=1):
        return SN.compute_rev({"waits_today": {"day_start": day, "until": until, "projects": [
            {"project": "P", "work_s": work, "held_s": cause, "turn_s": turn,
             "causes": {"campaign_slot": cause}}]}})
    assert rev() == rev(until="u2")
    for moved in (rev(day="d2"), rev(work=2), rev(turn=2), rev(cause=2)):
        assert moved != rev()


# ---- SPEC-0799: the queue order suggestions ------------------------------------------------

Q1, Q2, Q3 = ("SPEC-0951-20261103-aaaa", "SPEC-0952-20261103-bbbb",
              "SPEC-0953-20261103-cccc")


def _suggestion(rid, target, edit, args, *, project="Meta-Tools", first_seen="2026-12-01",
                status="open", kind="suggestion", **result):
    return rid, {"status": status, "kind": kind, "first_seen": first_seen, "by": None,
                 "result": {"id": rid, "rule": edit, "project": project, "target": target,
                            "other": args.get("ref"), "reason": f"reason {rid}",
                            "edit": {edit: {"campaign": target, **args}}, **result}}


def _record(cfg, *entries):
    OS.record_path(cfg).write_text(json.dumps(
        {"schema": OS.SCHEMA, "key": None, "watched": [], "entries": dict(entries)}))


@pytest.fixture
def queued(fx):
    cfg, now = fx["cfg"], dt.datetime.now().astimezone()
    for cid in (Q1, Q2, Q3):
        _campaign(cfg, cid, "QUEUED", now)
    return cfg


def suggestions(cfg):
    return SN.build(cfg)["ordering"]["suggestions"]


def test_ordering_lists_each_edit_kind_in_first_seen_order(queued):
    cfg = queued
    _record(cfg,
            _suggestion("c", Q3, "prioritize", {"priority": 2}, first_seen="2026-12-02",
                        locked=True),
            _suggestion("b", Q2, "drop_wait", {"ref": Q1, "add": [Q3]},
                        estimate={"before_s": 5000, "after_s": 3000}),
            _suggestion("a", Q2, "add_wait", {"ref": "IDEA-99999"}))
    a, b, c = suggestions(cfg)
    assert [a["id"], b["id"], c["id"]] == ["a", "b", "c"]
    assert (a["edit"], a["priority"], a["keeps"], a["saved_s"], a["locked"]) == (
        "add_wait", None, [], None, False)
    assert a["other"] == {"ref": "IDEA-99999"}               # names no campaign
    assert (b["edit"], b["keeps"], b["saved_s"], b["project"], b["reason"]) == (
        "drop_wait", [Q3], 2000, "Meta-Tools", "reason b")
    assert b["target"]["ref"] == b["target"]["campaign"] == Q2 and b["target"]["title"]
    assert b["other"]["campaign"] == Q1 and b["other"]["identity"]["project"] == "Meta-Tools"
    assert b["target"]["identity"]["spec_id"] == "SPEC-0952"
    assert (c["edit"], c["priority"], c["other"], c["locked"]) == ("prioritize", 2, None, True)


def test_ordering_leaves_out_what_is_not_an_open_suggestion_of_a_queued_campaign(queued):
    args = {"priority": 2}
    _record(queued,
            _suggestion("n", Q1, "prioritize", args, kind="notice"),
            _suggestion("d", Q1, "prioritize", args, status="dismissed"),
            _suggestion("p", Q1, "prioritize", args, status="applied"),
            _suggestion("e", Q1, "prioritize", args, status="expired"),
            _suggestion("r", ACTIVE, "prioritize", args),
            _suggestion("g", "SPEC-0999-20261103-zzzz", "prioritize", args),
            _suggestion("k", Q1, "prioritize", args))
    assert [s["id"] for s in suggestions(queued)] == ["k"]


def test_ordering_is_empty_without_a_record(fx):
    assert SN.build(fx["cfg"])["ordering"] == {"suggestions": [], "changes": []}


def test_ordering_lists_the_made_changes_of_waiting_campaigns_newest_first(queued):
    """SPEC-0809."""
    def change(rid, campaign, edit="add_wait", status="made", other=Q2, added=(Q2,), **kw):
        return {"id": rid, "campaign": campaign, "edit": edit, "status": status, "other": other,
                "added": list(added), "project": "Meta-Tools", "reason": f"reason {rid}",
                "at": "2026-12-01T00:00:00+00:00", "from": None, "to": None, **kw}

    OS.record_path(queued).write_text(json.dumps({
        "schema": OS.SCHEMA, "key": None, "watched": [], "entries": {}, "changes": [
            change("a", Q1),
            change("u", Q1, status="undone"), change("d", Q1, status="dismissed"),
            change("r", Q1, status="replaced"), change("p", Q1, status="pending"),
            change("s", ACTIVE), change("g", "SPEC-0999-20261103-zzzz"),
            change("b", Q3, "prioritize", other=None, added=(), **{"from": 3, "to": 2}),
            change("c", Q1, "drop_wait", other="IDEA-99999", added=(Q3,))]}))
    section = SN.build(queued)["ordering"]
    assert section["suggestions"] == []
    assert [c["id"] for c in section["changes"]] == ["c", "b", "a"]
    c, b, a = section["changes"]
    assert (c["other"], c["added"], c["edit"]) == ({"ref": "IDEA-99999"}, [Q3], "drop_wait")
    assert (b["other"], b["from"], b["to"], b["reason"]) == (None, 3, 2, "reason b")
    assert a["target"]["campaign"] == Q1 and a["target"]["title"] and a["at"]
    assert a["other"]["campaign"] == Q2 and a["project"] == "Meta-Tools"


def test_a_ref_resolves_to_the_suggestions_own_project(queued):
    now = dt.datetime.now().astimezone()
    mine, theirs = "SPEC-0960-20261103-aaaa", "SPEC-0960-20261103-bbbb"
    _campaign(queued, mine, "QUEUED", now, created_min=60)
    _campaign(queued, theirs, "QUEUED", now, created_min=5, project="Other")     # newer
    _record(queued, _suggestion("a", Q1, "add_wait", {"ref": "SPEC-0960"}),
            _suggestion("b", Q1, "add_wait", {"ref": "SPEC-0960"}, project="Third"))
    a, b = suggestions(queued)
    assert a["other"]["campaign"] == mine
    assert b["other"] == {"ref": "SPEC-0960"}         # a spec id never names another project's


def test_ordering_computes_nothing_and_writes_nothing(queued, monkeypatch):
    _record(queued, _suggestion("a", Q1, "add_wait", {"ref": Q2}))
    for mod, name in ((O, "compute"), (OF, "gather"), (OS, "compute"), (OS, "refresh")):
        monkeypatch.setattr(mod, name, lambda *a, **k: pytest.fail("the ordering was computed"))
    root = S.agentic_dir(queued).parent

    def files():
        return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}

    before = files()
    assert [s["id"] for s in SN._ordering(queued)["suggestions"]] == ["a"]     # the section alone
    assert files() == before
    first = SN.build(queued)
    assert SN.build(queued)["rev"] == first["rev"]     # an unchanged record, an unchanged rev


def test_an_unreadable_record_fails_only_the_ordering_section(queued):
    OS.record_path(queued).write_text("{nope")
    doc = SN.build(queued)
    assert doc["ordering"]["error"].startswith("RecordError: order record unreadable")
    assert [k for k, v in doc.items() if isinstance(v, dict) and set(v) == {"error"}] == [
        "ordering"]


def test_a_change_to_the_order_record_alone_rebuilds_after_an_expiry(queued):
    _record(queued, _suggestion("a", Q1, "add_wait", {"ref": Q2}))
    cache = SN.SnapshotCache(queued, refresh_s=3600, max_stale_s=3600)
    assert [s["id"] for s in cache.get()["ordering"]["suggestions"]] == ["a"]
    mark = SN.watermark(queued)
    _record(queued, _suggestion("a", Q1, "add_wait", {"ref": Q2}, status="dismissed"))
    _bump(OS.record_path(queued))
    assert SN.watermark(queued) != mark
    cache.expire(wrote=True)
    assert cache.get()["ordering"]["suggestions"] == []


def test_the_backlog_follows_a_move_and_lists_it(fx):   # SPEC-0802
    cfg = fx["cfg"]
    for cid in ("qa", "qb"):
        S.create_campaign(cfg, {"id": cid, "state": "QUEUED", "project": "P", "lean": {},
                                "spec_id": "SPEC-0001", "created_at": f"2026-01-01-{cid}"})
    doc = SN.build(cfg)
    assert doc["backlog"]["moves"] == []
    mark = SN.watermark(cfg)
    OH.move(cfg, "qb", "qa")
    assert SN.watermark(cfg) != mark
    moved = SN.build(cfg)
    ids = [r["campaign"] for r in moved["backlog"]["rows"] if r["campaign"] in ("qa", "qb")]
    assert ids == ["qb", "qa"] and moved["rev"] != doc["rev"]
    assert moved["backlog"]["moves"] == [{"campaign": "qb", "from": 2}]
    mark = SN.watermark(cfg)
    OH.moves_path(cfg).write_text("{")
    assert SN.watermark(cfg) != mark and SN.build(cfg)["backlog"]["moves"] is None


def test_health_carries_the_absence_and_a_covered_steward_until(fx, monkeypatch):
    """SPEC-0874."""
    cfg = fx["cfg"]
    rows = [{"reader": "conductor", "kind": "events", "pid": None, "held": False, "lag": 4,
             "cursor_age_s": 9},
            {"reader": "mailbox:steward:P", "kind": "mailbox", "pid": None, "held": False,
             "lag": 1, "cursor_age_s": 9},
            {"reader": "mailbox:steward:Q", "kind": "mailbox", "pid": 12, "held": True, "lag": 0},
            {"reader": "mailbox:human", "kind": "mailbox", "pid": None, "held": False, "lag": 0,
             "cursor_age_s": 9}]
    monkeypatch.setattr(E, "followers", lambda cfg, **k: rows)
    monkeypatch.setattr(E, "reader_holder", lambda cfg, r: None)
    CC.record_session(cfg, "conductor", {}, source="manual", session_id="s1")
    assert SN.build(cfg)["health"]["conductor"]["absence"] is None
    assert not [r for r in SN.build(cfg)["health"]["stewards"] if "until" in r]

    until = (dt.datetime.now().astimezone() + dt.timedelta(hours=2)).isoformat(timespec="seconds")
    UL._append(cfg, {"id": "a", "backend": "claude", "kind": "weekly", "model": None,
                     "until": until, "end": None, "cut_runs": []})
    health = SN.build(cfg)["health"]
    absence = health["conductor"]["absence"]
    assert absence["state"] == "out_of_usage" and absence["until"] == until
    assert absence["text"].startswith("conductor out of usage until ")
    assert set(absence["waiting"]) == {"parks", "mail", "answers"}
    assert [(r["address"], r.get("until")) for r in health["stewards"]] == [
        ("steward:P", until), ("steward:Q", None), ("human", None)]
