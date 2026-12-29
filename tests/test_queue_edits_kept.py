"""SPEC-0892: an edit made while a tick runs is kept by the tick's writes."""
import pytest

from nightwright.agentic import queue as Q
from nightwright.agentic import store as S

pytestmark = pytest.mark.fast

STEWARD = "steward:P"


@pytest.fixture
def cfg(tmp_path):
    cfg = {"data_dir": str(tmp_path / "data")}
    waits = [{"ref": ref, "kind": "campaign", "by": "ordering", "at": "2026-01-01T00:00:00Z",
              "why": "same files", "source": "option"} for ref in ("B", "C")]
    for cid in "BCD":
        S.create_campaign(cfg, {"id": cid, "state": "QUEUED", "priority": 3, "project": "P"})
    S.create_campaign(cfg, {"id": "A", "state": "QUEUED", "priority": 3, "project": "P",
                            "runner": "claude", "after": waits,
                            "backlog": {"ready": False, "blocked_by": ["waiting on B"]}})
    return cfg


def edit_waits(cfg, **kw):
    Q.apply_after(cfg, Q.plan_after(cfg, "A", by=STEWARD, why="not needed", **kw))


def refs(state, key="after"):
    return [e["ref"] for e in state.get(key) or []]


@pytest.mark.parametrize("edit, after, removed", [
    ({"remove": ["B"]}, ["C"], ["B"]),
    ({"remove": ["B", "C"]}, [], ["B", "C"]),
    ({"add": ["D"]}, ["B", "C", "D"], []),
])
def test_a_readiness_record_keeps_edited_waits(cfg, edit, after, removed):
    stale = S.read_state(cfg, "A")
    edit_waits(cfg, **edit)
    Q._record_backlog(cfg, stale, False, ["waiting on C"])
    st = S.read_state(cfg, "A")
    assert refs(st) == after and refs(st, "after_removed") == removed
    assert st["backlog"] is None and not S.read_ledger(cfg, "A", types=("backlog",))
    # the next tick reads the edited waits and records what it judged
    Q._record_backlog(cfg, st, not after, [])
    st = S.read_state(cfg, "A")
    assert st["backlog"]["ready"] is (not after) and refs(st) == after


def test_a_snapshot_keeps_an_edited_priority_order_and_backend(cfg):
    stale = S.read_state(cfg, "A")
    Q.apply_prioritize(cfg, Q.plan_prioritize(cfg, "A", 1, by="human", why="first"))
    Q.apply_backend(cfg, Q.plan_backend(cfg, "A", "default"))
    edited = S.read_state(cfg, "A")
    stale["steward_notified"] = ["PARKED#7"]
    assert Q._write_snapshot(cfg, "A", stale)
    st = S.read_state(cfg, "A")
    assert st["priority"] == 1 and st["priority_set"]["by"] == "human" and "runner" not in st
    assert st.get("ordered") == edited.get("ordered")
    assert st["steward_notified"] == ["PARKED#7"]


@pytest.fixture
def opened(monkeypatch):
    done = []
    monkeypatch.setattr(Q, "_do_open", lambda ctx, st: None)
    monkeypatch.setattr(Q, "_apply", lambda ctx, st, res: done.append(st["id"]) or {})
    return done


def test_an_item_whose_waits_were_edited_is_not_admitted_by_that_tick(cfg, opened):
    stale = S.read_state(cfg, "D")
    Q.apply_after(cfg, Q.plan_after(cfg, "D", add=["B"], by=STEWARD, why="needs it"))
    Q._admit_red_fix(Q._Ctx(cfg), Q.TickReport(), stale)
    st = S.read_state(cfg, "D")
    assert st["state"] == "QUEUED" and refs(st) == ["B"] and opened == []


def test_an_admission_keeps_an_edited_priority_and_backend(cfg, opened):
    stale = S.read_state(cfg, "D")
    Q.apply_prioritize(cfg, Q.plan_prioritize(cfg, "D", 1, by="human"))
    Q.apply_backend(cfg, Q.plan_backend(cfg, "D", "cursor"))
    Q._admit_red_fix(Q._Ctx(cfg), Q.TickReport(), stale)
    st = S.read_state(cfg, "D")
    assert (st["state"], st["priority"], st["runner"]) == ("OPENING", 1, "cursor")
    assert opened == ["D"]
