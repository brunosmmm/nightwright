"""SPEC-0692: the names a dashboard document carries.

`annotate` adds `identity` (project, kind, idea, spec) to every row that stands for a piece of
work and one `project_slots` map to the document. It only adds keys, on copies; the pages never
join ids themselves."""
from __future__ import annotations

import logging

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


class _Builder:
    """One link map for one document build."""

    def __init__(self, cfg):
        self.namer = worknames.Namer(cfg)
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
        return {**row, "identity": _four(names)}


def _each(value, fn):
    return [fn(r) for r in value] if isinstance(value, list) else value


def _within(value, keys, fn):
    if not isinstance(value, dict):
        return value
    return {**value, **{k: _each(value[k], fn) for k in keys if k in value}}


def _named(cfg, doc: dict) -> dict:
    b = _Builder(cfg)
    out = dict(doc)
    for key in _ROWS:
        if key in out:
            out[key] = _each(out[key], b.row)
    if "backlog" in out:
        out["backlog"] = _within(out["backlog"], _BACKLOG, b.row)
    if "inbox" in out:
        out["inbox"] = _within(out["inbox"], _INBOX, b.row)
    if "spec_reviews" in out:
        out["spec_reviews"] = _each(out["spec_reviews"], b.review)
    state = out.get("state")                        # the campaign document
    if isinstance(state, dict) and set(state) != {"error"} and out.get("campaign"):
        named = b.row(state, out["campaign"])
        out["state"] = named
    return out


def projects(obj, found=None) -> set:
    """Every real project a document names, in any `project` key."""
    found = set() if found is None else found
    if isinstance(obj, dict):
        name = obj.get("project")
        if isinstance(name, str) and name not in _NO_PROJECT:
            found.add(name)
        for v in obj.values():
            projects(v, found)
    elif isinstance(obj, list):
        for v in obj:
            projects(v, found)
    return found


def annotate(cfg, doc: dict) -> dict:
    """`doc` with `identity` and `project_slots` added. A failure leaves them out, logs one
    warning and fails no section."""
    try:
        doc = _named(cfg, doc)
    except Exception as e:                          # noqa: BLE001 - names never fail a document
        log.warning("dashboard names unavailable: %s: %s", type(e).__name__, e)
    try:
        found = projects(doc)
        slots = project_colors.slots(cfg, sorted(found)) if found else {}
        return {**doc, "project_slots": {p: n + 1 for p, n in slots.items()}}
    except Exception as e:                          # noqa: BLE001
        log.warning("dashboard project colors unavailable: %s: %s", type(e).__name__, e)
        return doc
