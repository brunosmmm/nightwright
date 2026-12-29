"""SPEC-0661: the snapshot's additions for the one-screen home page."""
import datetime as dt
import json
import subprocess

import pytest

from fixtures.dashboard_data import _campaign, _iso, _ledger, make_cfg
from nightwright import org as ORG
from nightwright.agentic import events as E
from nightwright.agentic import lease as L
from nightwright.agentic import main_state as MS
from nightwright.agentic import queue as Q
from nightwright.agentic import redmain as RM
from nightwright.agentic import spec_review as SR
from nightwright.agentic import store as S
from nightwright.agentic import usage_levels as UV
from nightwright.agentic import usage_limits as UL
from nightwright.agentic import waits as WT
from nightwright.agentic.dashboard import snapshot as SN

pytestmark = pytest.mark.fast

NOW = dt.datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)


@pytest.fixture
def cfg(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "config").mkdir()
    return make_cfg(tmp_path / "data", tmp_path / "config")


def _cid(n, kind="A"):
    return f"SPEC-{n:04d}-20261103-{kind * 4}"


def _cursor(cfg, reader, age_s):
    d = E.cursors_dir(cfg)
    d.mkdir(parents=True, exist_ok=True)
    name = reader.replace(":", "_")
    (d / f"{name}.json").write_text(json.dumps(
        {"reader": reader, "after": 0, "ts": _iso(NOW, age_s / 60)}))


def _lease(cfg, beat):
    p = L.lease_path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"pid": 999999, "host": "h", "heartbeat_at": beat}))


def _red(cfg, project, *, open_=True, fixes=()):
    p = RM.path(cfg, project)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"episode": 1, "open": open_, "opened_at": _iso(NOW, 42),
                             "failing": ["tests/test_x.py::t"], "fixes": list(fixes)}))


def test_new_keys_and_types_on_an_empty_data_dir(cfg):
    doc = SN.build(cfg, now=NOW)
    assert {"gate_slots", "spec_reviews", "main"} <= set(SN.TOP_KEYS) and set(doc) == set(SN.TOP_KEYS)
    assert doc["spec_reviews"] == [] and doc["main"] == {"red": [], "projects": MS.statuses(cfg)}
    assert doc["gate_slots"] is None or set(doc["gate_slots"]) == {"total", "held", "waiting"}
    assert doc["backlog"]["rows"] == [] and doc["delivered"] == []
    assert doc["health"]["runner"]["last_heartbeat_at"] is None          # no lease file
    assert doc["health"]["conductor"]["cursor_age_s"] is None            # none ever ran


def test_more_than_five_queued_and_delivered_are_all_listed(cfg):
    for n in range(7):
        _campaign(cfg, _cid(n, "q"), "QUEUED", NOW)
        _campaign(cfg, _cid(n + 20, "m"), "MERGED", NOW)
    doc = SN.build(cfg, now=NOW)
    assert doc["backlog"]["count"] == 7 and len(doc["backlog"]["rows"]) == 7
    assert len(doc["backlog"]["top"]) == 5 and len(doc["delivered"]) == 7


def test_red_episodes_open_and_closed(cfg):
    _red(cfg, "Meta-Tools", fixes=[{"campaign": "FIX-1", "outcome": "failed"},
                                   {"campaign": "FIX-2", "outcome": None}])
    _red(cfg, "other", open_=False)
    red = SN.build(cfg, now=NOW)["main"]["red"]
    assert [(r["project"], r["fix_campaign"]) for r in red] == [("Meta-Tools", "FIX-2")]
    assert red[0]["opened_at"] and red[0]["failing"] == ["tests/test_x.py::t"]
    _red(cfg, "Meta-Tools", fixes=[{"campaign": "FIX-1", "outcome": "failed"}])
    assert SN.build(cfg, now=NOW)["main"]["red"][0]["fix_campaign"] is None
    assert SN.build(cfg, now=NOW)["main"]["red"][0]["nobody"] is True    # SPEC-0856: repair off


def test_red_entries_carry_recheck(cfg):
    _red(cfg, "Meta-Tools", fixes=[{"campaign": "FIX-1", "outcome": None}])
    assert SN.build(cfg, now=NOW)["main"]["red"][0]["recheck"] is None
    _red(cfg, "Meta-Tools", fixes=[{"campaign": "FIX-1", "outcome": "merged",
                                    "merged_sha": "a" * 40}])
    assert SN.build(cfg, now=NOW)["main"]["red"][0]["recheck"] == {
        "job": "sentinel", "sha": None, "started_at": None}
    assert SN.build(cfg, now=NOW)["main"]["red"][0]["nobody"] is False   # SPEC-0856


def test_rev_ignores_the_heartbeat_and_not_the_lease_being_held(cfg, monkeypatch):
    _lease(cfg, _iso(NOW, 5))
    one = SN.build(cfg, now=NOW)
    assert one["health"]["runner"]["last_heartbeat_at"] == _iso(NOW, 5)  # the lock is not held
    assert SN.build(cfg, now=NOW)["rev"] == one["rev"]
    _lease(cfg, _iso(NOW, 1))
    assert SN.build(cfg, now=NOW)["rev"] == one["rev"]
    monkeypatch.setattr(L, "is_held", lambda c: True)
    assert SN.build(cfg, now=NOW)["rev"] != one["rev"]


def test_moves_on_active_waiting_and_parked_rows(cfg):
    steps = ("QUEUED", "OPENING", "IMPLEMENTING")
    for n, state, extra in ((1, "IMPLEMENTING", {}),
                            (2, "WAITING", {"waiting": {"resume_to": "IMPLEMENTING"}}),
                            (3, "PARKED", {"park": {"reason": "loop_exhausted"}})):
        _ledger(cfg, _campaign(cfg, _cid(n), state, NOW, **extra), NOW, *steps)
    doc = SN.build(cfg, now=NOW)
    for key in ("active", "waiting", "conductor_handling"):
        moves = doc[key][0]["moves"]
        assert [(m["from"], m["to"]) for m in moves] == [("QUEUED", "OPENING"),
                                                         ("OPENING", "IMPLEMENTING")], key
        assert all(m["ts"] for m in moves)


def test_stewards_dead_ones_are_listed_for_a_day(cfg):
    _cursor(cfg, "mailbox:steward:Fresh", 60)
    _cursor(cfg, "mailbox:steward:Old", 25 * 3600)
    stewards = SN.build(cfg, now=NOW)["health"]["stewards"]
    assert [(s["address"], s["pid"]) for s in stewards] == [("steward:Fresh", None)]


def test_a_running_spec_review_has_no_duration_and_moves_the_watermark(cfg):
    before = SN.watermark(cfg)
    SR.journal_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    SR.journal_path(cfg).write_text(json.dumps(
        {"kind": "start", "run_id": "r1", "spec_id": "SPEC-0001", "ts": _iso(NOW, 2),
         "timeout_s": 3600}) + "\n")
    assert SN.watermark(cfg) != before
    row = SN.build(cfg, now=NOW)["spec_reviews"][0]
    assert row["status"] == "running" and row["duration_s"] is None and row["started_at"]
    before = SN.watermark(cfg)
    _red(cfg, "Meta-Tools")
    assert SN.watermark(cfg) != before


def test_main_has_the_red_episodes_and_every_projects_state_and_keeps_its_rev(cfg):
    """SPEC-0846: `snap.main.projects` is `main_state.statuses`, and no age is in it."""
    _red(cfg, "Meta-Tools")
    doc = SN.build(cfg, now=NOW)
    assert [r["project"] for r in doc["main"]["red"]] == ["Meta-Tools"]
    assert doc["main"]["projects"] == MS.statuses(cfg)
    assert doc["main"]["projects"][0]["state"] == "failing"
    later = SN.build(cfg, now=NOW + dt.timedelta(hours=5))
    assert later["main"] == doc["main"] and later["rev"] == doc["rev"]


@pytest.mark.parametrize("queued", [1, 15])
def test_one_org_load_and_no_subprocess(cfg, monkeypatch, queued):
    for n in range(queued):
        _campaign(cfg, _cid(n, "q"), "QUEUED", NOW, kind="idea", spec_id=None, idea={"id": f"IDEA-{n + 1}"})
    calls = []
    monkeypatch.setattr(ORG, "load_tasks", _counted(calls, ORG.load_tasks))
    real = subprocess.Popen

    def popen(*a, **kw):
        raise AssertionError(f"subprocess: {a}")
    monkeypatch.setattr(subprocess, "Popen", popen)
    SN._main_red(cfg)
    doc = SN.build(cfg, now=NOW)
    monkeypatch.setattr(subprocess, "Popen", real)
    assert len(calls) == 1 and doc["main"] == {"red": [], "projects": MS.statuses(cfg)}


def _counted(calls, fn):
    def wrapper(*a, **kw):
        calls.append(1)
        return fn(*a, **kw)
    return wrapper


def test_delivered_ledgers_are_read_once_each(cfg, monkeypatch):
    ids = [_campaign(cfg, _cid(n, "m"), "MERGED", NOW, kind="idea") for n in range(7)]
    for cid in ids:
        _ledger(cfg, cid, NOW, "CLOSING", "MERGED")
    reads, real = [], S.read_ledger
    monkeypatch.setattr(S, "read_ledger", lambda c, cid, **kw: reads.append(cid) or real(c, cid, **kw))
    SN.build(cfg, now=NOW)
    assert all(reads.count(cid) == 1 for cid in ids), reads     # shared by every view (SPEC-0705)
    reads.clear()
    SN.build(cfg, now=NOW)
    assert all(reads.count(cid) == 0 for cid in ids), reads     # unchanged files


def test_moves_add_no_ledger_read_to_an_in_flight_row(cfg, monkeypatch):
    from nightwright.agentic.dashboard import flowcards as FC

    cid = _campaign(cfg, _cid(1), "IMPLEMENTING", NOW)
    _ledger(cfg, cid, NOW, "SPEC_REVIEW", "IMPLEMENTING")
    reads, real = [], S.read_ledger
    monkeypatch.setattr(S, "read_ledger", lambda c, i, **kw: reads.append(i) or real(c, i, **kw))
    payload = Q.dashboard_payload(cfg)
    FC._CACHE = {}
    reads.clear()
    doc = FC.decorate(cfg, payload)
    assert doc["active"][0]["moves"] and doc["active"][0]["progress"]
    assert reads.count(cid) == 1, reads                # flow, progress and moves share one read


def test_waits_today_and_rows_name_a_usage_limit(cfg):
    """SPEC-0872: `limits` per project row, `limit_labels` for the section."""
    now = dt.datetime.now().astimezone()
    stamp = lambda s: (now + dt.timedelta(seconds=s)).isoformat(timespec="seconds")
    cid = _cid(1)
    d = S.campaign_dir(cfg, cid)
    d.mkdir(parents=True, exist_ok=True)
    S.write_state(cfg, cid, {"id": cid, "state": "IMPLEMENTING", "project": "P",
                             "created_at": stamp(-600), "updated_at": stamp(0)})
    (d / "ledger.jsonl").write_text("".join(json.dumps(e) + "\n" for e in [
        {"ts": stamp(-600), "type": "transition", "from": "QUEUED", "to": "IMPLEMENTING"},
        {"ts": stamp(-600), "type": "wait", "cause": "usage_limit", "detail": "claude"}]))
    path = UL.periods_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"id": "p", "backend": "claude", "kind": "weekly",
                                "start": stamp(-900), "until": stamp(7200), "end": None,
                                "reset_at": stamp(7200)}) + "\n")
    waits = SN.build(cfg, now=now)["waits_today"]
    label = WT.limit_label("claude", WT.load_periods(cfg), now)
    assert ", until " in label and waits["limit_labels"] == {"claude": label}
    (row,) = [p for p in waits["projects"] if p["project"] == "P"]
    assert row["causes"]["usage_limit"] == row["limits"]["claude"]


# ---- SPEC-0893: the usage section -------------------------------------------------------------

def _level(cfg, percent=35.0, *, reported=NOW, reset=NOW + dt.timedelta(hours=2)):
    UV.levels_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    UV.levels_path(cfg).write_text(json.dumps({"levels": {"claude:five_hour": {
        "percent": percent, "reset_at": reset.timestamp(), "status": "allowed",
        "reported_at": reported.timestamp(), "first_at": reported.timestamp(),
        "overage": False, "points": []}}}), encoding="utf-8")


def test_usage_section_and_its_absence(cfg):
    assert "usage" in SN.TOP_KEYS and SN.build(cfg, now=NOW)["usage"] == []
    _level(cfg)
    [got] = SN.build(cfg, now=NOW)["usage"]
    assert got == UV.view(cfg, NOW)[0] and got["percent"] == 35
    assert got["short"].startswith("35% of 5-hour, resets")


def test_usage_section_fails_alone(cfg, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("no levels")
    monkeypatch.setattr(UV, "view", boom)
    doc = SN.build(cfg, now=NOW)
    assert doc["usage"] == {"error": "RuntimeError: no levels"}
    assert doc["main"]["red"] == [] and doc["backlog"]["rows"] == []


def test_watermark_moves_with_the_levels_file_age_and_reset(cfg, monkeypatch):
    real = dt.datetime.now().astimezone()
    later, signature = [real], UV.signature
    monkeypatch.setattr(UV, "signature", lambda c: signature(c, later[0]))
    before = SN.watermark(cfg)
    _level(cfg, reported=real, reset=real + dt.timedelta(hours=2))
    fresh = SN.watermark(cfg)
    assert fresh != before and SN.watermark(cfg) == fresh
    later[0] = real + dt.timedelta(minutes=61)                  # the report grew old
    old_ = SN.watermark(cfg)
    assert old_ != fresh
    later[0] = real + dt.timedelta(hours=3)                     # the reset passed
    assert SN.watermark(cfg) != old_
