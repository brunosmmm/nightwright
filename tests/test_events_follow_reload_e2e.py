"""SPEC-0881: `nw queue events --follow --for conductor` restarts itself in place on a code
change, when that is safe."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest
import waits

from nightwright.agentic import events as E
from nightwright.agentic import quiet as QT

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parent.parent


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@example.com", "-c", "user.name=t",
                    *args], check=True, capture_output=True, timeout=60)


def commit(repo):
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "c")


@pytest.fixture
def checkout(tmp_path):
    repo = tmp_path / "code"
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "node_modules")
    shutil.copytree(ROOT / "src" / "nightwright", repo / "src" / "nightwright", ignore=ignore)
    shutil.copytree(ROOT / "skills", repo / "skills", ignore=ignore)
    shutil.copy(ROOT / "pyproject.toml", repo / "pyproject.toml")
    (repo / ".gitignore").write_text("__pycache__/\n")
    git(repo, "init", "-q")
    commit(repo)
    return repo


@pytest.fixture
def home(checkout, tmp_path):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("agentic:\n  events:\n    code_check_s: 0.2\n")
    env = {**{k: v for k, v in os.environ.items()
              if not k.startswith(("HERDR_", "CLAUDE_", "NW_"))},
           "PYTHONPATH": str(checkout / "src"), "NW_CONFIG_DIR": str(cfg_dir),
           "NW_DATA_DIR": str(tmp_path / "data"), "NW_CACHE_DIR": str(tmp_path / "cache")}
    cfg = {"data_dir": str(tmp_path / "data"), "config_dir": str(cfg_dir), "agentic": {}}
    return env, cfg


class Follower:
    def __init__(self, env, cwd, *args, quiet=False):
        self.argv = [sys.executable, "-m", "nightwright", "queue", "events", "--follow", "--for",
                     "conductor", "--poll", "0.2", *([] if quiet else ["--all"]), *args]
        self.proc = subprocess.Popen(self.argv, env=env, cwd=cwd, stdout=subprocess.PIPE,
                                     text=True)
        self.lines = []
        self.thread = threading.Thread(target=lambda: self.lines.extend(self.proc.stdout),
                                       daemon=True)
        self.thread.start()

    def got(self, n):
        assert waits.until(lambda: len(self.lines) >= n), self.lines
        return json.loads(self.lines[n - 1])

    def stop(self):
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait(timeout=waits.WAIT_S)


def park(cfg):
    return E.append(cfg, "parked", by="queue",
                    data={"reason": "r", "detail": "d", "resume_to": "IMPLEMENTING"})["id"]


def edit(checkout, path, text):
    target = checkout / path
    target.write_text(target.read_text() + text)


def reader_files(cfg):
    paths = [E.events_path(cfg), *sorted(E.cursors_dir(cfg).glob("*.json"))]
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in paths if p.is_file()}


def test_restarts_in_place_then_exits_on_a_dependency_change(checkout, home, tmp_path):
    env, cfg = home
    follower = Follower(env, tmp_path, "--from-start")
    try:
        assert waits.until(lambda: E.reader_holder(cfg, "conductor") is not None)
        first = park(cfg)
        assert follower.got(1)["id"] == first                       # printed, not acked

        edit(checkout, "skills/nw-conduct/SKILL.md", "\nchanged\n")
        edit(checkout, "src/nightwright/agentic/events.py", "\n# changed\n")
        commit(checkout)
        during = park(cfg)                                          # while it restarts
        assert waits.until(lambda: len(follower.lines) >= 3), follower.lines
        rows = [follower.got(2), follower.got(3)]
        reloaded, = [r for r in rows if r["type"] == "code_reloaded"]
        assert reloaded["data"]["skills_changed"] == ["nw-conduct"]
        assert [r["id"] for r in rows if r["type"] == "parked"] == [during]

        last = park(cfg)
        assert follower.got(4)["id"] == last                        # neither earlier one again
        assert follower.proc.poll() is None
        assert E.reader_holder(cfg, "conductor") == follower.proc.pid
        second = subprocess.run(follower.argv, env=env, cwd=tmp_path, capture_output=True,
                                text=True, timeout=120)
        assert second.returncode != 0 and "already followed" in second.stderr
        assert second.stdout == ""

        edit(checkout, "pyproject.toml", "\n# changed\n")
        commit(checkout)
        assert follower.got(5)["type"] == "code_changed"
        assert follower.proc.wait(timeout=waits.WAIT_S) == 0
        waits.join(follower.thread)
        assert len(follower.lines) == 5, follower.lines
    finally:
        follower.stop()
    assert E.reader_holder(cfg, "conductor") is None


def test_a_failing_preflight_exits_and_check_restart_writes_nothing(checkout, home, tmp_path):
    env, cfg = home
    park(cfg)
    E.cursor_set(cfg, "conductor", 0)
    before = reader_files(cfg)
    check = [sys.executable, "-m", "nightwright", "queue", "events", "--check-restart"]
    done = subprocess.run(check, env=env, cwd=tmp_path, capture_output=True, text=True,
                          timeout=120)
    assert done.returncode == 0, done.stderr
    assert done.stdout == "" and reader_files(cfg) == before

    follower = Follower(env, tmp_path)
    try:
        assert follower.got(1)["type"] == "parked"
        edit(checkout, "src/nightwright/agentic/events.py", "\ndef broken(:\n")
        commit(checkout)
        assert follower.got(2)["type"] == "code_changed"
        assert follower.proc.wait(timeout=waits.WAIT_S) == 0
    finally:
        follower.stop()


def test_a_quiet_follower_prints_a_reload_only_for_a_skill_change(checkout, home, tmp_path):
    """SPEC-0902"""
    env, cfg = home
    follower = Follower(env, tmp_path, "--from-start", quiet=True)

    def reloads():
        return [r["action"] for r in QT.read_deliveries(cfg, "conductor")
                if r["type"] == "code_reloaded"]
    try:
        assert waits.until(lambda: E.reader_holder(cfg, "conductor") is not None)
        park(cfg)
        assert follower.got(1)["type"] == "parked"
        edit(checkout, "src/nightwright/agentic/events.py", "\n# changed\n")
        commit(checkout)
        assert waits.until(lambda: reloads() == ["hold"]), follower.lines
        after = park(cfg)
        assert follower.got(2)["id"] == after                  # no line for the reload
        edit(checkout, "skills/nw-conduct/SKILL.md", "\nchanged\n")
        commit(checkout)
        assert follower.got(3)["type"] == "code_reloaded"
        last = park(cfg)
        assert follower.got(4)["id"] == last                   # the restarted one is watching
        edit(checkout, "pyproject.toml", "\n# changed\n")
        commit(checkout)
        assert follower.got(5)["type"] == "code_changed"
        assert follower.proc.wait(timeout=waits.WAIT_S) == 0
    finally:
        follower.stop()
