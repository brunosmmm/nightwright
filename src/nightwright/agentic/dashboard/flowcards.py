"""SPEC-0610: each dashboard campaign row's flow overlay (`flow.compact_overlay`), with the
parsed campaign files cached between builds. SPEC-0640: each in-flight row also gets its attempts
(`attempts.progress`), cached with those files, and the words of what it waits for.

Reads campaign state and ledgers only and writes nothing; no queue-side module imports it
(SPEC-0400 invariant 2)."""
from __future__ import annotations

from .. import flow as FL
from .. import journey as JY
from .. import queue as Q
from .. import store
from ..profiles import review_params
from . import attempts as AT

SECTIONS = ("needs_you", "active", "conductor_handling", "waiting", "delivered")

# campaign dir -> [signature, (state, ledger), (limits, progress) or None]: the campaigns of the
# latest build only. Replaced whole, never mutated in place (a build fills only its own entries).
_CACHE: dict = {}


def forget() -> None:
    """Drop the memo after a settings change (SPEC-0871): it holds profile limits."""
    global _CACHE
    _CACHE = {}


def _stat(path):
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


def _read(cfg, campaign_id) -> tuple:
    return store.read_state(cfg, campaign_id), store.shared_ledger(cfg, campaign_id)


def _campaign(cfg, campaign_id, seen: dict) -> tuple:
    """`(state, ledger)`, re-read only when a file's size or mtime moved. The stat is taken
    before the read, so a write during the read is picked up by the next build."""
    d = store.campaign_dir(cfg, campaign_id)
    key = str(d)
    if key not in seen:
        sig = (_stat(d / "state.json"), _stat(d / "ledger.jsonl"))
        hit = _CACHE.get(key)
        seen[key] = list(hit) if hit and hit[0] == sig else [sig, _read(cfg, campaign_id), None]
    return seen[key][1]


def _limits(cfg, state, limits: dict) -> tuple:
    """`(loop_max, pass_score)` of the campaign's resolved profile; both None when it cannot be
    resolved."""
    key = (state.get("profile"), (state.get("repo") or {}).get("root"))
    if key not in limits:
        try:
            profile = Q.view_profile(cfg, *key)
            limits[key] = (profile.get("loop_max"), review_params(profile)[0])
        except (ValueError, OSError):
            limits[key] = (None, None)
    return limits[key]


def _loop_max(cfg, state, limits: dict):
    return _limits(cfg, state, limits)[0]


def _progress(cfg, campaign_id, seen: dict, limits: dict) -> dict:
    """The row's `progress`, derived again only when the campaign's files or limits moved."""
    try:
        state, ledger = _campaign(cfg, campaign_id, seen)
        entry = seen[str(store.campaign_dir(cfg, campaign_id))]
        key = _limits(cfg, state, limits)
        if entry[2] is None or entry[2][0] != key:
            try:
                got = AT.progress(state, ledger, loop_max=key[0], pass_score=key[1])
            except Exception as e:                  # noqa: BLE001 - cached like a result
                got = {"error": f"{type(e).__name__}: {e}"}
            entry[2] = (key, got)
        return entry[2][1]
    except Exception as e:                          # noqa: BLE001 - one row, not the section
        return {"error": f"{type(e).__name__}: {e}"}


def _wait_text(waiting) -> str:
    try:
        return JY.waiting_text(waiting)
    except Exception:                               # noqa: BLE001 - one row, not the section
        return "waiting"


def decorate(cfg, payload: dict) -> dict:
    """`payload`'s card sections as new rows, each with `flow`: the overlay, or
    `{"error": ...}` when that campaign's failed. In-flight rows also get `progress` (same error
    form) and, when they wait, `wait_text`. A section that is not a list is left out, and
    `payload` is not mutated."""
    global _CACHE
    seen: dict = {}
    limits: dict = {}
    out = {}
    for name in SECTIONS:
        rows = payload.get(name)
        if not isinstance(rows, list):
            continue
        out[name] = []
        for row in rows:
            try:
                state, ledger = _campaign(cfg, row["campaign"], seen)
                overlay = FL.compact_overlay(state, ledger,
                                             loop_max=_loop_max(cfg, state, limits),
                                             waiting=row.get("waiting_for"))
            except Exception as e:                  # noqa: BLE001 - one row, not the section
                overlay = {"error": f"{type(e).__name__}: {e}"}
            new = {**row, "flow": overlay}
            if name != "delivered":
                new["progress"] = _progress(cfg, row.get("campaign"), seen, limits)
                if row.get("waiting_for") is not None:
                    new["wait_text"] = _wait_text(row["waiting_for"])
            if name in ("active", "waiting", "conductor_handling"):     # SPEC-0661
                try:
                    ledger = _campaign(cfg, row["campaign"], seen)[1]
                    new["moves"] = [{"ts": e.get("ts"), "from": e.get("from"), "to": e.get("to")}
                                    for e in ledger if e.get("type") == "transition"][-2:]
                except Exception:           # noqa: BLE001 - one row, not the section
                    new["moves"] = []
            out[name].append(new)
    _CACHE = seen
    return {**payload, **out}
