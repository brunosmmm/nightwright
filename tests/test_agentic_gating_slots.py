"""SPEC-0395 / SPEC-0772: GATING campaigns do not occupy a profile slot."""
from test_agentic_waiting import _set, _started_parked, two  # noqa: F401  (fixture)
from nightwright.agentic import events as E
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S
import pytest

pytestmark = pytest.mark.fast


def test_gating_is_active_but_needs_no_slot():
    assert "GATING" in Q.ACTIVE_STATES and not Q.needs_claude({"state": "GATING"})
    assert Q.needs_claude({"state": "IMPLEMENTING"})


def test_gating_does_not_count_but_implementing_does(two):
    cfg, a, b = two
    _set(cfg, a, state="GATING")
    assert Q._active_count(cfg) == 0
    _set(cfg, a, state="IMPLEMENTING")
    assert Q._active_count(cfg) == 1


def test_resume_to_gating_never_waits_but_implementing_does(two):
    cfg, a, b = two
    _set(cfg, a, state="IMPLEMENTING")
    _started_parked(cfg, b)
    assert Q.plan_resume(cfg, b, to="GATING")["waits_for_slot"] is False
    assert Q.plan_resume(cfg, b, to="IMPLEMENTING")["waits_for_slot"] is True


def test_occupied_ignores_gating_rows_and_flights():
    grant = {"since": "2026-01-01T00:00:00+00:00"}
    rows = [{"id": "A", "state": "GATING"}, {"id": "B", "state": "IMPLEMENTING", "slot": grant},
            {"id": "D", "state": "IMPLEMENTING"}]                # SPEC-0772: D waits for one
    assert E._occupied(rows, {"in_flight": ["A", "C"], "agent_flights": ["C"]}) == 2   # B, C
    assert Q.slot_ids(rows) == {"B"}
