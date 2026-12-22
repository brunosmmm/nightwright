"""SPEC-0610: each dashboard campaign row's flow overlay (`flow.compact_overlay`), with the
parsed campaign files cached between builds.

Reads campaign state and ledgers only and writes nothing; no queue-side module imports it
(SPEC-0400 invariant 2)."""
from __future__ import annotations

from .. import flow as FL
from .. import store
from ..profiles import resolve_profile

SECTIONS = ("needs_you", "active", "conductor_handling", "waiting", "delivered")

# campaign dir -> (signature, (state, ledger)): the campaigns of the latest build only. Replaced
# whole, never mutated in place.
_CACHE: dict = {}


def _stat(path):
    try:
        st = path.stat()
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


def _read(cfg, campaign_id) -> tuple:
    return store.read_state(cfg, campaign_id), store.read_ledger(cfg, campaign_id)


def _campaign(cfg, campaign_id, seen: dict) -> tuple:
    """`(state, ledger)`, re-read only when a file's size or mtime moved. The stat is taken
    before the read, so a write during the read is picked up by the next build."""
    d = store.campaign_dir(cfg, campaign_id)
    key = str(d)
    if key not in seen:
        sig = (_stat(d / "state.json"), _stat(d / "ledger.jsonl"))
        hit = _CACHE.get(key)
        seen[key] = hit if hit and hit[0] == sig else (sig, _read(cfg, campaign_id))
    return seen[key][1]


def _loop_max(cfg, state, limits: dict):
    key = (state.get("profile"), (state.get("repo") or {}).get("root"))
    if key not in limits:
        try:
            limits[key] = resolve_profile(cfg, key[0], project_root=key[1]).get("loop_max")
        except (ValueError, OSError):
            limits[key] = None
    return limits[key]


def decorate(cfg, payload: dict) -> dict:
    """`payload`'s card sections as new rows, each with `flow`: the overlay, or
    `{"error": ...}` when that campaign's failed. A section that is not a list is left out,
    and `payload` is not mutated."""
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
            out[name].append({**row, "flow": overlay})
    _CACHE = seen
    return {**payload, **out}
