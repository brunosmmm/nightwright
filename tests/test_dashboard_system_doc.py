"""SPEC-0903: the `nw.dashboard.system.v1` document and `GET /api/system`."""
import json
import threading
from pathlib import Path

import pytest
import waits
from test_dashboard_server import Srv
from test_system_timeline import BASE, at, campaign, cfg, root, ts, write_lines  # noqa: F401

from fixtures.dashboard_data import seed
from nightwright.agentic import machine_history as MH
from nightwright.agentic import store as S
from nightwright.agentic import system_timeline as ST
from nightwright.agentic.dashboard import roadmap as ROAD
from nightwright.agentic.dashboard import snapshot as SN
from nightwright.agentic.dashboard import system_doc as SYS

pytestmark = pytest.mark.fast

NOW = at(90)


def mk(what_kind, what, start, end=None, **kw):
    kw.setdefault("source", "sample")
    return ST._record(what_kind, what, ts(start), end=None if end is None else ts(end), **kw)


def waits_seed(cfg):
    campaign(cfg, "c1", "P", (0, "usage_limit", "claude"), (10, "runner_restart", "draining"),
             (20, "merge_held", "red_base"), (30, "campaign_slot", None),
             (40, "gate_slot", None), (50, "other", "temp_pressure"))
    campaign(cfg, "c2", "Q", (0, "merge_held", "red_base"), (30, "usage_limit", "cursor"),
             (40, "other", "runner_not_running"))


def marks(doc):
    return {p["id"]: p for p in doc["periods"]}


def test_document_holds_the_window_waits_items_and_colors(cfg):
    waits_seed(cfg)
    doc = SYS.build(cfg, now=NOW)
    assert doc["schema"] == "nw.dashboard.system.v1"
    assert (doc["since"], doc["until"]) == (NOW.timestamp() - 48 * 3600, NOW.timestamp())
    assert ["c1", at(0).timestamp(), at(10).timestamp(), "usage_limit"] in doc["waits"]
    assert ["c2", at(40).timestamp(), at(60).timestamp(), "other"] in doc["waits"]
    assert set(doc["items"]) == {"c1", "c2"} == {w[0] for w in doc["waits"]}
    item = doc["items"]["c1"]
    assert set(item) == {"name", "title", "project", "color"}
    assert item["project"] == "P" and "no spec yet" in item["name"] and item["title"] == ""
    assert item["color"] in range(8) and doc["periods"] == []
    assert doc["gaps"] == ["parts of the system's history are incomplete"]
    assert not (Path(cfg["data_dir"]) / "project-colors.json").exists()


def test_waits_are_clipped_to_the_window(cfg):
    waits_seed(cfg)
    doc = SYS.build(cfg, now=at(48 * 60 + 5))
    first = min(doc["waits"], key=lambda w: w[1])
    assert first[1] == doc["since"] == at(5).timestamp()


def test_each_lane_its_title_note_and_list(cfg):
    waits_seed(cfg)
    ST._append(cfg, [
        mk("backend", "limited", 0, 60, id="lim", backend="claude", why="weekly limit"),
        mk("backend", "limited", 0, id="open", backend="cursor", why="weekly limit"),
        mk("backend", "limited", 0, 60, id="model", backend="claude", why="model limit (opus)"),
        mk("main", "failing", 0, 60, id="held", project="P", held=True),
        mk("main", "failing", 0, 60, id="going", project="P", held=False),
        mk("main", "failing", 0, 60, id="unknown", project="P"),
        mk("machine", "down", 0, 60, id="down", machine="w1", why="cooling down"),
        mk("machine", "up", 0, 60, id="up", machine="w1"),
        mk("slots", "full", 0, 60, id="slots", pool="gate", machine="local"),
        mk("usage", "level", 0, 60, id="usage", backend="claude", level=40),
        mk("resource", "low_disk", 0, 60, id="disk", machine="w1", why="1 GB free"),
        mk("resource", "low_memory", 0, 60, id="mem", machine="local"),
        mk("resource", "low_temp", 0, 60, id="temp", machine="local"),
        mk("resource", "oom_kill", 5, 5, id="oom", machine="w1", why="killed"),
        mk("resource", "oom_kill", 5, 5, id="oom2", why="killed"),
        mk("settings", "changed", 5, 5, id="set", why="slots", project="P"),
        mk("settings", "invalid", 6, 6, id="bad", why="YAMLError"),
        mk("settings", "changed", -49 * 60, -49 * 60, id="old"),
    ])
    got = marks(SYS.build(cfg, now=NOW))
    assert not {"up", "slots", "usage", "old"} & set(got)

    def of(key):
        p = got[key]
        return p["lane"], p["title"], p["note"], p["list"]

    reset = "reset " + SYS._clock(at(60), NOW)
    assert of("lim") == ("limit", "Claude usage limit: weekly limit", reset, "held")
    assert of("open") == ("limit", "Cursor usage limit: weekly limit", "still in force", "held")
    assert of("model") == ("limit", "Claude usage limit: model limit (opus)", reset, "none")
    assert of("held") == ("main", "P: main was failing", "merges were held", "held")
    assert of("going")[2] == "other merges went on" and of("unknown")[2] is None
    assert of("down") == ("mach", "w1: down", "cooling down", "held")
    assert of("disk") == ("mach", "w1: low disk", "1 GB free", "during")
    assert of("mem")[1::2] == ("local: low memory", "during")
    assert of("temp") == ("mach", "local: low temporary space", None, "held")
    assert of("oom") == ("mach", "w1: memory kill", "killed", "none")
    assert of("oom2")[1] == "Memory kill"
    assert of("set") == ("set", "Settings changed for P", "slots", "none")
    assert of("bad") == ("set", "Settings could not be loaded", "YAMLError", "none")
    assert got["open"]["end"] is None and got["lim"]["end"] == at(60).timestamp()
    assert (got["open"]["machine"], got["open"]["backend"]) == (None, "cursor")
    assert (got["down"]["machine"], got["down"]["backend"]) == ("w1", None)
    assert got["model"]["held"] == got["oom"]["held"] == got["set"]["held"] == []
    ten = 600.0
    assert got["lim"]["held"] == [["c1", ten, "usage_limit"]]
    assert got["temp"]["held"] == [["c1", ten, "temp_space"]]
    # low disk has no rule: the waits for a slot or a merge in that time, most first
    assert got["disk"]["held"] == [["c1", 3 * ten, "merge_held"], ["c2", 3 * ten, "merge_held"]]


def test_restart_records_join_into_one_mark_up_to_the_next_up(cfg):
    ST._append(cfg, [
        mk("runner", "up", -10, 0, id="u0", source="journal"),
        mk("runner", "draining", 0, 5, id="d", source="journal", why="code changed"),
        mk("runner", "stopped", 5, 8, id="s", source="journal", why="stop requested"),
        mk("runner", "up", 8, 20, id="u1", source="journal"),
        mk("runner", "stopped", 20, 25, id="s2", source="journal", why="crash: x"),
        mk("runner", "up", 25, 40, id="u2", source="journal"),
        mk("runner", "stopped", 40, id="s3", source="journal", why="stopped"),
    ])
    found = SYS.build(cfg, now=NOW)["periods"]
    assert [(p["id"], p["note"], p["start"], p["end"]) for p in found] == [
        ("d", "to load its new version", at(0).timestamp(), at(8).timestamp()),
        ("s2", "crash: x", at(20).timestamp(), at(25).timestamp()),
        ("s3", "stopped", at(40).timestamp(), None)]
    assert {(p["lane"], p["title"], p["list"]) for p in found} == {
        ("restart", "nw restarted", "held")}


def test_held_agrees_with_the_reports_cost(cfg):
    waits_seed(cfg)
    ST._append(cfg, [
        mk("backend", "limited", 3, 57, id="lim", backend="claude", why="weekly limit"),
        mk("runner", "stopped", 7, 47, id="run", source="journal"),
        mk("main", "failing", 4, 55, id="main", project="P"),
        mk("machine", "down", 1, 44, id="down", machine="w1"),
        mk("resource", "low_temp", 2, 59, id="temp", machine="local"),
    ])
    doc = SYS.build(cfg, now=NOW)
    report = ST.report(cfg, since=NOW - SYS.dt.timedelta(hours=48), now=NOW)
    cost = {p["id"]: p["cost_h"] for p in report["periods"]}
    for key, p in marks(doc).items():
        assert cost[key] > 0
        assert ST._hours(sum(row[1] for row in p["held"])) == cost[key], key


def test_machine_rows_are_ten_minutes_each(cfg):
    def row(m, mem, cpu, agents, tests, **kw):
        return {"schema": MH.SCHEMA, "at": ts(m), "mem_available_mb": mem, "cpu_busy": cpu,
                "agents": agents, "tests": tests, **kw}

    write_lines(MH.path(cfg), [row(1, 9000, 0.2, 1, None), row(9, 4000, 0.5, 3, None),
                               row(11, 5000, 0.1, 0, 2, peak={"cpu_busy": 0.9}),
                               row(-49 * 60, 1, 1, 9, 9)])
    start = at(0).timestamp() // 600 * 600
    assert SYS.build(cfg, now=NOW)["machine"] == [[start, 4000, 0.5, 3, None],
                                                  [start + 600, 5000, 0.9, 0, 2]]


def test_building_changes_neither_the_timeline_nor_a_campaign(cfg):
    waits_seed(cfg)
    ST._append(cfg, [mk("runner", "up", 0, source="journal")])
    ST.state_path(cfg).write_text("{}")

    def files():
        paths = [ST.log_path(cfg), ST.state_path(cfg),
                 *S.campaign_dir(cfg, "c1").parent.rglob("*")]
        return {str(p): p.read_bytes() for p in paths if p.is_file()}

    before = files()
    assert SYS.build(cfg, now=NOW)["periods"] == []
    assert files() == before


def test_route_answers_loading_then_the_document_with_an_etag(tmp_path, monkeypatch):
    fx = seed(tmp_path)
    release, real = threading.Event(), SYS._cached_build

    def slow(cfg):
        assert release.wait(waits.WAIT_S)
        return real(cfg)

    monkeypatch.setattr(SYS, "_cached_build", slow)
    s = Srv(fx)
    try:
        status, headers, body = s.req(path="/api/system")
        assert status == 503 and json.loads(body)["loading"] and headers["retry-after"]
        release.set()
        waits.join(s.cache.system._refresh.thread, waits.WAIT_S)
        status, headers, body = s.req(path="/api/system")
        assert status == 200 and json.loads(body)["schema"] == SYS.SCHEMA and headers["etag"]
        status, again, empty = s.req(path="/api/system",
                                     headers={"If-None-Match": headers["etag"]})
        assert (status, empty, again["etag"]) == (304, b"", headers["etag"])
        assert s.cache.system.last is None
    finally:
        release.set()
        s.close()


def test_route_answers_a_failed_first_build_with_its_error_and_tries_again(tmp_path, monkeypatch):
    fx = seed(tmp_path)
    calls = []

    def broken(cfg):
        calls.append(1)
        raise OSError("no log")

    monkeypatch.setattr(SYS, "_cached_build", broken)
    s = Srv(fx)
    try:
        assert s.req(path="/api/system")[0] == 503
        waits.join(s.cache.system._refresh.thread, waits.WAIT_S)
        status, _, body = s.req(path="/api/system")
        assert status == 503 and json.loads(body) == {"error": "OSError: no log"}
        assert json.loads(s.req(path="/api/system")[2])["loading"]
        waits.join(s.cache.system._refresh.thread, waits.WAIT_S)
        assert len(calls) == 2
    finally:
        s.close()


def test_an_old_document_is_served_marked_held_while_the_next_is_built(tmp_path, monkeypatch):
    clock, calls, release = [0.0], [], threading.Event()

    def build(cfg):
        calls.append(1)
        if len(calls) > 1:
            assert release.wait(waits.WAIT_S)
        return ROAD.Roadmap({"schema": SYS.SCHEMA}, b"{}", "r1")

    monkeypatch.setattr(SYS, "_cached_build", build)
    cache = SN.SnapshotCache(seed(tmp_path)["cfg"], clock=lambda: clock[0])
    system = SYS.beside(cache.cfg, cache)
    try:
        with pytest.raises(SN.Loading):
            system.peek()
        waits.join(system._refresh.thread, waits.WAIT_S)
        assert system.peek(0).rev == "r1"
        clock[0] += system._hold_limit() + 1
        old = system.peek(0)
        body = json.loads(old.body)
        assert body["held"] is True and body["saved_at"] > 0 and old.rev != "r1"
    finally:
        release.set()
        waits.join(system._refresh.thread, waits.WAIT_S)


def test_expiring_the_snapshot_cache_expires_the_system_cache(tmp_path):
    cache = SN.SnapshotCache(seed(tmp_path)["cfg"])
    system = SYS.beside(cache.cfg, cache)
    assert SYS.beside(cache.cfg, cache) is system
    cache.expire()
    assert system._expired


def test_a_merge_keeps_its_name_and_a_spec_campaign_its_title(cfg, monkeypatch):
    from nightwright.agentic import queue as Q
    campaign(cfg, "m1", "P", (0, "campaign_slot", None))
    path = S.campaign_dir(cfg, "m1") / "state.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "kind": "merge",
                                "merge": {"branch": "topic", "note": "Land the topic"}}))
    item = SYS.build(cfg, now=NOW)["items"]["m1"]
    assert (item["name"], item["title"]) == ("merge:topic", "Land the topic")
    def unreadable(state):
        raise OSError("gone")

    monkeypatch.setattr(Q, "_spec_title", unreadable)
    assert SYS.build(cfg, now=NOW)["items"]["m1"]["title"] == ""


def test_a_restart_no_up_followed_ends_where_its_record_ended(cfg):
    ST._append(cfg, [mk("runner", "stopped", 40, 45, id="s", source="journal", why="stopped")])
    [mark] = SYS.build(cfg, now=NOW)["periods"]
    assert (mark["start"], mark["end"]) == (at(40).timestamp(), at(45).timestamp())


def _gap_campaign(cfg, cid, spec=None, **extra):
    """A closed campaign with two runs that left no record."""
    campaign(cfg, cid, "P", (0, "campaign_slot", None))
    path = S.campaign_dir(cfg, cid) / "state.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "spec_id": spec, **extra}))
    for rid in ("004-implementer", "005-tester"):
        (S.runs_dir(cfg, cid) / rid).mkdir(parents=True)


def test_gaps_name_each_item_once_and_all_others_in_one_text(cfg):
    write_lines(ST.log_path(cfg), [])
    with ST.log_path(cfg).open("a") as stream:
        stream.write("{\n")                      # the timeline's own gap, beside the journal's
    _gap_campaign(cfg, "c-late", "SPEC-9009")
    _gap_campaign(cfg, "c-early", "SPEC-9001")
    _gap_campaign(cfg, "c-merge", kind="merge", merge={"branch": "topic"})
    gaps = SYS.build(cfg, now=NOW)["gaps"]
    assert gaps == ["times of merge:topic are incomplete",
                    "times of no idea / SPEC-9001 are incomplete",
                    "times of no idea / SPEC-9009 are incomplete",
                    "parts of the system's history are incomplete"]
    text = " ".join(gaps)
    assert not any(word in text for word in
                   (".json", "runner", "004-implementer", "005-tester", "c-late", "c-early"))


def test_two_campaigns_of_one_name_give_one_text_and_no_other_text_without_cause(
        cfg, monkeypatch):
    from nightwright.agentic import waits as WT
    _gap_campaign(cfg, "c1", "SPEC-9009")
    _gap_campaign(cfg, "c2", "SPEC-9009")
    monkeypatch.setattr(ST, "periods", lambda cfg, now=None: ([], []))
    real = WT.window_segments

    def own_only(cfg, **kw):
        rows, gaps = real(cfg, **kw)
        return rows, [g for g in gaps if g.startswith(("c1: ", "c2: "))]

    monkeypatch.setattr(WT, "window_segments", own_only)
    assert SYS.build(cfg, now=NOW)["gaps"] == [
        "times of no idea / SPEC-9009 are incomplete"]


def test_no_gaps_give_no_text(cfg, monkeypatch):
    from nightwright.agentic import waits as WT
    monkeypatch.setattr(ST, "periods", lambda cfg, now=None: ([], []))
    monkeypatch.setattr(WT, "window_segments", lambda cfg, **kw: ([], []))
    assert SYS.build(cfg, now=NOW)["gaps"] == []
