"""SPEC-0713: the low-space check sees the user's quota, and names the largest temp entries."""
import contextlib
import json
import os
import signal
import subprocess
from types import SimpleNamespace

import pytest
from waits import until

from nightwright.agentic import conductor_cost as CC
from nightwright.agentic import events as E
from nightwright.agentic import store as S
from nightwright.agentic import tmp_space as TS

pytestmark = pytest.mark.fast

_LARGEST, _QUOTA_BLOCK = TS.largest, TS._quota_block        # conftest replaces both
MB = 1024 * 1024


def _cfg(tmp_path):
    return {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "config"),
            "agentic": {"lease_ttl_s": 120}, "outbox_targets": {}, "specs_dir": str(tmp_path)}


def _block(monkeypatch, *, hard=0, soft=0, used=0, ihard=0, isoft=0, inodes=0):
    raw = TS._DQBLK.pack(hard, soft, used, ihard, isoft, inodes, 0, 0, 63).ljust(128, b"\0")
    monkeypatch.setattr(TS, "_quota_block", lambda path: raw)


@pytest.fixture
def roomy(tmp_path, monkeypatch):
    """$TMPDIR on the data dir's filesystem, which itself has 10 GB and 90% of its inodes free."""
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setattr(os, "statvfs", lambda p: SimpleNamespace(
        f_bavail=10_000 * 1024, f_frsize=1024, f_files=1_000_000, f_ffree=900_000))
    return _cfg(tmp_path)


# ---- the quota ------------------------------------------------------------------------------

def test_quota_uses_the_smaller_limit_and_never_goes_negative(monkeypatch):
    _block(monkeypatch, hard=2048, soft=1024, used=MB // 2, ihard=100, inodes=40)
    assert TS.user_quota("/x") == {"limit_mb": 1.0, "free_mb": 0.5,
                                   "limit_inodes": 100, "free_inodes": 60}
    _block(monkeypatch, soft=1024, used=5 * MB, isoft=10, inodes=99)
    assert TS.user_quota("/x") == {"limit_mb": 1.0, "free_mb": 0.0,
                                   "limit_inodes": 10, "free_inodes": 0}


def test_no_limit_or_an_error_is_no_quota(monkeypatch):
    _block(monkeypatch, used=5 * MB, inodes=7)
    assert TS.user_quota("/x") == {}
    monkeypatch.setattr(TS, "_quota_block", lambda path: b"short")
    assert TS.user_quota("/x") == {}
    monkeypatch.setattr(TS, "_quota_block", _QUOTA_BLOCK)
    assert TS.user_quota("/no/such/dir") == {}
    monkeypatch.setattr(TS.os, "geteuid", lambda: 0)
    assert _QUOTA_BLOCK("/") is None


def test_the_real_call_does_not_raise(monkeypatch, tmp_path):
    monkeypatch.setattr(TS, "_quota_block", _QUOTA_BLOCK)
    q = TS.user_quota(tmp_path)
    assert q == {} or all(v >= 0 for v in q.values())


def test_pressure_when_the_quota_is_nearly_used_up(roomy, monkeypatch):
    assert E.temp_pressure(roomy) is None
    _block(monkeypatch, hard=6284 * 1024, used=6184 * MB)
    p = E.temp_pressure(roomy)
    assert (p["free_mb"], p["quota_free_mb"], p["quota_limit_mb"]) == (100, 100, 6284)
    E.append(roomy, "temp_pressure", data={**p, "largest": [], "largest_partial": True})
    _block(monkeypatch, hard=6284 * 1024, used=1000 * MB)
    assert E.temp_pressure(roomy) is None


def test_pressure_from_the_inode_quota(roomy, monkeypatch):
    _block(monkeypatch, ihard=1000, inodes=950)
    p = E.temp_pressure(roomy)
    assert p["free_inodes"] == 50 and p["free_inodes_pct"] == 5.0 and "quota_free_mb" not in p
    _block(monkeypatch, ihard=1000, inodes=100)
    assert E.temp_pressure(roomy) is None


def test_a_quota_with_room_does_not_hide_a_full_filesystem(roomy, monkeypatch):
    _block(monkeypatch, hard=6284 * 1024, used=0)
    monkeypatch.setattr(os, "statvfs", lambda p: SimpleNamespace(
        f_bavail=100 * 1024, f_frsize=1024, f_files=0, f_ffree=0))
    assert E.temp_pressure(roomy)["free_mb"] == 100


# ---- the largest entries --------------------------------------------------------------------

def _fill(path, mb):
    path.mkdir(parents=True, exist_ok=True)
    (path / "f").write_bytes(os.urandom(mb * MB))


@pytest.fixture
def shared(tmp_path):
    root = tmp_path / "shared"
    root.mkdir()
    return root


def _stream(cfg, cid, run, text, age=0):
    f = S.campaigns_dir(cfg) / cid / "runs" / run / "stream.jsonl"
    f.parent.mkdir(parents=True)
    f.write_text(json.dumps({"command": text}) + "\n")
    t = f.stat().st_mtime - age
    os.utime(f, (t, t))


def test_largest_names_owners_and_deletes_nothing(tmp_path, shared):
    cfg, cid = _cfg(tmp_path), "SPEC-0521-20261226-aaaa"
    claude = shared / f"claude-{os.getuid()}"
    _fill(shared / "s0521", 6)
    _fill(claude / "-home-u-proj", 5)
    _fill(claude / f"-home-u-wt-{cid}", 4)
    _fill(claude / "s" / "123", 3)
    _fill(shared / "s05", 2)                        # a prefix of a named path is not named
    _fill(shared / "tiny", 1)
    _stream(cfg, cid, "001-implementer", f"mkdir {shared}/s0521", age=100)
    _stream(cfg, cid, "002-implementer", f"ls {shared}/s0521/f")
    before = sorted(map(str, shared.rglob("*")))
    assert _LARGEST(cfg, shared) == {"largest": [
        {"path": str(shared / "s0521"), "mb": 6, "owner": "queue", "run": f"{cid}/002-implementer",
         "who": f"queue: {cid}/002-implementer"},
        {"path": str(claude / "-home-u-proj"), "mb": 5, "owner": "session",
         "who": "owner not known"},
        {"path": str(claude / f"-home-u-wt-{cid}"), "mb": 4, "owner": "queue",
         "who": f"queue: {cid}"},
        {"path": str(claude / "s" / "123"), "mb": 3, "owner": "session",
         "who": "owner not known"},
        {"path": str(shared / "s05"), "mb": 2, "owner": "unknown", "who": "owner not known"}]}
    assert sorted(map(str, shared.rglob("*"))) == before


@contextlib.contextmanager
def _process(argv, **kw):
    p = subprocess.Popen(argv, start_new_session=True, **kw)
    try:
        yield p
    finally:
        os.killpg(p.pid, signal.SIGKILL)
        p.wait()


def _wait_held(folder):
    until(lambda: TS.folder_users([str(folder)], skip={os.getpid()})[0][str(folder)])


def _who(cfg, root):
    return {os.path.basename(r["path"]): r["who"] for r in _LARGEST(cfg, root)["largest"]}


def test_who_names_the_session_of_a_live_process(tmp_path, shared):
    """SPEC-0887: by `TMPDIR` or `CLAUDE_CODE_TMPDIR`, by working directory and by an open
    file."""
    work = tmp_path / "elsewhere"
    for d in (work, shared / "byenv" / "in", shared / "bycwd", shared / "unused",
              shared / "byfile", shared / "byclaude"):
        d.mkdir(parents=True)
    env = {**os.environ, "TMPDIR": str(shared / "byenv" / "in")}
    claude = {**os.environ, "CLAUDE_CODE_TMPDIR": str(shared / "byclaude")}
    with _process(["sleep", "60"], cwd=work, env=env), \
            _process(["sleep", "60"], cwd=work, env=claude), \
            open(shared / "byfile" / "log", "w") as log, \
            _process(["sleep", "60"], cwd=work, stdout=log), \
            _process(["sleep", "60"], cwd=shared / "bycwd"):
        for name in ("byenv", "byclaude", "byfile", "bycwd"):
            _wait_held(shared / name)
        assert _who(_cfg(tmp_path), shared) == {
            "byenv": "session in elsewhere", "bycwd": "session in bycwd",
            "byclaude": "session in elsewhere", "byfile": "session in elsewhere",
            "unused": "owner not known"}


@pytest.mark.parametrize("reader,words", [("conductor", "conductor"),
                                          ("steward:Meta-Tools", "helper of Meta-Tools")])
def test_who_names_the_conductor_and_a_helper(tmp_path, shared, reader, words):
    """The holder is a sibling of the follower: both are children of the session process."""
    cfg = _cfg(tmp_path)
    held = shared / "held"
    held.mkdir()
    script = f"sleep 60 & cd {shared}/held && sleep 60 & wait"
    with _process(["sh", "-c", script], cwd=tmp_path) as session:
        _wait_held(held)
        CC.record_session(cfg, reader, env={"CLAUDE_PID": str(session.pid)}, session_id="s1",
                          extra={"claude_start_ticks": CC._start_ticks(session.pid)})
        assert _who(cfg, shared) == {"held": words}
    assert _who(cfg, shared) == {"held": "owner not known"}     # the session is gone


@pytest.mark.parametrize("argv,service", [
    (["/usr/bin/nw", "queue", "run"], True), (["python", "/v/bin/nw", "queue", "dashboard"], True),
    (["python", "-m", "nightwright", "queue", "run"], True), (["nw", "queue", "list"], False),
    (["vim", "dashboard"], False), ([], False)])
def test_the_runner_and_dashboard_are_not_users(tmp_path, monkeypatch, argv, service):
    (tmp_path / "7").mkdir()
    (tmp_path / "7" / "cmdline").write_bytes("\0".join(argv).encode())
    (tmp_path / "7" / "cwd").symlink_to(tmp_path / "held")
    monkeypatch.setattr(TS, "PROC", str(tmp_path))
    held = str(tmp_path / "held")
    assert bool(TS.folder_users([held])[0][held]) is not service
    assert TS.folder_users([held], skip={7})[0][held] == []


def test_who_gives_the_data_folder_to_the_queue(tmp_path):
    cfg = _cfg(tmp_path)
    (S.agentic_dir(cfg) / "spec-reviews").mkdir(parents=True)
    assert _who(cfg, S.agentic_dir(cfg)) == {"spec-reviews": "queue"}


def test_largest_follows_no_links(tmp_path, shared):
    _fill(tmp_path / "outside", 3)
    (shared / "link").symlink_to(tmp_path / "outside")
    assert _LARGEST(_cfg(tmp_path), shared)["largest"][0]["mb"] == 0


def test_largest_stops_when_time_is_up_and_never_raises(tmp_path, shared, monkeypatch):
    _fill(shared / "a", 1)
    monkeypatch.setattr(TS, "SCAN_S", 0.0)
    assert _LARGEST(_cfg(tmp_path), shared)["largest_partial"] is True
    assert _LARGEST(_cfg(tmp_path), shared / "gone") == {}


def test_a_new_event_carries_the_largest_entries_once(roomy, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(TS, "largest", lambda cfg, path: calls.append(path) or {
        "largest": [{"path": "/t/x", "mb": 9, "owner": "unknown"}]})
    _block(monkeypatch, hard=1024, used=MB)
    (ev,) = [e for e in E.sync(roomy) if e["type"] == "temp_pressure"]
    assert ev["data"]["largest"][0]["path"] == "/t/x" and calls == [str(tmp_path)]
    assert not [e for e in E.sync(roomy) if e["type"] == "temp_pressure"] and len(calls) == 1


def test_real_quota_agrees_with_the_quota_program(monkeypatch):
    """Only where the program and a limit on /tmp exist; reads, never writes."""
    monkeypatch.setattr(TS, "_quota_block", _QUOTA_BLOCK)
    q = TS.user_quota("/tmp")
    try:
        text = subprocess.run(["quota", "-w"], capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.SubprocessError):
        pytest.skip("no quota program")
    if "limit_mb" not in q:
        pytest.skip("no space limit on /tmp")
    assert str(round(q["limit_mb"] * 1024)) in text
