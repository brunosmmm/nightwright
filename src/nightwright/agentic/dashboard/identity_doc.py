"""SPEC-0692: the names a dashboard document carries.

`annotate` adds `identity` (project, kind, idea, spec, and the rest of the resolver's record,
SPEC-0729) to every row that stands for a piece of work and one `project_slots` map to the
document. It only adds keys, on copies; the pages never join ids themselves."""
from __future__ import annotations

import logging
import threading
import time

from ... import identity as I
from ... import project_colors, worknames

log = logging.getLogger(__name__)

_KEYS = ("project", "kind", "idea_id", "spec_id")
_ROWS = ("active", "needs_you", "conductor_handling", "waiting", "delivered", "recent_events")
_BACKLOG = ("top", "rows")
_INBOX = ("escalations", "parks", "auto_applied")
_NO_PROJECT = (None, "", "?", I.NONE, I.UNKNOWN, I.CONFLICT)


def _four(names: dict) -> dict:
    return {k: names.get(k) for k in _KEYS}


def _ask(row: dict, names: dict, campaign=None) -> dict | None:
    """What `Index.of_item` is asked for a row; nothing for another machine's (SPEC-0729)."""
    if row.get("host"):
        return None
    return {"campaign": campaign,
            **{k: names.get(k) for k in ("project", "spec_id", "idea_id")}}


class _Builder:
    """One link map for one document build."""

    def __init__(self, cfg, links=None):
        self.namer = worknames.Namer(cfg, links)
        self.pending: list = []                 # (identity, `of_item` arguments or None)
        links = self.namer.links
        if links.get("unreadable") is True and not (links["specs"] or links["ideas"]):
            raise OSError("the link map cannot be read")

    def row(self, row, cid=None):
        """`row` with `identity`; unchanged when it names no piece of work."""
        from .. import queue as Q
        if not isinstance(row, dict):
            return row
        cid = cid or row.get("campaign")
        if row.get("host"):                         # another machine's: only what it carries
            names = worknames.row_names(row)
        elif cid:
            names = self.namer.campaign(cid, row)
        elif row.get("spec_id"):
            names = self.namer.spec(row.get("project"), row["spec_id"])
        elif row.get("idea_id"):                    # SPEC-0704: a question about an idea only
            names = self.namer.idea(row["idea_id"], row.get("project"))[0]
        else:
            return row
        out = _four(names)
        ids = list(dict.fromkeys([*(row.get("waiting_on") or []),
                                  *Q.waiting_on_ids(row.get("blocked_by"))]))
        if ids:
            out["refs"] = {i: _four(self.namer.ref(i, out["project"])) for i in ids}
        # SPEC-0753: the resolver does not know an unmerged spec, so the record stays the idea's
        asked = {**out, "spec_id": None} if names.get("unmerged") else out
        self.pending.append((out, _ask(row, asked, cid)))
        return {**row, "identity": out}

    def review(self, row):
        """A `spec_reviews` row records no project: the one that holds the spec id, if one does."""
        sid = I._canon(row.get("spec_id")) if isinstance(row, dict) else ""
        if not sid:
            return row
        owners = [p for p, _, s in (k.partition("\t") for k in self.namer.links["specs"]) if s == sid]
        if len(owners) == 1:
            names = I.names_of_spec(self.namer.links, owners[0], sid)
        else:
            names = {"project": I.UNKNOWN, "kind": "work", "idea_id": I.UNKNOWN,
                     "spec_id": row["spec_id"]}
        out = _four(names)
        self.pending.append((out, _ask(row, out)))
        return {**row, "identity": out}


def _each(value, fn):
    return [fn(r) for r in value] if isinstance(value, list) else value


def _within(value, keys, fn):
    if not isinstance(value, dict):
        return value
    return {**value, **{k: _each(value[k], fn) for k in keys if k in value}}


def _named(cfg, doc: dict, links=None) -> tuple[dict, list]:
    b = _Builder(cfg, links)
    out = dict(doc)
    for key in _ROWS:
        if key in out:
            out[key] = _each(out[key], b.row)
    if "work" in out:                                   # SPEC-0870
        out["work"] = _within(out["work"], ("suggestions",), b.row)
    if "backlog" in out:
        out["backlog"] = _within(out["backlog"], _BACKLOG, b.row)
    if "inbox" in out:
        out["inbox"] = _within(out["inbox"], _INBOX, b.row)
    if "ordering" in out:                           # SPEC-0799: each suggestion's two names
        out["ordering"] = _within(out["ordering"], ("suggestions",), lambda s: {
            **s, "target": b.row(s["target"]), "other": b.row(s["other"])})
    if "spec_reviews" in out:
        out["spec_reviews"] = _each(out["spec_reviews"], b.review)
    state = out.get("state")                        # the campaign document
    if isinstance(state, dict) and set(state) != {"error"} and out.get("campaign"):
        named = b.row(state, out["campaign"])
        out["state"] = named
    return out, b.pending


def _complete(cfg, pending: list) -> None:
    """SPEC-0729: add the record keys the link map does not carry to each pending `identity`, all
    of them or, when the resolver fails, none."""
    records = I.records_for(cfg, [ask for _, ask in pending])
    if records is None:
        return
    for (identity, _), record in zip(pending, records):
        identity.update(
            {k: record[k] for k in ("epic", "epic_project", "waits", "conflicts")} if record
            else {"epic": I.UNKNOWN, "epic_project": I.UNKNOWN, "waits": I.UNKNOWN,
                  "conflicts": []})


def _links_of(cfg, doc: dict) -> dict | None:
    """The link map for one campaign document: the last one that holds its spec or idea. The
    snapshot's builds keep it current."""
    from .. import queue as Q
    state = doc.get("state") or {}
    known = (state.get("project"), state["spec_id"]) if state.get("spec_id") else Q._idea_id_of(state)
    return I.link_map(cfg, known=known) if known else I.last_link_map(cfg)


class Records:
    """The resolver's records of the campaigns a page showed lately (SPEC-0755). The resolver
    reads every spec, idea and campaign, so a request takes the record of the last look, and a look
    older than `FRESH_S` is repeated on a thread. The first request for a campaign goes without:
    its `identity` then has only the names, as when the resolver fails."""

    FRESH_S = 60.0
    KEEP = 200

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self._lock = threading.Lock()
        self._kept: dict = {}               # what was asked -> (the keys added, clock())
        self._busy: set = set()

    def complete(self, cfg, pending: list) -> None:
        for identity, ask in pending:
            # SPEC-0871: a record looked up under other settings is not this one
            key = (cfg.get("_config_stamp"), *sorted((ask or {}).items()))
            with self._lock:
                kept = self._kept.get(key)
                due = key not in self._busy and (
                    kept is None or self.clock() - kept[1] >= self.FRESH_S)
                if due:
                    self._busy.add(key)
            if kept:
                identity.update(kept[0])
            if due:
                threading.Thread(target=self._look, args=(cfg, key, ask), daemon=True,
                                 name="nw-dashboard-names").start()

    def _look(self, cfg, key, ask) -> None:
        try:
            found: dict = {}
            _complete(cfg, [(found, ask)])
            if found:
                with self._lock:
                    self._kept.pop(key, None)
                    self._kept[key] = found, self.clock()
                    while len(self._kept) > self.KEEP:
                        del self._kept[next(iter(self._kept))]
        except Exception as e:                      # noqa: BLE001 - names never fail a document
            log.warning("dashboard names unavailable: %s: %s", type(e).__name__, e)
        finally:
            with self._lock:
                self._busy.discard(key)


def projects(obj, found=None) -> set:
    """Every real project a document names, in any `project` key."""
    found = set() if found is None else found
    if isinstance(obj, dict):
        name = obj.get("project")
        if isinstance(name, str) and name not in _NO_PROJECT:
            found.add(name)
        for k, v in obj.items():
            if k == "identity" and isinstance(v, dict):    # a wait's project is not a row's
                v = {key: x for key, x in v.items() if key not in ("waits", "conflicts")}
            projects(v, found)
    elif isinstance(obj, list):
        for v in obj:
            projects(v, found)
    return found


def annotate(cfg, doc: dict, records=None) -> dict:
    """`doc` with `identity` and `project_slots` added. A failure leaves them out, logs one
    warning and fails no section. With `records` (a `Records`) the document is a campaign's and
    waits for no rebuild of the index (SPEC-0755)."""
    try:
        doc, pending = _named(cfg, doc, None if records is None else _links_of(cfg, doc))
        (_complete if records is None else records.complete)(cfg, pending)
    except Exception as e:                          # noqa: BLE001 - names never fail a document
        log.warning("dashboard names unavailable: %s: %s", type(e).__name__, e)
    try:
        found = projects(doc)
        slots = project_colors.slots(cfg, sorted(found)) if found else {}
        return {**doc, "project_slots": {p: n + 1 for p, n in slots.items()}}
    except Exception as e:                          # noqa: BLE001
        log.warning("dashboard project colors unavailable: %s: %s", type(e).__name__, e)
        return doc
