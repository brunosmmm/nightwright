"""SPEC-0802: `POST /api/queue-order/plan|apply`, over real sockets on a temporary queue."""
import pytest

from nightwright.agentic import order_hand as OH
from nightwright.agentic.dashboard import audit as AU
from test_agentic_e2e import make_cfg, make_repo, script
from test_dashboard_answers import Srv
from test_queue_hand_order import add, order, place, set_state

pytestmark = pytest.mark.fast

MOVE = {"form": "move", "campaign": "C", "before": "A"}


@pytest.fixture
def world(tmp_path):
    cfg = make_cfg(tmp_path, make_repo(tmp_path), script(tmp_path, []))
    for cid in "ABC":
        add(cfg, cid)
    srv = Srv(cfg)
    yield cfg, srv
    srv.close()


def post(srv, step, body, **kw):
    return srv.post(f"/api/queue-order/{step}", body, **kw)


def do(srv, body):
    st, plan = post(srv, "plan", body)
    assert st == 200 and plan["summary"] and plan["effects"], plan
    return post(srv, "apply", {**body, "plan_token": plan["plan_token"]})


def test_move_undo_and_undo_all(world):
    cfg, srv = world
    st, plan = post(srv, "plan", MOVE)
    assert st == 200 and order(cfg) == "ABC" and not OH.moves_path(cfg).exists()
    assert do(srv, MOVE) == (200, {"summary": "Moved C from 3 to 1"})
    assert order(cfg) == "CAB"
    do(srv, {"form": "move", "campaign": "B", "before": "C"})
    assert do(srv, {"form": "undo"}) == (200, {"summary": "Undid 1 move"})
    assert order(cfg) == "CAB"
    do(srv, {"form": "move", "campaign": "B", "before": "C"})
    assert do(srv, {"form": "undo_all"}) == (200, {"summary": "Undid 2 moves"})
    assert order(cfg) == "ABC"


def test_writes_are_audited_and_expire_the_cache(world, monkeypatch):
    cfg, srv = world
    lines, expired = [], []
    monkeypatch.setattr(AU, "audit", lambda c, **kw: lines.append(kw))
    monkeypatch.setattr(srv.srv.cache, "expire", lambda **kw: expired.append(kw))
    do(srv, MOVE)
    do(srv, {"form": "undo"})
    assert [(a["action"], a["form"], a["status"]) for a in lines] == [
        ("plan", "move", 200), ("apply", "move", 200), ("plan", "undo", 200),
        ("apply", "undo", 200)]
    assert lines[1]["summary"] == "Moved C from 3 to 1"
    assert expired == [{"wrote": True}] * 2


def test_a_refusal_expires_the_cache(world, monkeypatch):
    cfg, srv = world
    expired = []
    monkeypatch.setattr(srv.srv.cache, "expire", lambda **kw: expired.append(kw))
    set_state(cfg, "C", "OPENING")
    assert post(srv, "plan", MOVE)[0] == 409
    assert expired == [{"wrote": True}]


def test_refusals_change_nothing(world):
    cfg, srv = world
    token = post(srv, "plan", MOVE)[1]["plan_token"]
    good = {**MOVE, "plan_token": token}
    assert post(srv, "apply", good, csrf=False)[0] == 403
    assert post(srv, "apply", good, origin=False)[0] == 403
    assert post(srv, "apply", good, headers={"Origin": "http://evil.example"})[0] == 403
    assert post(srv, "apply", MOVE)[0] == 400                              # no token
    assert post(srv, "apply", {**MOVE, "plan_token": "1.bad"})[0] != 200
    assert post(srv, "apply", {**good, "before": "B"})[0] != 200           # another move
    for body in (None, [], {"form": "nope"}, {**MOVE, "extra": 1}, {"form": "move", "campaign": "C"},
                 {"form": "move", "campaign": 1, "before": None}, {**MOVE, "before": "C"},
                 {"form": "undo", "campaign": "C"}, {**MOVE, "plan_token": token}):
        assert post(srv, "plan", body)[0] == 400, body
    assert srv.req("GET", "/api/queue-order/plan")[0] == 405
    st, out = post(srv, "plan", {"form": "undo"})
    assert st == 409 and "no move to undo" in out["error"]
    st, out = post(srv, "plan", {"form": "move", "campaign": "A", "before": "B"})
    assert st == 409 and "already stands there" in out["error"]
    assert order(cfg) == "ABC" and not OH.moves_path(cfg).exists()


def test_a_campaign_that_left_the_queue_is_a_409(world):
    cfg, srv = world
    token = post(srv, "plan", MOVE)[1]["plan_token"]
    set_state(cfg, "C", "OPENING")
    for step, body in (("apply", {**MOVE, "plan_token": token}), ("plan", MOVE)):
        st, out = post(srv, step, body)
        assert st == 409 and "the queue changed: C is no longer queued" == out["error"]
    assert place(cfg, "A") is None and not OH.moves_path(cfg).exists()


def test_an_undo_token_is_bound_to_the_newest_move(world):
    cfg, srv = world
    do(srv, MOVE)
    token = post(srv, "plan", {"form": "undo"})[1]["plan_token"]
    do(srv, {"form": "move", "campaign": "B", "before": "C"})
    assert post(srv, "apply", {"form": "undo", "plan_token": token})[0] != 200
    assert order(cfg) == "BCA"


def test_an_unreadable_record_is_a_409(world):
    cfg, srv = world
    token = post(srv, "plan", MOVE)[1]["plan_token"]
    OH.moves_path(cfg).write_text("{")
    for step, body in (("plan", MOVE), ("apply", {**MOVE, "plan_token": token}),
                       ("plan", {"form": "undo"}), ("plan", {"form": "undo_all"})):
        st, out = post(srv, step, body)
        assert st == 409 and "cannot be read" in out["error"], (step, body)
    assert order(cfg) == "ABC"
