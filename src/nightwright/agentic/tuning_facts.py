"""SPEC-0974: the facts setting advice reads: the system timeline, waits, machine samples, the
runs of the campaigns and the settings as they are now. Writes nothing."""
from __future__ import annotations

import datetime as dt

from . import gate_slots, store
from . import history as H
from . import local_memory as LM
from . import machine_history as MH
from . import system_timeline as ST
from . import tuning as T
from . import waits as WT
from . import workers as WK

LOOK_BACK = T.CHECK_FINAL               # the later check reads back this far
KEEP_RUNS = dt.timedelta(days=30)
LOCAL = "local"
_TIMES = ("start", "end", "job_start", "job_end")


def disabled_values(cfg) -> dict:
    """`{(setting, machine): value}` of the disabled workers: not advised now, but still set."""
    workers = (WK.normalize(cfg, dict(rec)) for rec in WK.read_strict(cfg))
    return {("test_slots", rec["name"]): rec["slots"] for rec in workers if not rec["enabled"]}


def slot_values(cfg) -> dict:
    """`{(setting, machine): value}` of the slot settings."""
    from . import profiles as PR
    out = {("agent_slots", LOCAL): PR.resolve_profile(cfg)["slots"],
           ("test_slots", LOCAL): gate_slots.settings(cfg)["slots"]}
    for rec in WK.read_strict(cfg):
        rec = WK.normalize(cfg, dict(rec))
        if rec["enabled"]:
            out[("test_slots", rec["name"])] = rec["slots"]
    return out


def _slurm_workers(cfg) -> set:
    """Workers that run jobs under Slurm, as set or as they last reported. Their machine rows are
    of whichever node ran a job, so only those with a test running say something about the room
    for the worker's slots (SPEC-0979)."""
    return {r.get("name") for r in WK.read_strict(cfg)
            if "slurm" in (r.get("executor"), r["info"].get("executor")
                           if isinstance(r.get("info"), dict) else None)}


def memory_value(cfg) -> int | None:
    """The run memory limit as set, also when asked from a shell that applies none."""
    got = LM.configured(cfg)
    return got["ram_mb"] if got else None


def _number(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _run(cid, rid, kind, rec: dict, start, end, machine, **extra) -> dict:
    res = rec.get("resources") if isinstance(rec.get("resources"), dict) else {}
    used = res.get("used") if isinstance(res.get("used"), dict) else {}
    limit = res.get("limit") if isinstance(res.get("limit"), dict) else {}
    peak = _number(used.get("max_rss_mb"))
    if kind == "gate" and machine == LOCAL:
        peak = _number(used.get("scope_peak_mb")) or peak
    message = str(res.get("oom") or "")
    if not message:                     # a gate with a limit says why in its log
        message = next((line.strip() for line in reversed(str(rec.get("tail") or "").splitlines())
                        if line.strip().startswith("out of memory:")), "")
    return {"id": f"{cid}:{rid}", "kind": kind, "start": start.isoformat(),
            "end": end.isoformat(), "machine": machine, "peak_mb": peak,
            "limit_mb": limit.get("ram_mb"), "oom_kills": used.get("oom_kills") or 0,
            "oom": message, "infra": rec.get("infra"), "timed_out": bool(rec.get("timed_out")),
            **extra}


def _ledger_runs(cid, event: dict):
    """The runs one `run.end` or `gate` ledger event holds."""
    ts = H._parse_ts(event.get("ts"))
    if ts is None:
        return
    if event.get("type") == "run.end":
        start = ts - dt.timedelta(seconds=_number(event.get("duration_s")) or 0)
        yield _run(cid, event.get("run_id"), "persona", event, start, ts,
                   event.get("worker") or LOCAL, role=event.get("persona"),
                   model=event.get("model"), backend=event.get("backend"),
                   cost=_number(event.get("cost_usd")) or 0.0)
        return
    began = H._parse_ts(event.get("started_at")) or ts
    seq = event.get("gate_seq") or f"s{event.get('seq')}"          # a synthetic gate has none
    at = {k: H._parse_ts(event.get(f"worker_{k}")) for k in ("started_at", "ended_at")}
    job = {"job": f"{cid}:g{seq}", "queue_s": _number(event.get("worker_wait_s")),
           "host": event.get("worker_host"),                        # SPEC-0979
           "job_start": at["started_at"] and at["started_at"].isoformat(),
           "job_end": at["ended_at"] and at["ended_at"].isoformat()}
    for n, result in enumerate(event.get("results") or []):
        if not isinstance(result, dict):
            continue
        end = began + dt.timedelta(seconds=_number(result.get("duration_s")) or 0)
        yield _run(cid, f"g{seq}.{n}", "gate", result, began, end,
                   event.get("worker") or LOCAL, **job)
        began = end


def read_runs(cfg, cache: dict, now) -> list:
    """The `Run`s of the last `KEEP_RUNS`. `cache` (`{runs, scanned}`, kept in the store) holds the
    few numbers of each; a ledger is read again only when its campaign changed."""
    runs, scanned = cache.setdefault("runs", {}), cache.setdefault("scanned", {})
    cutoff = now - KEEP_RUNS
    for st in store.list_campaigns(cfg, include_terminal=True):
        cid = st["id"]
        updated = H._parse_ts(st.get("updated_at"))
        if st.get("state") in store.TERMINAL_STATES and updated and updated < cutoff:
            continue
        mark = repr(H.campaign_signature(cfg, cid))
        if scanned.get(cid) == mark:
            continue
        for event in store.read_ledger(cfg, cid, types=["run.end", "gate"]):
            for row in _ledger_runs(cid, event):
                runs.setdefault(row["id"], row)
        scanned[cid] = mark
    for rid, row in list(runs.items()):
        if H._parse_ts(row["end"]) < cutoff:
            del runs[rid]
    return [T.Run(**{**r, **{k: H._parse_ts(r[k]) for k in _TIMES if r.get(k)}})
            for r in runs.values()]


def _samples(cfg, machine: str) -> list:
    file = None if machine == LOCAL else MH.named_path(cfg, machine)
    out = []
    for row in MH.read(cfg, file):
        at = H._parse_ts(row.get("at"))
        if at:
            out.append({**row, "at": at})
    return out


def collect(cfg, cache: dict, now: dt.datetime) -> list:
    """`[Slots, …, Memory]`, one per setting and machine."""
    now = H._aware(now)
    since = now - LOOK_BACK
    records = ST._records(cfg)[0].values()
    seen = H._parse_ts(ST.readcache.load(ST.state_path(cfg)).get("sampled_at")) or now
    periods, low, holds = {}, {}, []
    backends: dict = {}
    for rec in records:
        start = H._parse_ts(rec.get("start"))
        if not start:
            continue
        kind, what = rec.get("kind"), rec.get("what")
        end = H._parse_ts(rec.get("end"))
        if kind == "slots":
            periods.setdefault((rec.get("pool"), rec.get("machine")), []).append(
                (start, end or max(seen, start), what == "full", rec.get("limit")))
        elif kind == "resource" and what in ("low_disk", "low_temp"):
            low.setdefault(rec.get("machine"), []).append((start, end or now))
        elif kind == "usage" and what == "held":
            span = (start, end or now)
            holds.append((span, rec.get("refs") or []))
            backends.setdefault(rec.get("backend"), []).append(span)
    limits = [(p.start, min(p.end, now)) for p in WT.load_periods(cfg)]
    for p in WT.load_periods(cfg):
        backends.setdefault(p.backend, []).append((p.start, min(p.end, now)))
    limits += [span for span, _ in holds]
    waits: dict = {"campaign_slot": [], "gate_slot": [], "usage_limit": []}
    for row in WT.window_segments(cfg, since=since, now=now)[0]:
        for seg in row["segments"]:
            if seg["cause"] in waits:
                waits[seg["cause"]].append((row["campaign"], seg["start"], seg["end"]))
    held = waits["usage_limit"] + [(cid, a, b) for (a, b), refs in holds for cid in refs]
    runs = read_runs(cfg, cache, now)
    out, slurm = [], _slurm_workers(cfg)
    for (setting, machine), current in slot_values(cfg).items():
        agent = setting == "agent_slots"
        pool = "campaign" if agent else "gate"
        samples = _samples(cfg, machine)
        if machine in slurm:        # SPEC-0979: the rows of the nodes while they ran its tests
            samples = [s for s in samples if (s.get("tests") or 0) > 0]
        out.append(T.Slots(
            setting=setting, machine=machine, current=current,
            periods=periods.get((pool, machine), []), samples=samples,
            measured=machine == LOCAL or any(s.get("mem_available_mb") is not None
                                             for s in samples),
            waits=waits["campaign_slot" if agent else "gate_slot"], limits=limits,
            limited=held if agent else [],
            limited_backends=backends if agent else {},
            costs=[r for r in runs if r.kind == "persona"] if agent else [],
            runs=[r for r in runs if r.machine == machine
                  and r.kind == ("persona" if agent else "gate")],
            low=low.get(machine, []), top=WK.MAX_SLOTS if not agent else 10 ** 6,
            slurm=machine in slurm))
    out.append(T.Memory(current=memory_value(cfg), ram_mb=LM.total_ram_mb(),
                        runs=[r for r in runs if r.machine == LOCAL]))
    return out
