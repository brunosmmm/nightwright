"""SPEC-0524: the disk sweep removes finished work's leftovers and nothing a live run needs."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
from waits import until

pytestmark = pytest.mark.fast

from nightwright.agentic import disk_clean as DC
from nightwright.agentic import events as E
from nightwright.agentic import gates as G
from nightwright.agentic import remote_jobs as RJ
from nightwright.agentic import runproc as RP
from nightwright.agentic import store
from nightwright.agentic import tmp_space as TS

pytestmark = pytest.mark.fast

DAY = 86400


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    (tmp_path / "temp").mkdir()
    monkeypatch.setenv("TMPDIR", str(tmp_path / "temp"))     # never the host's /tmp
    return {"data_dir": str(tmp_path)}


def _campaign(cfg, cid, state):
    d = store.campaign_dir(cfg, cid)
    (d / "tmp" / "gate-1").mkdir(parents=True)
    (d / "tmp" / "gate-1" / "junk").write_text("x" * 100)
    run = d / "runs" / "001-implementer"
    run.mkdir(parents=True)
    for n in ("stream.jsonl", "run.json", "result.json", "prompt.md"):
        (run / n).write_text("y" * 50)
    (d / "state.json").write_text(json.dumps({"id": cid, "state": state}))
    return d


def _age(p, days):
    t = time.time() - days * DAY
    os.utime(p, (t, t))


def test_terminal_campaign_loses_tmp_and_old_stream_but_keeps_records(cfg):
    d = _campaign(cfg, "C-1", "MERGED")
    _age(d / "runs/001-implementer/stream.jsonl", 20)
    res = DC.sweep(cfg, force=True)
    assert not (d / "tmp").exists()
    assert not (d / "runs/001-implementer/stream.jsonl").exists()
    for n in ("run.json", "result.json", "prompt.md"):
        assert (d / "runs/001-implementer" / n).exists()
    assert (d / "state.json").exists()
    assert res["tmp_dirs"] == 1 and res["streams"] == 1 and res["bytes"] == 150


def test_recent_stream_and_live_campaign_are_untouched(cfg):
    done = _campaign(cfg, "C-2", "ABANDONED")
    live = _campaign(cfg, "C-3", "GATING")
    _age(live / "runs/001-implementer/stream.jsonl", 90)
    DC.sweep(cfg, force=True)
    assert (done / "runs/001-implementer/stream.jsonl").exists()      # younger than run_days
    assert (live / "runs/001-implementer/stream.jsonl").exists()
    assert (live / "tmp/gate-1/junk").exists()


def test_sentinel_logs_keep_newest_and_recent(cfg):
    logs = store.agentic_dir(cfg) / "sentinel" / "P.logs"
    logs.mkdir(parents=True)
    for i in range(1, DC.KEEP_NEWEST_LOGS + 11):
        f = logs / f"{i:03d}-pytest.log"
        f.write_text("z")
        _age(f, 60 - i * 0.1)
    recent = logs / "900-pytest.log"
    recent.write_text("z")
    DC.sweep(cfg, force=True)
    left = sorted(p.name for p in logs.iterdir())
    assert len(left) == DC.KEEP_NEWEST_LOGS
    assert "900-pytest.log" in left and "050-pytest.log" in left
    assert "001-pytest.log" not in left


def test_rate_limited_and_disableable(cfg):
    d = _campaign(cfg, "C-4", "MERGED")
    assert DC.sweep(cfg)["ran"] is True
    d2 = _campaign(cfg, "C-5", "MERGED")
    assert DC.sweep(cfg)["ran"] is False and (d2 / "tmp").exists()      # inside interval_s
    assert DC.sweep(cfg, now=time.time() + 2 * 3600)["ran"] is True and not (d2 / "tmp").exists()
    off = {"data_dir": cfg["data_dir"], "agentic": {"disk_clean": {"enabled": False}}}
    assert DC.sweep(off)["ran"] is False


def test_bad_settings_fall_back():
    s = DC.settings({"agentic": {"disk_clean": {"run_days": "x", "log_days": -1, "enabled": 3}}})
    assert s == DC.DEFAULTS


def test_pytest_keeps_only_failed_tmp_dirs():
    import tomllib
    from pathlib import Path
    ini = tomllib.loads((Path(__file__).parent.parent / "pyproject.toml").read_text())
    opts = ini["tool"]["pytest"]["ini_options"]
    assert opts["tmp_path_retention_policy"] == "failed"
    assert opts["tmp_path_retention_count"] == 1


# ---- what a killed process left (SPEC-0887) -------------------------------------------------

def _dead_pid():
    p = subprocess.Popen(["true"])
    p.wait()
    return p.pid


def _folder(path):
    path.mkdir(parents=True)
    (path / "junk").write_bytes(b"x" * (2 * 1024 * 1024))
    return path


def _put(file, **rec):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(rec))


def _marked(folder, *, pid, started=None, path=None):
    _folder(folder)
    _put(folder / TS.MARKER, schema=TS.MADE_SCHEMA, path=path or os.path.realpath(folder),
         pid=pid, started=started)
    return folder


def _events(cfg):
    path = E.events_path(cfg)
    lines = path.read_text().splitlines() if path.exists() else []
    return [e for e in map(json.loads, lines) if e["type"] == "temp_removed"]


@pytest.fixture
def left(cfg, tmp_path, monkeypatch):
    """A live campaign, spec reviews and a temp folder: `(removed, kept)` by the cleanup."""
    dead, me = _dead_pid(), os.getpid()
    ticks = RP.start_ticks(me)
    removed, kept = {}, {}
    live = _campaign(cfg, "C-1", "IMPLEMENTING")

    def run(name, *, wrapper=dead, child=dead):
        folder = _folder(live / "tmp" / f"run-{name}")
        if wrapper:
            _put(live / "runs" / name / "proc.json", wrapper_pid=wrapper)
        if child:
            _put(live / "runs" / name / "child.json", pid=child,
                 pgid=os.getpgrp() if child == me else child)
        return folder

    removed["run"] = run("007-implementer")
    kept["run of a live wrapper"] = run("008-implementer", wrapper=me)
    kept["run of a live child group"] = run("009-implementer", child=me)
    kept["run without child.json"] = run("010-implementer", child=None)
    kept["run without proc.json"] = run("011-implementer", wrapper=None)
    kept["run that has its run.end"] = run("012-implementer")
    with open(live / "ledger.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": store.now_iso(), "type": "run.end",
                            "run_id": "012-implementer"}) + "\n")
    kept["run a process uses"] = run("013-implementer")

    removed["gate"] = _folder(live / "tmp" / "gate-001")
    _put(live / "tmp" / "gate-001.json", pid=dead, started=1)
    kept["gate of a live owner"] = _folder(live / "tmp" / "gate-002")
    _put(live / "tmp" / "gate-002.json", pid=me, started=ticks)
    kept["gate without an owner record"] = _folder(live / "tmp" / "gate-003")
    closing = _campaign(cfg, "C-2", "CLOSING")
    kept["gate of a live close job"] = _folder(closing / "tmp" / "gate-004")
    _put(closing / "tmp" / "gate-004.json", pid=dead, started=1)
    monkeypatch.setattr(RJ, "live_close", lambda cfg, cid: {} if cid == "C-2" else None)

    reviews = store.agentic_dir(cfg) / "spec-reviews"
    removed["young killed spec review"] = _folder(reviews / "a" / "tmp")
    _put(reviews / "a" / "proc.json", wrapper_pid=dead)
    kept["young spec review without a process record"] = _folder(reviews / "b" / "tmp")
    kept["live spec review"] = _folder(reviews / "c" / "tmp")
    _put(reviews / "c" / "proc.json", wrapper_pid=me)

    temp = tmp_path / "temp"
    removed["marked"] = _marked(temp / "nw-git-dead", pid=dead)
    kept["unmarked nw folder"] = _folder(temp / "nw0672")
    kept["unmarked nw- folder"] = _folder(temp / "nw-other")
    kept["marked, maker lives"] = _marked(temp / "nw-git-live", pid=me, started=ticks)
    kept["marker names another path"] = _marked(temp / "nw-git-copy", pid=dead,
                                                path=str(temp / "nw-git-gone"))
    kept["target of a link"] = _marked(tmp_path / "elsewhere", pid=dead)
    link = temp / "nw-git-link"
    link.symlink_to(kept["target of a link"])
    kept["link"] = link
    kept["marked, a process uses it"] = _marked(temp / "nw-git-used", pid=dead)

    users = [subprocess.Popen(["sleep", "60"], cwd=p) for p in
             (kept["run a process uses"], kept["marked, a process uses it"])]
    until(lambda: all(TS.folder_users([str(kept["marked, a process uses it"])])[0].values()))
    yield removed, kept
    for p in users:
        p.kill()
        p.wait()


def test_leftovers_go_and_everything_else_stays(cfg, left):
    removed, kept = left
    out = DC.leftovers(cfg, reason="low_space")
    assert [k for k, p in removed.items() if p.exists()] == []
    assert [k for k, p in kept.items() if not p.exists()] == []
    assert not (removed["gate"].parent / "gate-001.json").exists()
    (ev,) = _events(cfg)
    data = ev["data"]
    assert (data["reason"], data["count"], out["count"]) == ("low_space", 4, 4)
    assert {f["path"] for f in data["folders"]} == {str(p) for p in removed.values()}
    assert [f["mb"] for f in data["folders"]] == [2] * 4 and data["mb"] == 8
    assert DC.leftovers(cfg, reason="low_space")["count"] == 0 and len(_events(cfg)) == 1


def test_the_sweep_does_the_same_but_keeps_a_young_spec_review(cfg, left):
    removed, kept = left
    young = removed.pop("young killed spec review")
    res = DC.sweep(cfg, force=True)
    assert young.exists() and [k for k, p in removed.items() if p.exists()] == []
    assert [k for k, p in kept.items() if not p.exists()] == []
    assert res["tmp_dirs"] == 3 and _events(cfg)[0]["data"]["reason"] == "sweep"


def test_disabled_cleanup_removes_nothing(cfg, left):
    removed, _ = left
    cfg["agentic"] = {"disk_clean": {"enabled": False}}
    assert DC.low_space(cfg) is None
    DC.sweep(cfg, force=True)
    assert all(p.exists() for p in removed.values()) and _events(cfg) == []


def test_the_low_space_cleanup_runs_at_most_every_five_minutes(cfg, tmp_path):
    now = time.time()
    assert DC.low_space(cfg, now=now) is None                  # nothing to remove
    folder = _marked(tmp_path / "temp" / "nw-git-dead", pid=_dead_pid())
    assert DC.low_space(cfg, now=now + 299) is None and folder.exists()
    assert DC.low_space(cfg, now=now + 301)["count"] == 1 and not folder.exists()


def test_without_a_process_list_nothing_is_removed(cfg, tmp_path, monkeypatch):
    folder = _marked(tmp_path / "temp" / "nw-git-dead", pid=_dead_pid())
    monkeypatch.setattr(TS, "folder_users", lambda *a, **k: None)
    assert DC.leftovers(cfg, reason="low_space")["count"] == 0 and folder.exists()


def test_made_folder_is_gone_after_a_normal_exit_and_cleared_after_a_kill(cfg, tmp_path,
                                                                        monkeypatch):
    temp = tmp_path / "temp"
    monkeypatch.setattr("tempfile.tempdir", str(temp))
    with TS.made_folder("git") as work:
        folder = Path(work).parent
        assert os.listdir(work) == [] and folder.parent == temp
        assert folder.name.startswith("nw-git-") and len(folder.name) == len("nw-git-") + 8
        assert json.loads((folder / TS.MARKER).read_text())["pid"] == os.getpid()
        assert DC.leftovers(cfg, reason="low_space")["count"] == 0      # its maker lives
    assert not folder.exists()
    code = ("import time\nfrom nightwright.agentic.tmp_space import made_folder\n"
            "with made_folder('git') as w:\n    print(w, flush=True)\n    time.sleep(60)\n")
    maker = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True,
                             env={**os.environ, "TMPDIR": str(temp)}, cwd=tmp_path)
    folder = Path(maker.stdout.readline().strip()).parent
    maker.send_signal(signal.SIGKILL)
    maker.wait()
    assert folder.exists()
    assert DC.leftovers(cfg, reason="low_space")["count"] == 1 and not folder.exists()


@pytest.mark.parametrize("module", [
    "release_archive.py", "backlog.py", "agentic/gate_agent_tests.py", "agentic/gitops.py",
    "agentic/remote_personas.py", "agentic/runner_unit.py", "agentic/workers_bootstrap.py",
    "agentic/workers_update.py"])
def test_the_listed_commands_make_marked_folders(module):
    text = (Path(DC.__file__).parents[1] / module).read_text()
    assert "made_folder(" in text and "TemporaryDirectory" not in text


def test_a_gate_run_writes_its_owner_record_and_removes_it(cfg, tmp_path):
    wt = tmp_path / "nw"
    wt.mkdir()
    cfg = {**cfg, "config_dir": str(tmp_path / "config"), "specs_dir": str(tmp_path),
           "agentic": {"lease_ttl_s": 120}}
    store.create_campaign(cfg, {"id": "C-9", "spec_id": "SPEC-0001", "project": "Meta-Tools",
                                "profile": "balanced", "state": "IMPLEMENTING",
                                "repo": {"base": "main", "worktree": str(wt)},
                                "cost": {"total_usd": 0.0, "cap_usd": 10.0}})
    seen = tmp_path / "seen.json"
    run = G.run_all({"gates": [{"name": "t", "cmd": f'cp "$TMPDIR.json" {seen}',
                                "timeout_s": 30}]},
                    store.read_state(cfg, "C-9"), cfg, seq=1)
    assert run.ok is True
    rec = json.loads(seen.read_text())
    assert rec == {"pid": os.getpid(), "started": RP.start_ticks(os.getpid())}
    assert list(store.campaign_tmp(cfg, "C-9").iterdir()) == []


@pytest.mark.parametrize("marker", ["{not json", '{"schema": "other", "pid": 1}', "[]", None])
def test_a_marked_folder_needs_a_readable_marker_of_its_own(cfg, tmp_path, marker):
    folder = _marked(tmp_path / "temp" / "nw-git-x", pid=_dead_pid())
    if marker is None:                                  # the marker is a link
        (folder / TS.MARKER).rename(tmp_path / "real.json")
        (folder / TS.MARKER).symlink_to(tmp_path / "real.json")
    else:
        (folder / TS.MARKER).write_text(marker)
    assert DC.leftovers(cfg, reason="low_space")["count"] == 0 and folder.exists()


def test_another_users_folder_stays(cfg, tmp_path, monkeypatch):
    folder = _marked(tmp_path / "temp" / "nw-git-x", pid=_dead_pid())
    uid = os.getuid()
    monkeypatch.setattr(os, "getuid", lambda: uid + 1)
    assert DC.leftovers(cfg, reason="low_space")["count"] == 0 and folder.exists()


def test_the_event_lists_twenty_folders_and_counts_all(cfg, tmp_path):
    dead = _dead_pid()
    for i in range(22):
        _marked(tmp_path / "temp" / f"nw-git-{i:02d}", pid=dead)
    DC.leftovers(cfg, reason="low_space")
    data = _events(cfg)[0]["data"]
    assert (data["count"], data["mb"], len(data["folders"])) == (22, 44, 20)


def test_an_owner_record_that_cannot_be_written_fails_no_gate_run(cfg, monkeypatch):
    monkeypatch.setattr(store, "_atomic_write",
                        lambda *a: (_ for _ in ()).throw(OSError("full")))
    store.mark_tmp_owner(cfg, "C-1", "gate-001", pid=1, started=None)


def test_a_linked_campaign_tmp_is_left_alone(cfg, tmp_path):
    live, dead = _campaign(cfg, "C-1", "IMPLEMENTING"), _dead_pid()
    outside = tmp_path / "outside"
    run, gate = _folder(outside / "run-001-x"), _folder(outside / "gate-009")
    _put(outside / "gate-009.json", pid=dead, started=1)
    _put(live / "runs" / "001-x" / "proc.json", wrapper_pid=dead)
    _put(live / "runs" / "001-x" / "child.json", pid=dead, pgid=dead)
    (live / "tmp" / "gate-1" / "junk").unlink()
    (live / "tmp" / "gate-1").rmdir()
    (live / "tmp").rmdir()
    (live / "tmp").symlink_to(outside)
    assert DC.leftovers(cfg, reason="low_space")["count"] == 0
    assert run.exists() and gate.exists()
