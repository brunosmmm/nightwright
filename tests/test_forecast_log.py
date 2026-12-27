"""SPEC-0740: forecast records, their reasons, accuracy and the web documents."""
import datetime as dt
import json
import threading

import pytest
from test_agentic_e2e import run_cli
from test_forecast import (at, camp, cfg, history, move, past, queued, runner,  # noqa: F401
                           running, ts)

from nightwright.agentic import events as E
from nightwright.agentic import forecast as FC
from nightwright.agentic import forecast_log as FL
from nightwright.agentic import journey as JY
from nightwright.agentic import queue as Q
from nightwright.agentic import roadmap_view as RV
from nightwright.agentic import store as S
from nightwright.agentic import timeline as TL
from nightwright.agentic import waits as WT
from nightwright.agentic.dashboard import roadmap as DR
from nightwright.agentic.dashboard import snapshot as SN

pytestmark = pytest.mark.fast


def fc(low=100, high=160, state="IMPLEMENTING", no_time=None, **facts):
    """A forecast as `build(facts=True)` gives it; `low` / `high` are minutes of `at`."""
    return {"low": None if no_time else ts(low), "high": None if no_time else ts(high),
            "no_time": {"reason": no_time, "text": no_time} if no_time else None,
            "samples": 5, "main_red": False,
            "facts": {"state": state, "stage": "build", "visits": {"build": 1}, "waits_for": {},
                      "ahead": [], "slots": 1, "main_red": False, "history": ts(-100), **facts}}


def put(cfg, cid, state, *moves):
    for m in moves:
        S.append_event(cfg, cid, m["type"], {k: m[k] for k in ("from", "to", "reason")})
        path = S.campaign_dir(cfg, cid) / "ledger.jsonl"
        lines = path.read_text().splitlines()
        lines[-1] = json.dumps({**json.loads(lines[-1]), "ts": m["ts"]})
        path.write_text("\n".join(lines) + "\n")
    S.write_state(cfg, cid, {**S.read_state(cfg, cid), "state": state})


def records(cfg, cid):
    return S.read_ledger(cfg, cid, types=("forecast",))


def moments(cfg, cid):
    return [e["moment"] for e in records(cfg, cid)]


def codes(old, new):
    return [r["code"] for r in FL.changes(old, new)]


# ---- moments ---------------------------------------------------------------------------------

def test_queued_then_start_each_once(cfg):
    queued(cfg, "a")
    assert FL.record(cfg, "a", fc(state="QUEUED"), at(0)) == "queued"
    assert FL.record(cfg, "a", fc(state="QUEUED"), at(1)) is None
    put(cfg, "a", "OPENING", move(2, "QUEUED", "OPENING"))
    # within the tolerance, a start is written all the same
    assert FL.record(cfg, "a", fc(state="OPENING"), at(3)) == "start"
    assert FL.record(cfg, "a", fc(state="OPENING"), at(4)) is None    # a new recorder: ledger only
    assert moments(cfg, "a") == ["queued", "start"]
    assert records(cfg, "a")[1]["reasons"] == []


def test_a_campaign_never_seen_queued_gets_start(cfg):
    running(cfg, "a", since=-10)
    assert FL.record(cfg, "a", fc(), at(0)) == "start"


def test_first_seen_long_after_it_started(cfg):
    past(cfg, "done", day=1)
    running(cfg, "a", since=-20)
    assert FL.record(cfg, "a", fc(), at(0)) == "seen"
    assert FL.record(cfg, "a", fc(), at(1)) is None
    put(cfg, "a", "MERGED", move(5, "IMPLEMENTING", "MERGED"))
    assert FL.accuracy(cfg, now=at(10))["campaigns"] == []


@pytest.mark.parametrize("through", ["PARKED", "QUEUED"])
def test_parked_while_queued_gets_start_when_it_starts(cfg, through):
    camp(cfg, "a", "PARKED", [move(-5000, "QUEUED", "PARKED")])
    assert FL.record(cfg, "a", fc(state="PARKED", no_time="parked"), at(-4999)) == "seen"
    if through == "QUEUED":
        put(cfg, "a", "QUEUED", move(-3, "PARKED", "QUEUED"))
        put(cfg, "a", "OPENING", move(-2, "QUEUED", "OPENING"))
    else:
        put(cfg, "a", "OPENING", move(-2, "PARKED", "OPENING"))
    assert FL.record(cfg, "a", fc(state="OPENING"), at(0)) == "start"


def test_what_is_never_recorded(cfg):
    running(cfg, "a")
    assert FL.record(cfg, "a", fc(state="GATING"), at(0)) is None          # state moved
    assert FL.record(cfg, "a", fc(no_time="runner_not_running"), at(0)) is None
    past(cfg, "done")
    assert FL.record(cfg, "done", fc(state="MERGED"), at(0)) is None       # closed
    assert FL.record(cfg, "gone", fc(), at(0)) is None
    assert records(cfg, "a") == [] == records(cfg, "done")


# ---- tolerance and reasons -------------------------------------------------------------------

def test_tolerance():
    old = fc(100, 160)                                          # floor: 900 s
    assert codes(old, fc(115, 175)) == []
    assert codes(old, fc(116, 176)) == ["ran_longer"]
    assert codes(old, fc(84, 144)) == ["ran_faster"]
    assert codes(old, fc(125, 135)) == []                       # narrowing
    assert codes(old, fc(70, 190)) == []                        # widening
    assert codes(old, fc(100, 160, stage="tests")) == []        # on to the next stage on time
    wide = fc(100, 340)                                         # a quarter of 4 h: 1 h
    assert codes(wide, fc(160, 400)) == []
    assert codes(wide, fc(161, 401)) == ["ran_longer"]


def test_no_time_changes():
    timed, parked, held = fc(), fc(no_time="parked"), fc(no_time="held")
    assert codes(timed, parked) == ["estimate_lost"]
    assert codes(parked, timed) == ["estimate_appeared"]
    assert codes(parked, held) == ["no_time_changed"]
    assert codes(parked, fc(no_time="parked")) == []
    assert "parked" in FL.changes(timed, parked)[0]["text"]


@pytest.mark.parametrize("was, now, code", [
    ({}, {"visits": {"build": 2}}, "sent_back"),
    ({}, {"state": "WAITING"}, "waiting"),
    ({"state": "WAITING"}, {}, "resumed"),
    ({}, {"main_red": True}, "main_red"),
    ({"main_red": True}, {}, "main_green"),
    ({}, {"waits_for": {"b": None}}, "blockers_changed"),
    ({"waits_for": {"b": ts(100)}}, {"waits_for": {"b": ts(120)}}, "blocker_moved"),
    ({"waits_for": {"b": ts(120)}}, {"waits_for": {"b": ts(100)}}, "blocker_moved"),
    ({"ahead": ["b"]}, {}, "queue_order"),
    ({}, {"slots": 2}, "slots_changed"),
])
def test_each_cause(was, now, code):
    assert codes(fc(100, 160, **was), fc(200, 260, **now)) == [code]


def test_causes_in_order_and_new_history():
    old = fc(100, 160)
    new = fc(200, 260, visits={"build": 2}, state="WAITING", main_red=True, ahead=["b"],
             waits_for={"b": None}, slots=2, history=ts(0))
    assert codes(old, new) == ["sent_back", "waiting", "main_red", "blockers_changed",
                               "queue_order", "slots_changed"]
    assert codes(old, fc(200, 260, history=ts(0))) == ["ran_longer", "new_history"]
    assert "build" in FL.changes(old, new)[0]["text"]


# ---- not activity ----------------------------------------------------------------------------

def test_a_forecast_entry_is_not_activity(cfg):
    history(cfg)
    running(cfg, "a")
    state = (S.campaign_dir(cfg, "a") / "state.json").read_bytes()
    assert FL.record(cfg, "a", fc(), at(0)) == "start"
    ev = records(cfg, "a")[0]
    assert E._fold({"active": {"ts": "before"}}, [ev])["active"] == {"ts": "before"}
    assert E._project_ledger_event(ev, {}, {"cost_warning_ratio": 0.8}, False) is None
    assert [r["type"] for r in JY.recent_lines(S.read_ledger(cfg, "a"), 3)] == ["transition"]
    row = Q.dashboard_payload(cfg, now=at(1))["active"][0]
    assert [e["type"] for e in row["recent_events"]] == ["transition"]
    assert [e["type"] for e in row["recent_lines"]] == ["transition"]
    assert (S.campaign_dir(cfg, "a") / "state.json").read_bytes() == state
    FL.record(cfg, "a", fc(300, 360), at(2))
    story = TL.story(S.read_ledger(cfg, "a"), campaign="a", state=S.read_state(cfg, "a"))
    lines = "\n".join(t for _, t, _ in TL.text_lines(story, expand=True, quiet=True))
    assert "Forecast (change)" in lines and "ran longer than expected" in lines


# ---- the recorder ----------------------------------------------------------------------------

def test_start_conditions(cfg):
    queued(cfg, "a")
    clock, calls = [0.0], []
    rec = FL.Recorder(clock=lambda: clock[0], compute=lambda c: calls.append(clock[0]))

    def tick(at_s):
        clock[0] = at_s
        rec.tick(cfg)
        if rec.thread:
            rec.thread.join()

    tick(0)                                             # the first tick
    tick(FL.INTERVAL_S - 1)
    assert calls == [0]
    tick(FL.INTERVAL_S)                                 # the interval, no change
    assert calls == [0, 300]
    put(cfg, "a", "OPENING")
    tick(300 + FL.MIN_GAP_S - 1)
    tick(300 + FL.MIN_GAP_S)                            # changed states, after the gap
    assert calls == [0, 300, 360]


def test_one_at_a_time_and_a_raising_computation(cfg, monkeypatch):
    gate, calls, journaled = threading.Event(), [], []
    monkeypatch.setattr(Q, "journal", lambda c, kind, **kw: journaled.append((kind, kw)))

    def compute(c):
        calls.append(1)
        gate.wait(30)
        raise RuntimeError("boom")

    clock = [0.0]
    rec = FL.Recorder(clock=lambda: clock[0], compute=compute)
    rec.tick(cfg)
    clock[0] = 10_000
    rec.tick(cfg)
    assert calls == [1] and rec.thread.daemon and journaled == []
    gate.set()
    rec.thread.join()
    rec.tick(cfg)
    assert journaled == [("forecast_record_failed", {"error": "RuntimeError: boom"})]


# ---- the latest file -------------------------------------------------------------------------

def test_latest(cfg):
    empty = {"generated_at": None, "stale": True, "campaigns": {}, "accuracy": None}
    assert FL.latest(cfg, at(0)) == empty
    running(cfg, "a")
    FL.write(cfg, at(0), {"a": fc()}, FL.accuracy(cfg, now=at(0)))
    doc = FL.latest(cfg, at(10))
    assert not doc["stale"] and doc["campaigns"]["a"]["changed"] is None
    assert doc["accuracy"]["summary"]["compared"] == 0 and "campaigns" not in doc["accuracy"]
    FL.write(cfg, at(1), {"a": fc(300, 360)}, FL.accuracy(cfg, now=at(1)))
    changed = FL.latest(cfg, at(2))["campaigns"]["a"]["changed"]
    assert changed["reasons"][0]["code"] == "ran_longer" and changed["at"]
    old = FL.latest(cfg, at(17))
    assert old["stale"] and old["campaigns"] == {} and old["generated_at"]
    FL.latest_path(cfg).write_text("{not json")
    assert FL.latest(cfg, at(0)) == empty


def test_build_gives_facts(cfg, runner):
    history(cfg)
    running(cfg, "a")
    queued(cfg, "b", "a")
    out = FC.build(cfg, at(0), facts=True)
    facts = out["b"]["facts"]
    assert facts["waits_for"] == {"a": out["a"]["high"]} and facts["ahead"] == []
    assert out["a"]["facts"]["stage"] == "build" and out["a"]["facts"]["visits"] == {"build": 1}
    assert facts["history"] and facts["slots"] == 1 and facts["state"] == "QUEUED"
    assert "facts" not in FC.build(cfg, at(0))["a"]


# ---- accuracy --------------------------------------------------------------------------------

def delivered(cfg, cid, low, high, *, landed, project="P", kind="implement", no_time=None,
              state="MERGED"):
    """Landed at minute `landed` with a `start` record of `low`..`high`."""
    start = {**fc(low, high, no_time=no_time), "moment": "start", "reasons": [],
             "type": "forecast", "ts": ts(-200)}
    camp(cfg, cid, state, [move(-200, "QUEUED", "IMPLEMENTING"), start,
                           move(landed, "IMPLEMENTING", state)], project=project)
    st = {**S.read_state(cfg, cid), "kind": kind}
    if kind is None:
        del st["kind"]
    S.write_state(cfg, cid, st)


def test_accuracy(cfg, monkeypatch):
    delivered(cfg, "within", -60, 0, landed=-20)
    delivered(cfg, "early", -60, 0, landed=-90, kind=None)
    delivered(cfg, "late", -60, 0, landed=30, kind="fixforward")
    delivered(cfg, "none", 0, 0, landed=-10, no_time="parked")
    delivered(cfg, "other", -60, 0, landed=-30, project="Q", state="HANDED_OFF")
    doc = FL.accuracy(cfg, now=at(100))
    p = doc["projects"]["P"]
    assert p == {"compared": 3, "within": 1, "early": 1, "late": 1, "median_error_s": 600,
                 "median_abs_error_s": 3600, "no_estimate": 1}
    assert doc["summary"]["compared"] == 4 and doc["projects"]["Q"]["within"] == 1
    assert [r["campaign"] for r in doc["campaigns"]] == ["late", "none", "within", "other",
                                                         "early"]
    assert doc["campaigns"][0]["no_time"] is None
    assert FL.accuracy(cfg, project="Q", now=at(100))["summary"]["compared"] == 1
    monkeypatch.setattr(FL, "WINDOW", 1)
    assert FL.accuracy(cfg, now=at(100))["projects"]["P"]["late"] == 1
    assert FL.accuracy(cfg, now=at(100))["summary"]["compared"] == 2
    assert FL.summarize([])["median_error_s"] is None


def test_accuracy_comes_from_the_cache(cfg, monkeypatch):
    delivered(cfg, "a", -60, 0, landed=-20)
    delivered(cfg, "red", -60, 0, landed=-20, kind="revert")
    path = FC.samples_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": "nw.forecast.samples.v1", "campaigns": {"a": None}}))
    assert len(FL.accuracy(cfg, now=at(0))["campaigns"]) == 2       # v1 rebuilt
    cache = json.loads(path.read_text())
    assert cache["schema"] == "nw.forecast.samples.v2"
    assert cache["campaigns"]["red"] is None and cache["accuracy"]["red"]["recorded_at"]
    monkeypatch.setattr(WT, "_read", lambda *a: pytest.fail("a ledger was read"))
    read = S.read_ledger
    monkeypatch.setattr(S, "read_ledger", lambda c, cid, **kw: pytest.fail("a ledger was read")
                        if cid in ("a", "red") else read(c, cid, **kw))
    assert len(FL.accuracy(cfg, now=at(0))["campaigns"]) == 2


# ---- the CLI ---------------------------------------------------------------------------------

def test_cli_accuracy(cfg, monkeypatch):
    args = ["queue", "forecast", "--accuracy"]
    result = run_cli(cfg, monkeypatch, args)
    assert result.exit_code == 0, result.output
    assert "no delivered campaign has a start forecast yet" in result.output
    delivered(cfg, "a", -60, 0, landed=-20)
    monkeypatch.setattr(FC, "build", lambda *a, **k: pytest.fail("simulated"))
    monkeypatch.setattr(S, "append_event", lambda *a, **k: pytest.fail("wrote a ledger"))
    text = run_cli(cfg, monkeypatch, args).output
    assert "all projects: 1 compared, 1 within" in text and "P: 1 compared" in text
    assert "landed" in text and "within" in text.splitlines()[-1]
    doc = json.loads(run_cli(cfg, monkeypatch, [*args, "--json"]).output)
    assert doc["schema"] == "nw.forecast.accuracy.v1" and doc["project"] is None
    assert doc["campaigns"][0]["campaign"] == "a" and doc["projects"]["P"]["compared"] == 1
    assert run_cli(cfg, monkeypatch, [*args, "--project", "nope"]).exit_code != 0


def test_cli_shows_the_last_change(cfg, runner, monkeypatch):
    history(cfg)
    running(cfg, "a")
    plain = run_cli(cfg, monkeypatch, ["queue", "forecast"])
    assert plain.exit_code == 0 and "changed" not in plain.output
    FL.record(cfg, "a", fc(), at(0))
    FL.record(cfg, "a", fc(300, 360), at(1))
    text = run_cli(cfg, monkeypatch, ["queue", "forecast"]).output
    assert "changed " in text and "ran longer than expected" in text
    doc = json.loads(run_cli(cfg, monkeypatch, ["queue", "forecast", "--json"]).output)
    assert doc["campaigns"][0]["changed"]["reasons"][0]["code"] == "ran_longer"


# ---- the web documents -----------------------------------------------------------------------

def test_web_documents(cfg, monkeypatch):
    running(cfg, "a", spec="0001")
    queued(cfg, "b", spec="0002")
    monkeypatch.setattr(FC, "build", lambda *a, **k: pytest.fail("computed"))
    now = dt.datetime.now().astimezone()

    def docs():
        return SN.build(cfg, now), RV.build(cfg, save_colors=False)

    def rows(road):
        found, todo = {}, [r for s in road["sections"] for r in s["rows"]]
        while todo:
            row = todo.pop()
            todo += row.get("children") or []
            if row.get("campaign"):
                found[row["campaign"]] = row["forecast"]
        return found

    snap, road = docs()
    assert snap["forecast"] == road["forecast"] == {"generated_at": None, "stale": True,
                                                    "accuracy": None}
    assert snap["active"][0]["forecast"] is None and set(rows(road).values()) == {None}
    assert not FL.latest_path(cfg).exists()

    before = SN.watermark(cfg)
    summary = {"summary": FL.summarize([]), "projects": {}}
    FL.write_latest(cfg, now, {"a": fc(), "b": fc(state="QUEUED")}, summary)
    assert SN.watermark(cfg) != before
    snap, road = docs()
    assert snap["forecast"]["stale"] is False and snap["forecast"]["accuracy"] == summary
    assert snap["active"][0]["forecast"]["low"] == ts(100)
    assert snap["backlog"]["rows"][0]["forecast"] == snap["backlog"]["top"][0]["forecast"]
    assert snap["backlog"]["rows"][0]["forecast"]["high"] == ts(160)
    assert rows(road)["a"]["low"] == ts(100) and rows(road)["b"]["low"] == ts(100)

    revs = snap["rev"], DR.build(cfg).rev
    FL.write_latest(cfg, now + dt.timedelta(seconds=30),
                    {"a": fc(), "b": fc(state="QUEUED")}, summary)
    assert (SN.build(cfg, now)["rev"], DR.build(cfg).rev) == revs


def test_a_changed_place_starts_a_computation_without_the_gap(cfg):   # SPEC-0802
    queued(cfg, "a")
    clock, calls, gate = [0.0], [], threading.Event()

    def compute(c):
        calls.append(clock[0])
        gate.wait(30)
        return None

    rec = FL.Recorder(clock=lambda: clock[0], compute=compute)

    def place(seq):
        S.write_state(cfg, "a", {**S.read_state(cfg, "a"),
                                 "place": {"band": 3, "seq": seq}}, place=True)

    def finish():
        gate.set()
        rec.thread.join()
        rec.thread = None
        gate.clear()

    rec.tick(cfg)
    finish()
    clock[0] = 1
    rec.tick(cfg)
    assert calls == [0]                                  # nothing changed
    place(1)
    rec.tick(cfg)
    clock[0] = 2
    place(2)
    rec.tick(cfg)                                        # one is running: it finishes first
    assert rec.thread.is_alive() and calls == [0, 1]
    finish()
    rec.tick(cfg)
    finish()
    assert calls == [0, 1, 2]
    state = S.read_state(cfg, "a")                       # as Undo does
    state.pop("place")
    S.write_state(cfg, "a", state, place=True)
    assert "place" not in S.read_state(cfg, "a")
    rec.tick(cfg)                                        # the same second: no gap, no interval
    finish()
    assert calls == [0, 1, 2, 2]
