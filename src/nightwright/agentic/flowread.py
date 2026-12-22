"""The reads behind one campaign's `nw.flow.overlay.v1`, shared by `nw campaign flow` and the
dashboard drilldown (SPEC-0611), and behind `nw.flow.aggregate.v1` across campaigns
(SPEC-0614). Writes nothing; a campaign's overlay reads no other campaign; not imported by any
queue-side module."""
from __future__ import annotations

import datetime as dt
import threading

from . import flow as FL
from . import history as H
from . import journey as JY
from . import persona_defs as PD
from . import store
from .profiles import resolve_profile


def campaign_overlay(cfg, cid, state, events, *, now, gaps=()) -> dict:
    """The overlay of `cid` from its already-read `state` and ledger `events` (with the `gaps`
    of that read, `history.read_ledger_with_gaps`)."""
    runs, gaps = H.campaign_run_rows(cfg, cid, state, events, now=now, gaps=gaps)
    root = (state.get("repo") or {}).get("root")
    try:
        loop_max = resolve_profile(cfg, state.get("profile"), project_root=root).get("loop_max")
    except (ValueError, OSError):
        loop_max = None
    try:
        reviewers = PD.reviewer_names(root)
    except (ValueError, OSError):
        reviewers = []
    return FL.overlay(state, events, runs=runs, now=now, loop_max=loop_max,
                      waiting=JY.waiting_for(state, events, now=now), gaps=gaps,
                      reviewers=reviewers)


def _reviewer_names(root) -> tuple:
    try:
        return tuple(PD.reviewer_names(root))
    except (ValueError, OSError):
        return ()


def _read_campaign(cfg, cid) -> tuple:
    """`(state, events, gaps)`. A missing or unparsable `state.json` is read as the history index
    reads it; an unreadable ledger raises OSError."""
    state = H._json(store.campaign_dir(cfg, cid) / "state.json")
    events, gaps = H.read_ledger_with_gaps(cfg, cid)
    if state is None:
        state = {"id": cid, "state": None}
        gaps.append("state.json: missing or unparsable")
    return state, events, gaps


def _scope(cfg, cid) -> dict:
    """What selects `cid`, and the repo root its reviewer personas come from."""
    state, events, _ = _read_campaign(cfg, cid)
    return {"row": {"campaign": cid, **H.campaign_scope(state, events)},
            "root": (state.get("repo") or {}).get("root")}


def _summary(cfg, cid, row, reviewers, now) -> dict:
    state, events, gaps = _read_campaign(cfg, cid)
    runs, gaps = H.campaign_run_rows(cfg, cid, state, events, now=now, gaps=gaps)
    doc = FL.overlay(state, events, runs=runs, now=now, gaps=gaps, reviewers=reviewers)
    return {**row, "loops": H.count_loops(events),
            **{key: doc[key] for key in ("edges", "other", "nodes", "unplaced", "gaps")}}


class AggregateReader:
    """SPEC-0614: `nw.flow.aggregate.v1` over the data dir's campaigns. Scope rows, and the
    summaries of terminal campaigns, are kept in memory by `history.campaign_signature`; nothing
    is written."""

    def __init__(self, cfg):
        self.cfg = cfg
        self._lock = threading.Lock()                   # concurrent reads build once
        self._scopes: dict = {}                         # cid -> (signature, scope)
        self._summaries: dict = {}                      # cid -> ((signature, reviewers), summary)

    def read(self, *, project=None, since=None, until=None, now=None) -> dict:
        """The aggregate of the campaigns `history.filter_index` selects. An invalid date raises
        ValueError."""
        now = now or dt.datetime.now().astimezone()
        with self._lock:
            return self._read(project, since, until, now)

    def _read(self, project, since, until, now) -> dict:
        cfg = self.cfg
        cids = H._campaign_dir_names(cfg)
        for memo in (self._scopes, self._summaries):
            for gone in set(memo) - set(cids):
                del memo[gone]
        scopes, signatures, unreadable = {}, {}, []
        for cid in cids:
            try:
                signatures[cid] = signature = H.campaign_signature(cfg, cid)
                kept = self._scopes.get(cid)
                if kept is None or kept[0] != signature:
                    kept = self._scopes[cid] = (signature, _scope(cfg, cid))
                scopes[cid] = kept[1]
            except Exception as e:                      # noqa: BLE001 - name it, sum the rest
                unreadable.append({"campaign": cid, "reason": f"{type(e).__name__}: {e}"})
        rows = [s["row"] for s in scopes.values()]
        selected = H.filter_index(rows, project=project, since=since, until=until)
        names: dict = {}                                # root -> reviewer names, per read
        summaries = []
        for row in selected:
            cid = row["campaign"]
            try:
                root = scopes[cid]["root"]
                if root not in names:
                    names[root] = _reviewer_names(root)
                key = (signatures[cid], names[root])
                kept = self._summaries.get(cid)
                if kept is None or kept[0] != key:
                    kept = (key, _summary(cfg, cid, row, names[root], now))
                    if row["outcome"]:                  # a live one's time still grows
                        self._summaries[cid] = kept
                summaries.append(kept[1])
            except Exception as e:                      # noqa: BLE001 - name it, sum the rest
                unreadable.append({"campaign": cid, "reason": f"{type(e).__name__}: {e}"})
        return FL.aggregate(
            summaries, filters={"project": project, "since": since, "until": until},
            projects=sorted({r["project"] for r in rows
                             if isinstance(r["project"], str) and r["project"]}),
            unreadable=sorted(unreadable, key=lambda u: u["campaign"]), now=now)
