"""SPEC-0965: `GET /api/story`, `POST /api/story/visit|write|hide` and the phone button's visit."""
import datetime as dt
import json
import time
from pathlib import Path

import pytest

import waits
from nightwright import project_colors as PC
from nightwright.agentic import escalations as ESC
from nightwright.agentic import metered as M
from nightwright.agentic import stories as ST
from nightwright.agentic import system_timeline as TL
from nightwright.agentic.dashboard import ntfy_buttons as NB
from push_support import cfg_for

from test_dashboard_answers import Srv
from test_dashboard_ntfy import TAILNET, server_json
from test_dashboard_ntfy_buttons import NOW, PHONE, ask
from test_stories import DAY, HOUR, World, answer

pytestmark = pytest.mark.fast

POSTS = ("/api/story/visit", "/api/story/write", "/api/story/hide")


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(ST, "_running", {})
    return World(tmp_path, monkeypatch)


@pytest.fixture
def srv(env):
    server = Srv(env.cfg)
    yield server
    server.close()


def get(srv):
    status, headers, raw = srv.req("GET", "/api/story")
    assert status == 200 and headers["cache-control"] == "no-store", raw
    return json.loads(raw)


def absent(env, ago=10 * HOUR):
    """An absence that started `ago` seconds ago and just ended."""
    ST.visit(env.cfg, time.time() - ago)
    ST.visit(env.cfg)


def test_reads_and_the_other_story_routes_record_no_visit_and_a_get_calls_no_model(env, srv):
    env.item(1)
    env.item(2)
    ST.visit(env.cfg, 1_800_000_000)
    before = ST.visits(env.cfg)
    get(srv)
    srv.req("GET", "/")
    assert env.requests == []
    env.reply(answer((1, 2)))
    assert srv.post("/api/story/write", {"project": "P", "period": "week"})[0] == 200
    assert srv.post("/api/story/hide", {})[0] == 200
    assert waits.until(lambda: ST.running(env.cfg, "P", "week") is None)
    assert ST.visits(env.cfg) == before


def test_the_visit_route_records_a_visit(env, srv):
    assert ST.visits(env.cfg) == {}
    assert srv.post("/api/story/visit", {}) == (200, {"ok": True})
    assert "last_seen" in ST.visits(env.cfg)


@pytest.mark.parametrize("path", POSTS)
def test_a_post_without_the_csrf_value_is_refused(env, srv, path):
    env.item(1)
    env.item(2)
    absent(env)
    before = ST.visits(env.cfg)
    status, body = srv.post(path, {"project": "P", "period": "week"}, csrf=False)
    assert (status, body["reason"]) == (403, "bad_csrf")
    assert ST.visits(env.cfg) == before and ST.running(env.cfg, "P", "week") is None
    assert env.requests == []


def test_wrong_methods_are_refused(env, srv):
    for path in POSTS:
        assert srv.req("GET", path)[0] == 405
    assert srv.post("/api/story", {})[0] == 405
    assert ST.visits(env.cfg) == {}


@pytest.mark.parametrize("body", [
    [], {}, {"project": "P"}, {"project": "", "period": "week"},
    {"project": 3, "period": "week"}, {"project": "P", "period": "month"}])
def test_a_write_needs_a_project_and_a_period(env, srv, body):
    status, out = srv.post("/api/story/write", body)
    assert (status, out["reason"]) == (400, "bad_body")


def test_the_three_states_with_the_items(env, srv):
    one, two = env.item(1, days=1), env.item(2, days=2)
    project = get(srv)["periods"]["week"]["projects"]["P"]
    assert (project["state"], project["story"]) == ("none", None)
    assert [i["id"] for i in project["items"]] == [one, two]
    env.reply(answer((1, 2)))
    lock = M.acquire(env.cfg, ST.CALL_LOCK)
    try:
        assert srv.post("/api/story/write", {"project": "P", "period": "week"}) == (
            200, {"ok": True, "writing": True})
        project = get(srv)["periods"]["week"]["projects"]["P"]
        assert project["state"] == "writing" and len(project["items"]) == 2
    finally:
        M.release(lock)
    assert waits.until(lambda: ST.running(env.cfg, "P", "week") is None)
    project = get(srv)["periods"]["week"]["projects"]["P"]
    assert project["state"] == "ready" and len(project["items"]) == 2
    assert project["story"]["stories"][0]["items"] == [one, two]
    assert srv.post("/api/story/write", {"project": "P", "period": "week"}) == (
        200, {"ok": True, "writing": False})


def test_the_get_carries_what_went_wrong_and_still_records_and_calls_nothing(env, srv):
    env.item(1, days=0.1)
    env.item(2, days=0.1, project="Q")
    now = time.time()
    ago, until = (dt.datetime.fromtimestamp(now - s, dt.timezone.utc).isoformat(timespec="seconds")
                  for s in (2 * HOUR, HOUR))
    TL.log_path(env.cfg).parent.mkdir(parents=True, exist_ok=True)
    TL._append(env.cfg, [TL._record("backend", "limited", ago, end=until, backend="claude",
                                    source="test")])
    ESC._write(env.cfg, {"id": "ESC-0001", "status": "answered", "project": "Q",
                         "answer": {"auto": True}, "answered_at": until})
    doc = get(srv)
    week = doc["periods"]["week"]
    assert abs(dt.datetime.fromisoformat(week["to"]).timestamp() - now) < 60
    assert week["pauses"] == [[ago, until]]
    slots = PC.slots(env.cfg, ["P", "Q"], save=False)
    assert slots["P"] != slots["Q"]
    assert {name: p["slot"] for name, p in week["projects"].items()} == slots
    sentence = {"text": "The Claude usage limit stopped work once. Work went on by itself.",
                "spans": [[ago, until]]}
    assert [p["wrong"] for p in week["projects"].values()] == [[sentence], [sentence]]
    assert [p["decided_auto"] for p in week["projects"].values()] == [0, 1]
    assert ST.visits(env.cfg) == {} and env.requests == []
    assert not (Path(env.cfg["data_dir"]) / PC.FILE).exists()


def test_each_period_is_served_when_the_timeline_cannot_be_read(env, srv, monkeypatch):
    env.item(1, days=0.1)
    absent(env)

    def broken(*args, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(TL, "periods", broken)
    periods = get(srv)["periods"]
    assert sorted(periods) == ["away", "week"]
    for period in periods.values():
        project = period["projects"]["P"]
        assert (project["wrong"], project["decided_auto"], project["slot"]) == (
            None, 0, PC.slots(env.cfg, ["P"], save=False)["P"])
        assert period["pauses"] == [] and period["to"] and len(project["items"]) == 1


def test_the_line_needs_an_absence_and_enough_items_over_all_projects(env, srv):
    env.item(1, days=0.1)
    env.item(2, days=0.1, project="Q")
    env.item(3, days=0.1, project="Q", ok=False)
    doc = get(srv)
    assert (doc["away"], doc["line"], list(doc["periods"])) == (None, {"show": False}, ["week"])
    absent(env)
    doc = get(srv)
    assert doc["line"] == {"show": True} and doc["away"]["from"] < doc["away"]["to"]
    env.cfg["agentic"]["story"] = {"min_items": 4}
    assert get(srv)["line"] == {"show": False}


def test_an_item_from_before_the_absence_does_not_count(env, srv):
    env.item(1, days=0.1)
    env.item(2, days=0.1)
    env.item(3, days=2)
    absent(env)
    assert get(srv)["line"] == {"show": False}


def test_hide_lasts_until_the_next_absence(env, srv):
    for n in (1, 2, 3):
        env.item(n, days=0.01)
    start = time.time() - DAY
    ST.visit(env.cfg, start)
    ST.visit(env.cfg, start + 3 * HOUR)
    assert get(srv)["line"]["show"] is True
    assert srv.post("/api/story/hide", {}) == (200, {"ok": True})
    assert get(srv)["line"]["show"] is False
    assert srv.post("/api/story/visit", {})[0] == 200      # a new absence, from 3 hours ago on
    ST.visit(env.cfg, time.time() + 3 * HOUR)
    env.item(4, days=-0.01)
    env.item(5, days=-0.01)
    env.item(6, days=-0.01)
    assert get(srv)["line"]["show"] is True


def test_hide_without_an_absence_changes_nothing(env, srv):
    assert srv.post("/api/story/hide", {})[0] == 200
    assert ST.visits(env.cfg) == {}


@pytest.mark.parametrize("name, method, path", [
    ("document", "GET", "/api/story"), ("visit", "POST", "/api/story/visit")])
def test_an_error_is_answered(env, srv, monkeypatch, name, method, path):
    def broken(*args, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(ST, name, broken)
    if method == "GET":
        status, _headers, raw = srv.req("GET", path)
        out = json.loads(raw)
    else:
        status, out = srv.post(path, {})
    assert (status, out["error"]) == (500, "OSError: disk full")


# ---- the phone button, and what is no visit ---------------------------------------------------

@pytest.fixture
def phone(tmp_path):
    cfg = cfg_for(tmp_path, push=False)
    server_json(cfg, TAILNET)
    return cfg


def test_only_a_successful_tap_records_a_visit(phone, monkeypatch):
    rec = ask(phone, monkeypatch)
    one, two = NB.mint(phone, rec, NOW)
    assert NB.redeem(phone, rec["id"], 1, "wrong", PHONE, NOW + 1)[0] == 403
    assert ST.visits(phone) == {}
    assert NB.redeem(phone, rec["id"], 2, two, PHONE, NOW + 5)[0] == 200
    seen = ST.visits(phone)
    assert seen["last_seen"].startswith("1970-01-12")
    assert NB.redeem(phone, rec["id"], 1, one, PHONE, NOW + 9000)[0] == 409
    assert ST.visits(phone) == seen


def test_a_tap_stands_when_its_visit_cannot_be_recorded(phone, monkeypatch):
    rec = ask(phone, monkeypatch)
    _one, two = NB.mint(phone, rec, NOW)

    def broken(*args, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(ST, "visit", broken)
    assert NB.redeem(phone, rec["id"], 2, two, PHONE, NOW + 5)[0] == 200


def test_an_answer_from_the_page_or_the_command_line_is_no_visit(phone, monkeypatch):
    first = ask(phone, monkeypatch)
    plan = ESC.plan_answer(phone, first["id"], choose="1", by="human")
    ESC.apply_answer(phone, plan)
    second = ask(phone, monkeypatch, question="And this?")
    server = Srv(phone)
    try:
        assert server.answer(second["id"], {"form": "choose", "choose": 1})[0] == 200
    finally:
        server.close()
    assert ST.visits(phone) == {}
