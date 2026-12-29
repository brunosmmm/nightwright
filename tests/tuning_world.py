"""SPEC-0974: a runner's machine with enough recorded use for one more test slot."""
import datetime as dt
import json

from nightwright.agentic import machine_history as MH
from nightwright.agentic import store as S
from nightwright.agentic import system_timeline as ST
from test_agentic_e2e import make_cfg, make_repo, script

CONFIG = """# my settings
timezone: America/New_York   # kept
agentic:
  # test slots on this box
  gates:
    slots: 2    # two for now
  local_memory_max: 60%
"""


def cfg_for(tmp_path, config=CONFIG):
    cfg = make_cfg(tmp_path, make_repo(tmp_path), script(tmp_path, []))
    cfg["cache_dir"] = str(tmp_path / "cache")
    S.agentic_dir(cfg).mkdir(parents=True, exist_ok=True)
    real = tmp_path / "dotfiles.yaml"
    real.write_text(config)
    link = tmp_path / "cfg" / "config.yaml"
    link.symlink_to(real)
    cfg["agentic"]["gates"] = {"slots": 2}
    return cfg


def record_use(cfg, now=None, slots=2):
    """Six days: the gate pool full for 6 hours, a gate run, and on two of them a 3 h wait."""
    now = now or dt.datetime.now().astimezone()
    records, samples = [], []
    for d in range(1, 7):
        start = (now - dt.timedelta(days=d)).replace(hour=10, minute=0, second=0, microsecond=0)
        records.append(ST._record(
            "slots", "full", start.isoformat(), end=(start + dt.timedelta(hours=6)).isoformat(),
            source="sample", pool="gate", machine="local", in_use=slots, limit=slots,
            subject=("gate", "local")))
        samples += [{"schema": MH.SCHEMA, "at": (start + dt.timedelta(hours=h)).isoformat(),
                     "span_s": 3600, "n": 120, "mem_available_mb": 9000, "cpu_busy": 0.4,
                     "mem_stall": 0.0, "io_stall": 0.0, "agents": 1, "tests": 1}
                    for h in range(6)]
    ST._append(cfg, records)
    MH.path(cfg).write_text("".join(json.dumps(r) + "\n" for r in samples))
    cid = "c1"
    day = lambda d, h: (now - dt.timedelta(days=d)).replace(
        hour=h, minute=0, second=0, microsecond=0).isoformat()
    S.create_campaign(cfg, {"id": cid, "state": "GATING", "priority": 3, "project": "P",
                            "spec_id": "SPEC-0001", "created_at": day(7, 1), "lean": {}})
    ledger = S.campaign_dir(cfg, cid) / "ledger.jsonl"
    with ledger.open("a") as f:
        for n, (kind, when, extra) in enumerate([
            ("wait", day(2, 10), {"cause": "gate_slot"}),
            ("transition", day(2, 13), {"from": "QUEUED", "to": "GATING", "reason": "x"}),
            ("wait", day(1, 10), {"cause": "gate_slot"}),
            ("gate", day(1, 14), {"gate_seq": 1, "ok": True, "started_at": day(1, 13),
                                  "duration_s": 600, "results": [
                                      {"name": "t", "ok": True, "duration_s": 600,
                                       "resources": {"used": {"max_rss_mb": 100,
                                                              "scope_peak_mb": 1500}}}]}),
        ]):
            f.write(json.dumps({"schema": "nw.ledger.event.v1", "ts": when, "seq": 100 + n,
                                "campaign": cid, "type": kind, "by": "tick", **extra}) + "\n")
    return now
