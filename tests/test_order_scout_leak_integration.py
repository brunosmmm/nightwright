"""SPEC-0823: a test's order scout call does not outlive it."""
import json
import os
import shutil
import signal
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from nightwright.agentic import ordering_scout as SC
from nightwright.agentic import runner as R
from nightwright.agentic import runproc as RP

# not `_no_tick_scout`: these tests keep the conftest one
from test_order_scout_integration import calls, env, pool, scout_threads, tick  # noqa: F401
import waits

pytestmark = pytest.mark.integration

FAKE_CLAUDE = Path(__file__).parent / "fixtures" / "fake_claude.py"


def test_the_suite_default_starts_no_scout_call(env, pool):       # noqa: F811
    before = set(scout_threads())
    tick(env, pool)
    for thread in set(scout_threads()) - before:
        waits.join(thread)
    assert calls(env) == []


def test_an_attached_run_ends_when_its_folder_is_removed(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "claude").symlink_to(FAKE_CLAUDE)
    release = tmp_path / "release"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_CLAUDE_SLEEP_S", "300")
    monkeypatch.setenv("FAKE_CLAUDE_RELEASE", str(release))
    run_dir = tmp_path / "run"
    req = SC.request({"data_dir": str(tmp_path / "data")}, SC.DEFAULTS, run_dir, "a prompt")
    raised, polling = [], threading.Event()

    class Watched(R.ClaudeRunner):
        def _poll(self):                            # only `_wait` polls: the claim is past
            polling.set()
            super()._poll()

    def run():
        try:
            Watched().run(req)
        except BaseException as e:                  # noqa: BLE001 — asserted below
            raised.append(e)

    thread = threading.Thread(target=run, daemon=True)
    child = None
    thread.start()
    try:
        assert waits.until(lambda: polling.is_set() and (run_dir / "child.json").is_file())
        child = json.loads((run_dir / "child.json").read_text())
        # the wrapper may still be writing into the folder
        assert waits.until(lambda: shutil.rmtree(run_dir, ignore_errors=True)
                           or not run_dir.exists())
        assert RP.group_alive(child)                # the child still runs
        waits.join(thread)
        (error,) = raised
        assert isinstance(error, FileNotFoundError)
        assert str(error) == f"the run folder is gone: {run_dir}"
    finally:
        release.write_text("")
        child = child or RP.read_json(run_dir / "child.json")
        if child:
            try:
                os.killpg(int(child["pgid"]), signal.SIGKILL)
            except OSError:
                pass


def test_a_run_with_hooks_waits_on_without_its_folder(tmp_path):
    """Non-goal: a campaign's own runs wait, detach and are adopted as before."""
    asked = []
    hooks = SimpleNamespace(adopt=None, detached=lambda: asked.append(1) or len(asked) > 2)
    req = SimpleNamespace(run_dir=tmp_path / "gone")
    assert R.ClaudeRunner()._wait(req, hooks) is R.DETACHED
