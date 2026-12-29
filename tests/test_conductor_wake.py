"""SPEC-0881: the conductor's watch survives an nw restart, and a usage limit's reset wakes a
conductor that is not watching or left wakes unacked."""
import datetime as dt
import io
import json
import os
import subprocess
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

from nightwright.agentic import cli_conduct as CCD
from nightwright.agentic import cli_mailbox as CM
from nightwright.agentic import codewatch as CW
from nightwright.agentic import conductor_cost as CC
from nightwright.agentic import conductor_role as CR
from nightwright.agentic import conductor_wake as W
from nightwright.agentic import events as E
from nightwright.agentic import queue as Q
from nightwright.agentic import quiet as QT
from nightwright.agentic import steward_wake as SW
from nightwright.agentic import steward_watch as SWA
from nightwright.agentic import store as S
from nightwright.agentic import usage_limits as UL

pytestmark = pytest.mark.fast

WHO = "conductor"
PID = os.getpid()
ROOT = Path(__file__).resolve().parent.parent
T0 = dt.datetime(2026, 12, 29, 2, 0, 0).astimezone()      # the reset
CHANGE = {"from_sha": "a" * 40, "to_sha": "b" * 40, "paths": ["src/nightwright/x.py"],
          "skills_changed": []}
UNWATCHED = ("nw: the usage limit has reset and nobody is following the conductor's events. Arm "
             "the watch again (/nw-conduct) with --ack of the last event you handled. Start no "
             "second conductor.")


def unread_line(first):
    return (f"nw: the usage limit has reset and events from #{first} on are not acked. Handle "
            "what you have not handled and ack it; arm the watch only if it has ended.")


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    for key in ("HERDR_ENV", "HERDR_PANE_ID", "HERDR_SOCKET_PATH", "CLAUDE_PID",
                "CLAUDE_CODE_SESSION_ID", E.RESUME_ENV):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / "cfg").mkdir()
    (tmp_path / "cfg" / "mappings.yaml").write_text("{}\n")
    return {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "cfg"),
            "outbox_targets": {"Demo": {"repo_path": str(tmp_path)}}, "project_axis": "bucket",
            "specs_dir": str(tmp_path / "specs"), "escalations": {"notify": "none"},
            "agentic": {}}


def limit(cfg, until=T0, *, end=None, source="live", backend="claude", kind="session",
          model=None):
    at = until.timestamp() - 3600
    period = UL._new_period(backend, kind, model, at, source)
    period["until"] = S.now_iso(until)
    period["end"] = None if end is None else S.now_iso(end)
    UL._append(cfg, period)


def register(cfg, pid=PID, sid="s1"):
    CC.record_session(cfg, WHO, {}, session_id=sid, extra={"claude_pid": pid})


def campaign(cfg):
    S.create_campaign(cfg, {"id": "DM-0001", "spec_id": "SPEC-0001", "project": "Demo",
                            "kind": "spec", "state": "IMPLEMENTING", "counters": {},
                            "repo": {"root": cfg["data_dir"]}})


@pytest.fixture
def stalled(cfg):
    """A registered conductor, nobody following, a campaign open, a limit that reset at T0."""
    register(cfg)
    campaign(cfg)
    limit(cfg)
    return cfg


class Wake:
    def __init__(self, woken=True, why="typed into pane w1:p1", error=None):
        self.woken, self.why, self.error, self.calls = woken, why, error, []

    def __call__(self, cfg, reason):
        self.calls.append(reason)
        if self.error:
            raise self.error
        return {"woken": self.woken, "why": self.why}


def tick(cfg, seconds, wake):
    W.tick(cfg, T0 + dt.timedelta(seconds=seconds), wake=wake)


def journal(cfg, kind):
    return [r for r in Q.read_journal(cfg) if r.get("kind") == kind]


def park(cfg):
    return E.append(cfg, "parked", by="queue",
                    data={"reason": "r", "detail": "d", "resume_to": "IMPLEMENTING"})["id"]


def admit(cfg):
    return E.append(cfg, "admitted", by="queue", data={})["id"]


def follow(cfg, steps=(), **kwargs):
    """Run the follower: one step before each later poll; it stops after the last one."""
    todo, out = list(steps), io.StringIO()

    def stop():
        if not todo:
            return True
        todo.pop(0)()
        return False

    kwargs.setdefault("quiet", True)
    result = E.follow(cfg, WHO, poll_s=0, out=out, stop=stop, code_root=None,
                      uncommitted=True, **kwargs)
    return result, [json.loads(x) for x in out.getvalue().splitlines()]


# ---- when a reset wakes ----------------------------------------------------------------------

def test_unwatched_wake_once_per_reset_also_after_a_restart(stalled):
    wake = Wake()
    tick(stalled, 299, wake)
    assert wake.calls == []
    tick(stalled, 300, wake)
    assert wake.calls == ["unwatched"]
    state = W.load(stalled)
    assert state["done"] is True and state["woken_at"] and state["why"] == wake.why
    for seconds in (400, 3600):
        tick(stalled, seconds, wake)        # the state is read from disk, as by a new runner
    assert wake.calls == ["unwatched"]
    row, = journal(stalled, "conductor_wake")
    assert row["woken"] is True and row["reset"] == S.now_iso(T0) and row["why"] == wake.why


def test_refused_wake_retries_no_sooner_than_60s(stalled):
    wake = Wake(woken=False, why="the agent in pane w1:p1 is working, not idle")
    tick(stalled, 300, wake)
    tick(stalled, 359, wake)
    assert len(wake.calls) == 1
    assert W.load(stalled)["why"] == wake.why and W.load(stalled)["done"] is False
    tick(stalled, 360, wake)
    assert len(wake.calls) == 2
    assert [r["woken"] for r in journal(stalled, "conductor_wake")] == [False, False]


def test_a_later_reset_wakes_again_and_an_older_one_is_ignored(stalled):
    wake = Wake()
    tick(stalled, 300, wake)
    limit(stalled, T0 - dt.timedelta(hours=1), kind="weekly")
    tick(stalled, 400, wake)
    assert len(wake.calls) == 1 and W.load(stalled)["reset"] == S.now_iso(T0)
    later = T0 + dt.timedelta(hours=2)
    limit(stalled, later, kind="weekly2")
    tick(stalled, 7200 + 300, wake)
    assert len(wake.calls) == 2 and W.load(stalled)["reset"] == S.now_iso(later)


def test_a_reset_with_a_fraction_of_a_second_is_one_reset(cfg):
    register(cfg)
    campaign(cfg)
    until = T0 + dt.timedelta(microseconds=700000)
    period = UL._new_period("claude", "session", None, T0.timestamp() - 60, "live")
    period["until"] = until.isoformat()
    UL._append(cfg, period)
    wake = Wake()
    tick(cfg, 400, wake)
    tick(cfg, 500, wake)
    assert len(wake.calls) == 1


def test_an_early_end_is_the_reset(cfg):
    register(cfg)
    campaign(cfg)
    limit(cfg, T0 + dt.timedelta(hours=3), end=T0)
    wake = Wake()
    tick(cfg, 300, wake)
    assert wake.calls == ["unwatched"]


@pytest.mark.parametrize("kwargs", [{"source": "backfill"}, {"backend": "codex"},
                                    {"kind": "model", "model": "no-such-model"}])
def test_periods_that_did_not_cover_the_conductor(cfg, kwargs):
    register(cfg)
    campaign(cfg)
    limit(cfg, **kwargs)
    wake = Wake()
    tick(cfg, 300, wake)
    assert wake.calls == [] and W.load(cfg) == {}


def test_older_than_six_hours_wakes_nobody(stalled):
    wake = Wake()
    tick(stalled, 6 * 3600 + 1, wake)
    assert wake.calls == []


def test_six_hours_is_still_open(stalled):
    wake = Wake()
    tick(stalled, 6 * 3600, wake)
    assert wake.calls == ["unwatched"]


def test_still_covered_waits(stalled):
    limit(stalled, T0 + dt.timedelta(hours=1), kind="weekly")
    wake = Wake()
    tick(stalled, 300, wake)
    assert wake.calls == [] and W.load(stalled)["done"] is False
    tick(stalled, 3600 + 300, wake)             # the second limit's own reset
    assert wake.calls == ["unwatched"]


@pytest.mark.parametrize("sessions", [[], [2 ** 30]])
def test_no_live_session_is_done(cfg, sessions):
    for pid in sessions:
        register(cfg, pid)
    campaign(cfg)
    limit(cfg)
    wake = Wake()
    tick(cfg, 300, wake)
    assert wake.calls == [] and W.load(cfg)["done"] is True


def test_followed_with_nothing_unacked_is_done(stalled):
    wake = Wake()
    with E.reader_lock(stalled, WHO):
        tick(stalled, 300, wake)
    assert wake.calls == [] and W.load(stalled)["done"] is True
    tick(stalled, 400, wake)                    # decided once for this reset
    assert wake.calls == []


def test_followed_with_an_acked_wake_is_done(stalled):
    ev = park(stalled)
    E.cursor_note_pending(stalled, WHO, ev)
    E.commit_ack(stalled, WHO, ev)
    wake = Wake()
    with E.reader_lock(stalled, WHO):
        tick(stalled, 300, wake)
    assert wake.calls == [] and W.load(stalled)["done"] is True


def test_unfollowed_with_nothing_waiting_is_done(cfg):
    register(cfg)
    limit(cfg)
    wake = Wake()
    tick(cfg, 300, wake)
    assert wake.calls == [] and W.load(cfg)["done"] is True


def test_followed_with_an_unacked_wake_is_unread_and_unwatched_wins(stalled):
    ev = park(stalled)
    E.cursor_note_pending(stalled, WHO, ev)
    wake = Wake(woken=False)
    with E.reader_lock(stalled, WHO):
        tick(stalled, 300, wake)
    tick(stalled, 400, wake)
    assert wake.calls == ["unread", "unwatched"]


def test_a_raising_wake_fails_nothing_and_is_retried(stalled):
    wake = Wake(error=subprocess.TimeoutExpired("nw", 30))
    tick(stalled, 300, wake)
    assert W.load(stalled)["why"].startswith("TimeoutExpired")
    assert journal(stalled, "conductor_wake_failed")
    wake.error = None
    tick(stalled, 360, wake)
    assert W.load(stalled)["done"] is True


def test_a_failing_tick_is_journaled_and_raises_nothing(stalled, monkeypatch):
    monkeypatch.setattr(UL, "last_reset", lambda *a: 1 / 0)
    tick(stalled, 300, Wake())
    assert "ZeroDivisionError" in journal(stalled, "conductor_wake_failed")[0]["error"]


def test_an_unreadable_state_file_is_replaced(stalled):
    W.state_path(stalled).parent.mkdir(parents=True, exist_ok=True)
    W.state_path(stalled).write_text("{not json")
    wake = Wake()
    tick(stalled, 300, wake)
    assert wake.calls == ["unwatched"]


def test_the_runner_tick_runs_the_wake(cfg, monkeypatch):
    seen = []
    monkeypatch.setattr(W, "tick", lambda conf: seen.append(conf))
    Q.tick(cfg, admit=False)
    assert seen == [cfg]


def test_the_wake_runs_in_a_child_with_its_reason(cfg, monkeypatch):
    seen = []

    def run(argv, **kwargs):
        seen.append((argv, kwargs["timeout"]))
        return subprocess.CompletedProcess(argv, 0, '{"woken": true, "why": "typed"}', "")

    monkeypatch.setattr(SWA.subprocess, "run", run)
    assert W._run_wake(cfg, "unread") == {"woken": True, "why": "typed"}
    argv, timeout = seen[0]
    assert argv[3:] == ["nightwright", "mailbox", "wake", "--to", "conductor", "--reason",
                        "unread", "--json"] and timeout == 30


def test_mailbox_wake_passes_the_reason(cfg, monkeypatch):
    seen = []
    monkeypatch.setattr(SW, "wake_unwatched",
                        lambda c, addr, reason=None: seen.append((addr, reason)) or (True, "ok"))
    res = CliRunner().invoke(CM.mailbox_group, ["wake", "--to", WHO, "--reason", "unread",
                                                "--json"], obj=cfg)
    assert res.exit_code == 0, res.output
    assert seen == [(WHO, "unread")]


# ---- the typed line --------------------------------------------------------------------------

class Herdr:
    def __init__(self, env, front, status="idle"):
        self.env, self.front, self.calls, self.status = env, front, [], status

    def call_json(self, args):
        self.calls.append(args)
        if args[:2] == ["pane", "get"]:
            return {"pane": {"agent_status": self.status}}
        return {"process_info": {"foreground_processes": [{"pid": p} for p in self.front]}}

    def call(self, args):
        self.calls.append(args)
        return True


@pytest.fixture
def herdr(tmp_path, monkeypatch):
    exe = tmp_path / "bin" / "herdr"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    fake = Herdr({"HERDR_ENV": "1", "PATH": str(exe.parent)}, [PID])
    monkeypatch.setattr(SW.H, "Client", lambda env=None: fake)
    return fake


def follow_from(cfg, monkeypatch, sid, *, pane="w1:p1", pid=PID):
    """One follower of the conductor, inside herdr when `pane`, then it stops."""
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", sid)
    monkeypatch.setenv("CLAUDE_PID", str(pid))
    for key, value in (("HERDR_ENV", "1"), ("HERDR_PANE_ID", pane)):
        if pane:
            monkeypatch.setenv(key, value)
        else:
            monkeypatch.delenv(key, raising=False)
    follow(cfg)


@pytest.mark.parametrize("reason", ["unwatched", "unread"])
def test_the_line_for_each_reason(cfg, monkeypatch, herdr, reason):
    follow_from(cfg, monkeypatch, "s1")
    E.cursor_set(cfg, WHO, 41)
    woken, why = SW.wake_unwatched(cfg, WHO, reason)
    assert woken, why
    line = UNWATCHED if reason == "unwatched" else unread_line(42)
    assert herdr.calls == [["pane", "process-info", "--pane", "w1:p1"], ["pane", "get", "w1:p1"],
                           ["pane", "run", "w1:p1", line]]


@pytest.mark.parametrize("status", ["working", "blocked"])
def test_a_busy_agent_is_not_typed_into(cfg, monkeypatch, herdr, status):
    follow_from(cfg, monkeypatch, "s1")
    herdr.status = status
    woken, why = SW.wake_unwatched(cfg, WHO, "unwatched")
    assert not woken and status in why
    assert [c[1] for c in herdr.calls] == ["process-info", "get"]


def test_no_reason_types_nothing(cfg, monkeypatch, herdr):
    follow_from(cfg, monkeypatch, "s1")
    woken, why = SW.wake_unwatched(cfg, WHO)
    assert not woken and "--reason" in why and herdr.calls == []


def test_a_newer_follower_outside_herdr_clears_the_old_pane(cfg, monkeypatch, herdr):
    follow_from(cfg, monkeypatch, "old")
    assert CC.herdr_panes(cfg)[WHO]["session_id"] == "old"
    CC.record_herdr_pane(cfg, "steward:Demo", {"HERDR_ENV": "1", "HERDR_PANE_ID": "w2:p2"})
    CR.take(cfg, {"CLAUDE_CODE_SESSION_ID": "new"})     # SPEC-0888: the newer one takes over
    follow_from(cfg, monkeypatch, "new", pane=None)
    assert list(CC.herdr_panes(cfg)) == ["steward:Demo"]
    woken, why = SW.wake_unwatched(cfg, WHO, "unwatched")
    assert not woken and "conductor" in why and herdr.calls == []


def test_a_refused_second_follower_leaves_the_placement(cfg, monkeypatch, herdr):
    follow_from(cfg, monkeypatch, "s1")
    with E.reader_lock(cfg, WHO):
        with pytest.raises(ValueError, match="already followed"):
            follow_from(cfg, monkeypatch, "s2", pane=None)
    assert CC.herdr_panes(cfg)[WHO]["session_id"] == "s1"


def test_a_session_resumed_under_a_new_pid_is_woken(cfg, monkeypatch, herdr):
    follow_from(cfg, monkeypatch, "s1", pid=os.getppid())
    follow_from(cfg, monkeypatch, "s1")
    row, = CC.sessions(cfg, WHO)
    assert row["claude_pid"] == PID and row["claude_start_ticks"] == CC._start_ticks(PID)
    campaign(cfg)
    limit(cfg)

    def wake(conf, reason):
        woken, why = SW.wake_unwatched(conf, WHO, reason)
        return {"woken": woken, "why": why}

    tick(cfg, 300, wake)
    assert herdr.calls[-1] == ["pane", "run", "w1:p1", UNWATCHED]


# ---- the unacked wake stays ------------------------------------------------------------------

@pytest.mark.parametrize("how", ["held", "filtered"])
def test_later_polls_keep_the_first_unacked_wake(cfg, how):
    ids = []
    kwargs = {} if how == "held" else {"quiet": False,
                                       "accept": lambda ev: ev["type"] != "admitted"}
    register(cfg)
    _, lines = follow(cfg, [lambda: ids.extend((park(cfg), admit(cfg), park(cfg))),
                            lambda: None], **kwargs)
    first, _, second = ids
    assert [x["id"] for x in lines] == [first, second]
    assert E.cursor_get(cfg, WHO) < first
    assert E.cursor_pending(cfg, WHO) == second
    limit(cfg)
    wake = Wake()
    with E.reader_lock(cfg, WHO):
        tick(cfg, 300, wake)
    assert wake.calls == ["unread"]


def test_an_ack_during_a_poll_does_not_move_the_cursor_back(cfg):
    ids, seen = [], []

    def accept(ev):
        if ev["type"] != "admitted":
            return True
        seen.append(ev["id"])
        if len(seen) == 2:                      # the second poll, after it read the cursor
            E.commit_ack(cfg, WHO, ids[2])
        return False

    follow(cfg, [lambda: ids.extend((park(cfg), admit(cfg), park(cfg))), lambda: None],
           accept=accept)
    assert len(seen) == 2 and E.cursor_get(cfg, WHO) == ids[2]


def test_a_held_event_after_the_ack_is_committed(cfg):
    ids = []
    follow(cfg, [lambda: ids.append(park(cfg)),
                 lambda: E.commit_ack(cfg, WHO, ids[0]),
                 lambda: ids.append(admit(cfg))])
    assert E.cursor_get(cfg, WHO) == ids[1]


# ---- the restart -----------------------------------------------------------------------------

def changed(monkeypatch, change=CHANGE):
    monkeypatch.setattr(CW.Watcher, "poll", lambda self, now: change)


def test_a_safe_change_restarts_and_neither_prints_nor_holds_again(cfg, monkeypatch):
    ids = []
    follow(cfg)                                                 # the reader starts at the end
    ids.extend((admit(cfg), park(cfg), admit(cfg)))
    changed(monkeypatch)
    result, lines = follow(cfg, preflight=lambda reader: reader == WHO)
    assert isinstance(result, E.Restart)
    assert [x["type"] for x in lines] == ["parked"]      # SPEC-0902: no skill changed, no line
    assert result.printed_through == ids[1]
    assert [r["type"] for r in QT._read_deliveries(cfg, WHO)].count("code_reloaded") == 1
    assert E.reader_holder(cfg, WHO) is not None                # still held after the return

    during = park(cfg)                                          # appended during the restart
    monkeypatch.setenv(E.RESUME_ENV, result.resume_value(WHO))
    changed(monkeypatch, None)
    _, again = follow(cfg, [lambda: None])
    assert [x["id"] for x in again] == [during] and E.RESUME_ENV not in os.environ
    held = [r for r in QT._read_deliveries(cfg, WHO) if r.get("action") == "hold"]
    # one per held event, and one for the silent reload (SPEC-0902)
    assert sorted(r["type"] for r in held) == ["admitted", "admitted", "code_reloaded"]
    assert QT.Digest.load(cfg, WHO).pending["held"] == {"admitted": 2}
    assert E.reader_holder(cfg, WHO) is None


def test_a_restart_with_a_zero_cursor_keeps_the_digest(cfg, monkeypatch):
    follow(cfg)
    park(cfg)
    changed(monkeypatch)
    result, _ = follow(cfg, preflight=lambda reader: True)
    digest = QT.Digest.load(cfg, WHO)
    digest.last_printed_last_id = 1                             # it has printed a digest
    digest.save()
    assert E.cursor_get(cfg, WHO) == 0                          # the wake is not acked
    monkeypatch.setenv(E.RESUME_ENV, result.resume_value(WHO))
    changed(monkeypatch, None)
    follow(cfg)
    assert QT.Digest.load(cfg, WHO).last_printed_last_id == 1   # not reset as for a replay


@pytest.mark.parametrize("change, preflight", [
    ({**CHANGE, "diff_failed": True, "paths": []}, lambda r: True),
    ({**CHANGE, "paths": ["pyproject.toml"]}, lambda r: True),
    (CHANGE, lambda r: False),
    (CHANGE, lambda r: 1 / 0),
    (CHANGE, None),
])
def test_an_unsafe_change_ends_the_follower(cfg, monkeypatch, change, preflight):
    changed(monkeypatch, change)
    result, lines = follow(cfg, preflight=preflight)
    assert not isinstance(result, E.Restart)
    assert [x["type"] for x in lines] == ["code_changed"]
    assert E.reader_holder(cfg, WHO) is None


@pytest.mark.parametrize("skills, expected", [
    (["nw-conduct"], ["code_reloaded", "code_changed"]),
    ([], ["code_changed"])])                    # SPEC-0902: a silent reload still says it failed
def test_a_failing_execv_says_code_changed_and_exits_0(cfg, monkeypatch, skills, expected):
    seen, at_exec = [], []

    def execv(path, argv):
        seen.append(os.environ[E.RESUME_ENV])
        fd = int(seen[-1].rsplit(":", 2)[1])
        lock = os.stat(E.cursors_dir(cfg) / f"{WHO}.lock")
        at_exec.append((os.get_inheritable(fd), os.path.samestat(os.fstat(fd), lock),
                        E.reader_holder(cfg, WHO)))
        raise OSError("no")

    monkeypatch.setattr(CCD.os, "execv", execv)
    monkeypatch.setattr(CCD, "_preflight", lambda reader: True)
    changed(monkeypatch, {**CHANGE, "skills_changed": skills})
    group = click.Group()
    CCD.attach(group)
    res = CliRunner().invoke(group, ["events", "--follow", "--for", WHO], obj=cfg)
    assert res.exit_code == 0, res.output
    types = [json.loads(x)["type"] for x in res.output.splitlines() if x.startswith("{")]
    assert types == expected
    assert seen[0].startswith(f"{WHO}:") and E.RESUME_ENV not in os.environ
    assert at_exec == [(True, True, PID)]       # inherited, the reader's lock file, still locked


@pytest.mark.parametrize("outcome, safe", [
    (0, True), (2, False), (subprocess.TimeoutExpired("nw", 60), False), (OSError(), False)])
def test_the_preflight_is_the_check_restart_command(monkeypatch, outcome, safe):
    seen = []

    def run(argv, **kwargs):
        seen.append((argv[3:], kwargs["timeout"]))
        if isinstance(outcome, Exception):
            raise outcome
        return subprocess.CompletedProcess(argv, outcome)

    monkeypatch.setattr(CCD.subprocess, "run", run)
    monkeypatch.setattr(CCD.sys, "argv", ["nw", "--verbose", "queue", "events", "--follow"])
    assert CCD._preflight(WHO) is safe
    assert seen == [(["nightwright", "--verbose", "queue", "events", "--check-restart"], 60)]


def test_reader_lock_adopts_only_the_readers_descriptor(cfg, tmp_path):
    with E.reader_lock(cfg, WHO) as first:
        first.keep = True
    assert E.reader_holder(cfg, WHO) is not None
    with E.reader_lock(cfg, WHO, adopt=first.fd) as second:
        assert second.fd == first.fd
        with pytest.raises(ValueError):
            with E.reader_lock(cfg, WHO):
                pass
    assert E.reader_holder(cfg, WHO) is None

    other = os.open(tmp_path / "other", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        with E.reader_lock(cfg, WHO, adopt=other) as lock:
            assert lock.fd != other
        os.fstat(other)                                         # left open
    finally:
        os.close(other)


@pytest.mark.parametrize("value", ["", "steward:Demo:7:3", "conductor:x:3", "conductor"])
def test_a_resume_value_of_another_reader_or_garbled_is_ignored(value):
    assert E._resumed(value, WHO) == (None, 0)


def test_the_skill_says_to_arm_again_during_a_limit():
    text = " ".join((ROOT / "skills" / "nw-conduct" / "SKILL.md").read_text().split())
    assert text.count("When the watch ends, arm it again in the same turn, before anything else, "
                      "also during a usage limit and also while waiting for the user. Start no "
                      "second conductor.") == 2
    assert "| `code_reloaded` | `code_reloaded` |" in text
