"""SPEC-0622: the duration medians behind the drilldown's slow flag (`flow_medians`)."""
import datetime as dt
import http.client
import json
import threading
from pathlib import Path

import pytest
from identity_fixtures import without_names_files

from fixtures.dashboard_data import _campaign, agg_events, make_cfg
from nightwright.agentic import flow as FL
from nightwright.agentic import flowread as FLR
from nightwright.agentic import store
from nightwright.agentic.dashboard import campaign as CP
from nightwright.agentic.dashboard import server as SV

pytestmark = pytest.mark.fast

NOW = dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
DAY = 1440                                                      # minutes
LEAVES_OF = {"implementer": "implement", "gate_triager": "gate_triage"}


def _to(state):
    return {"type": "transition", "to": state}


def _gate(seconds):
    return {"type": "gate", "duration_s": seconds}


def _run(persona, seconds, status="ok"):
    return {"persona": persona, "duration_s": seconds, "status": status}


def test_node_durations_of_runs():
    runs = [_run("implementer", 100.0), _run("implementer", 900.0, "timeout"),
            _run("implementer", 5.0, "running"), _run("implementer", None),
            _run("gate_triager", 30.0), _run("mystery", 7.0)]
    assert FL.node_durations([], runs, LEAVES_OF) == {
        "implement": [100.0, 900.0], "gate_triage": [30.0]}


def test_one_gate_sample_per_ended_gating_visit():
    ledger = [_to("GATING"), _gate(2.0), _gate(600.0), _gate(0.0), _gate(None), _to("TRIAGING"),
              _to("GATING"), _gate(0.0), _to("IMPLEMENTING"),       # nothing positive: no sample
              _to("CLOSING"), _gate(50.0),                          # not a GATING visit
              _to("GATING"), _gate(30.0), _to("REVIEWING"),
              _to("GATING"), _gate(99.0)]                           # still open: not finished
    assert FL.node_durations(ledger, [], LEAVES_OF) == {"gate_run": [602.0, 30.0]}


@pytest.mark.parametrize("own,median,samples,slow", [
    (150.0, 90.0, 5, True),                 # 60 s over, above 1.5 times
    (149.0, 90.0, 5, False),                # 59 s over
    (150.0, 90.0, 4, False),                # one sample short
    (300.0, 200.0, 5, True),                # exactly 1.5 times
    (299.0, 200.0, 5, False),
])
def test_slow_thresholds(own, median, samples, slow):
    got = FL.compare_durations({"implement": [own]},
                               {"implement": {"median_s": median, "samples": samples}})
    assert got == {"implement": {"own_s": own, "median_s": median, "samples": samples,
                                 "slow": slow}}


def test_only_leaves_with_both_figures_are_compared():
    ref = {"median_s": 10.0, "samples": 9}
    assert FL.compare_durations({"implement": [10.0, 20.0, 90.0]}, {"close": ref}) == {}
    got = FL.compare_durations({"implement": [10.0, 20.0, 90.0]}, {"implement": ref})
    assert got["implement"]["own_s"] == 20.0


def _seed(cfg, cid, state, durations, *, ago=DAY, project="Meta-Tools", gates=(), usd=None):
    """A campaign that ran an implementer per duration and then `gates`, ending `ago` minutes
    before NOW."""
    _campaign(cfg, cid, state, NOW, created_min=ago + 120, project=project)
    events = [(ago + 100, "transition", {"from": "QUEUED", "to": "IMPLEMENTING"})]
    for i, seconds in enumerate(durations):
        run = {"run_id": f"{i:03}-implementer", "persona": "implementer"}
        events += [(ago + 90, "run.start", run), (ago + 80, "run.end", {**run, "duration_s": seconds})]
    events.append((ago + 70, "transition", {"from": "IMPLEMENTING", "to": "GATING"}))
    events += [(ago + 60, "gate", {"duration_s": seconds}) for seconds in gates]
    events.append((ago, "transition", {"from": "GATING", "to": state}))
    agg_events(cfg, cid, NOW, *events)
    if usd is not None:
        _set_cost(cfg, cid, usd)


def _set_cost(cfg, cid, usd):
    path = store.campaign_dir(cfg, cid) / "state.json"
    state = json.loads(path.read_text())
    state["cost"] = {**(state.get("cost") or {}), "total_usd": usd}
    path.write_text(json.dumps(state))


@pytest.fixture
def cfg(tmp_path):
    cfg = make_cfg(tmp_path / "data", tmp_path / "config")
    _seed(cfg, "me", "IMPLEMENTING", [400.0], ago=0, gates=(5.0, 395.0))
    for i, seconds in enumerate([60.0, 80.0, 100.0, 120.0]):
        _seed(cfg, f"merged-{i}", "MERGED", [seconds], gates=(10.0, 90.0))
    # loops once more than the others and still counts once
    _seed(cfg, "handed", "HANDED_OFF", [1.0, 100.0, 5000.0], gates=(10.0, 90.0))
    _seed(cfg, "other-project", "MERGED", [9000.0], project="Other")
    _seed(cfg, "abandoned", "ABANDONED", [9000.0])
    _seed(cfg, "live", "IMPLEMENTING", [9000.0])
    _seed(cfg, "old", "MERGED", [9000.0], ago=31 * DAY)
    return cfg


def test_the_project_median_samples_delivered_recent_campaigns(cfg):
    got = FLR.AggregateReader(cfg).medians("Meta-Tools", exclude="me", now=NOW)
    assert got == {"implement": {"median_s": 100.0, "samples": 5},
                   "gate_run": {"median_s": 100.0, "samples": 5}}
    with_me = FLR.AggregateReader(cfg).medians("Meta-Tools", exclude="merged-0", now=NOW)
    assert with_me["implement"]["samples"] == 4             # `me` is live
    assert FLR.AggregateReader(cfg).medians(None, now=NOW) == {}


def test_medians_summarize_only_the_selected_and_skip_the_unreadable(cfg, monkeypatch):
    real, seen = FLR._summary, []

    def summary(cfg, cid, *a):
        seen.append(cid)
        if cid == "merged-3":
            raise OSError("no")
        return real(cfg, cid, *a)
    monkeypatch.setattr(FLR, "_summary", summary)
    got = FLR.AggregateReader(cfg).medians("Meta-Tools", exclude="me", now=NOW)
    assert got["implement"]["samples"] == 4
    assert sorted(seen) == ["handed", "merged-0", "merged-1", "merged-2", "merged-3"]


def test_the_drilldown_section(cfg):
    doc = CP.build(cfg, "me", FLR.AggregateReader(cfg))
    assert doc["flow_medians"] == {"project": "Meta-Tools", "window_days": 30, "nodes": {
        "implement": {"own_s": 400.0, "median_s": 100.0, "samples": 5, "slow": True},
        "gate_run": {"own_s": 400.0, "median_s": 100.0, "samples": 5, "slow": True}},
        "cost": {"median_usd": 1.25, "samples": 5}}
    assert "flow_medians" not in CP.build(cfg, "me")
    aggregate = FLR.AggregateReader(cfg).read(now=NOW)        # summaries carry them, it does not
    assert aggregate["sample"]["campaigns"] and '"durations"' not in json.dumps(aggregate)


def test_a_campaign_with_no_project_has_no_nodes(cfg):
    _seed(cfg, "loose", "IMPLEMENTING", [400.0], ago=0, project=None)
    doc = CP.build(cfg, "loose", FLR.AggregateReader(cfg))
    assert doc["flow_medians"] == {"project": None, "window_days": 30, "nodes": {},
                                   "cost": None}


def test_a_failing_reader_fails_that_section_alone(cfg):
    class Broken:
        def references(self, *a, **k):
            raise ValueError("no medians")
    doc = CP.build(cfg, "me", Broken())
    assert doc["flow_medians"] == {"error": "ValueError: no medians"}
    assert "error" not in doc["flow"] and "error" not in doc["state"]


def test_the_server_route_returns_the_section_and_writes_nothing(cfg):
    root = Path(cfg["data_dir"])

    def tree():
        return {str(p): (p.stat().st_size, p.stat().st_mtime_ns) if p.is_file() else None
                for p in root.rglob("*")}
    srv = SV.make_server(cfg, "127.0.0.1:0")
    before = tree()                                     # the server itself writes its secret
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=30)
        conn.request("GET", "/api/campaigns/me")
        response = conn.getresponse()
        assert response.status == 200
        body = json.loads(response.read())
        conn.close()
    finally:
        srv.shutdown()
        srv.server_close()
    assert body["flow_medians"]["nodes"]["implement"]["slow"] is True
    assert without_names_files(tree()) == without_names_files(before)


def _costs(cfg, **usd):
    for cid, value in usd.items():
        _set_cost(cfg, cid.replace("_", "-"), value)


def test_the_typical_campaign_cost(cfg):
    """SPEC-0624: the median total of the same selection as the durations, from 5 samples."""
    # every campaign outside the selection is expensive: one counted would move the median
    _costs(cfg, me=900.0, other_project=900.0, abandoned=900.0, live=900.0, old=900.0,
           merged_0=1.0, merged_1=2.0, merged_2=4.0, merged_3=8.0, handed=16.0)
    reader = FLR.AggregateReader(cfg)
    nodes, cost = reader.references("Meta-Tools", exclude="me", now=NOW)
    assert cost == {"median_usd": 4.0, "samples": 5}
    assert nodes == reader.medians("Meta-Tools", exclude="me", now=NOW) == {
        "implement": {"median_s": 100.0, "samples": 5},
        "gate_run": {"median_s": 100.0, "samples": 5}}
    assert CP.build(cfg, "me", reader)["flow_medians"]["cost"] == cost
    assert reader.references(None, now=NOW) == ({}, None)
    assert '"total_usd": 16' not in json.dumps(reader.read(now=NOW))     # the aggregate is as before


@pytest.mark.parametrize("costless", [0.0, None])
def test_a_costless_campaign_is_no_sample_and_four_are_too_few(cfg, costless):
    _costs(cfg, merged_0=1.0, merged_1=2.0, merged_2=4.0, merged_3=8.0, handed=costless)
    assert FLR.AggregateReader(cfg).references("Meta-Tools", exclude="me", now=NOW)[1] is None
    _seed(cfg, "fifth", "MERGED", [100.0], usd=3.0)
    assert FLR.AggregateReader(cfg).references("Meta-Tools", exclude="me", now=NOW)[1] == {
        "median_usd": 3.0, "samples": 5}
