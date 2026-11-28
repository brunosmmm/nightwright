"""SPEC-0606: the shared desktop notify sender. No real notifier is ever started."""
import subprocess

import pytest

from nightwright import notify as N

pytestmark = pytest.mark.fast


def _which(found):
    return lambda name: f"/usr/bin/{name}" if name in found else None


def test_auto_argv_linux():
    via, argv, err = N.auto_argv("T", "B", urgency="critical", which=_which({"notify-send"}),
                                 system=lambda: "Linux")
    assert (via, err) == ("notify-send", None)
    assert argv == ["/usr/bin/notify-send", "--app-name=nightwright", "--urgency=critical",
                    "--", "T", "B"]
    assert N.auto_argv("T", "B", which=_which({"notify-send"}),
                       system=lambda: "Linux")[1][2] == "--urgency=normal"


def test_auto_argv_linux_missing_tool():
    assert N.auto_argv("T", "B", which=_which(set()), system=lambda: "Linux") == (
        "none", None, "notify-send not found")


def test_auto_argv_darwin_escapes():
    via, argv, err = N.auto_argv('a"b\\c', 'x"y\\z', which=_which({"osascript"}),
                                 system=lambda: "Darwin")
    assert (via, err) == ("osascript", None)
    assert argv == ["/usr/bin/osascript", "-e",
                    'display notification "x\\"y\\\\z" with title "a\\"b\\\\c"']


def test_auto_argv_darwin_missing_tool():
    assert N.auto_argv("T", "B", which=_which(set()), system=lambda: "Darwin") == (
        "none", None, "osascript not found")


def test_auto_argv_unsupported_system():
    assert N.auto_argv("T", "B", which=_which(set()), system=lambda: "Windows") == (
        "none", None, "no desktop notifier for Windows")


def test_auto_argv_honours_patched_shutil_which(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: "/patched/" + name)
    monkeypatch.setattr("platform.system", lambda: "Linux")
    via, argv, _ = N.auto_argv("T", "B")
    assert via == "notify-send" and argv[0] == "/patched/notify-send"
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert N.auto_argv("T", "B")[2] == "notify-send not found"


class _R:
    def __init__(self, rc, out="", err=""):
        self.returncode, self.stdout, self.stderr = rc, out, err


def test_run_argv_outcomes():
    def boom(exc):
        def run(argv):
            raise exc
        return run

    ok = N.run_argv(["x"], "v", runner=lambda a: _R(0))
    assert ok["ok"] is True and ok["error"] is None and ok["via"] == "v" and ok["at"]
    bad = N.run_argv(["x"], "v", runner=lambda a: _R(2, err="nope\n"))
    assert bad["ok"] is False and bad["error"] == "exit 2: nope"
    cut = N.run_argv(["x"], "v", runner=lambda a: _R(1, out="z" * 999))
    assert len(cut["error"]) == 300
    to = N.run_argv(["x"], "v", runner=boom(subprocess.TimeoutExpired("x", 5)))
    assert to["ok"] is False and to["error"].startswith("TimeoutExpired:")
    oe = N.run_argv(["x"], "v", runner=boom(OSError("gone")))
    assert oe["ok"] is False and oe["error"] == "OSError: gone"


def test_run_argv_none_argv():
    assert N.run_argv(None, "none")["ok"] is True
    assert N.run_argv(None, "none")["error"] is None
    r = N.run_argv(None, "none", "notify-send not found")
    assert r["ok"] is False and r["error"] == "notify-send not found"
