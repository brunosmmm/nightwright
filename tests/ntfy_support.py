"""SPEC-0848 test helpers: run the server script on a pseudo-terminal with stand-in programs
first on PATH, so that it never touches this computer's systemd, firewall or Tailscale."""
import os
import pty
import select
import signal
import sys
import termios
import time
from pathlib import Path

import waits

SCRIPT = Path(__file__).resolve().parents[1] / (
    "src/nightwright/agentic/dashboard/ntfy_server_setup.sh")


def stand_in(bin_dir: Path, name: str, body: str) -> None:
    """A program `name` on PATH: `body` is Python, with `sys`, `os` and `args` at hand."""
    bin_dir.mkdir(parents=True, exist_ok=True)
    path = bin_dir / name
    path.write_text(f"#!{sys.executable} -IS\nimport os, sys\nargs = sys.argv[1:]\n{body}\n")
    path.chmod(0o755)


def run_script(env, *args, answers=(), script=SCRIPT, stdout=None) -> tuple[int, str]:
    """`bash <script> args` with a controlling terminal; each `password: ` / `confirm: ` prompt
    on it gets the next of `answers`. Returns the exit code and what the terminal showed.
    `stdout`: a file that takes standard output instead of the terminal."""
    pid, fd = pty.fork()
    if pid == 0:                                                  # pragma: no cover - child
        if stdout is not None:
            out = os.open(stdout, os.O_WRONLY | os.O_CREAT, 0o600)
            os.dup2(out, 1)
        os.execve("/bin/bash", ["bash", str(script), *args], env)
    seen, answered, left = b"", 0, list(answers)
    deadline = time.monotonic() + waits.WAIT_S
    while True:
        if time.monotonic() > deadline:
            os.kill(pid, signal.SIGKILL)
            raise AssertionError(f"the script did not finish: {seen.decode(errors='replace')}")
        if select.select([fd], [], [], 0.05)[0]:
            try:
                chunk = os.read(fd, 4096)
            except OSError:
                break
            if not chunk:
                break
            seen += chunk
        prompts = seen.count(b"password: ") + seen.count(b"confirm: ")
        # typed only once the program has turned the echo off, else the terminal would show it
        if left and prompts > answered and not termios.tcgetattr(fd)[3] & termios.ECHO:
            os.write(fd, (left.pop(0) + "\n").encode())
            answered += 1
    os.close(fd)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status), seen.decode(errors="replace").replace("\r", "")
