"""IDEA-1727: a gate stop left set by one test does not reach the next one."""
import pytest

from nightwright.agentic import gates as G

pytestmark = pytest.mark.fast


@pytest.mark.parametrize("turn", [1, 2])
def test_each_test_starts_with_gates_allowed_to_run(turn):
    assert G._stopping is False
    G.terminate_all()
    assert G._stopping is True
