"""SPEC-0609: the agentic flow as data (`nw.flow.v1`) and one campaign laid over it
(`nw.flow.overlay.v1`). It describes `queue.py` and never drives it: the queue does not import
this module. Every function here is pure: no filesystem, config or clock access."""
from __future__ import annotations

import copy
import datetime as dt
import re
import statistics

from . import collator, finding_blocks, followups, packet, store
from . import history as H
from . import journey as JY
from . import personas as PS
from . import queue as Q

SCHEMA = "nw.flow.v1"
OVERLAY_SCHEMA = "nw.flow.overlay.v1"
AGGREGATE_SCHEMA = "nw.flow.aggregate.v1"
FLOW_ID = "default"

OVERLAY_STATES = ("QUEUED", "OPENING", "WAITING", "PARKED", "ABANDONED")
OFF_FLOW_PERSONAS: tuple = ()            # builtin personas deliberately in no leaf
RARE_TRANSITIONS = frozenset({("SPEC_WRITING", "CLOSING"), ("TRIAGING", "DIVERGENCE_TRIAGE")})
_PORTS = {"REVIEWING": {"entry": "review_packet", "exit": "review_triage"}}

# (id, label, kind, parent, states, personas, compact [col,row], full [col,row]); a group's
# states and personas are its children's.
_NODES = (
    ("spec", "Spec", "group", None, (), (), (0, 0), None),
    ("spec_write", "Spec write", "step", "spec", ("SPEC_WRITING",), ("spec_writer",),
     None, (0, 0)),
    ("spec_review", "Spec review", "decision", "spec", ("SPEC_REVIEW",), ("spec_reviewer",),
     None, (1, 0)),
    ("implement", "Implement", "step", None, ("IMPLEMENTING",), ("implementer",), (1, 0), (2, 0)),
    ("gates", "Gates", "group", None, (), (), (2, 0), None),
    ("gate_run", "Gate run", "decision", "gates", ("GATING",), (), None, (3, 0)),
    ("gate_triage", "Gate triage", "step", "gates", ("TRIAGING",), ("gate_triager",),
     None, (3, 1)),
    ("review", "Review", "group", None, (), (), (3, 0), None),
    ("review_packet", "Review packet", "step", "review", ("REVIEWING",), (packet.MARSHAL,),
     None, (4, 0)),
    ("reviewers", "Reviewers", "step", "review", ("REVIEWING",), tuple(PS.REVIEWER_PERSONAS),
     None, (5, 0)),
    ("collator", "Collator", "step", "review", ("REVIEWING",), (collator.NAME,), None, (6, 0)),
    ("review_triage", "Review triage", "decision", "review", ("REVIEWING",),
     ("review_triager",), None, (7, 0)),
    ("divergence", "Divergence", "decision", "review", ("DIVERGENCE_TRIAGE",),
     ("divergence_triager",), None, (7, 1)),
    ("close", "Close", "step", None, ("CLOSING",), ("conflict_resolver",), (4, 0), (8, 0)),
    ("delivered", "Delivered", "terminal", None, ("MERGED", "HANDED_OFF"), (), (5, 0), (9, 0)),
)

# (from, to, loop label or None for a forward edge)
_EDGES = (
    # compact
    ("spec", "implement", None), ("implement", "gates", None), ("gates", "review", None),
    ("gates", "close", None), ("gates", "implement", "fix"), ("review", "implement", "fix"),
    ("review", "close", None), ("close", "gates", "re-gate"), ("close", "delivered", None),
    # full only (`close>delivered` above is shared)
    ("spec_write", "spec_review", None), ("spec_review", "spec_write", "revise"),
    ("spec_review", "implement", None), ("spec_write", "implement", None),
    ("implement", "gate_run", None), ("gate_run", "gate_triage", None),
    ("gate_triage", "gate_run", "retry"), ("gate_triage", "implement", "fix"),
    ("gate_run", "review_packet", None), ("gate_run", "close", None),
    ("gate_triage", "close", None), ("review_packet", "reviewers", None),
    ("reviewers", "collator", None), ("collator", "review_triage", None),
    ("review_triage", "implement", "fix"), ("review_triage", "divergence", None),
    ("divergence", "implement", "fix"), ("review_triage", "close", None),
    ("close", "gate_triage", "re-gate"),
)
# steps inside one state: drawn, never counted
_UNCOUNTED = frozenset({"review_packet>reviewers", "reviewers>collator",
                        "collator>review_triage"})


def _build() -> dict:
    nodes, layout = [], {"compact": {}, "full": {}}
    for nid, label, kind, parent, states, personas, compact, full in _NODES:
        children = [n for n in _NODES if n[3] == nid]
        if children:
            states = tuple(dict.fromkeys(s for c in children for s in c[4]))
            personas = tuple(dict.fromkeys(p for c in children for p in c[5]))
        nodes.append({"id": nid, "label": label, "level": "full" if parent else "compact",
                      "parent": parent, "states": list(states), "personas": list(personas),
                      "kind": kind})
        for view, at in (("compact", compact), ("full", full)):
            if at is not None:
                layout[view][nid] = list(at)
    edges = [{"id": f"{a}>{b}", "from": a, "to": b, "kind": "loop" if label else "forward",
              "label": label, "counted": f"{a}>{b}" not in _UNCOUNTED} for a, b, label in _EDGES]
    return {"schema": SCHEMA, "id": FLOW_ID, "nodes": nodes, "edges": edges,
            "ports": _PORTS, "layout": layout}


_DEFINITION = _build()
_EDGE_IDS = frozenset(e["id"] for e in _DEFINITION["edges"])
_COMPACT_EDGE_IDS = frozenset(
    e["id"] for e in _DEFINITION["edges"]
    if e["from"] in _DEFINITION["layout"]["compact"] and e["to"] in _DEFINITION["layout"]["compact"])
_PARENTS = frozenset(n["parent"] for n in _DEFINITION["nodes"] if n["parent"])
_LEAVES = tuple(n for n in _DEFINITION["nodes"] if n["id"] not in _PARENTS)
_COMPACT_OF = {s: n["id"] for n in _DEFINITION["nodes"] if n["level"] == "compact"
               for s in n["states"]}
# the one leaf holding a state; a state shared by several leaves (REVIEWING) has none
_LEAF_OF = {s: n["id"] for n in _LEAVES for s in n["states"] if s not in _PORTS}
_REVIEWING_LEAVES = tuple(n["id"] for n in _LEAVES if "REVIEWING" in n["states"])
_NODE_STATES = frozenset(_LEAF_OF) | frozenset(_PORTS)
# waiting in one of these is waiting for the step ahead
_HELD_STATES = frozenset({"QUEUED", "OPENING", "WAITING"})
_HIGH_SEVERITIES = frozenset({"blocker", "critical", "major", "must_fix"})     # SPEC-0625
DETAIL_MAX = 1000                        # a finding's text where no caller asks for more
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")       # as the dashboard's text cleaning


def definition() -> dict:
    """A fresh copy of the builtin `nw.flow.v1` document."""
    return copy.deepcopy(_DEFINITION)


def compact_definition() -> dict:
    """A fresh copy of the compact view alone: its nodes, the edges between them and their
    layout."""
    at = _DEFINITION["layout"]["compact"]
    return copy.deepcopy({
        "schema": SCHEMA, "id": FLOW_ID,
        "nodes": [n for n in _DEFINITION["nodes"] if n["id"] in at],
        "edges": [e for e in _DEFINITION["edges"] if e["id"] in _COMPACT_EDGE_IDS],
        "layout": {"compact": at}})


def full_definition() -> dict:
    """A fresh copy of the full view (SPEC-0611): the leaves, a frame per node with children,
    the edges between leaves and their layout."""
    at = _DEFINITION["layout"]["full"]
    return copy.deepcopy({
        "schema": SCHEMA, "id": FLOW_ID, "nodes": list(_LEAVES),
        "groups": [{"id": n["id"], "label": n["label"],
                    "members": [c["id"] for c in _LEAVES if c["parent"] == n["id"]]}
                   for n in _DEFINITION["nodes"] if n["id"] in _PARENTS],
        "edges": [e for e in _DEFINITION["edges"] if e["from"] in at and e["to"] in at],
        "layout": {"full": at}})


def _port(state, side):
    return _PORTS[state][side] if state in _PORTS else _LEAF_OF.get(state)


def classify(frm, to) -> str:
    """`overlay` | `other` | `internal` | `edge` for one state transition."""
    if frm in OVERLAY_STATES or to in OVERLAY_STATES:
        return "overlay"
    a, b = _COMPACT_OF.get(frm), _COMPACT_OF.get(to)
    if a is None or b is None or (frm, to) in RARE_TRANSITIONS:
        return "other"
    x, y = _port(frm, "exit"), _port(to, "entry")
    if a == b:
        return "internal" if x == y or f"{x}>{y}" in _EDGE_IDS else "other"
    return "edge" if f"{a}>{b}" in _EDGE_IDS and f"{x}>{y}" in _EDGE_IDS else "other"


def _transitions(ledger) -> list:
    """`(from, to, reason)` per `transition` event; a missing `from` is the previous `to`."""
    out, cur = [], "QUEUED"
    for ev in ledger:
        if ev.get("type") != "transition":
            continue
        frm, to = ev.get("from") or cur, ev.get("to") or cur
        out.append((frm, to, ev.get("reason")))
        cur = to
    return out


def _counts(pairs) -> tuple:
    """`(edges, other)`: `{edge id: count}` in definition order, and the `other` transitions."""
    edges, other = {}, {}
    for frm, to, _ in pairs:
        cls = classify(frm, to)
        if cls == "other":
            other[(frm, to)] = other.get((frm, to), 0) + 1
        elif cls in ("edge", "internal"):
            ids = {f"{_COMPACT_OF[frm]}>{_COMPACT_OF[to]}",
                   f"{_port(frm, 'exit')}>{_port(to, 'entry')}"}
            for eid in ids & _EDGE_IDS:
                edges[eid] = edges.get(eid, 0) + 1
    return ({e["id"]: edges[e["id"]] for e in _DEFINITION["edges"] if e["id"] in edges},
            [{"from": f, "to": t, "count": n} for (f, t), n in sorted(other.items(), key=str)])


def _badge(state, pairs):
    st = state.get("state")
    last = None
    for frm, to, _ in pairs:
        for s in (frm, to):
            if s in _COMPACT_OF:
                last = s
    if st == "PARKED":
        reason = (state.get("park") or {}).get("reason")
        kind, at, owner = "parked", last, Q.park_owner(reason)
    elif st == "WAITING":
        waiting = state.get("waiting") or {}
        kind, at, owner, reason = "waiting", waiting.get("resume_to"), None, waiting.get("reason")
    elif st == "ABANDONED":
        kind, at, owner = "abandoned", last, None
        reason = pairs[-1][2] if pairs else None
    else:
        return None
    return {"kind": kind, "node": _COMPACT_OF.get(at), "leaf": _LEAF_OF.get(at),
            "owner": owner, "reason": reason}


def compact_overlay(state, ledger, *, loop_max=None, waiting=None) -> dict:
    """The campaign on the compact view, from its state and ledger alone."""
    pairs = _transitions(ledger)
    edges, _ = _counts(pairs)
    loops = int((state.get("counters") or {}).get("loops") or 0)
    limit = loop_max if loop_max is not None else "?"
    return {
        "schema": OVERLAY_SCHEMA, "flow": FLOW_ID, "campaign": state.get("id"),
        "current": _COMPACT_OF.get(state.get("state")), "badge": _badge(state, pairs),
        "edges": {k: v for k, v in edges.items() if k in _COMPACT_EDGE_IDS},
        "loops": loops, "loop_max": loop_max,
        "caption": JY.why(state, ledger, waiting, loops=f"{loops}/{limit}"),
    }


def _persona_leaves(reviewers) -> dict:
    out = {p: n["id"] for n in _LEAVES for p in n["personas"]}
    for name in reviewers:
        out.setdefault(name, "reviewers")
    return out


def _current_leaf(state, ledger, leaf_of_persona):
    st = state.get("state")
    if st != "REVIEWING":
        return _LEAF_OF.get(st)
    entered = max((i for i, e in enumerate(ledger)
                   if e.get("type") == "transition" and e.get("to") == st), default=-1)
    after = ledger[entered + 1:]
    ended = {e.get("run_id") for e in after if e.get("type") == "run.end"}
    for ev in reversed(after):
        if ev.get("type") == "run.start" and ev.get("run_id") not in ended:
            leaf = leaf_of_persona.get(ev.get("persona"))
            if leaf in _REVIEWING_LEAVES:
                return leaf
    return None


def _visits(state, pairs) -> dict:
    """Entries into each node from outside it; overlay states in between change nothing."""
    out = {n["id"]: 0 for n in _DEFINITION["nodes"]}
    last: set = set()
    seq = [s for frm, to, _ in pairs for s in (frm, to)] + [state.get("state")]
    for s in seq:
        inside = {n["id"] for n in _DEFINITION["nodes"] if s in n["states"]}
        if not inside:
            continue
        for nid in inside - last:
            out[nid] += 1
        last = inside
    return out


def _event_nodes(ledger, run_nodes) -> dict:
    """`{str(seq): [leaf ids]}` (SPEC-0611): the event's run's leaf, else the leaf of the state
    in force (a transition's destination). `REVIEWING` entered is its entry port, and any other
    event in it belongs to all its leaves; an overlay state carries the last node state."""
    out, cur, last = {}, "QUEUED", None
    for ev in ledger:
        entering = False
        if ev.get("type") == "transition":
            frm, cur = ev.get("from") or cur, ev.get("to") or cur
            if frm in _COMPACT_OF:
                last = frm
            entering = cur in _PORTS
        if cur in _COMPACT_OF:
            last = cur
        if ev.get("seq") is None:
            continue
        leaf = run_nodes.get(ev.get("run_id"))
        state = last if cur in OVERLAY_STATES else cur
        if leaf:
            leaves = [leaf]
        elif entering:
            leaves = [_PORTS[cur]["entry"]]
        elif state in _PORTS:
            leaves = list(_REVIEWING_LEAVES)
        else:
            leaves = [_LEAF_OF[state]] if state in _LEAF_OF else []
        out[str(ev["seq"])] = leaves
    return out


def _cost(runs) -> tuple:
    """`(cost_usd, unrecorded)`: the sum of the positive costs (None when there is none) and the
    number of runs without one."""
    costs = [r["cost_usd"] for r in runs if (r.get("cost_usd") or 0) > 0]
    return (round(sum(costs), 6) if costs else None), len(runs) - len(costs)


def _merge(spans) -> list:
    """The union of `(start, end)` spans, as disjoint ones in order."""
    out: list = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _uncovered(start, end, merged) -> list:
    """The parts of `[start, end]` that no span of `merged` covers."""
    out, at = [], start
    for a, b in merged:
        if a >= end:
            break
        if a > at:
            out.append((at, a))
        at = max(at, b)
    if end > at:
        out.append((at, end))
    return out


def _length(spans) -> float:
    return sum((b - a).total_seconds() for a, b in spans)


def _work_spans(ledger, runs, leaf_of_persona, start, end, now) -> list:
    """`(leaf or None, start, end)` per agent run and gate, clipped to the window."""
    moves = sorted(filter(None, (H._parse_ts(e.get("ts")) for e in ledger
                                 if e.get("type") == "transition")))
    spans = []
    for run in runs:
        began = H._parse_ts(run.get("started_at"))
        if not began:
            continue
        moved = next((t for t in moves if t > began), None)
        duration = run.get("duration_s")
        if run.get("status") == "running":
            ended = moved or now      # a dead runner's run must not absorb later idle time
        elif duration is not None:
            ended = began + dt.timedelta(seconds=duration)
        else:
            ended = moved
        spans.append((leaf_of_persona.get(run.get("persona")), began, ended))
    for event in ledger:
        duration = event.get("duration_s")
        if event.get("type") != "gate" or not isinstance(duration, (int, float)):
            continue
        took = dt.timedelta(seconds=max(0, duration))
        began = H._parse_ts(event.get("started_at"))
        if not began:                 # the event is appended when the gate ends
            stamp = H._parse_ts(event.get("ts"))
            began = stamp - took if stamp else None
        if began:
            spans.append(("gate_run", began, began + took))
    return [(leaf, max(a, start), min(b, end)) for leaf, a, b in spans
            if b and min(b, end) > max(a, start)]


def _awaited_leaf(state, visits, index):
    """The leaf that the `_HELD_STATES` visit at `index` waits for."""
    later = next((v.state for v in visits[index + 1:] if v.state in _NODE_STATES), None)
    if later:
        return _port(later, "entry")
    key = {"WAITING": "waiting", "PARKED": "park"}.get(state.get("state"))
    resume = (state.get(key) or {}).get("resume_to") if key else None
    if resume in _NODE_STATES:
        return _port(resume, "entry")
    last = next((v.state for v in reversed(visits) if v.state in _NODE_STATES), None)
    return _port(last, "exit") if last else None


def _timing(state, ledger, runs, leaf_of_persona, now) -> tuple:
    """`(work, wait, time)`: seconds per leaf that has any, and the overlay's `time` object.
    Idle parked time (SPEC-0628) is in `parked_s` alone, not in wall or wait."""
    now = H._aware(now)
    start, end = H.visit_bounds(state, ledger, now)
    visits = H.phase_visits(state, ledger, start, end)
    end = max(start, end or (visits[-1].end if visits else start))
    spans = _work_spans(ledger, runs, leaf_of_persona, start, end, now)
    covered = _merge((a, b) for _, a, b in spans)
    work = {leaf: _length(_merge((a, b) for at, a, b in spans if at == leaf))
            for leaf in {at for at, _, _ in spans}}
    reviews = sorted((began, leaf_of_persona[r.get("persona")]) for r in runs
                     if leaf_of_persona.get(r.get("persona")) in _REVIEWING_LEAVES
                     and (began := H._parse_ts(r.get("started_at"))))
    wait: dict = {}
    pending = queued = parked = 0.0
    for i, visit in enumerate(visits):
        idle = _uncovered(visit.start, min(visit.end, end), covered)
        # a running gate has no record yet: its open tail is neither work nor wait
        if (i == len(visits) - 1 and visit.state == state.get("state") == "GATING"
                and idle and idle[-1][1] == end):
            pending = _length([idle.pop()])
        if visit.state == "PARKED":     # not the queue's time, and no node's wait
            parked += _length(idle)
            continue
        if visit.state == "QUEUED":
            queued += _length(idle)
        for a, b in idle:
            if visit.state == "REVIEWING":
                leaf = next((at for began, at in reviews if a <= began < visit.end),
                            "review_triage")
            elif visit.state in _HELD_STATES:
                leaf = _awaited_leaf(state, visits, i)
            else:
                leaf = _LEAF_OF.get(visit.state)
            if leaf:
                wait[leaf] = wait.get(leaf, 0.0) + _length([(a, b)])
    wall = (end - start).total_seconds() - parked
    idle_s = wall - _length(covered) - pending
    off_work = work.pop(None, 0.0)
    off_wait = max(0.0, idle_s - sum(wait.values()))     # also the time in no state visit
    wall_s, work_s = round(wall), round(_length(covered))
    pending_s = min(round(pending), wall_s - work_s)
    wait_s = wall_s - work_s - pending_s
    return work, wait, {"wall_s": wall_s, "work_s": work_s,
                        "wait_s": wait_s, "queue_s": min(round(queued), wait_s),
                        "pending_s": pending_s, "parked_s": round(parked),
                        "off_node_work_s": round(off_work), "off_node_wait_s": round(off_wait)}


def _seconds_of(row):
    value = row.get("duration_s")
    return value if isinstance(value, (int, float)) else None


def node_durations(ledger, runs, leaf_of_persona) -> dict:
    """`{leaf: [seconds]}` of finished work (SPEC-0622): one sample per ended agent run, and on
    `gate_run` one per ended GATING visit, the sum of its gates' positive durations (one gate
    command alone would mix a fast check with the test suite)."""
    out: dict = {}
    for run in runs:
        leaf, took = leaf_of_persona.get(run.get("persona")), _seconds_of(run)
        if leaf and took is not None and run.get("status") != "running":
            out.setdefault(leaf, []).append(took)
    gating, total = False, 0.0
    for event in ledger:
        if event.get("type") == "transition":
            if total:
                out.setdefault("gate_run", []).append(total)
            gating, total = event.get("to") == "GATING", 0.0
        elif gating and event.get("type") == "gate":
            total += max(0, _seconds_of(event) or 0)
    return out


def compare_durations(own, project) -> dict:
    """Per leaf with both figures, this campaign's median duration (`own` is `node_durations`)
    against the project's (`{leaf: {"median_s", "samples"}}`)."""
    out = {}
    for leaf, durations in own.items():
        ref = project.get(leaf)
        if not durations or not ref:
            continue
        own_s, median_s = statistics.median(durations), ref["median_s"]
        out[leaf] = {"own_s": own_s, "median_s": median_s, "samples": ref["samples"],
                     "slow": (ref["samples"] >= 5 and own_s >= 1.5 * median_s
                              and own_s - median_s >= 60)}
    return out


def _add_timing(nodes, work, wait) -> None:
    """`work_s` and `wait_s` on every node: null unless reached, a group's the sum of its
    reached leaves."""
    reached = {n["id"]: (round(work.get(n["id"], 0)), round(wait.get(n["id"], 0)))
               for n in _LEAVES
               if nodes[n["id"]]["visits"] or nodes[n["id"]]["runs"]
               or n["id"] in work or n["id"] in wait}
    for nid, row in nodes.items():
        ids = [n["id"] for n in _LEAVES if n["parent"] == nid] if nid in _PARENTS else [nid]
        mine = [reached[i] for i in ids if i in reached]
        row["work_s"] = sum(w for w, _ in mine) if mine else None
        row["wait_s"] = sum(w for _, w in mine) if mine else None


def _gate_marks(ledger) -> tuple:
    """`(passed, failed, timed_out)` over the `gate` events (SPEC-0625): an interrupted red one
    neither passed nor failed; `timed_out` counts those with a required result that timed out."""
    passed = failed = timed = 0
    for event in ledger:
        if event.get("type") != "gate":
            continue
        results = [r for r in event.get("results") or [] if isinstance(r, dict)]
        if event.get("ok") is True:
            passed += 1
        elif event.get("ok") is False and not any(r.get("interrupted") for r in results):
            failed += 1
        timed += any(not r.get("ok") and r.get("required", True) and r.get("timed_out")
                     for r in results)
    return passed, failed, timed


def _verdict_parts(ev, verdict) -> tuple:
    """SPEC-0647: `(problem, fix, done_when)` of a `finding` event, not cut. The fields of the one
    matching item of its run's `verdict` when it has any, else split from the joined text."""
    detail = str(ev.get("detail") or "")
    split = PS.split_finding_text(detail)
    if not isinstance(verdict, dict):
        return split
    hits = [item for key in ("findings", "must_fix") for item in verdict.get(key) or []
            if isinstance(item, dict) and item.get("title") == ev.get("title")
            and (item.get("files") or []) == (ev.get("files") or [])]
    if len(hits) != 1:
        return split
    fix, done = (v.strip() if isinstance(v := hits[0].get(k), str) and v.strip() else None
                 for k in ("suggested_fix", "acceptance"))
    if fix is None and done is None:
        return split
    suffix = PS.finding_text(hits[0], "") or ""
    problem = detail[:-len(suffix)].strip() or None if detail.endswith(suffix) else split[0]
    return problem, fix, done


def _triage_waivers(ledger) -> dict:
    """SPEC-0650: key -> `("triager", reason)` of the ledger's `triage` events; the last wins."""
    out = {}
    for ev in ledger:
        waive = ev.get("waive") if ev.get("type") == "triage" else None
        for w in waive if isinstance(waive, list) else []:
            if isinstance(w, dict) and isinstance(w.get("key"), str):
                out[w["key"]] = ("triager", w.get("reason"))
    return out


def finding_groups(spec_id, ledger, leaf_of_persona, reports=(), detail_max=DETAIL_MAX,
                   waivers=None) -> list:
    """SPEC-0625: the `finding` events above `info`, one group per `followups.finding_key`.
    `reports` are `(key, persona, loop, status)` next to the `prior_status` of the ledger's
    `run.end` verdicts. A loop is 1 plus the fix transitions before it, so it never restarts
    with the loop budget. SPEC-0647: `detail` and its `problem` / `fix` / `done_when` parts are
    cut at `detail_max`, and `detail_cut` says one was. SPEC-0650: `waived_by` and
    `waive_reason` come from the first source that has the finding: `waivers["human"]` (key ->
    reason), the ledger's `triage` events, `waivers["packet"]` (key -> (origin, reason))."""
    human = (waivers or {}).get("human") or {}
    triaged = _triage_waivers(ledger)
    packets = (waivers or {}).get("packet") or {}
    groups: dict = {}
    verdicts: dict = {}                                                 # run id -> verdict
    said = [(key, -1, loop, status) for key, _, loop, status in reports]   # (key, at, loop, status)
    loop = 1
    for at, ev in enumerate(ledger):
        loop += H.is_fix_loop(ev)
        verdict = ev.get("verdict")
        if ev.get("type") == "run.end" and ev.get("verdict_ok") is True and isinstance(verdict, dict):
            verdicts[ev.get("run_id")] = verdict
            said += [(p["id"], at, loop, p["status"]) for p in verdict.get("prior_status") or []
                     if isinstance(p, dict) and isinstance(p.get("id"), str)
                     and p.get("status") in ("open", "fixed")]
        if ev.get("type") != "finding" or ev.get("severity") == "info":
            continue
        title = str(ev.get("title") or "")
        detail = str(ev.get("detail") or "")
        if title == "implementer blocker":           # else different blockers would merge
            title = next(iter(detail.strip().splitlines()), title)
        files = [str(f) for f in ev.get("files") or [] if f is not None]
        key = followups.finding_key(spec_id, title, files)
        group = groups.setdefault(key, {"first": at, "loops": set(), "severities": [],
                                        "personas": []})
        persona = ev.get("persona")
        group["loops"].add(loop)
        group["severities"].append(ev.get("severity"))
        if persona and persona not in group["personas"]:
            group["personas"].append(persona)
        group.update(title=title, files=files, detail=detail, event=ev, last=at, persona=persona)
    rows = []
    for key, group in groups.items():
        mine = [r for r in said if r[0] == key]
        high = [s for s in group["severities"] if s in _HIGH_SEVERITIES]
        persona = group["persona"]
        if any(r[3] == "waived" for r in mine):
            status = "waived"
        elif not mine:
            status = None
        else:
            status = "open" if group["last"] > mine[-1][1] else mine[-1][3]
        run_id = group["event"].get("run_id")
        texts = (group["detail"], *_verdict_parts(group["event"],
                                                  verdicts.get(run_id) if run_id else None))
        detail, problem, fix, done_when = (t if t is None else t[:detail_max] for t in texts)
        waived_by, reason = (("human", human[key]) if key in human else
                             triaged.get(key) or packets.get(key) or (None, None))
        rows.append((group["first"], {
            "key": key, "title": group["title"], "severity": (high or group["severities"])[-1],
            "personas": group["personas"],
            "node": "close" if persona == "close" else leaf_of_persona.get(persona),
            "files": group["files"], "detail": detail,
            "detail_cut": any(t is not None and len(t) > detail_max for t in texts),
            "problem": problem, "fix": fix, "done_when": done_when,
            **finding_blocks.blocks(problem, fix, files),
            "loops": sorted(group["loops"] | {r[2] for r in mine if r[3] == "open"}),
            "status": status, "waived_by": waived_by,
            "waive_reason": _CTRL.sub("", reason) if isinstance(reason, str) else None}))
    rows.sort(key=lambda r: (r[1]["status"] in ("fixed", "waived"),
                             r[1]["severity"] not in _HIGH_SEVERITIES, -len(r[1]["loops"]), r[0]))
    return [row for _, row in rows]


def overlay(state, ledger, *, runs, now, loop_max=None, waiting=None, gaps=(),
            reviewers=(), reports=(), detail_max=DETAIL_MAX, waivers=None) -> dict:
    """The campaign on both views. `runs` is `history.campaign_history(...)["runs"]` (or
    `history.campaign_run_rows`); `reviewers` names further reviewer personas
    (project-declared ones); `reports`, `detail_max` and `waivers` go to `finding_groups`."""
    out = compact_overlay(state, ledger, loop_max=loop_max, waiting=waiting)
    pairs = _transitions(ledger)
    out["edges"], other = _counts(pairs)
    leaf_of_persona = _persona_leaves(reviewers)
    parent = {n["id"]: n["parent"] for n in _LEAVES}
    node_runs: dict = {n["id"]: [] for n in _DEFINITION["nodes"]}
    unplaced, run_nodes = [], {}
    for run in runs:
        leaf = leaf_of_persona.get(run.get("persona"))
        if run.get("run_id") is not None:
            run_nodes[run["run_id"]] = leaf
        if leaf is None:
            unplaced.append(run)
            continue
        for nid in (leaf, parent[leaf]):
            if nid:
                node_runs[nid].append(run)
    start, end = H.visit_bounds(state, ledger, now)
    seconds: dict = {}
    for v in H.phase_visits(state, ledger, start, end):
        seconds[v.state] = seconds.get(v.state, 0.0) + (v.end - v.start).total_seconds()
    visits = _visits(state, pairs)
    gate_ok, gate_fail, gate_timeouts = _gate_marks(ledger)
    nodes = {}
    for node in _DEFINITION["nodes"]:
        nid, mine = node["id"], node_runs[node["id"]]
        if nid in _REVIEWING_LEAVES:
            count = len({r.get("loop") for r in mine})
            spent = [r["duration_s"] for r in mine if r.get("duration_s") is not None]
        else:
            count = visits[nid]
            spent = [seconds[s] for s in node["states"] if s in seconds]
        cost, unrecorded = _cost(mine)
        # SPEC-0624: the run that came closest to its own persona's cap
        fracs = [r["budget_frac"] for r in mine if r.get("budget_frac") is not None]
        # the `review` group's time is wall time: only its REVIEWING leaves sum run durations
        nodes[nid] = {"visits": count, "time_s": round(sum(spent)) if spent else None,
                      "time_basis": "agent" if nid in _REVIEWING_LEAVES else "wall",
                      "cost_usd": cost, "cost_unrecorded_runs": unrecorded, "runs": len(mine),
                      "budget_frac": max(fracs, default=None),
                      "timeouts": sum(r.get("status") == "timeout" for r in mine)
                      + (gate_timeouts if nid in ("gate_run", "gates") else 0)}
    nodes["gate_run"].update(gate_ok=gate_ok, gate_fail=gate_fail)
    work, wait, time = _timing(state, ledger, runs, leaf_of_persona, now)
    _add_timing(nodes, work, wait)
    longest = max((n["id"] for n in _LEAVES), key=lambda i: nodes[i]["time_s"] or 0)
    out.update(time=time, state=state.get("state"),
               current_leaf=_current_leaf(state, ledger, leaf_of_persona), nodes=nodes,
               dominant=longest if (nodes[longest]["time_s"] or 0) > 0 else None,
               run_nodes=run_nodes, event_nodes=_event_nodes(ledger, run_nodes),
               unplaced={"runs": len(unplaced), "cost_usd": _cost(unplaced)[0]},
               loop_cost_usd=_cost([r for r in runs if (r.get("loop") or 0) >= 1])[0] or 0,
               other=other, gaps=list(gaps),
               finished=state.get("state") in store.TERMINAL_STATES,
               findings=finding_groups(state.get("spec_id"), ledger, leaf_of_persona, reports,
                                       detail_max, waivers))
    return out


def _plural(n, word) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _total(values):
    """The sum of the recorded values, None when none is."""
    known = [v for v in values if v is not None]
    return (round(sum(known), 6) if known else None), len(known)


def _aggregate_caption(sample, loops) -> str:
    if not sample["campaigns"]:
        return "no campaigns match"
    outcomes = ", ".join(f"{sample[key]} {key.replace('_', ' ')}"
                         for key in ("merged", "handed_off", "abandoned", "live") if sample[key])
    return (f"{_plural(sample['campaigns'], 'campaign')} ({outcomes}); "
            f"{_plural(loops['total'], 'loop')}, median {loops['median']:g}")


def aggregate(summaries, *, filters, projects, unreadable, now) -> dict:
    """SPEC-0614: the sum of per-campaign overlays. One summary is `{campaign, outcome,
    created_at, closed_at, loops, edges, other, nodes, unplaced, gaps}`; from `edges` on, as
    `overlay()` returns them."""
    summaries = list(summaries)
    sample = {"campaigns": len(summaries), "merged": 0, "handed_off": 0, "abandoned": 0,
              "live": 0, "unreadable": len(unreadable),
              "with_gaps": sum(bool(s["gaps"]) for s in summaries)}
    edges, taken, other, stamps = {}, {}, {}, []
    for s in summaries:
        sample[s["outcome"] or "live"] += 1
        for eid, n in s["edges"].items():
            edges[eid] = edges.get(eid, 0) + n
            taken[eid] = taken.get(eid, 0) + 1
        for t in s["other"]:
            row = other.setdefault((t["from"], t["to"]), [0, 0])
            row[0] += t["count"]
            row[1] += 1
        stamp = s["closed_at"] or s["created_at"]
        if H._parse_ts(stamp):
            stamps.append(stamp)
    ids = [e["id"] for e in _DEFINITION["edges"] if e["id"] in edges]
    nodes = {}
    for node in _DEFINITION["nodes"]:
        nid = node["id"]
        rows = [s["nodes"][nid] for s in summaries]
        time_s, time_campaigns = _total(r["time_s"] for r in rows)
        cost, cost_campaigns = _total(r["cost_usd"] for r in rows)
        nodes[nid] = {"visits": sum(r["visits"] for r in rows),
                      "campaigns": sum(bool(r["visits"] or r["runs"]) for r in rows),
                      "time_s": time_s, "time_campaigns": time_campaigns,
                      "time_basis": "agent" if nid in _REVIEWING_LEAVES else "wall",
                      "cost_usd": cost, "cost_campaigns": cost_campaigns,
                      "cost_unrecorded_runs": sum(r["cost_unrecorded_runs"] for r in rows),
                      "runs": sum(r["runs"] for r in rows)}
    counts = [s["loops"] for s in summaries]
    median = statistics.median(counts) if counts else None
    loops = {"total": sum(counts), "median": median, "max": max(counts, default=None)}
    longest = max((n["id"] for n in _LEAVES), key=lambda i: nodes[i]["time_s"] or 0)
    return {
        "schema": AGGREGATE_SCHEMA, "flow": FLOW_ID,
        "generated_at": now.isoformat(timespec="seconds"), "filters": dict(filters),
        "projects": list(projects), "sample": sample, "unreadable": list(unreadable),
        "span": {"first": min(stamps, key=H._time_key, default=None),
                 "last": max(stamps, key=H._time_key, default=None)},
        "edges": {i: edges[i] for i in ids}, "edge_campaigns": {i: taken[i] for i in ids},
        "other": [{"from": f, "to": t, "count": n, "campaigns": c}
                  for (f, t), (n, c) in sorted(other.items(), key=str)],
        "nodes": nodes, "loops": loops,
        "unplaced": {"runs": sum(s["unplaced"]["runs"] for s in summaries),
                     "cost_usd": _total(s["unplaced"]["cost_usd"] for s in summaries)[0]},
        "dominant": longest if (nodes[longest]["time_s"] or 0) > 0 else None,
        "current": None, "current_leaf": None, "badge": None,
        "caption": _aggregate_caption(sample, loops),
    }
