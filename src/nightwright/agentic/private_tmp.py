"""A private `/tmp` for each local persona run (SPEC-0713).

SPEC-0253 gives a run its own `TMPDIR`, removed with the run, but a persona also writes to literal
`/tmp/...` paths. `wrap` starts the run under `bwrap` with that same folder mounted over `/tmp`, so
those files land in it and go with it. There is no pid namespace: process groups, pids and
liveness checks work as in an unwrapped run. When the mount cannot be made the run starts
unwrapped and the outcome is recorded for the watchdog (`private_tmp_off`). Nothing here deletes."""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path

from . import workers

TARGET = "/tmp"                 # the mount point; tests use a folder of their own
PROBE_TIMEOUT_S = 10.0          # per probe command
MARKER = "private-tmp.json"     # in the run dir (this run) and the agentic dir (the last run)
_SSH_COPIES_MAX = 40
_BAD_OWNER = re.compile(r"Bad owner or permissions on (\S+)")
# 128+N a program may well choose itself; `killed by N` is not claimed for these
_AMBIGUOUS = {signal.SIGTERM, signal.SIGINT, signal.SIGHUP}


def enabled(cfg) -> bool:
    """`agentic.private_tmp.enabled`; anything but `false` is on."""
    raw = (cfg.get("agentic") or {}).get("private_tmp")
    return not (isinstance(raw, dict) and raw.get("enabled") is False)


def launch_info(env: dict) -> dict | None:
    """What the detached wrapper needs (`launch.json`): the folder is the run's `TMPDIR`, read
    from its env because a re-run swaps that for a folder of its own."""
    if not env.get("TMPDIR"):
        return None
    data = env.get("NW_DATA_DIR")
    out = {"dir": env["TMPDIR"], "target": TARGET, "marker": None, "ssh_dir": None}
    if data:
        out["marker"] = str(Path(data) / "agentic" / MARKER)
        # the /tmp control folder of this data dir only: a host can hold thousands of others
        out["ssh_dir"] = str(Path(TARGET) / workers.tmp_ssh_dir({"data_dir": data}).name)
    return out


def _under(path, target) -> bool:
    p, t = os.path.realpath(path), os.path.realpath(target)
    return p == t or p.startswith(t + os.sep)


def hidden_path(argv, env, cwd, run_dir, info) -> str | None:
    """A path the run needs that the mount would hide, else None."""
    target = info["target"]
    needed = [cwd, run_dir, info["dir"], sys.prefix, env.get("HOME"), env.get("NW_DATA_DIR"),
              env.get("NW_CONFIG_DIR"), env.get("NW_WORKTREE")]
    # whole arguments that are paths: the program itself, --add-dir, settings files
    needed += [a for a in argv if a.startswith("/") and len(a) < 4096 and "\n" not in a
               and os.path.exists(a)]
    return next((str(p) for p in needed if p and _under(p, target)), None)


def bind_backs(env, target, ssh_dir=None) -> list[str]:
    """Shared sockets under the target that a run may really need, when they exist."""
    out = [f"{target}/.X11-unix", ssh_dir]
    out += [env.get(k) or "" for k in ("SSH_AUTH_SOCK", "XAUTHORITY", "XDG_RUNTIME_DIR")]
    out += re.findall(r"unix:path=([^,;]+)", env.get("DBUS_SESSION_BUS_ADDRESS") or "")
    seen = []
    for p in out:
        p = os.path.normpath(p) if p else ""
        if p.startswith(target + "/") and os.path.exists(p) and p not in seen:
            seen.append(p)
    return seen


def bwrap_args(bwrap, info, binds) -> list[str]:
    args = [bwrap, "--dev-bind", "/", "/", "--bind", info["dir"], info["target"]]
    for p in binds:
        args += ["--bind", p, p]
    return args


def _ignore_term() -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)


class Wrapped:
    """The command line of a wrapped run. bwrap ignores TERM (it would otherwise die at once and
    take the agent's grace period with it); `env --default-signal` restores it for the command.
    `copies` are (path, bytes) shown in place of files ssh rejects inside a user namespace."""

    def __init__(self, args, env_exe, copies=()):
        self.args, self.env_exe, self.copies = list(args), env_exe, dict(copies)

    def popen(self, argv, around=list, **kw):
        """Start `argv` wrapped. `around` may put a command that execs its own around it all."""
        fds = []
        try:
            args = list(self.args)
            for path, data in self.copies.items():
                fd = os.memfd_create("nw-ssh-config")
                fds.append(fd)
                with open(fd, "wb", closefd=False) as f:
                    f.write(data)
                os.lseek(fd, 0, os.SEEK_SET)
                args += ["--perms", "0444", "--ro-bind-data", str(fd), path]
            args += [self.env_exe, "--default-signal=TERM", *argv]
            return subprocess.Popen(around(args),
                                    pass_fds=fds, preexec_fn=_ignore_term, **kw)
        finally:
            for fd in fds:
                os.close(fd)

    def check(self, argv, env, cwd) -> tuple[int, str]:
        return _finish(self.popen(argv, env=env, cwd=cwd, process_group=0, **_PIPES))


_PIPES = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.PIPE}


def _finish(proc) -> tuple[int, str]:
    """(exit code, stderr) of a probe command; its group is killed when it takes too long."""
    try:
        _, err = proc.communicate(timeout=PROBE_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        return -1, f"no answer within {PROBE_TIMEOUT_S:g} s"
    return proc.returncode, err.decode("utf-8", "replace").strip()


def _check_ssh(wrapped: Wrapped, ssh, env, cwd) -> str | None:
    """Make ssh accept its config inside the namespace, where root's files seem to belong to
    `nobody`. None when it works (or does not work outside either), else why not."""
    cmd = [ssh, "-G", "localhost"]
    err = ""
    for _ in range(_SSH_COPIES_MAX):
        code, err = wrapped.check(cmd, env, cwd)
        if code == 0:
            return None
        found = _BAD_OWNER.search(err)
        path = os.path.realpath(found[1]) if found else None
        if path is None or path in wrapped.copies:
            break
        try:
            wrapped.copies[path] = Path(path).read_bytes()
        except OSError:
            break
    outside, _ = _finish(subprocess.Popen(cmd, env=env, cwd=cwd, process_group=0, **_PIPES))
    if outside != 0:
        wrapped.copies.clear()
        return None
    return f"ssh does not work inside the mount: {err[-300:]}"


def wrap(argv, env, cwd, run_dir, info) -> tuple[Wrapped | None, dict]:
    """The wrapper for this run, or None, and the record `{active, why, scope}`. Probed before
    every launch with the arguments the launch uses."""
    def off(why, scope):
        return None, {"active": False, "why": why, "scope": scope}

    path = env.get("PATH")
    if shutil.which(argv[0], path=path) is None:
        return off(f"{argv[0]} not found", "run")
    if not os.path.isdir(info["dir"]):
        return off(f"no folder {info['dir']}", "run")
    hidden = hidden_path(argv, env, cwd, run_dir, info)
    if hidden:
        return off(f"{hidden} is under {info['target']}", "run")
    bwrap, env_exe = shutil.which("bwrap", path=path), shutil.which("env", path=path)
    if not bwrap or not env_exe:
        return off(f"{'env' if bwrap else 'bwrap'} is not installed", "host")
    wrapped = Wrapped(bwrap_args(bwrap, info, bind_backs(
        env, info["target"], info.get("ssh_dir"))), env_exe)
    try:
        code, err = wrapped.check(["true"], env, cwd)
        if code != 0:
            return off(f"bwrap failed ({code}): {err[-300:]}", "host")
        ssh = shutil.which("ssh", path=path)
        why = _check_ssh(wrapped, ssh, env, cwd) if ssh else None
    except (OSError, subprocess.SubprocessError) as e:
        return off(f"bwrap probe failed: {e}", "host")
    if why:
        return off(why, "host")
    return wrapped, {"active": True, "why": None, "scope": None}


def _write(path: Path, doc: dict) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(doc) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def record(run_dir, info, doc, ts) -> None:
    """Write the run's record and, unless the reason is this run's own, the host's. Never
    raises: a full disk must not stop the run here."""
    try:
        _write(Path(run_dir) / MARKER, doc)
        if info.get("marker") and doc["scope"] != "run":
            _write(Path(info["marker"]), {**doc, "run": str(run_dir), "ts": ts})
    except OSError:
        pass


def problem(cfg) -> dict | None:
    """`{why, run}` when the last launch could not use the mount because of the host. Reads one
    small file; the dashboard calls this too."""
    if not enabled(cfg):
        return None
    try:
        doc = json.loads((Path(cfg["data_dir"]) / "agentic" / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("active") is not False:
        return None
    return {"why": str(doc.get("why")), "run": str(doc.get("run"))}


def exit_status(rc: int) -> int:
    """bwrap reports a command killed by signal N as 128+N; return Popen's form, -N."""
    n = rc - 128
    if n not in _AMBIGUOUS and 0 < n < signal.NSIG:
        return -n
    return rc
