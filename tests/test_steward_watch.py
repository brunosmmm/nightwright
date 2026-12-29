"""SPEC-0792: a steward that stops watching its mailbox is woken, and shown if that fails."""
import contextlib
import datetime as dt
import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from nightwright.agentic import cli_mailbox as CM
from nightwright.agentic import conductor_cost as CC
from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as E
from nightwright.agentic import mailbox as M
from nightwright.agentic import queue as Q
from nightwright.agentic import steward_wake as SW
from nightwright.agentic import steward_watch as W
from nightwright.agentic import store as S
from nightwright.agentic import usage_limits as UL
from nightwright.agentic.dashboard import inbox as IB

pytestmark = pytest.mark.fast

ADDR = "steward:Demo"
PID = os.getpid()
ROOT = Path(__file__).resolve().parent.parent
T0 = dt.datetime(2026, 12, 27, 2, 0, 0).astimezone()


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    for key in ("HERDR_ENV", "HERDR_PANE_ID", "HERDR_SOCKET_PATH", "CLAUDE_PID",
                "CLAUDE_CODE_SESSION_ID"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / "cfg").mkdir()
    (tmp_path / "cfg" / "mappings.yaml").write_text("{}\n")
    return {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "cfg"),
            "outbox_targets": {"Demo": {"repo_path": str(tmp_path)}}, "project_axis": "bucket",
            "specs_dir": str(tmp_path / "specs"), "escalations": {"notify": "none"},
            "agentic": {}}


def campaign(cfg, cid="DM-0001", state="IMPLEMENTING", project="Demo"):
    S.create_campaign(cfg, {"id": cid, "spec_id": f"SPEC-{cid[-4:]}", "project": project,
                            "kind": "spec", "state": state, "counters": {},
                            "repo": {"root": cfg["data_dir"]}})
    return cid


def set_state(cfg, cid, state):
    st = S.read_state(cfg, cid)
    st["state"] = state
    S.write_state(cfg, cid, st)


def register(cfg, pid=PID, sid="s1", **extra):
    CC.record_session(cfg, ADDR, {}, session_id=sid, extra={"claude_pid": pid, **extra})


class Wake:
    def __init__(self, woken=False, why="the agent in pane w1:p1 is working, not idle",
                 error=None):
        self.woken, self.why, self.error, self.calls = woken, why, error, []

    def __call__(self, cfg, addr):
        self.calls.append(addr)
        if self.error:
            raise self.error
        return {"woken": self.woken, "why": self.why}


def tick(cfg, seconds, wake):
    W.tick(cfg, T0 + dt.timedelta(seconds=seconds), wake=wake)


def run(cfg, until, wake, start=0, step=30):
    """Tick every `step` seconds, as a running runner does."""
    for s in [*range(start, until, step), until]:
        tick(cfg, s, wake)


def records(cfg, status="open"):
    return [r for r in ESC.list_all(cfg, status) if r.get("kind") == W.KIND]


@pytest.fixture
def lapse(cfg):
    campaign(cfg)
    register(cfg)
    return cfg


def follower(cfg):
    return E.reader_lock(cfg, f"mailbox:{ADDR}")


# ---- the lapse and the wake ------------------------------------------------------------------

def test_wake_runs_at_300s_and_not_before(lapse):
    wake = Wake(woken=True)
    run(lapse, 299, wake)
    assert wake.calls == [] and W.load(lapse)[ADDR]["since"] == S.now_iso(T0)
    tick(lapse, 300, wake)
    assert wake.calls == [ADDR]
    assert W.load(lapse)[ADDR]["woken_at"] and "woken:" in W.load(lapse)[ADDR]["why"]


@pytest.mark.parametrize("why", ["followed", "terminal", "unregistered", "dead", "reused",
                                 "off"])
def test_no_lapse_is_recorded(cfg, why):
    campaign(cfg, state="MERGED" if why == "terminal" else "IMPLEMENTING")
    if why == "dead":
        register(cfg, pid=2 ** 22 + 7)
    elif why == "reused":
        register(cfg, claude_start_ticks=CC._start_ticks(PID) + 1)
    elif why != "unregistered":
        register(cfg)
    if why == "off":
        cfg["agentic"] = {"events": {"steward_unfollowed_s": 0}}
    wake = Wake()
    with follower(cfg) if why == "followed" else contextlib.nullcontext():
        run(cfg, 1000, wake)
    assert wake.calls == [] and records(cfg) == [] and W.load(cfg) == {}


def test_rows_with_matching_or_no_start_ticks_are_alive(cfg):
    assert CC.session_alive({"claude_pid": PID})
    assert CC.session_alive({"claude_pid": PID, "claude_start_ticks": CC._start_ticks(PID)})
    for pid in (None, True, 0, -1, 2 ** 80, "12"):
        assert not CC.session_alive({"claude_pid": pid})


def test_campaign_without_a_project_counts_for_the_internal_one(cfg):
    campaign(cfg, project=None)
    addr = f"steward:{Q.INTERNAL_PROJECT}"
    CC.record_session(cfg, addr, {}, session_id="s", extra={"claude_pid": PID})
    wake = Wake(woken=True)
    run(cfg, 300, wake)
    assert wake.calls == [addr]


def test_follow_records_the_start_ticks(cfg, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "s9")
    monkeypatch.setenv("CLAUDE_PID", str(PID))
    M.follow(cfg, ADDR, stop=lambda: True, poll_s=0, code_root=None, out=io.StringIO())
    row, = CC.sessions(cfg, ADDR)
    assert row["claude_pid"] == PID and row["claude_start_ticks"] == CC._start_ticks(PID)


def test_failed_wake_retries_after_60s_and_success_is_final(lapse):
    wake = Wake()
    run(lapse, 300, wake)
    tick(lapse, 359, wake)
    assert len(wake.calls) == 1
    tick(lapse, 360, wake)
    assert len(wake.calls) == 2
    wake.woken = True
    run(lapse, 2000, wake, start=390)
    assert len(wake.calls) == 3


def test_a_new_episode_wakes_again(lapse):
    wake = Wake(woken=True)
    run(lapse, 300, wake)
    with follower(lapse):
        tick(lapse, 330, wake)
    assert W.load(lapse) == {}
    run(lapse, 660, wake, start=360)
    assert len(wake.calls) == 2


def test_a_gap_in_ticking_starts_the_episode_again(lapse):
    wake = Wake(woken=True)
    run(lapse, 900, wake)
    old, = records(lapse)
    tick(lapse, 5000, wake)
    entry = W.load(lapse)[ADDR]
    assert entry["since"] == S.now_iso(T0 + dt.timedelta(seconds=5000))
    assert entry["woken_at"] is None and entry["tried_at"] is None
    assert entry["escalation_id"] == old["id"] and len(wake.calls) == 1
    run(lapse, 6000, wake, start=5030)
    assert len(wake.calls) == 2
    assert [r["id"] for r in records(lapse)] == [old["id"]]


@pytest.mark.parametrize("closed", ["answered", "withdrawn"])
def test_a_gap_in_ticking_files_nothing_after_the_record_was_closed(lapse, closed):
    wake = Wake(woken=True)
    run(lapse, 900, wake)
    rec, = records(lapse)
    if closed == "answered":
        ESC._mutate(lapse, rec["id"], lambda r: r.update(status="answered"))
    else:
        ESC.withdraw(lapse, rec["id"], "seen", "human")
    tick(lapse, 5000, wake)
    run(lapse, 6000, wake, start=5030)
    assert [r["id"] for r in records(lapse, None)] == [rec["id"]]
    assert W.load(lapse)[ADDR]["escalation_id"] == rec["id"]
    with follower(lapse):                                   # seen to end: forgotten
        tick(lapse, 6030, wake)
    run(lapse, 6960, wake, start=6060)
    assert len(records(lapse, None)) == 2


@pytest.mark.parametrize("delay", [1, 45])
def test_a_delay_shorter_than_the_tick_interval_still_wakes_and_files(lapse, delay):
    lapse["agentic"] = {"events": {"steward_unfollowed_s": delay,
                                   "steward_unfollowed_item_s": 120}}
    wake = Wake(woken=True)
    run(lapse, 120, wake, step=50)
    assert wake.calls == [ADDR] and len(records(lapse)) == 1
    assert W.load(lapse)[ADDR]["since"] == S.now_iso(T0)


def test_an_older_dead_row_does_not_hide_a_live_session(cfg):
    campaign(cfg)
    register(cfg, pid=2 ** 22 + 7, sid="old")
    register(cfg, sid="new")
    wake = Wake(woken=True)
    run(cfg, 300, wake)
    assert wake.calls == [ADDR]


def test_each_project_gets_its_own_record(lapse):
    lapse["outbox_targets"]["Other"] = {"repo_path": lapse["data_dir"]}
    campaign(lapse, "OT-0002", project="Other")
    CC.record_session(lapse, "steward:Other", {}, session_id="o", extra={"claude_pid": PID})
    run(lapse, 2000, Wake(woken=True))
    assert sorted(r["project"] for r in records(lapse, None)) == ["Demo", "Other"]
    with follower(lapse):
        tick(lapse, 2030, Wake())
    assert [r["project"] for r in records(lapse)] == ["Other"]


def test_a_failing_wake_runner_is_journaled_and_the_item_still_files(lapse, monkeypatch):
    seen = []
    monkeypatch.setattr(Q, "journal", lambda cfg, event, **kw: seen.append((event, kw)))
    wake = Wake(error=subprocess.TimeoutExpired("nw", 30))
    run(lapse, 900, wake)
    assert [e for e, _ in seen if e == "steward_watch_failed"]
    assert "TimeoutExpired" in seen[0][1]["error"]
    rec, = records(lapse)
    assert "not woken: TimeoutExpired" in rec["question"]


def test_one_project_failing_does_not_stop_the_others(lapse, monkeypatch):
    lapse["outbox_targets"]["Other"] = {"repo_path": lapse["data_dir"]}
    campaign(lapse, "OT-0002", project="Other")
    CC.record_session(lapse, "steward:Other", {}, session_id="o", extra={"claude_pid": PID})
    real = E.reader_holder
    monkeypatch.setattr(E, "reader_holder", lambda cfg, reader: (_ for _ in ()).throw(
        OSError("boom")) if reader == f"mailbox:{ADDR}" else real(cfg, reader))
    wake = Wake(woken=True)
    run(lapse, 300, wake)
    assert wake.calls == ["steward:Other"]


def test_a_failing_scan_is_journaled_and_retried(lapse, monkeypatch):
    seen = []
    monkeypatch.setattr(Q, "journal", lambda cfg, event, **kw: seen.append((event, kw["what"])))
    wake = Wake(woken=True)
    with monkeypatch.context() as m:
        m.setattr(ESC, "list_all", lambda *a: (_ for _ in ()).throw(OSError("disk")))
        tick(lapse, 0, wake)                                    # does not raise
    assert seen == [("steward_watch_failed", "scan")]
    run(lapse, 300, wake)
    assert wake.calls == [ADDR]


def test_a_record_closed_meanwhile_still_ends_the_episode(lapse, monkeypatch):
    run(lapse, 900, Wake())
    monkeypatch.setattr(ESC, "withdraw", lambda *a: (_ for _ in ()).throw(ValueError("closed")))
    with follower(lapse):
        tick(lapse, 930, Wake())
    assert W.load(lapse) == {}


def test_unreadable_state_file_does_not_stop_the_watch(lapse):
    path = W.state_path(lapse)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json")
    wake = Wake(woken=True)
    run(lapse, 300, wake)
    assert wake.calls == [ADDR]


def test_default_wake_runner_runs_the_hidden_command(cfg, monkeypatch):
    seen = {}

    def fake(argv, **kw):
        seen.update(argv=argv, **kw)
        return subprocess.CompletedProcess(argv, 0, '{"woken": true, "why": "typed"}', "")

    monkeypatch.setattr(W.subprocess, "run", fake)
    assert W._run_wake(cfg, ADDR) == {"woken": True, "why": "typed"}
    assert seen["argv"] == [sys.executable, "-P", "-m", "nightwright", "mailbox", "wake", "--to",
                            ADDR, "--json"]
    assert seen["timeout"] == 30
    monkeypatch.setattr(W.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(
        argv, 1, "", "Error: nope\n"))
    with pytest.raises(RuntimeError, match="nope"):
        W._run_wake(cfg, ADDR)


def test_the_runner_tick_runs_the_watch(cfg, monkeypatch):
    seen = []
    monkeypatch.setattr(W, "tick", lambda conf: seen.append(conf))
    Q.tick(cfg, admit=False)
    assert seen == [cfg]


# ---- the dashboard item ----------------------------------------------------------------------

def test_item_at_900s_with_its_text_and_options(lapse):
    campaign(lapse, "DM-0002", state="PARKED")
    wake = Wake()
    run(lapse, 899, wake)
    assert records(lapse) == []
    tick(lapse, 900, wake)
    rec, = records(lapse)
    assert rec["project"] == "Demo" and not rec.get("campaign") and not rec.get("campaigns")
    assert rec["topic"] == "scope" and ESC.human_only(rec) and not ESC.eligible(rec)
    assert rec["by"] == "conductor" and rec["recommendation"] is None
    assert [o["label"] for o in rec["options"]] == list(W.OPTIONS) == [
        "I will get the steward watching again",
        "leave it until the mailbox is followed again"]
    for part in ("for 15 min", "- DM-0001: IMPLEMENTING", "- DM-0002: PARKED",
                 "Last wake: not woken: the agent in pane w1:p1 is working, not idle",
                 "/nw-steward"):
        assert part in rec["question"]
    run(lapse, 3000, wake, start=930)
    assert [r["id"] for r in records(lapse, None)] == [rec["id"]]


def test_item_shows_under_needs_you_and_hides_no_park_card(lapse):
    st = S.read_state(lapse, "DM-0001")
    Q._park(lapse, st, "implementer_blocked", "stuck", "IMPLEMENTING")
    rows = [{"campaign": "DM-0001", "park": {"reason": "implementer_blocked"}}]
    run(lapse, 900, Wake())
    rec, = records(lapse)
    doc = IB.build_inbox(lapse, rows)
    assert [e["id"] for e in doc["escalations"]] == [rec["id"]]
    assert [p["campaign"] for p in doc["parks"]] == ["DM-0001"]


@pytest.mark.parametrize("item_s,expected_at", [(0, None), (10, 300), (1200, 1200)])
def test_item_delay_settings(lapse, item_s, expected_at):
    lapse["agentic"] = {"events": {"steward_unfollowed_item_s": item_s}}
    wake = Wake(woken=True)
    run(lapse, (expected_at or 3000) - 1, wake)
    assert records(lapse) == []
    tick(lapse, expected_at or 3000, wake)
    assert len(records(lapse)) == (1 if expected_at else 0)


@pytest.mark.parametrize("end,reason", [
    ("followed", "the mailbox is followed again"),
    ("gone", "no steward session of Demo is alive"),
    ("done", "no campaign of Demo is open or parked"),
    ("off", "the steward watch is off")])
@pytest.mark.parametrize("state_lost", [False, True])
def test_record_is_withdrawn_when_the_lapse_ends(lapse, monkeypatch, end, reason, state_lost):
    run(lapse, 900, Wake())
    rec, = records(lapse)
    if state_lost:
        W.state_path(lapse).unlink()
    if end == "gone":
        monkeypatch.setattr(CC, "session_alive", lambda row: False)
    elif end == "done":
        set_state(lapse, "DM-0001", "MERGED")
    elif end == "off":
        lapse["agentic"] = {"events": {"steward_unfollowed_s": 0}}
    with follower(lapse) if end == "followed" else contextlib.nullcontext():
        tick(lapse, 930, Wake())
    got = ESC.read(lapse, rec["id"])
    assert got["status"] == "withdrawn" and reason in got["withdrawn"]["reason"]
    assert got["withdrawn"]["by"] == "tick" and W.load(lapse) == {}


@pytest.mark.parametrize("closed", ["answered", "withdrawn"])
def test_no_second_record_in_an_episode_but_one_in_the_next(lapse, closed):
    wake = Wake(woken=True)
    run(lapse, 900, wake)
    rec, = records(lapse)
    if closed == "answered":
        ESC._mutate(lapse, rec["id"], lambda r: r.update(status="answered"))
    else:
        ESC.withdraw(lapse, rec["id"], "seen", "human")
    run(lapse, 3000, wake, start=930)
    assert len(records(lapse, None)) == 1
    with follower(lapse):
        tick(lapse, 3030, wake)
    run(lapse, 3960, wake, start=3060)
    assert len(records(lapse, None)) == 2 and len(records(lapse)) == 1


def test_a_lost_state_file_adopts_the_open_record(lapse):
    run(lapse, 900, Wake())
    rec, = records(lapse)
    W.state_path(lapse).unlink()
    run(lapse, 3000, Wake(), start=930)
    assert [r["id"] for r in records(lapse, None)] == [rec["id"]]
    assert W.load(lapse)[ADDR]["escalation_id"] == rec["id"]


def test_the_watch_changes_no_campaign(lapse):
    st = S.read_state(lapse, "DM-0001")
    Q._park(lapse, st, "implementer_blocked", "stuck", "IMPLEMENTING")
    before = S.read_state(lapse, "DM-0001")
    run(lapse, 900, Wake())
    with follower(lapse):
        tick(lapse, 930, Wake())
    assert S.read_state(lapse, "DM-0001") == before


def test_importing_the_watch_loads_no_herdr_module():
    code = ("import sys, nightwright.agentic.steward_watch;"
            "print([m for m in sys.modules if m.startswith('nightwright.agentic.herdr') "
            "or m == 'nightwright.agentic.steward_wake'])")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         check=True, timeout=120).stdout.strip()
    assert out == "[]"


# ---- `nw mailbox wake` -----------------------------------------------------------------------

LINE = ("nw: nobody is following steward:Demo while campaigns are open or parked. Arm the mailbox "
        "follower (/nw-steward) and keep it armed.")


class Herdr:
    """A fake herdr client that keeps the environment it was built with."""
    status, front, made = "idle", [PID], []

    def __init__(self, env=None, **kw):
        self.env, self.calls = env, []
        Herdr.made.append(self)

    def call_json(self, args):
        self.calls.append(args)
        if args[:2] == ["pane", "get"]:
            return {"pane": {"agent_status": self.status}}
        return {"process_info": {"foreground_processes": [{"pid": p} for p in self.front]}}

    def call(self, args):
        self.calls.append(args)
        return True


@pytest.fixture
def herdr(cfg, monkeypatch, tmp_path):
    exe = tmp_path / "bin" / "herdr"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    monkeypatch.setattr(Herdr, "made", [])
    monkeypatch.setattr(SW.H, "Client", Herdr)

    def follow():
        with monkeypatch.context() as m:
            for key, value in (("HERDR_ENV", "1"), ("HERDR_PANE_ID", "w1:p1"),
                               ("HERDR_SOCKET_PATH", "/run/herdr.sock"),
                               ("PATH", str(exe.parent)), ("CLAUDE_CODE_SESSION_ID", "s1"),
                               ("CLAUDE_PID", str(PID))):
                m.setenv(key, value)
            M.follow(cfg, ADDR, stop=lambda: True, poll_s=0, code_root=None, out=io.StringIO())

    follow()
    monkeypatch.setenv("PATH", "/nonexistent")          # the runner: no herdr environment
    return exe


def wake_cli(cfg):
    res = CliRunner().invoke(CM.mailbox_group, ["wake", "--to", ADDR, "--json"], obj=cfg)
    assert res.exit_code == 0, res.output
    return json.loads(res.output)


def test_wake_command_uses_the_placement_socket_and_binary(cfg, herdr):
    rec = CC.herdr_panes(cfg)[ADDR]
    assert rec["socket_path"] == "/run/herdr.sock" and rec["herdr_bin"] == str(herdr)
    got = wake_cli(cfg)
    assert got["woken"] is True, got
    client, = Herdr.made
    assert client.env["HERDR_ENV"] == "1" and client.env["HERDR_SOCKET_PATH"] == "/run/herdr.sock"
    assert client.env["PATH"].split(os.pathsep) == [str(herdr.parent), "/nonexistent"]
    assert client.calls[-1] == ["pane", "run", "w1:p1", LINE]


@pytest.mark.parametrize("fail,why", [("busy", "is working, not idle"),
                                      ("elsewhere", "is not in pane"),
                                      ("off", "agentic.steward_wake is off")])
def test_wake_command_types_nothing_and_says_why(cfg, herdr, monkeypatch, fail, why):
    if fail == "busy":
        monkeypatch.setattr(Herdr, "status", "working")
    elif fail == "elsewhere":
        monkeypatch.setattr(Herdr, "front", [PID + 1])
    else:
        cfg["agentic"] = {"steward_wake": False}
    got = wake_cli(cfg)
    assert got["woken"] is False and why in got["why"], got
    assert not [c for x in Herdr.made for c in x.calls if c[:2] == ["pane", "run"]]


def test_wake_command_reports_an_older_placement(cfg, herdr):
    path = CC._herdr_panes_path(cfg)
    data = json.loads(path.read_text())
    del data[ADDR]["socket_path"], data[ADDR]["herdr_bin"]
    path.write_text(json.dumps(data))
    got = wake_cli(cfg)
    assert got["woken"] is False, got
    assert "not inside a herdr pane" in got["why"] and "older follower" in got["why"]
    client, = Herdr.made
    assert "HERDR_SOCKET_PATH" not in client.env and client.env["PATH"] == "/nonexistent"


def test_wake_command_is_hidden_and_refuses_an_unknown_address(cfg):
    assert CM.mailbox_group.commands["wake"].hidden
    res = CliRunner().invoke(CM.mailbox_group, ["wake", "--to", "steward:Nope"], obj=cfg)
    assert res.exit_code == 1 and "unknown steward project" in res.output


# ---- the follower on a code change -----------------------------------------------------------

def follow_change(cfg, code_repo, files, preflight):
    out, calls = io.StringIO(), {"n": 0}

    def stop():
        calls["n"] += 1
        if calls["n"] == 1:
            code_repo.commit(files)
        return calls["n"] >= 50

    got = M.follow(cfg, ADDR, out=out, poll_s=0.01, stop=stop, code_root=code_repo.root,
                   code_check_s=0.01, preflight=preflight)
    return got, [json.loads(x) for x in out.getvalue().splitlines()]


def test_safe_change_asks_for_a_restart(cfg, code_repo):
    asked = []
    got, lines = follow_change(cfg, code_repo, {"skills/nw-steward/SKILL.md": "new\n"},
                               lambda addr: asked.append(addr) or True)
    assert isinstance(got, M.Restart) and got == 0 and asked == [ADDR]
    line, = lines
    assert line["type"] == "code_reloaded" and line["id"] is None
    assert line["data"]["skills_changed"] == ["nw-steward"]
    assert E.reader_holder(cfg, f"mailbox:{ADDR}") is None          # the lock is released
    assert not E.events_path(cfg).exists()                          # never an event
    assert "restarted, do not arm another" in E.summary_line(line)


@pytest.mark.parametrize("unsafe", ["pyproject", "preflight", "raises", "diff", "none"])
def test_unsafe_change_exits_with_code_changed(cfg, code_repo, monkeypatch, unsafe):
    files = {"src/nightwright/x.py": "x = 2\n"}
    preflight = lambda addr: True                                   # noqa: E731
    if unsafe == "pyproject":
        files["pyproject.toml"] = "[project]\n"
    elif unsafe == "preflight":
        preflight = lambda addr: False                              # noqa: E731
    elif unsafe == "raises":
        preflight = lambda addr: 1 / 0                              # noqa: E731
    elif unsafe == "diff":
        monkeypatch.setattr(E.CW, "_changed_paths", lambda *a: None)
    else:
        preflight = None
    got, lines = follow_change(cfg, code_repo, files, preflight)
    assert not isinstance(got, M.Restart)
    assert [x["type"] for x in lines] == ["code_changed"]


@pytest.mark.parametrize("code,ok", [(0, True), (1, False), (None, False)])
def test_preflight_runs_mailbox_list_with_the_root_options(monkeypatch, code, ok):
    seen = {}

    def fake(argv, **kw):
        seen.update(argv=argv, **kw)
        if code is None:
            raise subprocess.TimeoutExpired(argv, 60)
        return subprocess.CompletedProcess(argv, code)

    monkeypatch.setattr(CM.sys, "argv", ["nw", "--split", "mailbox", "follow", "--to", ADDR])
    monkeypatch.setattr(CM.subprocess, "run", fake)
    assert CM._preflight(ADDR) is ok
    assert seen["argv"] == [sys.executable, "-P", "-m", "nightwright", "--split", "mailbox",
                            "list", "--to", ADDR, "--json"]
    assert seen["timeout"] == 60 and "env" not in seen


@pytest.mark.parametrize("raises", [False, True])
def test_cli_reexecutes_or_says_code_changed(cfg, monkeypatch, raises):
    change = {"from_sha": "a" * 40, "to_sha": "b" * 40, "paths": [], "skills_changed": []}
    execs = []

    def execv(exe, argv):
        execs.append((exe, argv))
        if raises:
            raise OSError("no exec")

    monkeypatch.setattr(M, "follow", lambda *a, **kw: M.Restart(1, change))
    monkeypatch.setattr(CM.os, "execv", execv)
    monkeypatch.setattr(CM.sys, "argv", ["nw", "mailbox", "follow", "--to", ADDR])
    res = CliRunner().invoke(CM.mailbox_group, ["follow", "--to", ADDR], obj=cfg)
    assert res.exit_code == 0, res.output
    assert execs == [(sys.executable, [sys.executable, "-P", "-m", "nightwright", "mailbox",
                                       "follow", "--to", ADDR])]
    assert [json.loads(x)["type"] for x in res.output.splitlines()] == (
        ["code_changed"] if raises else [])


@pytest.mark.parametrize("args,key,value", [([], "preflight", CM._preflight),
                                            (["--no-code-watch"], "code_root", None)])
def test_cli_follow_passes_the_preflight_unless_the_watch_is_off(cfg, monkeypatch, args, key,
                                                                 value):
    seen = []
    monkeypatch.setattr(M, "follow", lambda *a, **kw: seen.append(kw) or 0)
    res = CliRunner().invoke(CM.mailbox_group, ["follow", "--to", ADDR, *args], obj=cfg)
    assert res.exit_code == 0, res.output
    assert seen[0][key] is value
    assert ("preflight" in seen[0]) is (key == "preflight")


# ---- the skills ------------------------------------------------------------------------------

def test_skills_say_what_the_spec_says():
    steward = " ".join((ROOT / "skills/nw-steward/SKILL.md").read_text().split())
    for said in ("Never stop the mailbox watch, and never leave it ended, while the project has a "
                 "campaign that is open or parked, also when you are waiting for the user. When "
                 "the Monitor ends, arm it again in the same turn",
                 "`code_reloaded` line means the follower restarted itself on new code: do not arm "
                 "another; re-read the skills named in `skills_changed`",
                 "**re-arm the Monitor at once**"):
        assert said in steward
    conduct = " ".join((ROOT / "skills/nw-conduct/SKILL.md").read_text().split())
    assert ("A `steward_unwatched` record (SPEC-0792: a steward session stopped watching its "
            "mailbox) is the human's: do not answer it, and once it is answered record it as "
            "applied with nothing to carry out") in conduct


@pytest.mark.parametrize("covered", [True, False])
def test_the_question_says_out_of_usage_and_the_unread_count(lapse, covered):
    """SPEC-0874."""
    cfg = lapse
    until = T0 + dt.timedelta(hours=3)
    if covered:
        UL._append(cfg, {"id": "a", "backend": "claude", "kind": "weekly", "model": None,
                         "until": until.isoformat(timespec="seconds"), "end": None,
                         "cut_runs": []})
    for text in ("seen", "one", "two"):
        M.send(cfg, to=ADDR, frm="human", text=text)
    E.cursor_set(cfg, f"mailbox:{ADDR}", M.read_inbox(cfg, ADDR)[0]["seq"])
    run(cfg, 900, Wake())
    (rec,) = records(cfg)
    assert "Unread in its mailbox: 2" in rec["question"]
    words = f"steward of Demo is out of usage until {UL.clock_words(until, T0)}"
    assert (words in rec["question"]) is covered
    assert ("out of usage" in rec["question"]) is covered


def test_the_item_is_never_reminded(lapse):
    """SPEC-0874: it alerts once; another question is still reminded."""
    cfg = lapse
    run(cfg, 900, Wake())
    (rec,) = records(cfg)
    other = ESC.apply_escalate(cfg, ESC.plan_escalate(cfg, None, question="q", options=["a"]))
    later = dt.datetime.now().astimezone() + dt.timedelta(days=30)
    assert [r["id"] for r in ESC.remind_due(cfg, later)] == [other["id"]]
    assert ESC.read(cfg, rec["id"]).get("reminded_at") is None
