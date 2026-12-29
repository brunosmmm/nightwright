"""SPEC-0721: a memory limit for the work the runner starts on this machine.

A local gate, and the agent of a local persona run, starts in a transient systemd scope of its own
with `MemoryMax` and `MemorySwapMax`, so a runaway process is killed by its own limit instead of
filling RAM and swap. `systemd-run --scope` moves itself into the scope and then execs the command:
pid, session, process group, environment and rusage are those of a plain start. Without a usable
systemd user manager (`usable`) the command starts plainly, without a limit. Worker jobs never get
one here: Slurm limits them. SPEC-0890: a worker without Slurm whose user lingers gets a scope
without a limit, to be measured in (`worker_metering`)."""
from __future__ import annotations

import os
import pwd
import re
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

KEY = "_memory_limit"               # on a gate dict: `{ram_mb, swap_mb}`, set by `limited`
METER_KEY = "_meter"                # SPEC-0884: on a gate dict of this machine, to measure it
OFF_ENV = "NW_LOCAL_MEMORY_OFF"     # tests: no scope whatever the config says
BUS_KEY = "_runtime_dir"            # SPEC-0890: on a metered gate dict of a worker job
LINGER_DIR = "/var/lib/systemd/linger"
RUNTIME_ROOT = "/run/user"
DEFAULT_SHARE = 0.5
SWAP_SHARE = 0.25                   # of the RAM limit, on top of it
MIN_MB = 64
SETTING = "agentic.local_memory_max"
PROBE_TIMEOUT_S = 10.0
PROBE_RETRY_S = 60.0
RESULT_WAIT_S = 10.0
LOG_WAIT_S = 2.0                    # SPEC-0884: for systemd's line about an OOM kill
SIGKILLED = (-9, 137)
_SIZE_RE = re.compile(r"(\d+(?:\.\d+)?)([MG])\Z")
_SHARE_RE = re.compile(r"(\d+(?:\.\d+)?)%\Z")
_PROBE = 'cat "/sys/fs/cgroup$(sed -n s/^0:://p /proc/self/cgroup)/memory.max"'

_LOCK = threading.Lock()
_probed: dict = {}                  # user manager -> (usable, monotonic time of the probe)


def total_ram_mb() -> int | None:
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") // 2**20
    except (ValueError, OSError, AttributeError):
        return None


def limit(cfg, total_mb: int | None = None) -> dict | None:
    """The limit this process puts on a run: `configured`, but none inside a Slurm job."""
    if os.environ.get(OFF_ENV) or os.environ.get("SLURM_JOB_ID"):
        return None
    return configured(cfg, total_mb)


def configured(cfg, total_mb: int | None = None) -> dict | None:
    """`{ram_mb, swap_mb}` from `agentic.local_memory_max`: a share of RAM (`50%`, the default),
    a size (`8G`, `6000M`) or `off`. None: no limit (off, RAM unknown). Says what the setting is,
    whatever the environment of this process (SPEC-0974)."""
    raw = ((cfg or {}).get("agentic") or {}).get("local_memory_max")
    text = str(raw).strip() if raw is not None else ""
    if raw is False or text.lower() in ("off", "none"):
        return None
    m = _SIZE_RE.match(text)
    if m:
        ram = float(m[1]) * (1024 if m[2] == "G" else 1)
    else:
        total = total_mb or total_ram_mb()
        if not total:
            return None
        s = _SHARE_RE.match(text)
        share = float(s[1]) / 100 if s else DEFAULT_SHARE
        ram = total * (share if 0 < share <= 1 else DEFAULT_SHARE)
    ram = max(MIN_MB, int(ram))
    return {"ram_mb": ram, "swap_mb": int(ram * SWAP_SHARE)}


def metered() -> bool:
    """SPEC-0884: whether a run on this machine gets a scope to be measured in, limit or not.
    Never inside a Slurm job: a user scope would leave the job's cgroup."""
    return not (os.environ.get(OFF_ENV) or os.environ.get("SLURM_JOB_ID"))


def limited(gate: dict, cfg) -> dict:
    """`gate` with this machine's limit and measuring mark; for the callers that run gates here,
    not on a worker."""
    lim = limit(cfg)
    gate = {**gate, KEY: lim} if lim else gate
    return {**gate, METER_KEY: True} if metered() else gate


def runtime_dir() -> str:
    """Where this user's systemd manager is reached from."""
    return f"{RUNTIME_ROOT}/{os.getuid()}"


def bus_env(env, bus: str | None):
    """`env` with `XDG_RUNTIME_DIR` set to `bus` where it lacks it (SPEC-0890)."""
    return {**env, "XDG_RUNTIME_DIR": bus} if bus and "XDG_RUNTIME_DIR" not in env else env


def user_name() -> str | None:
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except (KeyError, OSError):
        return None


def worker_metering(executor: str) -> str:
    """SPEC-0890: whether a job of this worker can meter its runs, and why not: `slurm`, `off`,
    `no_linger`, `no_user_manager` or `scope`, checked in that order. Without lingering the user
    manager stops with the SSH session and would take a running scope with it. Never raises."""
    if executor == "slurm" or os.environ.get("SLURM_JOB_ID"):
        return "slurm"
    if os.environ.get(OFF_ENV):
        return "off"
    try:
        user = user_name()
        if not user or not (Path(LINGER_DIR) / user).exists():
            return "no_linger"
        bus = runtime_dir()
        # the job's commands see PATH and HOME of this process, not its `XDG_RUNTIME_DIR`
        own = {k: os.environ[k] for k in ("PATH", "HOME") if k in os.environ}
        return "scope" if Path(bus).is_dir() and usable(bus_env(own, bus)) else "no_user_manager"
    except Exception:                               # noqa: BLE001 — never fails a job
        return "no_user_manager"


def describe(lim: dict) -> str:
    return (f"{lim['ram_mb'] / 1024:.1f} GB of RAM plus {lim['swap_mb'] / 1024:.1f} GB of swap, "
            f"{SETTING}")


def _argv(binary: str, lim: dict | None, policy: str, unit: str | None,
          command: list) -> list[str]:
    # no variable expansion: systemd-run would rewrite `$VAR` and `$$` in the command itself
    return [binary, "--user", "--scope", "--quiet", "--expand-environment=no",
            "--description=nightwright local run", *([f"--unit={unit}"] if unit else []),
            *(["-p", f"MemoryMax={lim['ram_mb']}M", "-p", f"MemorySwapMax={lim['swap_mb']}M"]
              if lim else []),
            "-p", f"OOMPolicy={policy}", "--", *command]


def _binary(name: str) -> str | None:
    return shutil.which(name) or shutil.which(name, path="/usr/bin:/bin")


def usable(env=None) -> bool:
    """Whether a scope with a memory limit works here, tried for real with `env` (the child's: it
    must reach the user bus). A success is kept, a failure is tried again after a minute."""
    env = os.environ if env is None else env
    binary = _binary("systemd-run")
    if not binary:
        return False
    key = (binary, env.get("XDG_RUNTIME_DIR"), env.get("DBUS_SESSION_BUS_ADDRESS"))
    with _LOCK:
        ok, at = _probed.get(key, (False, None))
        if ok or (at is not None and time.monotonic() - at < PROBE_RETRY_S):
            return ok
        try:
            p = subprocess.run(
                _argv(binary, {"ram_mb": MIN_MB, "swap_mb": MIN_MB}, "kill", None,
                      ["/bin/sh", "-c", _PROBE]),
                env=dict(env), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                timeout=PROBE_TIMEOUT_S)
            ok = p.returncode == 0 and p.stdout.strip() == str(MIN_MB * 2**20)
        except (OSError, subprocess.SubprocessError):
            ok = False
        _probed[key] = (ok, time.monotonic())
        return ok


def wrap(command: list, lim: dict | None, env, *, policy: str, meter: bool = False,
         runtime_dir: str | None = None) -> tuple[list, str | None]:
    """`(argv, scope unit)` that runs `command` under `lim`; `(command, None)` when there is no
    limit (and nothing to `meter`, SPEC-0884) or no scope can be had. `policy` is what an OOM kill does to the rest of the scope:
    `kill` ends all of it, `continue` leaves it running. `runtime_dir` (SPEC-0890, a worker): the
    user bus of an `env` that may lack `XDG_RUNTIME_DIR`. The caller then starts the returned
    argv with `bus_env(env, runtime_dir)`, and the command is started without the variable."""
    bus = bus_env(env, runtime_dir) if runtime_dir else env
    if not (lim or meter) or not usable(bus):
        return command, None
    if bus is not env:
        command = [_binary("env") or "/usr/bin/env", "-u", "XDG_RUNTIME_DIR", *command]
    unit = f"nw-local-{uuid.uuid4().hex[:12]}.scope"
    return _argv(_binary("systemd-run"), lim, policy, unit, command), unit


def oom_error(unit: str, lim: dict | None, *, wait_s: float = RESULT_WAIT_S,
              env=None) -> str | None:
    """Why the OOM killer ended scope `unit`, or None when it did not. For a scope whose command
    was SIGKILLed. A failed scope stays loaded with its result until it is reset, done here."""
    systemctl = _binary("systemctl")
    if not systemctl:
        return None

    def ctl(*args):
        return subprocess.run([systemctl, "--user", *args], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=PROBE_TIMEOUT_S, env=env)
    end = time.monotonic() + wait_s
    try:
        while True:                 # systemd may learn of the kill just after we reaped the command
            out = ctl("show", unit, "-p", "ActiveState,Result,MemoryPeak").stdout
            got = dict(ln.split("=", 1) for ln in out.splitlines() if "=" in ln)
            if got.get("ActiveState") in ("failed", "inactive") or time.monotonic() >= end:
                break
            time.sleep(0.1)
        if got.get("ActiveState") == "failed":
            ctl("reset-failed", unit)
    except (OSError, subprocess.SubprocessError):
        return None
    if got.get("Result") != "oom-kill":
        return None
    peak = got.get("MemoryPeak") or ""
    if not lim:                     # SPEC-0884: a scope that only measures
        at = f", at {int(peak) / 2**30:.1f} GB" if peak.isdigit() else ""
        return f"out of memory: killed because the machine ran out{at}"
    if peak.isdigit() and int(peak) < 0.95 * lim["ram_mb"] * 2**20:
        return (f"out of memory: killed because the machine ran out, at {int(peak) / 2**30:.1f} GB "
                f"and below its own limit ({describe(lim)})")
    return f"out of memory: killed at the local memory limit ({describe(lim)})"


def oom_logged(unit: str, lim: dict | None, *, wait_s: float = LOG_WAIT_S,
               env=None) -> str | None:
    """SPEC-0884: what systemd logged about scope `unit`, or None without an OOM kill. Under
    `OOMPolicy=continue` the unit's result stays clean and an emptied scope is gone, so
    `oom_error` cannot see the kill; this line is what is left of it."""
    journalctl = _binary("journalctl")
    if not journalctl:
        return None
    end = time.monotonic() + wait_s
    while True:                     # systemd may write it just after we reaped the command
        try:
            out = subprocess.run(
                [journalctl, "--quiet", "--no-pager", "--output=cat", f"--user-unit={unit}"],
                stdin=subprocess.DEVNULL, capture_output=True, text=True,
                timeout=PROBE_TIMEOUT_S, env=env).stdout
        except (OSError, subprocess.SubprocessError):
            return None
        if "OOM killer" in out:
            under = f", under its limit ({describe(lim)})" if lim else ""
            return f"out of memory: ended by the kernel's OOM killer{under}"
        if time.monotonic() >= end:
            return None
        time.sleep(0.2)
