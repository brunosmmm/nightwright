"""SPEC-0825: outside the order scout's own tests, a runner tick starts no background scout.
The override fixture of `test_order_scout_integration` is deliberately not imported."""
import pytest

from nightwright.agentic import ordering_scout as SC

from test_order_scout_integration import (answer, calls, env, listing, pool,  # noqa: F401
                                          rescript, scout_threads, tick)

pytestmark = pytest.mark.integration


def test_a_tick_starts_no_background_scout(env, pool):
    env.cfg["agentic"]["ordering"] = {"scout": {"auto": True}}
    rescript(env, answer(env))
    assert listing()["scout_missing"] == {"files": 2, "needs": 1}    # there is work to ask about
    before = set(scout_threads())
    tick(env, pool)
    assert not set(scout_threads()) - before
    assert calls(env) == [] and SC.answers(env.cfg) == [{}, {}]
