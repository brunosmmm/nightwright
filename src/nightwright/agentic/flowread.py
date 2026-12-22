"""The reads behind one campaign's `nw.flow.overlay.v1`, shared by `nw campaign flow` and the
dashboard drilldown (SPEC-0611). Writes nothing and reads no other campaign; not imported by any
queue-side module."""
from __future__ import annotations

from . import flow as FL
from . import history as H
from . import journey as JY
from . import persona_defs as PD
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
