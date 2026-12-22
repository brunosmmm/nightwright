"""SPEC-0614: `flow.aggregate`, `flowread.AggregateReader` and `nw campaign flow --aggregate`,
against the ledgers, the per-campaign overlays and the history index."""
import datetime as dt
import json
from collections import Counter

import pytest
from click.testing import CliRunner

from fixtures.dashboard_data import (AGG_ABANDONED, AGG_MERGED, AGG_NOSTATE, AGG_UNREADABLE,
                                     DRILL, agg_events, seed_aggregate)
from nightwright.agentic import flow as FL
from nightwright.agentic import flowread as FLR
from nightwright.agentic import history as H
from nightwright.agentic import store as S
from nightwright.cli import cli
from nightwright.console import console

pytestmark = pytest.mark.fast

NOW = dt.datetime.now().astimezone().replace(microsecond=0) + dt.timedelta(hours=1)


def _day(ago):
    return (NOW - dt.timedelta(days=ago)).date().isoformat()


FILTERS = ({}, {"project": "Meta-Tools"}, {"project": "Other"}, {"since": _day(5)},
           {"until": _day(5)}, {"project": "Meta-Tools", "since": _day(12), "until": _day(5)},
           {"project": "nope"})


@pytest.fixture
def cfg(tmp_path):
    return seed_aggregate(tmp_path)["cfg"]


def read(cfg, reader=None, **filters):
    return (reader or FLR.AggregateReader(cfg)).read(now=NOW, **filters)


@pytest.fixture
def summaries(monkeypatch):
    """The summaries the last read handed to `flow.aggregate`."""
    seen, real = {}, FL.aggregate

    def spy(rows, **kw):
        seen.clear()
        seen.update({r["campaign"]: r for r in rows})
        return real(rows, **kw)
    monkeypatch.setattr(FL, "aggregate", spy)
    return seen


def overlay_of(cfg, cid):
    events, gaps = H.read_ledger_with_gaps(cfg, cid)
    state = {"id": cid, "state": None} if cid == AGG_NOSTATE else S.read_state(cfg, cid)
    return FLR.campaign_overlay(cfg, cid, state, events, now=NOW, gaps=gaps)


def direct_counts(cfg, cids):
    """Edge and `other` counts from the ledgers' transitions, without `flow`'s counting."""
    definition = FL.full_definition()
    leaf = {s: n["id"] for n in definition["nodes"] for s in n["states"] if s != "REVIEWING"}
    counted = {e["id"] for e in definition["edges"] if e["counted"]}
    skip = set(FL.OVERLAY_STATES)
    edges, other = Counter(), Counter()
    for cid in cids:
        for e in H.read_ledger_with_gaps(cfg, cid)[0]:
            if e["type"] != "transition" or skip & {e["from"], e["to"]}:
                continue
            a = "review_triage" if e["from"] == "REVIEWING" else leaf.get(e["from"])
            b = "review_packet" if e["to"] == "REVIEWING" else leaf.get(e["to"])
            if f"{a}>{b}" in counted:
                edges[f"{a}>{b}"] += 1
            elif a != b:
                other[(e["from"], e["to"])] += 1
    return edges, other, counted


@pytest.mark.parametrize("filters", FILTERS)
def test_the_sample_is_the_history_index_selection(cfg, summaries, filters):
    doc = read(cfg, **filters)
    want = {r["campaign"]: r for r in
            H.filter_index(H.history_index(cfg, now=NOW, cache=False), **filters)}
    unreadable = {u["campaign"] for u in doc["unreadable"]}
    assert set(summaries) <= set(want) <= set(summaries) | unreadable
    loops = sorted(want[c]["loops"] for c in summaries)
    assert doc["loops"]["total"] == sum(loops) and doc["sample"]["campaigns"] == len(loops)
    assert doc["loops"]["max"] == (loops[-1] if loops else None)
    mid = len(loops) // 2
    assert doc["loops"]["median"] == (
        None if not loops else loops[mid] if len(loops) % 2 else (loops[mid - 1] + loops[mid]) / 2)
    for key in ("merged", "handed_off", "abandoned", "live"):
        assert doc["sample"][key] == sum((want[c]["outcome"] or "live") == key for c in summaries)


@pytest.mark.parametrize("filters", ({}, {"project": "Meta-Tools"}))
def test_counts_and_node_figures_are_the_sum_over_the_sample(cfg, summaries, monkeypatch,
                                                             filters):
    doc = read(cfg, **filters)
    cids = list(summaries)
    edges, other, counted = direct_counts(cfg, cids)
    assert {k: v for k, v in doc["edges"].items() if k in counted} == dict(edges)
    assert {(t["from"], t["to"]): t["count"] for t in doc["other"]} == dict(other)

    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    cli_edges, readable = Counter(), []
    for cid in cids:
        result = CliRunner().invoke(cli, ["campaign", "flow", cid, "--json"])
        if result.exit_code:
            assert cid == AGG_NOSTATE, result.output
            continue
        readable.append(cid)
        cli_edges.update(json.loads(result.output)["edges"])
    stateless = overlay_of(cfg, AGG_NOSTATE)["edges"] if AGG_NOSTATE in cids else {}
    assert Counter(doc["edges"]) == cli_edges + Counter(stateless)

    overlays = [overlay_of(cfg, cid) for cid in cids]
    for nid, row in doc["nodes"].items():
        rows = [o["nodes"][nid] for o in overlays]
        assert row["visits"] == sum(r["visits"] for r in rows), nid
        assert row["runs"] == sum(r["runs"] for r in rows), nid
        for key, have in (("time_s", "time_campaigns"), ("cost_usd", "cost_campaigns")):
            known = [r[key] for r in rows if r[key] is not None]
            assert row[have] == len(known), (nid, key)
            assert row[key] == (pytest.approx(sum(known)) if known else None), (nid, key)


def test_an_unrecorded_figure_is_null_never_zero(cfg):
    doc = read(cfg, project="Other")
    node = doc["nodes"]["implement"]
    assert node["cost_usd"] is None and node["cost_campaigns"] == 0 and node["runs"] == 1
    assert node["time_s"] > 0 and node["time_campaigns"] == 1
    assert doc["dominant"] is not None and doc["projects"] == ["Meta-Tools", "Other"]


def test_unreadable_stateless_and_other(cfg, monkeypatch):
    doc = read(cfg)
    assert [u["campaign"] for u in doc["unreadable"]] == [AGG_UNREADABLE]
    assert doc["unreadable"][0]["reason"].startswith("IsADirectoryError")
    assert doc["sample"]["unreadable"] == 1 and doc["sample"]["with_gaps"] >= 2
    assert {"from": "GATING", "to": "IMPLEMENTING", "count": 1, "campaigns": 1} in doc["other"]
    # listed whatever the filters: its scope is unknown
    assert read(cfg, project="nope")["sample"]["unreadable"] == 1

    real = FL.overlay

    def failing(state, events, **kw):
        if state.get("id") == AGG_MERGED:
            raise KeyError("broken")
        return real(state, events, **kw)
    monkeypatch.setattr(FL, "overlay", failing)
    broken = read(cfg)
    assert {u["campaign"] for u in broken["unreadable"]} == {AGG_UNREADABLE, AGG_MERGED}
    assert broken["sample"]["campaigns"] == doc["sample"]["campaigns"] - 1


def test_a_stateless_campaign_is_summed_as_live_with_a_gap(cfg, summaries):
    read(cfg)
    row = summaries[AGG_NOSTATE]
    assert row["outcome"] is None and "state.json: missing or unparsable" in row["gaps"]
    assert row["edges"]["implement>gate_run"] == 2


def test_terminal_summaries_are_memoized_until_the_ledger_grows(cfg, monkeypatch):
    built, real = [], FL.overlay
    monkeypatch.setattr(FL, "overlay",
                        lambda st, ev, **kw: built.append(st["id"]) or real(st, ev, **kw))
    reader = FLR.AggregateReader(cfg)
    first = read(cfg, reader)
    assert {AGG_MERGED, AGG_ABANDONED, DRILL} <= set(built)
    built.clear()
    assert read(cfg, reader) == first
    assert DRILL in built and AGG_NOSTATE in built          # live: their time grows
    assert not {AGG_MERGED, AGG_ABANDONED} & set(built)
    agg_events(cfg, AGG_MERGED, NOW, (0, "transition", {"from": "CLOSING", "to": "TRIAGING"}))
    built.clear()
    again = read(cfg, reader)
    assert AGG_MERGED in built and AGG_ABANDONED not in built
    assert again["edges"]["close>gates"] == \
        first["edges"].get("close>gates", 0) + 1


def _summary(cid, outcome, loops, *, time_s=None, cost=None, edges=None, visits=0):
    node = {"visits": visits, "runs": 0, "time_s": time_s, "cost_usd": cost,
            "cost_unrecorded_runs": 0}
    idle = {"visits": 0, "runs": 0, "time_s": None, "cost_usd": None, "cost_unrecorded_runs": 0}
    return {"campaign": cid, "outcome": outcome, "created_at": "2026-12-01T10:00:00+00:00",
            "closed_at": None, "loops": loops, "edges": edges or {}, "other": [], "gaps": [],
            "unplaced": {"runs": 0, "cost_usd": None},
            "nodes": {n["id"]: node if n["id"] == "implement" else idle
                      for n in FL.definition()["nodes"]}}


def _aggregate(rows):
    return FL.aggregate(rows, filters={}, projects=[], unreadable=[], now=NOW)


def test_aggregate_sums_median_null_and_caption():
    rows = [_summary("a", "merged", 0, time_s=10, cost=0.0, edges={"spec>implement": 1},
                     visits=1),
            _summary("b", "merged", 2, time_s=5, edges={"spec>implement": 2}, visits=2),
            _summary("c", None, 7)]
    doc = _aggregate(rows)
    assert doc["loops"] == {"total": 9, "median": 2, "max": 7}
    assert doc["edges"] == {"spec>implement": 3} and doc["edge_campaigns"] == {"spec>implement": 2}
    node = doc["nodes"]["implement"]
    assert (node["time_s"], node["time_campaigns"], node["campaigns"]) == (15, 2, 2)
    assert (node["cost_usd"], node["cost_campaigns"]) == (0.0, 1)      # a recorded zero is kept
    assert doc["nodes"]["close"]["time_s"] is None and doc["nodes"]["close"]["cost_usd"] is None
    assert doc["dominant"] == "implement" and doc["unplaced"] == {"runs": 0, "cost_usd": None}
    assert doc["caption"] == "3 campaigns (2 merged, 1 live); 9 loops, median 2"
    even = _aggregate(rows[:2])
    assert even["loops"]["median"] == 1
    assert even["caption"] == "2 campaigns (2 merged); 2 loops, median 1"
    empty = _aggregate([])
    assert empty["loops"] == {"total": 0, "median": None, "max": None}
    assert empty["caption"] == "no campaigns match" and empty["dominant"] is None
    assert empty["span"] == {"first": None, "last": None} and empty["edges"] == {}


def _cells(text):
    """The text tables' rows: first cell -> all cells."""
    rows = [[c.strip() for c in line.split("│")[1:-1]]
            for line in text.splitlines() if line.startswith("│")]
    return {row[0]: row for row in rows}


def test_cli_text_shows_recorded_figures_with_coverage_and_the_edges_table(cfg, monkeypatch):
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    monkeypatch.setattr(console, "width", 200)

    def run(*args):
        result = CliRunner().invoke(cli, ["campaign", "flow", "--aggregate", *args])
        assert result.exit_code == 0, result.output
        return result.output

    doc = json.loads(run("--json"))
    rows = _cells(run())
    size, node = doc["sample"]["campaigns"], doc["nodes"]["implement"]
    assert 0 < node["cost_campaigns"] < size and node["campaigns"] != size
    spent, cost = rows["implement"][2].removesuffix(" (most time)"), rows["implement"][3]
    assert spent.endswith(f"s {node['time_campaigns']}/{size}")
    assert cost == f"${node['cost_usd']:.2f} {node['cost_campaigns']}/{size}"

    eid = "implement>gate_run"
    count, campaigns = doc["edges"][eid], doc["edge_campaigns"][eid]
    assert count != campaigns
    assert rows[eid] == [eid, str(count), str(campaigns)]


def test_cli_text_shows_unplaced_runs_and_strips_control_characters(cfg, monkeypatch):
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    monkeypatch.setattr(console, "width", 200)
    mystery = {"run_id": "002-mystery", "persona": "mystery"}
    agg_events(cfg, AGG_MERGED, NOW,
               (0, "run.start", mystery),
               (0, "run.end", {**mystery, "duration_s": 1.0, "cost_usd": 0.25,
                               "charged_usd": 0.25}),
               (0, "transition", {"from": "GATING", "to": "BOGUS\x1b[31m"}))

    doc = read(cfg)
    assert doc["unplaced"]["runs"] > 0 and doc["unplaced"]["cost_usd"] > 0
    result = CliRunner().invoke(cli, ["campaign", "flow", "--aggregate"])
    assert result.exit_code == 0, result.output
    assert (f"unplaced: {doc['unplaced']['runs']} runs, cost "
            f"${doc['unplaced']['cost_usd']:.2f}") in result.output
    assert "GATING -> BOGUS[31m  1 in 1" in result.output and "\x1b" not in result.output


def test_a_change_of_reviewer_names_rebuilds_terminal_summaries(cfg, monkeypatch):
    built, real = [], FL.overlay
    monkeypatch.setattr(FL, "overlay",
                        lambda st, ev, **kw: built.append(st["id"]) or real(st, ev, **kw))
    reader = FLR.AggregateReader(cfg)
    read(cfg, reader)
    built.clear()
    monkeypatch.setattr(FLR, "_reviewer_names", lambda root: ("another_reviewer",))
    read(cfg, reader)
    assert {AGG_MERGED, AGG_ABANDONED} <= set(built)


def test_cli_text_json_and_usage_errors(cfg, monkeypatch):
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    monkeypatch.setattr(console, "width", 200)       # no cell of the node table wraps

    def run(*args):
        return CliRunner().invoke(cli, ["campaign", "flow", *args])

    result = run("--aggregate", "--project", "Other", "--since", _day(5), "--until", _day(0),
                 "--json")
    assert result.exit_code == 0, result.output
    doc = json.loads(result.output)
    assert doc["schema"] == "nw.flow.aggregate.v1" and doc["sample"]["campaigns"] == 1
    assert doc["filters"] == {"project": "Other", "since": _day(5), "until": _day(0)}

    text = run("--aggregate", "--project", "Other").output
    lines = {line.split()[1]: line for line in text.splitlines() if line.startswith("│")}
    assert "1 campaign (1 abandoned); 1 loop, median 1" in text and "project=Other" in text
    assert "not recorded 0/1" in lines["implement"] and "s 1/1" in lines["implement"]
    assert "not recorded 0/1" in lines["close"]
    assert "unreadable campaigns:" in text and AGG_UNREADABLE in text
    everything = run("--aggregate").output
    assert "other transitions:" in everything and "GATING -> IMPLEMENTING  1 in 1" in everything

    for args in (("--aggregate", DRILL), ("--project", "Other"), ("--since", _day(1)),
                 ("--until", _day(1)), (DRILL, "--project", "Other")):
        assert run(*args).exit_code == 2, args
    bad = run("--aggregate", "--since", "yesterday")
    assert bad.exit_code == 2 and "invalid date 'yesterday'" in bad.output
