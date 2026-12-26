"""SPEC-0611: the drilldown's flow graph data (`flow_definition`, `flow`, `older_runs`) against
`nw campaign flow`, the ledger and the history layer."""
import datetime as dt
import hashlib
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

import pytest
from identity_fixtures import without_names_files
from click.testing import CliRunner

from fixtures.dashboard_data import DRILL, seed_drill
from nightwright.agentic import flow as FL
from nightwright.agentic import flowread as FLR
from nightwright.agentic import history as H
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import campaign as CP
from nightwright.cli import cli
from test_dashboard_imports import QUEUE_SIDE

pytestmark = pytest.mark.fast

NOW = dt.datetime.now().astimezone().replace(microsecond=0) + dt.timedelta(hours=1)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    real = FLR.campaign_overlay
    monkeypatch.setattr(FLR, "campaign_overlay", lambda *a, **k: real(*a, **{**k, "now": NOW}))
    return seed_drill(tmp_path)["cfg"]


def test_the_drilldown_flow_is_the_cli_overlay(cfg, monkeypatch):
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    result = CliRunner().invoke(cli, ["campaign", "flow", DRILL, "--json"])
    assert result.exit_code == 0, result.output
    doc = CP.build(cfg, DRILL)
    assert doc["flow"] == json.loads(result.output)
    assert doc["flow_definition"] == FL.full_definition()
    assert doc["flow"]["current_leaf"] == "reviewers"
    assert doc["flow"]["other"] == [{"from": "GATING", "to": "IMPLEMENTING", "count": 1}]
    assert doc["flow"]["unplaced"] == {"runs": 1, "cost_usd": 0.25}
    assert [g for g in doc["flow"]["gaps"] if g.startswith("ledger: line")]
    assert set(doc["flow"]["event_nodes"]) == {str(e["seq"]) for e in S.read_ledger(cfg, DRILL)}


def test_edge_counts_node_figures_match_the_ledger_and_history(cfg):
    flow = CP.build(cfg, DRILL)["flow"]
    definition = FL.full_definition()
    leaf = {s: n["id"] for n in definition["nodes"] for s in n["states"] if s != "REVIEWING"}
    want = Counter()
    for e in S.read_ledger(cfg, DRILL):
        if e["type"] == "transition":
            a = "review_triage" if e["from"] == "REVIEWING" else leaf.get(e["from"])
            b = "review_packet" if e["to"] == "REVIEWING" else leaf.get(e["to"])
            want[f"{a}>{b}"] += 1
    for edge in definition["edges"]:
        if edge["counted"]:
            assert flow["edges"].get(edge["id"], 0) == want[edge["id"]], edge["id"]

    history = H.campaign_history(cfg, DRILL, now=NOW, cache=False)
    wall = {p["phase"]: p["wall_s"] for p in history["phases"]}
    assert flow["nodes"]["implement"]["time_s"] == wall["implement"]
    for node in definition["nodes"]:
        mine = [r for r in history["runs"] if r["persona"] in node["personas"]]
        row = flow["nodes"][node["id"]]
        spent = sum(r["cost_usd"] or 0 for r in mine)
        assert row["runs"] == len(mine) and (row["cost_usd"] or 0) == pytest.approx(spent)
        if row["time_basis"] == "agent":
            durations = [r["duration_s"] for r in mine if r["duration_s"] is not None]
            assert row["time_s"] == (round(sum(durations)) if durations else None)
    assert set(flow["run_nodes"]) == {r["run_id"] for r in history["runs"]}


def test_older_runs_are_the_rows_beyond_the_listed_ones(cfg):
    doc = CP.build(cfg, DRILL)
    ids = [r["run"] for r in doc["runs"] + doc["older_runs"]]
    assert len(doc["runs"]) == CP.RUNS_N and len(ids) == 26
    assert ids == sorted(ids, reverse=True)
    assert doc["older_runs"][-1]["run"] == "001-implementer"
    assert set(doc["older_runs"][0]) == set(doc["runs"][0])


@pytest.mark.parametrize("target,name,key", [(FLR, "campaign_overlay", "flow"),
                                             (FL, "full_definition", "flow_definition")])
def test_a_flow_failure_fails_alone(cfg, monkeypatch, target, name, key):
    def boom(*a, **k):
        raise ValueError("no flow")
    monkeypatch.setattr(target, name, boom)
    doc = CP.build(cfg, DRILL)
    assert doc[key] == {"error": "ValueError: no flow"}
    assert doc["runs"] and doc["older_runs"] and doc["story"]["loops"] and doc["timeline"]
    assert "error" not in doc["flow" if key == "flow_definition" else "flow_definition"]


def test_building_writes_nothing(cfg):
    root = Path(cfg["data_dir"])

    def tree():
        return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else ""
                for p in root.rglob("*")}
    before = tree()
    CP.build(cfg, DRILL)
    assert without_names_files(tree()) == without_names_files(before)


def test_run_rows_equal_the_history_runs(cfg):
    events, gaps = H.read_ledger_with_gaps(cfg, DRILL)
    runs, gaps = H.campaign_run_rows(cfg, DRILL, S.read_state(cfg, DRILL), events, now=NOW,
                                     gaps=gaps)
    history = H.campaign_history(cfg, DRILL, now=NOW, cache=False)
    assert runs == history["runs"]
    assert set(gaps) <= set(history["gaps"])


def test_one_ledger_read_and_no_history_build(cfg, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the flow must not build the campaign's history")
    for name in ("_header", "_global_records", "_conductor_attribution", "_campaign_dir_names"):
        monkeypatch.setattr(H, name, boom)
    calls, real = [], H.read_ledger_with_gaps
    marker = {"seq": 9999, "ts": NOW.isoformat(), "type": "note", "text": "only in this read",
              "author": "t"}

    def marked(*a):
        calls.append(a)
        events, gaps = real(*a)
        return [*events, marker], gaps
    monkeypatch.setattr(H, "read_ledger_with_gaps", marked)
    doc = CP.build(cfg, DRILL)
    assert "error" not in doc["flow"] and "error" not in doc["story"]
    assert len(calls) == 1
    # the marker is in no file: story, raw and overlay all come from that one read
    assert "9999" in doc["raw"] and "9999" in doc["flow"]["event_nodes"]
    assert doc["story"]["events"] == len(doc["raw"]) == len(doc["flow"]["event_nodes"])


def test_an_unreadable_ledger_is_an_error_not_an_empty_story(cfg, monkeypatch):
    real = Path.open

    def deny(self, *a, **k):
        if self.name == "ledger.jsonl":
            raise PermissionError(13, "denied", str(self))
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "open", deny)
    doc = CP.build(cfg, DRILL)
    for key in ("story", "raw", "flow"):
        assert doc[key]["error"].startswith("PermissionError"), key
    assert doc["runs"] and doc["state"]["state"] == "REVIEWING"


def test_a_missing_ledger_is_an_empty_story_and_a_gap(cfg, monkeypatch):
    real = Path.open

    def gone(self, *a, **k):
        if self.name == "ledger.jsonl":
            raise FileNotFoundError(2, "no such file", str(self))
        return real(self, *a, **k)
    monkeypatch.setattr(Path, "open", gone)
    doc = CP.build(cfg, DRILL)
    assert doc["story"]["events"] == 0 and "ledger: missing" in doc["flow"]["gaps"]


def test_no_queue_side_module_loads_flowread():
    mods = ", ".join(f"nightwright.agentic.{m}" for m in QUEUE_SIDE)
    code = f"import sys, {mods}; print('nightwright.agentic.flowread' in sys.modules)"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         check=True, timeout=120).stdout.strip()
    assert out == "False"
