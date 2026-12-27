"""SPEC-0802: a place in the queue set by hand, and the moves kept for Undo.

A campaign's state may hold `place = {"band": 1..5, "seq": n, "moved": bool, "at": iso}`;
`queue.admission_key` reads it through `sort_key`. Only a move, an undo and a priority change
write it (`store.write_state` keeps the stored one on every other write). All of them take the
order lock first and an item lock second."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

from . import store

MOVES_FILE = "queue_moves.json"
HELD_STATES = ("PARKED", "OPENING")          # with a place: both can return to QUEUED
LISTED_STATES = ("QUEUED", "PARKED")         # whose moves are kept and listed


class Refused(ValueError):
    """The move or undo cannot be made; nothing was written."""


def place_of(state: dict) -> dict | None:
    place = state.get("place")
    if (isinstance(place, dict) and type(place.get("band")) is int and 1 <= place["band"] <= 5
            and type(place.get("seq")) is int):
        return place
    return None


def sort_key(state: dict, priority: int, place: dict | None) -> tuple:
    """Placed: `(band, 0, seq, "", id)`; unplaced: `(priority, 1, 0, created_at, id)`."""
    cid = state.get("id") or ""
    if place:
        return (place["band"], 0, place["seq"], "", cid)
    return (priority, 1, 0, state.get("created_at") or "", cid)


def held(state: dict) -> bool:
    return state.get("state") in HELD_STATES and place_of(state) is not None


def moves_path(cfg) -> Path:
    return Path(cfg["data_dir"]).expanduser() / MOVES_FILE


def load_moves(cfg) -> list[dict]:
    """The record, oldest first; `Refused` when it cannot be read."""
    try:
        text = moves_path(cfg).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    except (OSError, ValueError) as e:
        raise Refused(f"the record of your moves cannot be read: {e}")
    try:
        moves = json.loads(text)
        if not all(isinstance(m["id"], str) and isinstance(m["campaign"], str)
                   and type(m["from"]) is int and isinstance(m["before"], dict) for m in moves):
            raise ValueError("an entry has the wrong shape")
    except (ValueError, KeyError, TypeError) as e:
        raise Refused(f"the record of your moves cannot be read: {e}")
    return moves


def _save_moves(cfg, moves: list) -> None:
    store._atomic_write(moves_path(cfg), json.dumps(moves, indent=1) + "\n")


def _states(cfg) -> dict:
    return {s["id"]: s for s in store.list_campaigns(cfg)}


def _kept(moves: list, states: dict) -> list:
    """Without the entries of campaigns that are neither QUEUED nor PARKED."""
    return [m for m in moves
            if (states.get(m["campaign"]) or {}).get("state") in LISTED_STATES]


def listed_moves(cfg) -> list[dict] | None:
    """The snapshot's `backlog.moves`, oldest first; None when the record is unreadable."""
    try:
        moves = load_moves(cfg)
    except Refused:
        return None
    if not moves:
        return []
    states = _states(cfg)
    out = []
    for m in _kept(moves, states):
        st = states[m["campaign"]]
        row = {"campaign": m["campaign"], "from": m["from"]}
        if st.get("state") == "PARKED":      # no queue row to read the title from
            from . import queue as Q
            row.update(parked=True, title=Q.campaign_label(st))
        out.append(row)
    return out


def newest_move(cfg) -> str:
    """The newest listed move's id; `Refused` when there is none."""
    moves = _kept(load_moves(cfg), _states(cfg))
    if not moves:
        return _refuse("there is no move to undo")
    return moves[-1]["id"]


def _refuse(why: str):
    raise Refused(why)


def _write_place(cfg, cid: str, place: dict | None) -> None:
    """Under the order lock: only to a campaign still QUEUED or held."""
    with store.item_lock(cfg, cid):
        st = store.read_state(cfg, cid)
        if st.get("state") != "QUEUED" and st.get("state") not in HELD_STATES:
            return
        if st.get("place") == place:
            return
        if place is None:
            st.pop("place", None)
        else:
            st["place"] = place
        store.write_state(cfg, cid, st, place=True)


def move(cfg, campaign: str, before: str | None, *, by: str = "human",
         write: bool = True) -> dict:
    """Put `campaign` before the queued `before` (None: last). `{campaign, from, to}`;
    `write=False` only checks and says."""
    from . import queue as Q
    if before == campaign:
        raise ValueError("before must be another campaign")
    with store.order_lock(cfg):
        states = _states(cfg)
        queued = sorted((s for s in states.values() if s.get("state") == "QUEUED"),
                        key=Q.admission_key)
        ids = [s["id"] for s in queued]
        for cid in (campaign, before):
            if cid is not None and cid not in ids:
                _refuse(f"the queue changed: {cid} is no longer queued")
        rest = [s for s in queued if s["id"] != campaign]
        pos = len(rest) if before is None else [s["id"] for s in rest].index(before)
        start = ids.index(campaign)
        if pos == start:
            _refuse("it already stands there")
        out = {"campaign": campaign, "from": start + 1, "to": pos + 1}
        moves = _kept(load_moves(cfg), states)
        if not write:
            return out
        band = {s["id"]: (place_of(s) or {}).get("band") or Q._priority(s)
                for s in states.values()}
        band[campaign] = band[rest[pos - 1 if pos else 0]["id"]]
        merged = sorted(rest + [s for s in states.values() if held(s)],
                        key=lambda s: sort_key(s, Q._priority(s), place_of(s)))
        names = [s["id"] for s in merged]
        at = names.index(rest[pos - 1]["id"]) + 1 if pos else names.index(rest[0]["id"])
        names.insert(at, campaign)
        now = store.now_iso()
        places = {cid: {"band": band[cid], "seq": seq, "at": now,
                        "moved": cid == campaign or bool((place_of(states[cid]) or {}).get("moved"))}
                  for seq, cid in enumerate(names, 1)}
        with store.item_lock(cfg, campaign):        # no other item lock is taken inside it
            if store.read_state(cfg, campaign).get("state") != "QUEUED":
                _refuse(f"the queue changed: {campaign} is no longer queued")
            _save_moves(cfg, moves + [{
                "id": uuid.uuid4().hex[:12], "campaign": campaign, "from": start + 1, "at": now,
                "before": {c: place_of(states[c]) for c in names}}])
            _write_place(cfg, campaign, places.pop(campaign))
            store.append_event(cfg, campaign, "note", {
                "text": f"moved in the queue by hand: {start + 1} → {pos + 1}",
                "author": by, "provenance": True}, by=by)
        for cid, place in places.items():
            _write_place(cfg, cid, place)
    return out


def undo(cfg, *, all_: bool = False) -> int:
    """Restore the places from before the newest move (`all_`: the oldest one, emptying the
    record). The number of moves undone."""
    with store.order_lock(cfg):
        states = _states(cfg)
        moves = _kept(load_moves(cfg), states)
        if not moves:
            _refuse("there is no move to undo")
        entry, left = (moves[0], []) if all_ else (moves[-1], moves[:-1])
        for cid, st in states.items():
            if st.get("state") == "QUEUED" or held(st):
                _write_place(cfg, cid, entry["before"].get(cid))
        _save_moves(cfg, left)
    return len(moves) - len(left)


def priority_changed(cfg, state: dict, *, person: bool) -> bool:
    """SPEC-0802, for `apply_prioritize` under the order and item locks, when the priority
    changes: drop the place (in `state` and on disk) when a person changed it or nobody moved
    the campaign by hand; a person's change also leaves the moves record. True when a place set
    by hand stays."""
    cid = state["id"]
    place, stays = place_of(state), False
    if place:
        if person or not place.get("moved"):
            state.pop("place")
            on_disk = store.read_state(cfg, cid)
            on_disk.pop("place", None)
            store.write_state(cfg, cid, on_disk, place=True)
        else:
            stays = True
    if person:
        try:
            moves = load_moves(cfg)
        except Refused:
            return stays                     # unreadable: Undo is refused anyway
        kept = [{**m, "before": {c: p for c, p in m["before"].items() if c != cid}}
                for m in moves if m["campaign"] != cid]
        if kept != moves:
            _save_moves(cfg, kept)
    return stays
