"""SPEC-0792: `nw mailbox follow` restarts itself in place on a code change, when that is safe."""
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest
import waits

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


def test_follower_restarts_in_place_then_exits_on_broken_code(checkout, tmp_path):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    (cfg_dir / "config.yaml").write_text("agentic:\n  events:\n    code_check_s: 0.2\n")
    env = {**{k: v for k, v in os.environ.items()
              if not k.startswith(("HERDR_", "CLAUDE_", "NW_"))},
           "PYTHONPATH": str(checkout / "src"), "NW_CONFIG_DIR": str(cfg_dir),
           "NW_DATA_DIR": str(tmp_path / "data"), "NW_CACHE_DIR": str(tmp_path / "cache")}
    nw = [sys.executable, "-m", "nightwright", "mailbox"]

    def send(text):
        subprocess.run([*nw, "send", "--to", "human", "--from", "conductor", text], env=env,
                       cwd=tmp_path, check=True, capture_output=True, timeout=120)

    proc = subprocess.Popen([*nw, "follow", "--to", "human", "--from-start", "--poll", "0.2"],
                            env=env, cwd=tmp_path, stdout=subprocess.PIPE, text=True)
    lines = []
    reader = threading.Thread(target=lambda: lines.extend(proc.stdout), daemon=True)
    reader.start()

    def got(n):
        assert waits.until(lambda: len(lines) >= n), lines
        return json.loads(lines[n - 1])

    try:
        send("before")
        assert got(1)["text"] == "before"

        skill = checkout / "skills" / "nw-steward" / "SKILL.md"
        skill.write_text(skill.read_text() + "\nchanged\n")
        module = checkout / "src" / "nightwright" / "agentic" / "mailbox.py"
        module.write_text(module.read_text() + "\n# changed\n")
        commit(checkout)
        line = got(2)
        assert line["type"] == "code_reloaded", line
        assert line["data"]["skills_changed"] == ["nw-steward"]

        send("after")
        assert got(3)["text"] == "after"               # once, and `before` is not repeated
        assert proc.poll() is None
        lock = tmp_path / "data" / "agentic"
        pids = [p.read_text().strip() for p in lock.rglob("mailbox*human*.pid")]
        assert pids == [str(proc.pid)]

        module.write_text(module.read_text() + "\ndef broken(:\n")
        commit(checkout)
        assert got(4)["type"] == "code_changed"
        assert proc.wait(timeout=waits.WAIT_S) == 0
        waits.join(reader)
        assert len(lines) == 4, lines
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=30)
