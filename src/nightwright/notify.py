"""SPEC-0606: the shared desktop notify sender — pick the platform notifier and run it.

`auto_argv` chooses `notify-send` (Linux) or `osascript` (macOS); `run_argv` runs an argv and
reports `{via, ok, error, at}`, never raising. Callers need no escalation record: the
escalation path (SPEC-0232) and later the digest notifier both go through here."""
from __future__ import annotations

import platform
import shutil
import subprocess

from .agentic import store

NOTIFY_TIMEOUT_S = 5
_ERR_CUT = 300


def _osa(s: str) -> str:
    """Escape for an AppleScript string literal (backslash first)."""
    return s.replace("\\", "\\\\").replace('"', '\\"')


def auto_argv(title: str, body: str, *, urgency: str = "normal", which=None,
              system=None) -> tuple[str, list | None, str | None]:
    """`(via, argv, error)`; `argv` None when no notifier is available. `which` and `system`
    default at call time (so a patched `shutil.which` is seen); `which` takes one argument."""
    which = which or shutil.which
    system = system or platform.system
    name = system()
    if name == "Linux":
        exe = which("notify-send")
        if not exe:
            return "none", None, "notify-send not found"
        return "notify-send", [exe, "--app-name=nightwright", f"--urgency={urgency}", "--",
                               title, body], None
    if name == "Darwin":
        exe = which("osascript")
        if not exe:
            return "none", None, "osascript not found"
        script = f'display notification "{_osa(body)}" with title "{_osa(title)}"'
        return "osascript", [exe, "-e", script], None
    return "none", None, f"no desktop notifier for {name}"


def _run(argv):
    return subprocess.run(argv, capture_output=True, text=True, timeout=NOTIFY_TIMEOUT_S)


def run_argv(argv, via: str, error: str | None = None, *, runner=None) -> dict:
    """Run `argv` through `runner(argv)` (one argument, resolved at call time; default
    `_run`); never raises. `argv` None: ok unless `error` is set."""
    runner = runner or _run
    ok = argv is not None
    if argv is not None:
        try:
            r = runner(argv)
            if r.returncode != 0:
                ok = False
                error = (f"exit {r.returncode}: " + (r.stderr or r.stdout or "").strip())[:_ERR_CUT]
        except Exception as e:                         # OSError, timeout, a broken notifier
            ok, error = False, f"{type(e).__name__}: {e}"[:_ERR_CUT]
    elif error is None:
        ok = True
    return {"via": via, "ok": ok, "error": error, "at": store.now_iso()}
