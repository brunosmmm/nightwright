"""SPEC-0890: a worker job samples its box while it runs.

The process that does the job's work (`worker run-job`, or the local executor's `gate-job`) runs
one `Sampler` thread. Jobs on one box share the box's files (`machine_history.box_sample`), so
they give one row per interval between them, and each job's `done` frame carries the rows the
coordinator does not hold yet.

SPEC-0907: the box goes on being sampled between jobs. `ensure_idle` leaves one idle sampler
(`python -m nightwright.agentic.worker_samples`, in a session of its own) per host and data
directory; it holds `machine-sampler-<host>.lock`. Nothing here lists processes, a sample of the
box starts none, and nothing here fails a job.

SPEC-0963: an `@reboot` line in the worker user's crontab starts that sampler again after the box
restarts, and the sampler goes on however long no job comes.

SPEC-0964: under Slurm the idle sampler also has the other nodes sampled
(`machine_history.node_sample`, its one subprocess), and `node_rows` gives a frame those rows.

SPEC-0969: where the user lingers, a job also leaves an enabled systemd user unit that runs the
sampler when the user manager starts. nw writes it itself and runs no `systemctl`.

SPEC-0972: the runner also asks the box to start a sampler that does not run (`idle_on`), and the
boot under which the restart line was written and the one in which it last ran are kept, so that a
restart which did not run it is seen."""
from __future__ import annotations

import datetime as dt
import fcntl
import hashlib
import itertools
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import nightwright

from .. import buildid
from . import history as H
from . import machine_history as MH
from . import runproc
from . import store

WAKE_S = 5.0
ROWS_MAX = 1000
AFTER_ROWS_MAX = 5000               # SPEC-0907: rows of a `done` frame after `machine_after`
NODE_ROWS_MAX = 5000                # SPEC-0964: node rows of a `done` frame, in whole samples
AFTER_HOSTS_MAX = MH.HELD_HOSTS_MAX
_JOIN_S = 10.0
IDLE_S = 120.0
OFF_ENV = "NW_IDLE_SAMPLES"
MODULE = "nightwright.agentic.worker_samples"
_LOCK_TRIES, _LOCK_RETRY_S = 5, 0.05
CRONTAB_ENV = "NW_CRONTAB"
CRONTAB_TIMEOUT_S = 10.0
_MARK = "# nightwright idle samples "     # SPEC-0963: ends nw's crontab line, with the data dir
LINGER_ENV = "NW_LINGER_DIR"              # SPEC-0969: tests; empty means nobody lingers
PROC_ENV = "NW_PROC_DIR"                  # SPEC-0972: tests
BOOT_GRACE_S = 300.0                      # SPEC-0972: cron may not have run the line yet


def host_name() -> str:
    """This host's name, safe in a file name."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", socket.gethostname()) or "localhost"


def lock_path(cfg, host: str) -> Path:
    """Held by the host's idle sampler; its time is the last job's, its text the slot limit."""
    return store.agentic_dir(cfg) / f"machine-sampler-{host}.lock"


def counts(cfg, executor: str, slots: int) -> dict:
    """`{agents, tests}`: the persona and gate jobs whose job process runs on this host. Under
    `local` the tests are the held gate slots below `slots`; Slurm takes no slot, so there they
    are the running gate jobs of this host. SPEC-0907: `busy` is there when any job process of
    this host is alive, or a claimed job has none yet and its `job.lock` is held."""
    from . import gate_slots
    from . import worker as W
    from . import worker_job as WJ
    me = socket.gethostname()
    found = {"persona": 0, "gate": 0}
    busy = False
    jd = W.jobs_dir(cfg)
    for job in jd.iterdir() if jd.is_dir() else []:
        if (job / "result.json").exists():
            continue                            # finished: not worth reading
        proc = runproc.read_json(job / "proc.json") or {}
        if not proc and WJ._lock_held(job):
            busy = True                         # `submit` still reads the bundle, or `gate-job`
        if proc.get("host") != me or not WJ._pid_alive(proc):
            continue
        busy = True
        kind = (runproc.read_json(job / "job.json") or {}).get("kind")
        if kind in found:
            found[kind] += 1
    tests = found["gate"] if executor == "slurm" else \
        sum(1 for h in gate_slots.held(cfg, None) if h["slot"] < slots)
    return {"agents": found["persona"], "tests": tests, **({"busy": True} if busy else {})}


def _after(payload: dict) -> dict | None:
    """`payload.machine_after` as `{host: time}`; None when it is absent or not usable (an older
    coordinator), which gives the frame SPEC-0890 gives."""
    given = payload.get("machine_after")
    if not isinstance(given, dict) or len(given) > AFTER_HOSTS_MAX:
        return None
    out = {host: H._parse_ts(at) if isinstance(at, str) else None for host, at in given.items()}
    return None if None in out.values() else out


class Sampler:
    def __init__(self, cfg, executor: str, payload: dict):
        from . import gate_slots
        self.cfg, self.executor, self.host = cfg, executor, host_name()
        self.slots = payload.get("host_slots") or gate_slots.settings(cfg)["slots"]
        self.after = _after(payload)
        self.since = dt.datetime.now().astimezone().replace(microsecond=0)
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True, name="nw-samples")
        self._thread.start()

    def tick(self) -> None:
        try:
            MH.mark_job(self.cfg, self.host)    # SPEC-0907: no idle row over this time
            MH.box_sample(self.cfg, self.host,
                          lambda: counts(self.cfg, self.executor, self.slots),
                          dt.datetime.now().astimezone())
        except Exception:                       # noqa: BLE001 — never fails a job
            pass

    def _run(self) -> None:
        while True:                             # at least once, however short the job
            self.tick()
            if self._stop.wait(WAKE_S):
                return

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(_JOIN_S)
        try:
            MH.mark_job(self.cfg, self.host)
        except Exception:                       # noqa: BLE001 — never fails a job
            pass

    def rows(self) -> list:
        """Stop sampling; the rows of the `done` frame. With `machine_after`, the rows newer
        than the named time, of this host and of each host that has an idle sampler's lock file,
        the newest `AFTER_ROWS_MAX`. Without it, this host's rows since the job started, the
        newest `ROWS_MAX`."""
        try:
            self.stop()
            if self.after is None:
                return [r for r in MH.read(self.cfg, MH.named_path(self.cfg, self.host))
                        if H._parse_ts(r["at"]) >= self.since][-ROWS_MAX:]
            locks = store.agentic_dir(self.cfg).glob("machine-sampler-*.lock")
            hosts = {self.host} | {p.name.removeprefix("machine-sampler-").removesuffix(".lock")
                                   for p in locks}
            found = []
            for host in sorted(hosts):
                after = self.after.get(host)
                found += [r for r in MH.read(self.cfg, MH.named_path(self.cfg, host))
                          if after is None or H._parse_ts(r["at"]) > after]
            found.sort(key=lambda r: H._parse_ts(r["at"]))
            return found[-AFTER_ROWS_MAX:]
        except Exception:                       # noqa: BLE001 — never fails a job
            return []

    def node_rows(self) -> list:
        """SPEC-0964: with `machine_after`, this data directory's node rows newer than the time
        it names for them, oldest first: whole samples up to `NODE_ROWS_MAX` rows, and at least
        one sample. The rest comes with a later job. A row's time is that of its last sample
        (`MH._until`), as in `MH.held`: a merged row goes while any of it is newer."""
        try:
            if self.after is None:
                return []
            after = self.after.get(MH.HELD_NODES)
            found = sorted(((MH._until(r), r)
                            for r in MH.read(self.cfg, MH.node_path(self.cfg))),
                           key=lambda x: x[0])
            out: list = []
            for at, sample in itertools.groupby(found, key=lambda x: x[0]):
                if after is not None and at <= after:
                    continue
                rows = [r for _, r in sample]
                if out and len(out) + len(rows) > NODE_ROWS_MAX:
                    break
                out += rows
            return out
        except Exception:                       # noqa: BLE001 — never fails a job
            return []


def start(cfg, executor: str, payload: dict) -> Sampler | None:
    """A running `Sampler`, or None when it cannot be had."""
    try:
        return Sampler(cfg, executor, payload)
    except Exception:                           # noqa: BLE001 — never fails a job
        return None


# ---- SPEC-0907: the idle sampler -------------------------------------------------------------

def ensure_idle(cfg, slots: int | None, *, keep: bool = False) -> None:
    """A job came to this host: say so in the idle sampler's lock file, with the job's slot
    limit (None: the host's own; with `keep`, a persona job, the value already there stays),
    and start the sampler when nobody holds the file. SPEC-0963, SPEC-0969: the restart line
    and the boot unit are made sure of first; with the sampler turned off, all are ended
    instead. Never raises."""
    try:
        if os.environ.get(OFF_ENV) == "0":
            _turn_off(cfg, host_name())
            return
        from . import gate_slots
        host = host_name()
        MH.mark_job(cfg, host)                  # the claim and spool are job time too
        _set_restart(cfg, host, on=True)
        _set_unit(cfg)
        fd = os.open(lock_path(cfg, host), os.O_RDWR | os.O_CREAT, 0o644)
        try:
            os.utime(fd)
            if not (keep and os.fstat(fd).st_size):
                data = str(slots or gate_slots.settings(cfg)["slots"]).encode("ascii")
                os.pwrite(fd, data, 0)
                os.ftruncate(fd, len(data))
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except OSError:
                return                          # one runs
        finally:
            os.close(fd)                        # drops the probe's flock
        _spawn(cfg)
    except Exception:                           # noqa: BLE001 — never fails a job
        pass


def idle_on(cfg) -> None:
    """SPEC-0972: `nw worker idle-on`: start this host's idle sampler where a job left its lock
    file and no process holds it. The file is neither created nor changed. Never raises."""
    try:
        if os.environ.get(OFF_ENV) == "0":
            return
        fd = os.open(lock_path(cfg, host_name()), os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except OSError:
            return                              # one runs
        finally:
            os.close(fd)                        # drops the probe's flock
        _spawn(cfg)
    except Exception:                           # noqa: BLE001 — no lock file, or no sampler
        pass


def _spawn(cfg) -> None:
    env = {**os.environ, "NW_DATA_DIR": str(cfg["data_dir"])}
    if cfg.get("config_dir"):
        env["NW_CONFIG_DIR"] = str(cfg["config_dir"])
    subprocess.Popen([sys.executable, "-m", MODULE], env=env, cwd="/",
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)


# ---- SPEC-0963: the restart line -------------------------------------------------------------

def restart_path(cfg, host: str) -> Path:
    """Held while the crontab is read and written; its text is the last outcome."""
    return store.agentic_dir(cfg) / f"machine-restart-{host}"


def crontab_command() -> str | None:
    """`NW_CRONTAB` when set (empty: none), else `crontab` from `PATH`; None when there is no
    such command."""
    given = os.environ.get(CRONTAB_ENV)
    if given is None:
        return shutil.which("crontab")
    return shutil.which(given) if given else None


def _cron_escape(text: str) -> bytes:
    return os.fsencode(text.replace("%", "\\%"))  # cron reads a bare `%` as a line break


def _mark(cfg) -> bytes:
    """What ends nw's line for this data directory."""
    return _cron_escape(_MARK + str(cfg["data_dir"]))


def restart_line(cfg) -> bytes | None:
    """nw's crontab line; None for a path that one line cannot hold."""
    env = {"NW_DATA_DIR": str(cfg["data_dir"])}
    if cfg.get("config_dir"):
        env["NW_CONFIG_DIR"] = str(cfg["config_dir"])
    if any(c in path for path in (sys.executable, *env.values()) for c in "\r\n"):
        return None
    words = " ".join(f"{k}={shlex.quote(v)}" for k, v in env.items())
    command = (f"@reboot cd / && {words} {shlex.quote(sys.executable)} -m {MODULE} --start"
               " >/dev/null 2>&1 ")
    return _cron_escape(command) + _mark(cfg)


# ---- SPEC-0972: whether the restart line ran --------------------------------------------------

def boot_path(cfg, host: str) -> Path:
    """`{"line": boot, "ran": boot}`: the boot under which nw's line was written, and the one in
    which it last ran. Written under the host's `restart_path` flock."""
    return store.agentic_dir(cfg) / f"machine-boot-{host}"


def _proc_file(name: str) -> str | None:
    try:
        return (Path(os.environ.get(PROC_ENV) or "/proc") / name).read_text(
            encoding="ascii", errors="replace").strip() or None
    except OSError:
        return None


def _boot_id() -> str | None:
    return _proc_file("sys/kernel/random/boot_id")


def _uptime_s() -> float | None:
    try:
        return float((_proc_file("uptime") or "").split()[0])
    except (ValueError, IndexError):
        return None


def _read_boot(cfg, host: str) -> dict:
    try:
        found = json.loads(boot_path(cfg, host).read_text(encoding="ascii"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _write_boot(cfg, host: str, state: dict) -> None:
    _replace(boot_path(cfg, host), lambda temp: temp.write_text(json.dumps(state), "ascii"))


def _note_line(cfg, host: str, *, added: bool) -> None:
    """The line is in the crontab; `added`: it was not before. Never raises."""
    try:
        boot = _boot_id()
        if boot is None:
            return
        state = _read_boot(cfg, host)
        if added:
            _write_boot(cfg, host, {"line": boot, "ran": None})
        elif not state.get("line"):
            _write_boot(cfg, host, {**state, "line": boot})
    except OSError:
        pass                                    # not judged until a later job writes it


def _note_ran(cfg, host: str) -> None:
    """The crontab line runs: in this boot. Nothing where nw never wrote one. Never raises."""
    try:
        boot = _boot_id()
        if boot is None:
            return
        fd = os.open(restart_path(cfg, host), os.O_RDWR)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            _write_boot(cfg, host, {**_read_boot(cfg, host), "ran": boot})
        finally:
            os.close(fd)                        # drops the flock
    except OSError:
        pass


def _restart_missed(cfg, host: str) -> bool:
    """Whether the box restarted after the line was written and this boot did not run it. False
    where the boot id or the uptime cannot be read."""
    boot, up = _boot_id(), _uptime_s()
    if boot is None or up is None or up < BOOT_GRACE_S:
        return False
    state = _read_boot(cfg, host)
    return bool(state.get("line")) and boot not in (state["line"], state.get("ran"))


def _rewrite(command: str, mark: bytes, line: bytes | None) -> tuple[bool, bool]:
    """Make `line` (None: no line) the one line in the crontab that ends with `mark`, as its
    first line; every other line stays byte for byte. `(done, had)`: `done` is False when the
    crontab could not be read or written, `had` whether `line` was in it already; it is written
    only when its text differs."""
    opts = {"env": {**os.environ, "LC_ALL": "C"}, "capture_output": True,
            "timeout": CRONTAB_TIMEOUT_S}
    got = subprocess.run([command, "-l"], stdin=subprocess.DEVNULL, **opts)
    if got.returncode == 0:
        text = got.stdout
    elif b"no crontab for" in got.stderr:
        text = b""
    else:
        return False, False
    old = text.split(b"\n")
    had = line in old
    lines = [ln for ln in old if not (ln.startswith(b"@reboot ") and ln.endswith(mark))]
    if line is not None:
        lines.insert(0, line)
    new = b"\n".join(lines)
    if new and not new.endswith(b"\n"):
        new += b"\n"
    if new == text:
        return True, had
    return subprocess.run([command, "-"], input=new, **opts).returncode == 0, had


def _set_restart(cfg, host: str, *, on: bool) -> bool:
    """Put nw's line in the user's crontab (`on`) or take it out, under the host's `flock`, and
    keep the outcome. False when that could not be done; True too where there is no `crontab`
    command, so nothing to do. Never raises."""
    try:
        command = crontab_command()
        if command is None:
            return True
        path = restart_path(cfg, host)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            done = had = False
            try:
                line = restart_line(cfg) if on else None
                if line is not None or not on:
                    done, had = _rewrite(command, _mark(cfg), line)
            except (OSError, subprocess.SubprocessError):
                pass
            if done and on:                     # SPEC-0972
                _note_line(cfg, host, added=not had)
            elif done:
                boot_path(cfg, host).unlink(missing_ok=True)
            data = b"refused" if not done else b"cron" if on else b""
            os.pwrite(fd, data, 0)
            os.ftruncate(fd, len(data))
            return done
        finally:
            os.close(fd)                        # drops the flock
    except Exception:                           # noqa: BLE001 — never fails a job
        return False


# ---- SPEC-0969: the boot unit ----------------------------------------------------------------

def lingers() -> bool:
    """Whether this user's systemd manager starts when the box starts, with no login."""
    from . import local_memory as LM
    base = os.environ.get(LINGER_ENV)
    if base is None:
        base = LM.LINGER_DIR
    user = LM.user_name()
    return bool(base and user) and os.path.exists(os.path.join(base, user))


def unit_paths(cfg) -> tuple[Path, Path]:
    """The boot unit of this data directory and its `default.target` link."""
    from . import runner_unit
    digest = hashlib.sha256(os.fsencode(str(cfg["data_dir"]))).hexdigest()[:12]
    name = f"nw-idle-samples-{digest}.service"
    base = runner_unit.unit_dir()
    return base / name, base / "default.target.wants" / name


def unit_text(cfg) -> bytes | None:
    """The boot unit; None for a path that it cannot hold."""
    env = {"NW_DATA_DIR": str(cfg["data_dir"])}
    if cfg.get("config_dir"):
        env["NW_CONFIG_DIR"] = str(cfg["config_dir"])
    if any(c in path for path in (sys.executable, *env.values()) for c in "\r\n") \
            or any(c in sys.executable for c in '$"\\'):
        return None

    def quoted(value: str) -> str:
        return value.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%")

    lines = [
        f"# Generated by nightwright: idle samples of {cfg['data_dir']}",
        "[Unit]",
        "Description=nightwright idle samples",
        "[Service]",
        "Type=simple",                  # the sampler itself: `--start` would leave a child
        "WorkingDirectory=/",           # `-m` imports from it, else the user's home
        *(f'Environment="{key}={quoted(value)}"' for key, value in env.items()),
        f'ExecStart="{sys.executable.replace("%", "%%")}" -m {MODULE}',
        "[Install]",
        "WantedBy=default.target",
    ]
    return os.fsencode("\n".join(lines) + "\n")


def _replace(path: Path, make) -> None:
    """`make(temp)` beside `path`, then rename that over `path`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}-{threading.get_ident()}.tmp")
    temp.unlink(missing_ok=True)
    try:
        make(temp)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _set_unit(cfg) -> None:
    """Where the user lingers, make the boot unit and its link what they should be; one that
    already is, is not written. Never raises."""
    try:
        text = unit_text(cfg) if lingers() else None
        if text is None:
            return
        unit, link = unit_paths(cfg)
        if not (unit.is_file() and unit.read_bytes() == text):
            _replace(unit, lambda temp: temp.write_bytes(text))
        target = f"../{unit.name}"
        if not (link.is_symlink() and os.readlink(link) == target):
            _replace(link, lambda temp: temp.symlink_to(target))
    except Exception:                           # noqa: BLE001 — never fails a job
        pass


def _remove_unit(cfg) -> bool:
    """Remove the link and the unit file, each whatever became of the other; False when one
    that is there stays. Never raises."""
    try:
        unit, link = unit_paths(cfg)
        done = True
        for path in (link, unit):
            try:
                path.unlink()
            except OSError:
                done = done and not os.path.lexists(path)
        return done
    except Exception:                           # noqa: BLE001 — reported as not done
        return False


def _has_unit(cfg) -> bool:
    try:
        unit, link = unit_paths(cfg)
        return lingers() and unit.is_file() and link.is_symlink()
    except Exception:                           # noqa: BLE001 — `info` never fails on it
        return False


def _turn_off(cfg, host: str) -> None:
    """Remove the boot unit, the host's lock file, so a running sampler ends at its next wake,
    and nw's line where this box ever had one."""
    _remove_unit(cfg)
    lock_path(cfg, host).unlink(missing_ok=True)
    if restart_path(cfg, host).exists():
        _set_restart(cfg, host, on=False)


def idle_off(cfg) -> bool:
    """`nw worker idle-off`: end this host's idle sampler and remove the restart line and the
    boot unit; the rows stay. False when any of them could not be done. Never raises."""
    try:
        host = host_name()
        lock_path(cfg, host).unlink(missing_ok=True)
        cron = _set_restart(cfg, host, on=False)
        unit = _remove_unit(cfg)
        return cron and unit
    except Exception:                           # noqa: BLE001 — reported as not done
        return False


def idle_restart(cfg) -> str:
    """Whether this box starts its sampler after a restart, read without running or writing
    anything: `off`; `cron` (the last crontab outcome, and no restart was missed); `unit`
    (SPEC-0969: the user lingers and the boot unit is there); `cron_missed` (SPEC-0972: the
    crontab took the line but the last restart did not run it); else `no_crontab`, `refused` or
    `not_yet`."""
    if os.environ.get(OFF_ENV) == "0":
        return "off"
    command = crontab_command()
    last = ""
    if command is not None:
        try:
            last = restart_path(cfg, host_name()).read_text(encoding="ascii", errors="replace")
        except OSError:
            pass
    missed = last == "cron" and _restart_missed(cfg, host_name())
    if last == "cron" and not missed:
        return "cron"
    if _has_unit(cfg):
        return "unit"
    if missed:
        return "cron_missed"
    if command is None:
        return "no_crontab"
    return "refused" if last == "refused" else "not_yet"


def _hold(path: Path) -> int | None:
    """The lock file, flocked for this process's life; None when it is gone or another sampler
    holds it. Tried a few times: a job's probe holds it for a moment."""
    try:
        fd = os.open(path, os.O_RDWR)
    except OSError:
        return None
    for _ in range(_LOCK_TRIES):
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError:
            time.sleep(_LOCK_RETRY_S)
    os.close(fd)
    return None


def _stamp() -> tuple:
    """What the installed files look like, by `stat` alone: the build id is only worked out
    again (which may run git) when this differs."""
    found = []
    for directory, subdirs, files in os.walk(Path(nightwright.__file__).parent):
        subdirs[:] = [d for d in subdirs if d != "__pycache__"]
        for name in files:
            path = os.path.join(directory, name)
            try:
                st = os.stat(path)
            except OSError:
                continue
            found.append((path, st.st_mtime_ns, st.st_size, st.st_ino))
    return tuple(sorted(found))


class _Idle:
    """The idle sampler's state between wakes; `fd` holds its lock file."""

    def __init__(self, cfg, host: str, fd: int):
        self.cfg, self.host, self.fd = cfg, host, fd
        self.stamp, self.build = _stamp(), buildid.local()

    def _changed(self) -> bool:
        """Whether another build is installed now. Not asked while a worker update runs."""
        from . import worker as W
        if (W.worker_dir(self.cfg) / "updating").exists():
            return False
        stamp = _stamp()
        if stamp == self.stamp:
            return False
        build = buildid.local()
        self.stamp = stamp
        return build != self.build

    def _slots(self) -> int:
        from . import gate_slots
        try:
            return int(os.pread(self.fd, 32, 0))
        except ValueError:
            return gate_slots.settings(self.cfg)["slots"]

    def wake(self, now: dt.datetime) -> str | None:
        """One wake: why the sampler ends (`gone`: no data directory, `removed`: no lock file,
        `changed`: other code is installed), else None after sampling the box."""
        if not Path(self.cfg["data_dir"]).is_dir():
            return "gone"
        held = os.fstat(self.fd)
        try:
            if os.stat(lock_path(self.cfg, self.host)).st_ino != held.st_ino:
                return "removed"
        except OSError:
            return "removed"
        try:
            if self._changed():
                return "changed"
        except Exception:                       # noqa: BLE001 — half an install: ask again
            pass
        try:
            from . import executors as EX
            executor, slots = EX.configured(self.cfg), self._slots()
            MH.box_sample(self.cfg, self.host, lambda: counts(self.cfg, executor, slots), now)
        except Exception:                       # noqa: BLE001 — a failed sample ends nothing
            pass
        try:
            from . import executors as EX
            if EX.configured(self.cfg) == "slurm":
                MH.node_sample(self.cfg, self.host, now)        # SPEC-0964
        except Exception:                       # noqa: BLE001 — a failed sample ends nothing
            pass
        return None


def idle(cfg, *, clock=None, wake_s: float = IDLE_S, stop: threading.Event | None = None) -> str:
    """Sample this host's box every `wake_s` until there is a reason to end (`_Idle.wake`), and
    return it: also `held` (another sampler runs) and `stopped` (`stop` was set)."""
    clock = clock or (lambda: dt.datetime.now().astimezone())
    stop = stop or threading.Event()
    host = host_name()
    fd = _hold(lock_path(cfg, host))
    if fd is None:
        return "held"
    try:
        state = _Idle(cfg, host, fd)
        while True:
            why = state.wake(clock())
            if why:
                return why
            if stop.wait(wake_s):
                return "stopped"
    finally:
        os.close(fd)                            # drops the flock


def main(argv: list[str] | None = None) -> int:
    from ..config import load_config
    if "--start" in (sys.argv[1:] if argv is None else argv):   # SPEC-0963: the crontab line
        cfg = load_config()
        _note_ran(cfg, host_name())                             # SPEC-0972
        if lock_path(cfg, host_name()).exists():
            _spawn(cfg)
        return 0
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
    # half a second over: a wake a hair early would miss a row that is 120 s apart under pressure
    if idle(load_config(), wake_s=IDLE_S + 0.5) == "changed":
        try:
            os.execv(sys.executable, [sys.executable, "-m", MODULE])
        except OSError:
            return 1                            # the next job starts another
    return 0


if __name__ == "__main__":
    sys.exit(main())
