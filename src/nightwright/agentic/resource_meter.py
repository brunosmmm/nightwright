"""SPEC-0884: what a run and this machine use, read from kernel counter files.

Nothing here starts a process or lists processes. The process that already waits for a run reads
its cgroup while it waits (`RunMeter`), a Slurm job's cgroup is read by `gate_cgroup.Meter` with
the same readers (`read_cgroup`), and the system timeline takes `machine_sample`. A value whose
file is missing or unreadable is absent, never zero."""
from __future__ import annotations

import os
import time
from pathlib import Path

CGROUP_ROOT = "/sys/fs/cgroup"
PROC = "/proc"
SYS_BLOCK = "/sys/dev/block"
SCOPE = "local_scope"
PRESSED = {"cpu": 50.0, "memory": 10.0, "io": 40.0}     # `some avg60` at least this: under pressure
FIRST_READS = (0.5, 1.0, 2.0)       # a run is read this long after its start,
READ_S, READ_PRESSED_S = 5.0, 20.0  # then this often
SUMMED = ("disk_read_mb", "disk_write_mb", "oom_kills", "scope_cpu_s", "monitor_cpu_ms")


def _text(path) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return None


def _field(text: str | None, name: str) -> int | None:
    """The value of the `name value` line of a flat-keyed file."""
    for line in (text or "").splitlines():
        key, _, value = line.partition(" ")
        if key == name and value.strip().isdigit():
            return int(value)
    return None


def _some(path, key: str) -> float | None:
    """`key` of the `some` line of a pressure file."""
    for line in (_text(path) or "").splitlines():
        if line.startswith("some "):
            for part in line.split()[1:]:
                k, _, v = part.partition("=")
                if k == key:
                    try:
                        return float(v)
                    except ValueError:
                        return None
    return None


def pressed(proc=None) -> bool:
    """Whether the machine is under cpu, memory or io pressure."""
    base = Path(proc or PROC) / "pressure"
    return any((_some(base / name, "avg60") or 0.0) >= floor for name, floor in PRESSED.items())


def _stacked(device: str, sys_block) -> bool:
    """A device on top of others (dm-crypt, md): its bytes are counted again below it."""
    try:
        with os.scandir(Path(sys_block) / device / "slaves") as entries:
            return next(entries, None) is not None
    except OSError:
        return False


def read_cgroup(directory, *, sys_block=None) -> dict:
    """`{max_rss_mb, cpu_s, disk_read_mb, disk_write_mb, stall_s, oom_kills}` of one cgroup,
    each only when its file could be read."""
    d, out = Path(directory), {}
    peak = (_text(d / "memory.peak") or "").strip()
    if peak.isdigit():
        out["max_rss_mb"] = round(int(peak) / 2**20, 1)
    usec = _field(_text(d / "cpu.stat"), "usage_usec")
    if usec is not None:
        out["cpu_s"] = round(usec / 1e6, 3)
    io = _text(d / "io.stat")
    if io is not None:
        read = written = 0
        for line in io.splitlines():
            device, *pairs = line.split() or [""]
            if not device or _stacked(device, sys_block or SYS_BLOCK):
                continue
            got = dict(p.split("=", 1) for p in pairs if "=" in p)
            read += int(got["rbytes"]) if got.get("rbytes", "").isdigit() else 0
            written += int(got["wbytes"]) if got.get("wbytes", "").isdigit() else 0
        out["disk_read_mb"] = round(read / 2**20, 1)
        out["disk_write_mb"] = round(written / 2**20, 1)
    stall = {}
    for name in ("cpu", "memory", "io"):
        total = _some(d / f"{name}.pressure", "total")
        if total is not None:
            stall[name] = round(total / 1e6, 3)
    if stall:
        out["stall_s"] = stall
    kills = _field(_text(d / "memory.events"), "oom_kill")
    if kills is not None:
        out["oom_kills"] = kills
    return out


def scope_dir(pid: int, unit: str, *, proc=None, root=None) -> Path | None:
    """The directory of scope `unit`: the cgroup of `pid` once it ends in the unit's name, else
    the unit's directory under the user manager's `app.slice`."""
    root = Path(root or CGROUP_ROOT)
    for line in (_text(Path(proc or PROC) / str(pid) / "cgroup") or "").splitlines():
        if line.startswith("0::") and line.rstrip().endswith("/" + unit):
            return root / line[3:].strip().lstrip("/")
    uid = os.getuid()
    d = root / f"user.slice/user-{uid}.slice/user@{uid}.service/app.slice" / unit
    return d if d.is_dir() else None


class RunMeter:
    """The readings of one run's scope. `tick()` from the wait loop reads when one is due and
    keeps the last good value of each key: systemd removes an empty scope. Never raises."""

    def __init__(self, unit: str, pid: int, *, clock=time.monotonic):
        self.unit, self.pid, self.clock = unit, pid, clock
        self.dir: Path | None = None
        self.used: dict = {}
        self.cpu = 0.0                          # thread time the meter itself took
        self.start = clock()
        self.early = list(FIRST_READS)
        self.due = self.start + self.early.pop(0)

    def read(self) -> None:
        began = time.thread_time()
        try:
            if self.dir is None:
                self.dir = scope_dir(self.pid, self.unit)
            if self.dir is not None:
                self.used.update(read_cgroup(self.dir))
        except Exception:                       # noqa: BLE001 — never fails a run
            pass
        self.cpu += time.thread_time() - began

    def tick(self) -> None:
        now = self.clock()
        if now < self.due:
            return
        self.read()
        if self.early:
            self.due = max(now, self.start + self.early.pop(0))
            return
        began = time.thread_time()
        try:
            every = READ_PRESSED_S if pressed() else READ_S
        except Exception:                       # noqa: BLE001
            every = READ_S
        self.cpu += time.thread_time() - began
        self.due = now + every

    def finish(self, wall_s: float) -> dict | None:
        """One last reading, then what was read; None when nothing ever was."""
        self.read()
        if not self.used:
            return None
        return {**self.used, "wall_s": wall_s, "rss_scope": SCOPE,
                "monitor_cpu_ms": round(self.cpu * 1000, 3)}


def as_gate(used: dict) -> dict:
    """A local gate's scope reading under its own keys: `max_rss_mb`, `cpu_s` and `rss_scope`
    stay the `wait4` values, which the size suggestions read."""
    names = {"max_rss_mb": "scope_peak_mb", "cpu_s": "scope_cpu_s"}
    return {names.get(k, k): v for k, v in used.items() if k not in ("wall_s", "rss_scope")}


def merge(used: list) -> dict:
    """The meter's keys over several attempts of one gate: the peak is the maximum, the rest add
    up. `max_rss_mb`, `cpu_s`, `wall_s` and `rss_scope` are `gates.merge_used`'s."""
    out: dict = {}
    for u in used:
        for key, value in (u or {}).items():
            if key == "scope_peak_mb":
                out[key] = max(out.get(key, value), value)
            elif key in SUMMED:
                out[key] = round(out.get(key, 0) + value, 3)
            elif key == "stall_s":
                got = out.setdefault(key, {})
                for name, s in value.items():
                    got[name] = round(got.get(name, 0) + s, 3)
    return out


def difference(before: dict, after: dict) -> dict:
    """What the disk, stall and kill counters of one cgroup grew by between two readings."""
    out = {}
    for key in ("disk_read_mb", "disk_write_mb", "oom_kills"):
        if key in before and key in after:
            out[key] = round(max(after[key] - before[key], 0), 3)
    stall = {n: round(max(s - before["stall_s"][n], 0), 3)
             for n, s in after.get("stall_s", {}).items() if n in before.get("stall_s", {})}
    if stall:
        out["stall_s"] = stall
    return out


# ---- the machine ------------------------------------------------------------------------------

STALLS = {"cpu_stall": "cpu", "mem_stall": "memory", "io_stall": "io"}


def _cpu_jiffies(proc: Path) -> list | None:
    """`[busy, total]` of the `cpu` line of `/proc/stat`."""
    fields = (_text(proc / "stat") or "").split("\n", 1)[0].split()
    if len(fields) < 9 or fields[0] != "cpu":
        return None
    try:
        v = [int(x) for x in fields[1:9]]
    except ValueError:
        return None
    return [sum(v) - v[3] - v[4], sum(v)]           # not idle, not iowait


def _mem_available_mb(proc: Path) -> int | None:
    for line in (_text(proc / "meminfo") or "").splitlines():
        fields = line.split()
        if len(fields) > 1 and fields[0] == "MemAvailable:" and fields[1].isdigit():
            return int(fields[1]) // 1024
    return None


def machine_sample(previous: dict | None, elapsed_s: float | None, *, proc=None):
    """`(values, readings, rebooted)`: the machine now, the counters to pass as `previous` next
    time, and whether a counter went back. None without `/proc/meminfo`."""
    base = Path(proc or PROC)
    if _text(base / "meminfo") is None:
        return None
    previous = previous or {}
    values, readings, rebooted = {}, {}, False
    available = _mem_available_mb(base)
    if available is not None:
        values["mem_available_mb"] = available
    cpu = _cpu_jiffies(base)
    if cpu:
        readings["cpu"] = cpu
        old = previous.get("cpu")
        if old:
            busy, total = cpu[0] - old[0], cpu[1] - old[1]
            if total < 0:
                rebooted = True
            elif total > 0:
                values["cpu_busy"] = round(min(max(busy / total, 0.0), 1.0), 4)
    for key, name in STALLS.items():
        total = _some(base / "pressure" / name, "total")
        if total is None:
            continue
        readings[key] = total
        old = previous.get(key)
        if old is None:
            continue
        if total < old:
            rebooted = True
        elif elapsed_s and elapsed_s > 0:
            values[key] = round(min((total - old) / 1e6 / elapsed_s, 1.0), 4)
    if rebooted:                                    # no share across a reboot
        values = {k: v for k, v in values.items() if k == "mem_available_mb"}
    return values, readings, rebooted
