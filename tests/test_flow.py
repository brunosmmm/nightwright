"""SPEC-0609: the flow definition, the campaign overlay and `nw campaign flow`."""
import ast
import datetime as dt
import hashlib
import inspect
import itertools
import json
import shutil
from collections import Counter
from pathlib import Path

import pytest
from click.testing import CliRunner

from nightwright.agentic import collator, flow as FL, history as H, journey as JY, packet
from nightwright.agentic import personas as PS
from nightwright.agentic import queue as Q
from nightwright.agentic import store
from nightwright.agentic.profiles import resolve_profile
from nightwright.cli import cli

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parent / "fixtures"
RECORDED = json.loads((FIXTURES / "flow_transitions.json").read_text())
T0 = dt.datetime(2026, 12, 1, 10, 0, tzinfo=dt.timezone.utc)
LOOP_CID = "SPEC-0394-20261102-ae5b"        # in the agentic_history fixture


def _ts(minutes):
    return (T0 + dt.timedelta(minutes=minutes)).isoformat()


def _moves(*steps):
    """`(to, reason)` steps after QUEUED as transition events, one minute apart."""
    out, cur = [], "QUEUED"
    for i, (to, reason) in enumerate(steps):
        out.append({"type": "transition", "from": cur, "to": to, "reason": reason,
                    "ts": _ts(i + 1)})
        cur = to
    return out


def _state(state, **extra):
    return {"id": "c1", "state": state, "created_at": _ts(0), **extra}


def _run(persona, cost=1.0, duration=60.0, loop=0):
    return {"persona": persona, "cost_usd": cost, "duration_s": duration, "loop": loop}


def _overlay(state, ledger, runs=(), **kw):
    return FL.overlay(state, ledger, runs=list(runs), now=T0 + dt.timedelta(hours=2), **kw)


LOOPING = (("OPENING", "admitted"), ("IMPLEMENTING", "opened"), ("GATING", "implemented"),
           ("TRIAGING", "gates_failed"), ("IMPLEMENTING", "triage_fix"),
           ("GATING", "implemented"), ("REVIEWING", "gates_green"),
           ("IMPLEMENTING", "review_fix"), ("GATING", "implemented"),
           ("REVIEWING", "gates_green"))


# ---- definition -------------------------------------------------------------------------

def test_definition_shape_and_consistency():
    doc = FL.definition()
    assert doc["schema"] == "nw.flow.v1" and doc["id"] == "default"
    nodes = {n["id"]: n for n in doc["nodes"]}
    assert len(nodes) == len(doc["nodes"])
    parents = {n["parent"] for n in doc["nodes"] if n["parent"]}
    compact = {i for i, n in nodes.items() if n["level"] == "compact"}
    leaves = set(nodes) - parents
    assert compact == {"spec", "implement", "gates", "review", "close", "delivered"}
    assert compact & leaves == {"implement", "close", "delivered"}
    for n in doc["nodes"]:
        assert set(n) == {"id", "label", "level", "parent", "states", "personas", "kind"}
        assert n["kind"] in {"step", "decision", "group", "terminal"}
        assert n["parent"] is None or n["parent"] in compact
    assert nodes["reviewers"]["kind"] == "step"
    for gid in parents:
        children = [n for n in doc["nodes"] if n["parent"] == gid]
        for key in ("states", "personas"):
            assert set(nodes[gid][key]) == {x for c in children for x in c[key]}
    assert set(doc["layout"]["compact"]) == compact
    assert set(doc["layout"]["full"]) == leaves
    for view in doc["layout"].values():
        assert len({tuple(v) for v in view.values()}) == len(view)
    assert doc["layout"]["compact"]["close"] == [4, 0]
    assert doc["layout"]["full"]["divergence"] == [7, 1]
    ids = [e["id"] for e in doc["edges"]]
    assert len(set(ids)) == len(ids) == 28
    for e in doc["edges"]:
        assert e["id"] == f"{e['from']}>{e['to']}"
        assert {e["from"], e["to"]} <= compact or {e["from"], e["to"]} <= leaves
        assert e["kind"] in {"forward", "loop"}
    assert {e["id"] for e in doc["edges"] if not e["counted"]} == {
        "review_packet>reviewers", "reviewers>collator", "collator>review_triage"}
    assert "gate_triage>close" in ids
    assert doc["ports"] == {"REVIEWING": {"entry": "review_packet", "exit": "review_triage"}}


# the Design table: id: (kind, parent, states, personas, compact [col,row], full [col,row])
REVIEWER_NAMES = tuple(PS.REVIEWER_PERSONAS)
DESIGN_NODES = {
    "spec": ("group", None, ("SPEC_WRITING", "SPEC_REVIEW"),
             ("spec_writer", "spec_reviewer"), [0, 0], None),
    "spec_write": ("step", "spec", ("SPEC_WRITING",), ("spec_writer",), None, [0, 0]),
    "spec_review": ("decision", "spec", ("SPEC_REVIEW",), ("spec_reviewer",), None, [1, 0]),
    "implement": ("step", None, ("IMPLEMENTING",), ("implementer",), [1, 0], [2, 0]),
    "gates": ("group", None, ("GATING", "TRIAGING"), ("gate_triager",), [2, 0], None),
    "gate_run": ("decision", "gates", ("GATING",), (), None, [3, 0]),
    "gate_triage": ("step", "gates", ("TRIAGING",), ("gate_triager",), None, [3, 1]),
    "review": ("group", None, ("REVIEWING", "DIVERGENCE_TRIAGE"),
               ("review_marshal", *REVIEWER_NAMES, "findings_collator", "review_triager",
                "divergence_triager"), [3, 0], None),
    "review_packet": ("step", "review", ("REVIEWING",), ("review_marshal",), None, [4, 0]),
    "reviewers": ("step", "review", ("REVIEWING",), REVIEWER_NAMES, None, [5, 0]),
    "collator": ("step", "review", ("REVIEWING",), ("findings_collator",), None, [6, 0]),
    "review_triage": ("decision", "review", ("REVIEWING",), ("review_triager",), None, [7, 0]),
    "divergence": ("decision", "review", ("DIVERGENCE_TRIAGE",), ("divergence_triager",),
                   None, [7, 1]),
    "close": ("step", None, ("CLOSING",), ("conflict_resolver",), [4, 0], [8, 0]),
    "delivered": ("terminal", None, ("MERGED", "HANDED_OFF"), (), [5, 0], [9, 0]),
}
DESIGN_LOOP_EDGES = {
    "gates>implement", "review>implement", "close>gates", "spec_review>spec_write",
    "gate_triage>gate_run", "gate_triage>implement", "review_triage>implement",
    "divergence>implement", "close>gate_triage",
}
DESIGN_FORWARD_EDGES = {
    "spec>implement", "implement>gates", "gates>review", "gates>close", "review>close",
    "close>delivered", "spec_write>spec_review", "spec_review>implement",
    "spec_write>implement", "implement>gate_run", "gate_run>gate_triage",
    "gate_run>review_packet", "gate_run>close", "gate_triage>close", "review_packet>reviewers",
    "reviewers>collator", "collator>review_triage", "review_triage>divergence",
    "review_triage>close",
}


def test_definition_matches_the_design_table():
    doc = FL.definition()
    assert [n["id"] for n in doc["nodes"]] == list(DESIGN_NODES)
    for node in doc["nodes"]:
        kind, parent, states, personas, compact, full = DESIGN_NODES[node["id"]]
        assert (node["kind"], node["parent"]) == (kind, parent), node["id"]
        assert node["level"] == ("compact" if compact else "full"), node["id"]
        assert sorted(node["states"]) == sorted(states), node["id"]
        assert sorted(node["personas"]) == sorted(personas), node["id"]
        assert doc["layout"]["compact"].get(node["id"]) == compact, node["id"]
        assert doc["layout"]["full"].get(node["id"]) == full, node["id"]
    assert {e["id"]: e["kind"] for e in doc["edges"]} == {
        **dict.fromkeys(DESIGN_LOOP_EDGES, "loop"),
        **dict.fromkeys(DESIGN_FORWARD_EDGES, "forward")}
    assert FL.OVERLAY_STATES == ("QUEUED", "OPENING", "WAITING", "PARKED", "ABANDONED")


def test_definition_is_a_copy():
    doc = FL.definition()
    doc["nodes"][0]["states"].append("X")
    doc["ports"]["REVIEWING"]["entry"] = "x"
    doc["layout"]["compact"].clear()
    again = FL.definition()
    assert "X" not in again["nodes"][0]["states"] and again["layout"]["compact"]
    assert again["ports"]["REVIEWING"]["entry"] == "review_packet"


# ---- drift ------------------------------------------------------------------------------

def _unpartitioned(states):
    compact = [n for n in FL.definition()["nodes"] if n["level"] == "compact"]
    return [s for s in states
            if sum(s in n["states"] for n in compact) + (s in FL.OVERLAY_STATES) != 1]


def test_every_queue_state_is_placed_once(monkeypatch):
    assert _unpartitioned(Q.STATES) == []
    monkeypatch.setattr(Q, "STATES", (*Q.STATES, "NEW_STATE"))
    assert _unpartitioned(Q.STATES) == ["NEW_STATE"]


def test_every_builtin_persona_is_placed_once():
    parents = {n["parent"] for n in FL.definition()["nodes"]}
    leaves = [n for n in FL.definition()["nodes"] if n["id"] not in parents]
    for name in {*PS.PERSONAS, packet.MARSHAL, collator.NAME}:
        placed = sum(name in n["personas"] for n in leaves) + (name in FL.OFF_FLOW_PERSONAS)
        assert placed == 1, name


# ---- transitions ------------------------------------------------------------------------

def test_recorded_pairs_classify_as_in_the_spec_table():
    assert len(RECORDED) == 51
    assert [(r["from"], r["to"], FL.classify(r["from"], r["to"])) for r in RECORDED] == \
        [(r["from"], r["to"], r["class"]) for r in RECORDED]
    assert Counter(r["class"] for r in RECORDED) == {
        "edge": 12, "internal": 6, "overlay": 31, "other": 2}


def test_replay_counts_edges_and_other():
    ledger = [{"type": "transition", "from": r["from"], "to": r["to"]}
              for r in RECORDED for _ in range(r["count"])]
    doc = _overlay(_state("MERGED"), ledger)
    definition = FL.definition()
    compact = definition["layout"]["compact"]
    node_of = {s: n["id"] for n in definition["nodes"] if n["id"] in compact for s in n["states"]}
    for edge in definition["edges"]:
        if edge["from"] in compact and edge["to"] in compact:
            want = sum(r["count"] for r in RECORDED if r["class"] == "edge"
                       and (node_of[r["from"]], node_of[r["to"]]) == (edge["from"], edge["to"]))
            assert doc["edges"].get(edge["id"], 0) == want, edge["id"]
    assert doc["edges"]["close>delivered"] == 326          # shared by both views, counted once
    assert doc["edges"]["gate_run>gate_triage"] == 314
    assert doc["edges"]["review_triage>divergence"] == 23
    assert not set(doc["edges"]) & {"review_packet>reviewers", "reviewers>collator",
                                    "collator>review_triage"}
    assert all(v > 0 for v in doc["edges"].values())
    assert doc["other"] == [
        {"from": "SPEC_WRITING", "to": "CLOSING", "count": 2},
        {"from": "TRIAGING", "to": "DIVERGENCE_TRIAGE", "count": 1}]


def test_every_drawn_pair_has_a_full_edge():
    definition = FL.definition()
    edges = {e["id"] for e in definition["edges"]}
    ports = definition["ports"]["REVIEWING"]
    parents = {n["parent"] for n in definition["nodes"]}
    leaves = {s: n["id"] for n in definition["nodes"] if n["id"] not in parents
              for s in n["states"] if s != "REVIEWING"}
    for frm, to in itertools.product(Q.STATES, repeat=2):
        if FL.classify(frm, to) not in ("edge", "internal"):
            continue
        a = ports["exit"] if frm == "REVIEWING" else leaves[frm]
        b = ports["entry"] if to == "REVIEWING" else leaves[to]
        assert a == b or f"{a}>{b}" in edges, (frm, to)


@pytest.mark.parametrize("reason", ["waived", "spec_renamed"])
def test_triage_to_close_is_counted_on_both_views(reason):
    doc = _overlay(_state("CLOSING"), [{"type": "transition", "from": "TRIAGING",
                                        "to": "CLOSING", "reason": reason}])
    assert doc["edges"] == {"gates>close": 1, "gate_triage>close": 1}


def test_unknown_states_are_reported_not_raised():
    ledger = _moves(("OPENING", "admitted"), ("IMPLEMENTING", "opened"), ("NEWTHING", "new"))
    doc = _overlay(_state("NEWTHING"), ledger)
    assert doc["current"] is None and doc["current_leaf"] is None and doc["badge"] is None
    assert doc["state"] == "NEWTHING"
    assert doc["other"] == [{"from": "IMPLEMENTING", "to": "NEWTHING", "count": 1}]


def test_missing_from_is_the_previous_to():
    doc = _overlay(_state("GATING"), [{"type": "transition", "to": "IMPLEMENTING"},
                                      {"type": "transition", "to": "GATING"}])
    assert doc["edges"] == {"implement>gates": 1, "implement>gate_run": 1}


# ---- overlay ----------------------------------------------------------------------------

def test_looping_campaign():
    state = _state("REVIEWING", counters={"loops": 2})
    ledger = _moves(*LOOPING)
    runs = [_run("implementer", 2.0, loop=0), _run("implementer", 0.0, loop=1),
            _run("implementer", None, loop=2), _run("gate_triager", 0.5, loop=0),
            _run("review_marshal", 0.0, 10, 1), _run("conformance_reviewer", 1.0, 100, 1),
            _run("test_reviewer", 2.0, 200, 1), _run("test_reviewer", 0.0, 50, 2),
            _run("review_triager", None, None, 1)]
    doc = _overlay(state, ledger, runs, loop_max=3, gaps=["a gap"])
    assert doc["current"] == "review" and doc["current_leaf"] is None
    assert doc["loops"] == state["counters"]["loops"] and doc["loop_max"] == 3
    assert doc["caption"] == JY.why(state, ledger, None, loops="2/3")
    assert doc["gaps"] == ["a gap"]
    assert doc["edges"]["gates>implement"] == 1 and doc["edges"]["review>implement"] == 1
    assert doc["edges"]["review_triage>implement"] == 1
    assert doc["edges"]["gate_run>review_packet"] == 2
    nodes = doc["nodes"]
    assert set(nodes) == {n["id"] for n in FL.definition()["nodes"]}
    assert nodes["implement"]["visits"] == 3 and nodes["gates"]["visits"] == 3
    assert nodes["gate_run"]["visits"] == 3 and nodes["gate_triage"]["visits"] == 1
    assert nodes["review"]["visits"] == 2 and nodes["reviewers"]["visits"] == 2
    assert nodes["spec"] == {"visits": 0, "time_s": None, "time_basis": "wall", "cost_usd": None,
                             "cost_unrecorded_runs": 0, "runs": 0, "work_s": None, "wait_s": None,
                             "budget_frac": None, "timeouts": 0}
    assert nodes["implement"]["cost_usd"] == 2.0
    assert nodes["implement"]["cost_unrecorded_runs"] == 2 and nodes["implement"]["runs"] == 3
    assert nodes["review_packet"]["cost_usd"] is None
    assert nodes["review_triage"]["time_s"] is None
    assert nodes["reviewers"]["time_s"] == 350 and nodes["reviewers"]["cost_usd"] == 3.0
    assert nodes["gate_run"]["time_s"] == 180
    assert nodes["gates"]["time_s"] == 180 + 60


def test_reset_loops_keep_edge_history():
    state = _state("REVIEWING", counters={"loops": 0})
    ledger = _moves(*LOOPING)
    doc = _overlay(state, ledger)
    assert doc["loops"] == 0 and doc["edges"]["review>implement"] == 1
    assert doc["loop_max"] is None
    assert doc["caption"] == JY.why(state, ledger, None, loops="0/?")


@pytest.mark.parametrize("reason,owner", [("human_decision", "human"),
                                          ("loop_exhausted", "conductor")])
def test_parked_badge(reason, owner):
    ledger = _moves(*LOOPING[:5], ("PARKED", reason))
    doc = _overlay(_state("PARKED", park={"reason": reason}), ledger)
    assert doc["current"] is None and doc["current_leaf"] is None
    assert doc["badge"] == {"kind": "parked", "node": "implement", "leaf": "implement",
                            "owner": owner, "reason": reason}


def test_parked_from_review_and_from_queued():
    ledger = _moves(*LOOPING, ("PARKED", "human"))
    badge = _overlay(_state("PARKED", park={"reason": "human"}), ledger)["badge"]
    assert badge["node"] == "review" and badge["leaf"] is None
    badge = _overlay(_state("PARKED", park={"reason": "human"}),
                     _moves(("PARKED", "human")))["badge"]
    assert badge["node"] is None and badge["leaf"] is None


def test_waiting_abandoned_queued_and_opening():
    ledger = _moves(*LOOPING[:3], ("WAITING", "no_slot"))
    state = _state("WAITING", waiting={"resume_to": "GATING", "reason": "no_slot"})
    wf = JY.waiting_for(state, ledger)
    doc = _overlay(state, ledger, waiting=wf)
    assert doc["badge"] == {"kind": "waiting", "node": "gates", "leaf": "gate_run",
                            "owner": None, "reason": "no_slot"}
    assert doc["caption"] == JY.why(state, ledger, wf, loops="0/?")
    queued = _overlay(_state("WAITING", waiting={"resume_to": "QUEUED"}), [])["badge"]
    assert queued["node"] is None and queued["leaf"] is None

    ledger = _moves(*LOOPING[:2], ("PARKED", "human"), ("ABANDONED", "dropped"))
    badge = _overlay(_state("ABANDONED"), ledger)["badge"]
    assert badge == {"kind": "abandoned", "node": "implement", "leaf": "implement",
                     "owner": None, "reason": "dropped"}

    for name in ("QUEUED", "OPENING"):
        doc = _overlay(_state(name), [])
        assert doc["current"] is None and doc["current_leaf"] is None and doc["badge"] is None
    pending = _overlay(_state("IMPLEMENTING", park_requested={"reason": "human"}), [])
    assert pending["badge"] is None and pending["current"] == "implement"


def test_park_and_resume_is_one_visit():
    ledger = _moves(("OPENING", "admitted"), ("IMPLEMENTING", "opened"), ("PARKED", "human"),
                    ("IMPLEMENTING", "resumed"))
    doc = _overlay(_state("IMPLEMENTING"), ledger)
    assert doc["nodes"]["implement"]["visits"] == 1
    assert doc["edges"] == {}


def test_current_leaf_of_an_open_review_run():
    start = {"type": "run.start", "persona": "implementer", "run_id": "001"}   # orphaned
    ledger = [start, *_moves(*LOOPING),
              {"type": "run.start", "persona": "test_reviewer", "run_id": "002"}]
    state = _state("REVIEWING")
    assert _overlay(state, ledger)["current_leaf"] == "reviewers"
    ledger.append({"type": "run.end", "persona": "test_reviewer", "run_id": "002"})
    assert _overlay(state, ledger)["current_leaf"] is None
    ledger.append({"type": "run.start", "persona": "implementer", "run_id": "003"})
    assert _overlay(state, ledger)["current_leaf"] is None
    ledger.append({"type": "run.start", "persona": "findings_collator", "run_id": "004"})
    assert _overlay(state, ledger)["current_leaf"] == "collator"


def test_unlisted_and_declared_reviewer_personas():
    ledger = [*_moves(*LOOPING),
              {"type": "run.start", "persona": "docs_reviewer", "run_id": "009"}]
    runs = [_run("docs_reviewer", 1.5, 30), _run("mystery", 0.25), _run(None, 0.0)]
    doc = _overlay(_state("REVIEWING"), ledger, runs)
    assert doc["unplaced"] == {"runs": 3, "cost_usd": 1.75}
    doc = _overlay(_state("REVIEWING"), ledger, runs, reviewers=["docs_reviewer"])
    assert doc["unplaced"] == {"runs": 2, "cost_usd": 0.25}
    assert doc["nodes"]["reviewers"]["cost_usd"] == 1.5
    assert doc["nodes"]["review"]["runs"] == 1
    assert doc["current_leaf"] == "reviewers"
    assert _overlay(_state("REVIEWING"), ledger, [_run("mystery", 0.0)])["unplaced"] == {
        "runs": 1, "cost_usd": None}


def test_compact_overlay_keys_and_ids():
    doc = FL.compact_overlay(_state("REVIEWING"), _moves(*LOOPING))
    assert set(doc) == {"schema", "flow", "campaign", "current", "badge", "edges", "loops",
                        "loop_max", "caption"}
    assert doc["schema"] == "nw.flow.overlay.v1" and doc["campaign"] == "c1"
    assert set(doc["edges"]) == {"implement>gates", "gates>implement", "gates>review",
                                 "review>implement"}


# ---- SPEC-0611: the drilldown's additions ------------------------------------------------

def test_full_definition_is_the_full_view_of_the_definition():
    doc, full = FL.definition(), FL.full_definition()
    parents = {n["parent"] for n in doc["nodes"] if n["parent"]}
    at = doc["layout"]["full"]
    assert full["schema"] == "nw.flow.v1" and full["id"] == doc["id"]
    assert set(full) == {"schema", "id", "nodes", "groups", "edges", "layout"}
    assert full["nodes"] == [n for n in doc["nodes"] if n["id"] not in parents]
    assert {n["id"] for n in full["nodes"]} == set(at)
    assert full["groups"] == [
        {"id": p["id"], "label": p["label"],
         "members": [n["id"] for n in doc["nodes"] if n["parent"] == p["id"]]}
        for p in doc["nodes"] if p["id"] in parents]
    assert full["edges"] == [e for e in doc["edges"] if e["from"] in at and e["to"] in at]
    assert full["layout"] == {"full": at}
    full["nodes"][0]["states"].append("X")                      # a copy
    assert FL.full_definition() != full and FL.definition() == doc


def test_dominant_is_the_leaf_with_the_largest_time():
    steps = (("IMPLEMENTING", "opened"), ("GATING", "implemented"), ("CLOSING", "gates_green"),
             ("MERGED", "merged"))
    doc = _overlay(_state("MERGED"), _moves(*steps))           # one minute each: a tie
    assert [doc["nodes"][n]["time_s"] for n in ("implement", "gate_run", "close")] == [60] * 3
    assert doc["dominant"] == "implement"                       # first in definition order
    reviewing = (("IMPLEMENTING", "opened"), ("REVIEWING", "gates_green"))
    doc = _overlay(_state("REVIEWING"), _moves(*reviewing),
                   [_run("conformance_reviewer", duration=4000),
                    _run("conformance_reviewer", duration=4000)])
    assert doc["dominant"] == "reviewers"                       # agent time beats wall time
    assert doc["nodes"]["reviewers"]["time_s"] == 8000
    doc = _overlay(_state("QUEUED"), [])
    assert doc["dominant"] is None


def test_time_basis():
    nodes = _overlay(_state("QUEUED"), [])["nodes"]
    agent = {i for i, n in nodes.items() if n["time_basis"] == "agent"}
    assert agent == {"review_packet", "reviewers", "collator", "review_triage"}
    assert {n["time_basis"] for i, n in nodes.items() if i not in agent} == {"wall"}


def test_run_nodes_covers_every_run():
    runs = [{**_run(persona), "run_id": f"{i:03}"} for i, persona in enumerate(
        ("implementer", "docs_reviewer", "mystery", "review_triager"))]
    doc = _overlay(_state("IMPLEMENTING"), [], runs, reviewers=("docs_reviewer",))
    assert doc["run_nodes"] == {"000": "implement", "001": "reviewers", "002": None,
                                "003": "review_triage"}
    for nid in ("implement", "reviewers", "review_triage"):
        assert list(doc["run_nodes"].values()).count(nid) == doc["nodes"][nid]["runs"]
    assert doc["unplaced"]["runs"] == 1


def test_event_nodes_follow_the_four_rules():
    every = ["review_packet", "reviewers", "collator", "review_triage"]

    def move(frm, to):
        return {"type": "transition", "from": frm, "to": to, "ts": _ts(1)}

    def note(**kw):
        return {"type": "note", "ts": _ts(1), **kw}

    ledger = [
        note(),                                         # 0: before the first node state
        move("QUEUED", "IMPLEMENTING"),                 # 1: the destination
        note(run_id="rev"),                             # 2: its run's leaf wins
        note(run_id="mystery"),                         # 3: an unplaced run: the state's leaf
        move("IMPLEMENTING", "REVIEWING"),              # 4: the entry port
        note(),                                         # 5: all the REVIEWING leaves
        note(run_id="rev"),                             # 6: the run's leaf
        move("REVIEWING", "PARKED"),                    # 7: carried REVIEWING: all four
        note(),                                         # 8
        move("PARKED", "REVIEWING"),                    # 9: resume enters again
        move("REVIEWING", "WAITING"),                   # 10
        move("WAITING", "GATING"),                      # 11
        move("GATING", "ABANDONED"),                    # 12: carried GATING
        move("ABANDONED", "NEWTHING"),                  # 13: unknown state
        note(),                                         # 14
    ]
    ledger = [{**e, "seq": i} for i, e in enumerate(ledger)]
    runs = [{**_run("conformance_reviewer"), "run_id": "rev"},
            {**_run("mystery"), "run_id": "mystery"}]
    got = _overlay(_state("NEWTHING"), ledger, runs)["event_nodes"]
    assert got == {str(i): want for i, want in enumerate([
        [], ["implement"], ["reviewers"], ["implement"], ["review_packet"], every,
        ["reviewers"], every, every, ["review_packet"], every, ["gate_run"], ["gate_run"],
        [], []])}


def test_queue_does_not_import_flow():
    for node in ast.walk(ast.parse(inspect.getsource(Q))):
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or "").endswith("flow")
            assert "flow" not in {a.name for a in node.names}
        elif isinstance(node, ast.Import):
            assert not any(a.name.endswith(".flow") for a in node.names)


# ---- CLI --------------------------------------------------------------------------------

@pytest.fixture
def invoke(tmp_path, monkeypatch):
    root = tmp_path / "data"
    shutil.copytree(FIXTURES / "agentic_history", root)
    cfg = {"data_dir": str(root), "cache_dir": str(tmp_path / "cache"),
           "agentic": {"default_profile": "balanced", "history": {"cache": True}}}
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    monkeypatch.setattr("nightwright.console.console._width", 200)    # COLUMNS is read once, at import

    def run(*args):
        return CliRunner().invoke(cli, ["campaign", "flow", *args])
    run.cfg, run.tmp = cfg, tmp_path
    return run


def _tree_hash(root):
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        digest.update(str(path.relative_to(root)).encode())
        if path.is_file():
            digest.update(path.read_bytes())
    return digest.hexdigest()


def test_cli_definition(invoke):
    result = invoke("--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == FL.definition()
    text = invoke()
    assert text.exit_code == 0, text.output
    assert "gate_triager" in text.output and "gate_triage -> close" in text.output


def test_cli_overlay_matches_history_and_writes_nothing(invoke):
    before = _tree_hash(invoke.tmp)
    result = invoke(LOOP_CID, "--json")
    assert result.exit_code == 0, result.output
    text = invoke(LOOP_CID)
    assert text.exit_code == 0, text.output
    assert _tree_hash(invoke.tmp) == before
    doc = json.loads(result.output)
    history = H.campaign_history(invoke.cfg, LOOP_CID, cache=False)
    assert doc["schema"] == "nw.flow.overlay.v1" and doc["campaign"] == LOOP_CID
    assert doc["caption"] in text.output and "implement" in text.output
    state = store.campaign_state(invoke.cfg, LOOP_CID)
    ledger = store.read_ledger(invoke.cfg, LOOP_CID)
    limit = resolve_profile(invoke.cfg, state.get("profile")).get("loop_max")
    loops = (state.get("counters") or {}).get("loops", 0)
    assert limit is not None and doc["loop_max"] == limit and doc["loops"] == loops
    assert doc["caption"] == JY.why(state, ledger, JY.waiting_for(state, ledger),
                                    loops=f"{loops}/{limit}")
    wall = {p["phase"]: p["wall_s"] for p in history["phases"]}
    for node, phase in (("spec", "spec"), ("implement", "implement"), ("gates", "gate"),
                        ("close", "close"), ("review", "review")):
        assert (doc["nodes"][node]["time_s"] or 0) == wall[phase], node
    spent = sum(r["cost_usd"] for r in history["runs"] if (r["cost_usd"] or 0) > 0)
    nodes = FL.definition()["nodes"]
    parents = {n["parent"] for n in nodes}
    for ids in ([n["id"] for n in nodes if n["id"] not in parents],
                [n["id"] for n in nodes if n["level"] == "compact"]):
        total = sum(doc["nodes"][i]["cost_usd"] or 0 for i in ids)
        assert total + (doc["unplaced"]["cost_usd"] or 0) == pytest.approx(spent)
    for leaf in ("review_packet", "reviewers", "collator", "review_triage"):
        durations = [r["duration_s"] for r in history["runs"]
                     if r["persona"] in next(n for n in nodes if n["id"] == leaf)["personas"]
                     and r["duration_s"] is not None]
        assert doc["nodes"][leaf]["time_s"] == (round(sum(durations)) if durations else None)


def test_cli_spec_id_and_unknown(invoke):
    result = invoke("SPEC-0394", "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["campaign"] == LOOP_CID
    assert invoke("SPEC-0394").exit_code == 0
    missing = invoke("NOPE")
    assert missing.exit_code == 1 and "no campaign 'NOPE'" in missing.stderr


def _campaign(cfg, state, ledger, runs=()):
    """Write one campaign (state, ledger, run records) into the temporary data dir."""
    root = store.campaign_dir(cfg, state["id"])
    root.mkdir(parents=True)
    (root / "state.json").write_text(json.dumps(state))
    (root / "ledger.jsonl").write_text("".join(json.dumps(e) + "\n" for e in ledger))
    for rid, record in runs:
        run_dir = store.runs_dir(cfg, state["id"]) / rid
        run_dir.mkdir(parents=True)
        (run_dir / "run.json").write_text(json.dumps(record))


def test_cli_waiting_campaign_uses_project_limit_and_reviewers(invoke):
    repo = invoke.tmp / "repo"
    personas, profiles = repo / ".nw" / "personas", repo / ".nw" / "profiles"
    personas.mkdir(parents=True)
    profiles.mkdir(parents=True)
    (personas / "docs_reviewer.yaml").write_text(
        "schema: nw.persona.v1\nname: docs_reviewer\nrole: reviewer\n"
        "template: docs_reviewer.md\n")
    (personas / "docs_reviewer.md").write_text("Review the docs.\n")
    (profiles / "balanced.yaml").write_text("schema: nw.profile.v1\nloop_max: 7\n")
    state = {"id": "IDEA-1-20261201-aaaa", "state": "WAITING", "created_at": _ts(0),
             "profile": "balanced", "repo": {"root": str(repo)}, "counters": {"loops": 2},
             "waiting": {"resume_to": "REVIEWING", "reason": "no_slot"}}
    ledger = _moves(*LOOPING, ("WAITING", "no_slot"))
    _campaign(invoke.cfg, state, ledger, [("001", _run("docs_reviewer", 1.5, 30, 1))])

    result = invoke(state["id"], "--json")
    assert result.exit_code == 0, result.output
    doc = json.loads(result.output)
    limit = resolve_profile(invoke.cfg, "balanced", project_root=str(repo))["loop_max"]
    assert limit == 7 and doc["loop_max"] == limit
    assert doc["caption"] == JY.why(state, ledger, JY.waiting_for(state, ledger), loops="2/7")
    assert doc["caption"] == "waiting for a campaign slot, then review"
    assert doc["badge"] == {"kind": "waiting", "node": "review", "leaf": None, "owner": None,
                            "reason": "no_slot"}
    assert doc["unplaced"] == {"runs": 0, "cost_usd": None}
    assert doc["nodes"]["reviewers"]["runs"] == 1
    assert doc["nodes"]["reviewers"]["cost_usd"] == 1.5


def _cells(output, node):
    """The cells of `node`'s row in the text node table."""
    for line in output.splitlines():
        cells = [c.strip() for c in line.split("\u2502")][1:-1]
        if cells and cells[0].removesuffix(" *") == node:
            return cells
    raise AssertionError(f"no row for {node} in:\n{output}")


def test_cli_text_parked_with_unplaced_other_and_gaps(invoke):
    state = {"id": "IDEA-2-20261201-bbbb", "state": "PARKED", "created_at": _ts(0),
             "profile": "balanced", "park": {"reason": "loop_exhausted"},
             "counters": {"loops": 3}}
    ledger = [*_moves(("OPENING", "admitted"), ("SPEC_WRITING", "opened"),
                      ("CLOSING", "waived"), ("GATING", "regate"),
                      ("TRIAGING", "gates_failed"), ("IMPLEMENTING", "triage_fix"),
                      ("PARKED", "loop_exhausted")),
              {"type": "run.start", "persona": "implementer", "run_id": "003", "ts": _ts(6)},
              {"type": "run.end", "persona": "implementer", "run_id": "003", "ts": _ts(7)}]
    _campaign(invoke.cfg, state, ledger, [("001", _run("implementer", 0.0)),
                                          ("002", _run("mystery", 0.25))])
    result = invoke(state["id"])
    assert result.exit_code == 0, result.output
    lines = [line.strip() for line in result.output.splitlines()]
    assert f"{state['id']}  PARKED  loops 3/3" in lines
    assert "parked: loop limit reached (3/3)" in lines
    assert "parked (conductor) at implement: loop_exhausted" in lines
    assert _cells(result.output, "implement")[3] == "not recorded"          # cost, not $0.00
    assert _cells(result.output, "delivered")[2:4] == ["not recorded"] * 2  # time, cost
    assert "unplaced: 1 runs, cost $0.25" in lines
    longest = json.loads(invoke(state["id"], "--json").output)["dominant"]
    assert _cells(result.output, longest)[2].endswith("s (most time)")
    assert result.output.count("(most time)") == 1
    at = lines.index("other transitions:")
    assert lines[at + 1:at + 3] == ["CLOSING -> GATING  1", "SPEC_WRITING -> CLOSING  1"]
    assert "run 003: no run record" in lines[lines.index("gaps:") + 1:]


def test_cli_text_unknown_state_prints_its_name(invoke):
    state = {"id": "IDEA-3-20261201-cccc", "state": "NEWTHING", "created_at": _ts(0),
             "profile": "no_such_profile"}
    _campaign(invoke.cfg, state, _moves(("OPENING", "admitted"), ("NEWTHING", "new")),
              [("001", _run("mystery", None))])
    result = invoke(state["id"])
    assert result.exit_code == 0, result.output
    lines = [line.strip() for line in result.output.splitlines()]
    assert f"{state['id']}  NEWTHING  loops 0/?" in lines
    assert "unplaced: 1 runs, cost not recorded" in lines
    assert _cells(result.output, "implement")[2:4] == ["not recorded"] * 2


def test_cli_text_labels_agent_time(invoke):
    state = {"id": "IDEA-4-20261201-dddd", "state": "REVIEWING", "created_at": _ts(0),
             "profile": "balanced"}
    _campaign(invoke.cfg, state, _moves(("IMPLEMENTING", "opened"), ("REVIEWING", "green")),
              [("001", _run("conformance_reviewer", 1.0, 90000, 0))])
    result = invoke(state["id"])
    assert result.exit_code == 0, result.output
    assert _cells(result.output, "reviewers")[2] == "90000s agent (most time)"
    assert _cells(result.output, "implement")[2] == "60s"
    assert _cells(result.output, "review")[2].endswith("s")          # wall time, unlabelled


# ---- SPEC-0647: a finding in full and in parts ------------------------------------------

def _finding_ledger(item, *, detail=None, verdict=True, verdict_ok=True, run_id="r1"):
    """A reviewer's `run.end` and the `finding` event the queue records for `item`."""
    end = {"type": "run.end", "run_id": run_id, "verdict_ok": verdict_ok, "ts": _ts(1),
           "verdict": {"findings": [item]} if verdict else None}
    event = {"type": "finding", "persona": "test_reviewer", "severity": "major", "ts": _ts(1),
             "title": item["title"], "files": list(item.get("files") or []), "run_id": run_id,
             "detail": Q.finding_detail(item) if detail is None else detail}
    return [end, event]


def _finding(ledger, **kw):
    (row,) = _overlay(_state("REVIEWING"), ledger, **kw)["findings"]
    return row


def test_a_long_finding_is_cut_at_the_callers_limit():
    item = {"title": "t", "detail": "x" * 5000, "files": ["a.py"]}
    short = _finding(_finding_ledger(item))
    assert (len(short["detail"]), len(short["problem"]), short["detail_cut"]) == (1000, 1000, True)
    full = _finding(_finding_ledger(item), detail_max=20_000)
    assert full["detail"] == full["problem"] == "x" * 5000 and full["detail_cut"] is False
    huge = _finding(_finding_ledger({**item, "detail": "y" * 25_000}), detail_max=20_000)
    assert len(huge["detail"]) == 20_000 and huge["detail_cut"] is True


def test_parts_come_from_the_verdict_fields():
    item = {"title": "t", "detail": "it breaks\nDone when: quoted", "files": ["a.py"],
            "suggested_fix": "do\nthis", "acceptance": "it works", "trigger": "on tuesdays"}
    row = _finding(_finding_ledger(item))
    assert row["problem"] == "it breaks\nDone when: quoted\ntrigger: on tuesdays"
    assert (row["fix"], row["done_when"]) == ("do\nthis", "it works")
    assert row["detail_cut"] is False


# a verdict item whose values the joined text cannot give back: the splitter reads other parts
AMBIGUOUS = {"title": "t", "detail": "it breaks", "files": ["a.py"],
             "suggested_fix": "mend it\nDone when: not this",
             "acceptance": "it works\nFix: nor this\nDone when: the log says so"}
EXACT = ("it breaks", AMBIGUOUS["suggested_fix"], AMBIGUOUS["acceptance"])


def _parts(row):
    return row["problem"], row["fix"], row["done_when"]


def _split_of(item):
    split = PS.split_finding_text(Q.finding_detail(item))
    assert split != EXACT                  # else a fallback could not be told from a match
    return split


def test_the_verdict_fields_win_over_the_joined_text():
    assert _parts(_finding(_finding_ledger(AMBIGUOUS))) == EXACT
    assert _split_of(AMBIGUOUS)


@pytest.mark.parametrize("other", [
    [dict(AMBIGUOUS)],                                   # two items match
    None])                                               # no item at all
def test_no_single_matching_item_falls_back_to_the_joined_text(other):
    end, event = _finding_ledger(AMBIGUOUS)
    end["verdict"] = {"findings": [AMBIGUOUS], "must_fix": other} if other else {"findings": []}
    assert _parts(_finding([end, event])) == _split_of(AMBIGUOUS)


@pytest.mark.parametrize("change", [{"files": ["b.py"]}, {"title": "another"}])
def test_a_differing_item_is_not_matched(change):
    end, event = _finding_ledger(AMBIGUOUS)
    end["verdict"] = {"findings": [{**AMBIGUOUS, **change}]}
    assert _parts(_finding([end, event])) == _split_of(AMBIGUOUS)


def test_another_runs_verdict_is_not_matched():
    end, event = _finding_ledger(AMBIGUOUS)
    assert _parts(_finding([{**end, "run_id": "r2"}, event])) == _split_of(AMBIGUOUS)


def test_a_must_fix_item_is_matched():
    item = {"title": "t", "detail": "broken", "files": ["a.py"], "acceptance": "works"}
    end, event = _finding_ledger(item, detail="broken")    # the queue records `detail` alone
    end["verdict"] = {"must_fix": [item]}
    assert _parts(_finding([end, event])) == ("broken", None, "works")


def test_an_item_is_matched_on_the_events_title_before_the_blocker_rewrite():
    item = {**AMBIGUOUS, "title": "implementer blocker"}
    row = _finding(_finding_ledger(item))
    assert row["title"] == "it breaks" and _parts(row) == EXACT


@pytest.mark.parametrize("kw", [{"verdict": False}, {"verdict_ok": False}])
def test_parts_come_from_the_joined_text_without_a_usable_verdict(kw):
    item = {"title": "t", "detail": "broken\nbadly", "suggested_fix": "mend\nit",
            "acceptance": "mended\nfully"}
    row = _finding(_finding_ledger(item, **kw))
    assert (row["problem"], row["fix"], row["done_when"]) == ("broken\nbadly", "mend\nit",
                                                              "mended\nfully")


def test_parts_that_are_absent_are_null():
    def parts(detail):
        row = _finding(_finding_ledger({"title": "t", "detail": "d"}, detail=detail))
        return row["problem"], row["fix"], row["done_when"]

    assert parts("only the problem") == ("only the problem", None, None)
    assert parts("p\nFix: f") == ("p", "f", None)
    assert parts("p\nDone when: w") == ("p", None, "w")
    assert parts("") == (None, None, None)


@pytest.mark.parametrize("item", [
    {"detail": "p\nsecond", "suggested_fix": "f\nmore", "acceptance": "w\nmore"},
    {"detail": "p"}, {"suggested_fix": "f"}, {"acceptance": "w"},
    {"detail": "Fix: in prose\np", "acceptance": "w"}, {}])
def test_split_finding_text_inverts_finding_text(item):
    text = PS.finding_text(item)
    problem, fix, done_when = PS.split_finding_text(text)
    again = {"detail": problem, "suggested_fix": fix, "acceptance": done_when}
    assert PS.finding_text(again) == text
    if "suggested_fix" in item:
        assert (problem, fix, done_when) == (item.get("detail"), item["suggested_fix"],
                                             item.get("acceptance"))


def test_findings_carry_lead_rest_diffs_and_fix_blocks():       # SPEC-0657
    item = {"title": "t", "detail": "A first sentence that is long. More.\n@@ -1 +1 @@\n-a\n+b",
            "files": ["a.py"], "suggested_fix": "Do this."}
    row = _finding(_finding_ledger(item))
    assert (row["lead"], row["rest"]) == ("A first sentence that is long.", "More.")
    assert row["diffs"][0]["files"][0]["name"] == "a.py"
    assert row["fix_blocks"] == [{"type": "prose", "text": "Do this."}]
    assert row["problem"].endswith("+b") and row["fix"] == "Do this."
