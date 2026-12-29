"""The reads behind one campaign's `nw.flow.overlay.v1`, shared by `nw campaign flow` and the
dashboard drilldown (SPEC-0611), and behind `nw.flow.aggregate.v1` across campaigns
(SPEC-0614). Writes nothing; a campaign's overlay reads no other campaign; not imported by any
queue-side module."""
from __future__ import annotations

import datetime as dt
import json
import statistics
import threading

from . import review_set as RS
from . import flow as FL
from . import followups
from . import history as H
from . import journey as JY
from . import packet as PK
from . import persona_defs as PD
from . import redmain as RM
from . import store
from .profiles import resolve_profile

MEDIAN_DAYS = 30                                        # SPEC-0622: the project median's window
COST_SAMPLES_MIN = 5                                    # SPEC-0624: fewer give no typical cost


def campaign_overlay(cfg, cid, state, events, *, now, gaps=(),
                     detail_max=FL.DETAIL_MAX) -> dict:
    """The overlay of `cid` from its already-read `state` and ledger `events` (with the `gaps`
    of that read, `history.read_ledger_with_gaps`); `detail_max` cuts a finding's texts."""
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
                      waiting=JY.waiting_for(state, events, now=now, red=(
                          RM.hold_info(cfg, state.get("project"))
                          if state.get("state") == "CLOSING" else None)), gaps=gaps,
                      reviewers=reviewers, reports=_waived_reports(cfg, cid),
                      detail_max=detail_max, waivers=_waivers(cfg, cid, state))


def _waived_reports(cfg, cid) -> list:
    """SPEC-0625: the `waived` items of the campaign's review packets, which the ledger lacks.
    An item's `id` is its `followups.finding_key`; a packet's loop restarts with the loop
    budget, so none is taken."""
    out = []
    for path in sorted(store.campaign_dir(cfg, cid).glob("packet-loop-*.json")):
        try:
            items = json.loads(path.read_text(encoding="utf-8")).get("findings") or []
            out += [(i.get("id"), None, None, "waived") for i in items
                    if i.get("status") == "waived"
                    and i.get("evidence") != PK.LATER_EVIDENCE]        # SPEC-0688: not waived
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    return out


def _waivers(cfg, cid, state) -> dict:
    """SPEC-0650: the waiver reasons the ledger lacks: the human's overrides, and what the
    review packets' `waived` items say (older campaigns); the highest loop's packet wins. An
    override's `id` is positional (`correctness#0`), so its title and files give the key, as
    in `packet._waiver_hit`."""
    ov = state.get("human_overrides")
    waive = ov.get("waive") if isinstance(ov, dict) else None
    spec_id = state.get("spec_id")
    human = {followups.finding_key(spec_id, str(w["title"]), w.get("files") or []): w.get("reason")
             for w in (waive if isinstance(waive, list) else [])
             if isinstance(w, dict) and w.get("title")}
    packets: dict = {}

    def loop(path) -> int:
        n = path.stem.rpartition("-")[2]
        return int(n) if n.isdigit() else 0

    for path in sorted(store.campaign_dir(cfg, cid).glob("packet-loop-*.json"), key=loop):
        try:
            items = json.loads(path.read_text(encoding="utf-8")).get("findings") or []
            for i in items:
                if i.get("status") != "waived" or not isinstance(i.get("id"), str):
                    continue
                evidence = str(i.get("evidence") or "")
                for origin in ("human", "triager"):
                    prefix = f"{origin} waiver:"
                    if evidence.startswith(prefix):
                        packets[i["id"]] = (origin, evidence[len(prefix):].strip() or None)
                if evidence.startswith("out of scope:"):
                    packets[i["id"]] = ("collator", evidence)
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    return {"human": human, "packet": packets}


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
    cost = state.get("cost")
    return {**row, "loops": H.count_loops(events),
            "total_usd": cost.get("total_usd") if isinstance(cost, dict) else None,
            "durations": FL.node_durations(events, runs, FL._persona_leaves(reviewers)),
            **{key: doc[key] for key in ("edges", "other", "nodes", "unplaced", "gaps")}}


def campaign_medians(cfg, cid, state, events, reader, *, now, gaps=()) -> dict:
    """SPEC-0622: the drilldown's `flow_medians`, this campaign's typical run per leaf against
    the project's (`reader.references`), and the project's typical campaign cost (SPEC-0624).
    No project, no nodes and no cost."""
    project, nodes, cost = state.get("project"), {}, None
    if project:
        runs, _ = H.campaign_run_rows(cfg, cid, state, events, now=now, gaps=gaps)
        leaves = FL._persona_leaves((*_reviewer_names((state.get("repo") or {}).get("root")),
                                     *RS.names(events)))
        medians, cost = reader.references(project, exclude=cid, now=now)
        nodes = FL.compare_durations(FL.node_durations(events, runs, leaves), medians)
    return {"project": project, "window_days": MEDIAN_DAYS, "nodes": nodes, "cost": cost}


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

    def medians(self, project, *, exclude=None, now=None) -> dict:
        """SPEC-0622: `{leaf: {"median_s", "samples"}}` over the other campaigns of `project`
        delivered in the last `MEDIAN_DAYS`. A campaign gives one sample per leaf, the median of
        its durations there."""
        return self.references(project, exclude=exclude, now=now)[0]

    def references(self, project, *, exclude=None, now=None) -> tuple:
        """`(nodes, cost)` from one selection of campaigns: `nodes` is what `medians` returns;
        `cost` (SPEC-0624) is `{"median_usd", "samples"}` over their positive total costs, None
        with fewer than `COST_SAMPLES_MIN`."""
        if not project:
            return {}, None
        now = now or dt.datetime.now().astimezone()
        with self._lock:
            scopes, signatures, _ = self._scan()
            rows = [s["row"] for s in scopes.values()
                    if s["row"]["outcome"] in ("merged", "handed_off")
                    and s["row"]["campaign"] != exclude]
            selected = H.filter_index(rows, project=project,
                                      since=now - dt.timedelta(days=MEDIAN_DAYS))
            summaries = self._summarize(selected, scopes, signatures, now, [])
        samples: dict = {}
        for summary in summaries:
            for leaf, durations in summary["durations"].items():
                samples.setdefault(leaf, []).append(statistics.median(durations))
        totals = [s["total_usd"] for s in summaries
                  if isinstance(s["total_usd"], (int, float)) and s["total_usd"] > 0]
        cost = ({"median_usd": statistics.median(totals), "samples": len(totals)}
                if len(totals) >= COST_SAMPLES_MIN else None)
        return ({leaf: {"median_s": statistics.median(values), "samples": len(values)}
                 for leaf, values in samples.items()}, cost)

    def _scan(self) -> tuple:
        """`(scopes, signatures, unreadable)` of every campaign in the data dir."""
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
        return scopes, signatures, unreadable

    def _summarize(self, selected, scopes, signatures, now, unreadable) -> list:
        """The summaries of the `selected` rows; an unreadable one is named in `unreadable`."""
        cfg = self.cfg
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
        return summaries

    def _read(self, project, since, until, now) -> dict:
        scopes, signatures, unreadable = self._scan()
        rows = [s["row"] for s in scopes.values()]
        selected = H.filter_index(rows, project=project, since=since, until=until)
        summaries = self._summarize(selected, scopes, signatures, now, unreadable)
        return FL.aggregate(
            summaries, filters={"project": project, "since": since, "until": until},
            projects=sorted({r["project"] for r in rows
                             if isinstance(r["project"], str) and r["project"]}),
            unreadable=sorted(unreadable, key=lambda u: u["campaign"]), now=now)
