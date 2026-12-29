"""SPEC-0974: the record of setting advice (`<agentic>/tuning.json`), its recompute, and the only
writes of a setting: `apply` and `undo`, run by a person. No runner step or prompt calls them."""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import os
import secrets

from ..config import DEFAULT_CONFIG, _load_yaml
from ..export import _atomic_write
from . import config_edit, gate_slots, store
from . import history as H
from . import tuning as T
from . import tuning_facts as TF
from . import workers as WK

SCHEMA = "nw.tuning.v1"
EVERY = dt.timedelta(hours=1)
QUIET = dt.timedelta(days=14)           # a dismissed setting and direction is not offered again
KEEP = dt.timedelta(days=90)
SHOWN = dt.timedelta(days=14)           # an applied change stays on the home page this long


class Refused(Exception):
    pass


def path(cfg):
    return store.agentic_dir(cfg) / "tuning.json"


def _now(now=None) -> dt.datetime:
    return H._aware(now or dt.datetime.now().astimezone())


@contextlib.contextmanager
def _locked(cfg):
    lock = store.agentic_dir(cfg) / "tuning.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)                    # drops the flock


def load(cfg) -> dict:
    try:
        doc = json.loads(path(cfg).read_text(encoding="utf-8"))
        if doc.get("schema") == SCHEMA:
            return doc
    except (OSError, ValueError, AttributeError):
        pass
    return {"schema": SCHEMA, "computed_at": None, "findings": [], "records": {}}


def _save(cfg, doc) -> None:
    _atomic_write(path(cfg), json.dumps(doc), encoding="utf-8")


def fresh(cfg) -> dict:
    """`cfg` with the `agentic` section as `config.yaml` holds it now (`cfg` without the file)."""
    if not os.path.exists(_config_path(cfg)):
        return cfg
    user = _load_yaml(os.path.join(cfg["config_dir"], "config.yaml"), {}).get("agentic")
    return {**cfg, "agentic": {**DEFAULT_CONFIG["agentic"], **(user or {})}}


# ---- recompute --------------------------------------------------------------------------------

def _direction(row) -> str:
    return "up" if row["to"] > row["from"] else "down"


def _newest(rec) -> dt.datetime:
    return max(filter(None, (H._parse_ts(rec.get(k)) for k in
                             ("created_at", "applied_at", "undone_at", "dismissed_at",
                              "expired_at"))))


def reconcile(doc: dict, facts: list, now, disabled: dict | None = None) -> None:
    """Fold the findings of `facts` into the records of `doc`. `disabled` holds the values of the
    settings that have no facts for now; an applied change still in place there waits its check."""
    records, findings = doc.setdefault("records", {}), []
    offered = set()
    for f in facts:
        row = T.finding(f, now)
        if row["kind"] == "recommend":
            direction = _direction(row)
            same = [(i, r) for i, r in records.items()
                    if (r["setting"], r["machine"], r["direction"])
                    == (row["setting"], row["machine"], direction)]
            quiet = [H._parse_ts(r["dismissed_at"]) + QUIET for _, r in same
                     if r["status"] == "dismissed"]
            if quiet and max(quiet) > now:
                row = {**row, "kind": "no_change",
                       "reason": f"dismissed until {max(quiet).date().isoformat()}"}
            else:
                rid = next((i for i, r in same if r["status"] == "open"
                            and (r["from"], r["to"]) == (row["from"], row["to"])), None)
                if rid is None:
                    rid = f"tn-{secrets.token_hex(4)}"
                    records[rid] = {"id": rid, "status": "open", "direction": direction,
                                    "created_at": now.isoformat()}
                records[rid].update({k: v for k, v in row.items() if k not in ("kind", "current")})
                row = {**row, "id": rid}
                offered.add(rid)
        findings.append(row)
    by_key = {(f.setting, f.machine): f for f in facts}
    for rid, rec in list(records.items()):
        if rec["status"] == "open" and rid not in offered:
            rec.update(status="expired", expired_at=now.isoformat())
        elif rec["status"] == "applied" and not (rec.get("check") or {}).get("final") \
                and (disabled or {}).get((rec["setting"], rec["machine"])) != rec["to"]:
            got = T.check(rec, by_key.get((rec["setting"], rec["machine"])),
                          H._parse_ts(rec["applied_at"]), now)
            if got:
                rec["check"] = got
        if rid not in offered and now - _newest(rec) > KEEP:
            del records[rid]
    doc["findings"], doc["computed_at"] = findings, now.isoformat()


def recompute(cfg, now=None) -> dict:
    """Compute from current data and save. The settings are read from `config.yaml` again, so a
    process that has not reloaded yet cannot call an applied change void."""
    now, cfg = _now(now), fresh(cfg)
    with _locked(cfg):
        doc = load(cfg)
        reconcile(doc, TF.collect(cfg, doc.setdefault("cache", {}), now), now,
                  TF.disabled_values(cfg))
        _save(cfg, doc)
    return doc


def on_tick(cfg, pool, now=None) -> None:
    """The long-running runner's recompute, at most once an hour. Never raises."""
    if not pool.runner_since:
        return
    now = _now(now)
    try:
        last = H._parse_ts(load(cfg).get("tried_at"))
        if last and now - last < EVERY:
            return
        with _locked(cfg):              # first, so a failing recompute waits its hour too
            doc = load(cfg)
            doc["tried_at"] = now.isoformat()
            _save(cfg, doc)
        recompute(cfg, now)
    except Exception as e:              # noqa: BLE001 - never fails the tick
        try:
            from . import queue as Q
            Q.journal(cfg, "tuning_failed", error=f"{type(e).__name__}: {e}")
        except Exception:               # noqa: BLE001
            pass


# ---- apply, undo, dismiss ---------------------------------------------------------------------

def _config_path(cfg) -> str:
    return os.path.join(cfg["config_dir"], "config.yaml")


def _keys(cfg, rec) -> tuple:
    if rec["setting"] == "agent_slots":
        name = cfg["agentic"].get("default_profile") or "balanced"
        return ("agentic", "profiles", name, "slots")
    if rec["setting"] == "test_slots":
        return ("agentic", "gates", "slots")
    return ("agentic", "local_memory_max")


def current(cfg, rec):
    """The value the record's setting has now."""
    cfg = fresh(cfg)
    if rec["setting"] == "run_memory":
        return TF.memory_value(cfg)
    if rec["setting"] == "test_slots" and rec["machine"] == TF.LOCAL:
        return gate_slots.settings(cfg)["slots"]
    return TF.slot_values(cfg).get((rec["setting"], rec["machine"]))


def check_action(cfg, rid: str, action: str) -> dict:
    """The record `action` may run on, else `Refused`. Writes nothing."""
    rec = load(cfg)["records"].get(rid)
    if rec is None:
        raise Refused(f"no recommendation {rid}")
    need = "applied" if action == "undo" else "open"
    if rec["status"] != need:
        raise Refused(f"{rid} is {rec['status']}, not {need}; nothing was changed")
    if action != "dismiss":
        want = rec["to"] if action == "undo" else rec["from"]
        have = current(cfg, rec)
        if have != want:
            raise Refused(f"{T.label(rec)} is now {have}, not {want}; nothing was changed")
    return rec


def _set_worker(cfg, name: str, expected: int, value: int) -> None:
    """The registry write of `nw workers set --slots`."""
    def fn(records):
        rec = next((r for r in records if r.get("name") == name), None)
        if rec is None or WK.normalize(cfg, dict(rec))["slots"] != expected:
            raise Refused(f"worker {name} changed meanwhile; nothing was changed")
        rec["slots"] = value
    WK.update(cfg, fn)


def _worker(rec) -> bool:
    return rec["setting"] == "test_slots" and rec["machine"] != TF.LOCAL


def _restore(cfg, keys, previous, created) -> None:
    if previous is None:
        config_edit.remove_key(_config_path(cfg), keys, created)
    else:
        config_edit.set_key(_config_path(cfg), keys, previous)


def apply(cfg, rid: str, by: str, now=None) -> dict:
    now = _now(now)
    with _locked(cfg):
        rec = check_action(cfg, rid, "apply")
        done: dict = {}
        try:
            if _worker(rec):
                _set_worker(cfg, rec["machine"], rec["from"], rec["to"])
            else:
                keys = _keys(fresh(cfg), rec)
                text = f"{rec['to']}M" if rec["setting"] == "run_memory" else str(rec["to"])
                got = config_edit.set_key(_config_path(cfg), keys, text)
                done = {"keys": list(keys), **got}
        except config_edit.Refused as e:
            raise Refused(str(e))
        try:
            if done and current(cfg, rec) != rec["to"]:
                raise Refused(f"writing {'.'.join(done['keys'])} does not change {T.label(rec)}: "
                              "another setting overrides it")
            doc = load(cfg)
            doc["records"][rid].update(done, status="applied", applied_at=now.isoformat(), by=by)
            _save(cfg, doc)
        except BaseException:           # the change is not recorded, so undo could not take it back
            if done:
                _restore(cfg, tuple(done["keys"]), done["previous"], done["created"])
            else:
                _set_worker(cfg, rec["machine"], rec["to"], rec["from"])
            raise
        return doc["records"][rid]


def undo(cfg, rid: str, by: str, now=None) -> dict:
    now = _now(now)
    with _locked(cfg):
        rec = check_action(cfg, rid, "undo")
        try:
            if _worker(rec):
                _set_worker(cfg, rec["machine"], rec["to"], rec["from"])
            else:
                _restore(cfg, tuple(rec["keys"]), rec["previous"], rec["created"])
        except config_edit.Refused as e:
            raise Refused(str(e))
        doc = load(cfg)
        doc["records"][rid].update(status="undone", undone_at=now.isoformat(), undone_by=by)
        _save(cfg, doc)
        return doc["records"][rid]


def dismiss(cfg, rid: str, by: str, now=None) -> dict:
    now = _now(now)
    with _locked(cfg):
        check_action(cfg, rid, "dismiss")
        doc = load(cfg)
        doc["records"][rid].update(status="dismissed", dismissed_at=now.isoformat(),
                                   dismissed_by=by)
        _save(cfg, doc)
        return doc["records"][rid]


# ---- the home page's lines --------------------------------------------------------------------

def view(cfg, now=None) -> dict:
    """`{lines, note}` read from the store: open recommendations, limit findings and the applied
    changes of the last 14 days. Computes nothing and writes nothing."""
    now = _now(now)
    doc = load(cfg)
    lines = []
    for row in doc["findings"]:
        if row["kind"] == "recommend":
            rec = doc["records"].get(row.get("id"))
            if rec and rec["status"] == "open":
                lines.append({"id": rec["id"], "kind": "open", "actions": ["apply", "dismiss"],
                              "text": T.recommendation_text(rec),
                              "evidence": T.evidence_text(rec)})
        elif row["kind"] == "limit":
            lines.append({"id": None, "kind": "limit", "actions": [],
                          "text": f"{T.label(row).capitalize()}: {row['reason']}."})
    for rec in doc["records"].values():
        if rec["status"] == "applied" and now - H._parse_ts(rec["applied_at"]) <= SHOWN:
            lines.append({"id": rec["id"], "kind": "applied", "actions": ["undo"],
                          "text": f"{T.label(rec).capitalize()} set to "
                                  f"{T.value(rec['setting'], rec['to'])} by {rec['by']}; "
                                  f"{T.check_text(rec.get('check'))}."})
    short = doc["findings"] and all(r["kind"] == "not_enough_data" for r in doc["findings"])
    return {"lines": lines,
            "note": "Setting advice: not enough data" if short and not lines else None}
