"""SPEC-0884: a memory kill in a persona run or a campaign gate, written to the runner journal
(`oom_kill` rows) when the ledger records it; the system timeline shows it from there."""
from __future__ import annotations

from pathlib import Path

from . import store


def _kill(result: dict) -> tuple:
    """`(count, message)` of the memory kills of a run or gate record; `(0, None)` for none."""
    res = result.get("resources") if isinstance(result.get("resources"), dict) else {}
    used = res.get("used") if isinstance(res.get("used"), dict) else {}
    count = used.get("oom_kills") or 0
    message = res.get("oom")
    if result.get("infra") == "oom" and not message:
        tail = str(result.get("tail") or "").strip().splitlines()
        message = tail[-1] if tail else "out of memory"
    if message or result.get("infra") == "oom":
        count = max(count, 1)
    return count, str(message)[:300] if message else None


def note(cfg, campaign: str, type: str, rec: dict) -> None:
    """One row per killed run or gate of the ledger event `rec`. Never raises."""
    try:
        if type == "run.end":
            found = [(f"persona {rec.get('persona')}", rec.get("run_id"), rec)]
        else:
            found = [(f"gate {r.get('name')}",
                      Path(r["log"]).with_suffix(".json").name if r.get("log") else None, r)
                     for r in rec.get("results") or [] if isinstance(r, dict)]
        for what, run_id, result in found:
            count, message = _kill(result)
            if not count:
                continue
            from . import queue as Q
            project = rec.get("project") or store.read_state(cfg, campaign).get("project")
            Q.journal(cfg, "oom_kill", campaign=campaign, project=project,
                      machine=result.get("worker") or rec.get("worker") or "local", what=what,
                      run_id=run_id, count=count, message=message)
    except (Exception, SystemExit):             # noqa: BLE001 — never fails a ledger write
        pass
