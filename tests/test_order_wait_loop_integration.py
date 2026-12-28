"""SPEC-0837: automatic ordering and the lateness check in turn over the same real campaigns."""
import datetime as dt

import pytest

from nightwright.agentic import ordering_facts as F
from nightwright.agentic import orders as ORDERS
from nightwright.agentic import store as S

from test_agentic_e2e import _git, _write
from test_order_auto import changes, refs, set_mode, share, tick, world  # noqa: F401
from test_order_late import Env
from test_order_suggestions_integration import cid, nw

pytestmark = pytest.mark.integration

SPECS = ("docs/specs/0001-trivial.md", "docs/specs/0002-second.md")


def commit(repo, message):
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


@pytest.fixture
def loop(world, monkeypatch):  # noqa: F811
    """The two queued campaigns in mode `auto`, SPEC-0002 ordered, so the lateness check runs."""
    env = Env(world.cfg, world.repo, monkeypatch)
    env.now = dt.datetime.now(dt.timezone.utc)          # after the campaigns were created
    monkeypatch.setattr(ORDERS, "_git_cache", {})
    set_mode(world.cfg)
    ORDERS.add(world.cfg, "SPEC-0002", "asked")
    world.env = env
    return world


def rounds(loop, n=3):
    """`n` ticks and lateness checks in turn: the `unneeded_wait`s raised."""
    out = []
    for _ in range(n):
        tick(loop.cfg)
        loop.env.now += dt.timedelta(minutes=20)
        out += [e for e in loop.env.raised() if e[1] == "unneeded_wait"]
    return out


def test_ordering_and_the_lateness_check_agree(loop):
    original = {rel: (loop.repo / rel).read_text() for rel in SPECS}
    target = cid(loop.cfg, "SPEC-0002")
    share(loop)
    commit(loop.repo, "both touch pyproject.toml")

    assert rounds(loop) == []
    assert [c["edit"] for c in changes(loop.cfg)] == ["add_wait"]
    added = refs(S.read_state(loop.cfg, target))
    assert len(added) == 1

    nw("after", target, "--remove", added[0], "--by", "conductor", "--yes")
    assert rounds(loop) == []
    assert refs(S.read_state(loop.cfg, target)) == [] and len(changes(loop.cfg)) == 1

    _write(loop.repo, "src/other.py", "x = 1\n")
    share(loop, "src/other.py")
    commit(loop.repo, "a new shared file")
    assert rounds(loop) == []
    assert refs(S.read_state(loop.cfg, target)) == added
    assert [c["edit"] for c in changes(loop.cfg)] == ["add_wait", "add_wait"]

    for rel, text in original.items():
        _write(loop.repo, rel, text)
    commit(loop.repo, "the two move apart")
    loop.files = {"SPEC-0001": ["src/a.py"], "SPEC-0002": ["src/b.py"]}
    assert rounds(loop) == []
    assert refs(S.read_state(loop.cfg, target)) == []
    assert [c["edit"] for c in changes(loop.cfg)] == ["add_wait", "add_wait", "drop_wait"]


def test_the_same_check_reports_a_conductors_wait(loop):
    """The control: these rounds do raise `unneeded_wait` for a wait nothing judges needed."""
    loop.files = {"SPEC-0001": ["src/a.py"], "SPEC-0002": ["src/b.py"]}
    loop.needs = "yes"
    nw("after", cid(loop.cfg, "SPEC-0002"), "--add", "SPEC-0001", "--by", "conductor", "--yes")
    assert F.mode_for(loop.cfg, "Meta-Tools")[0] == "auto"
    assert [e[0] for e in rounds(loop)] == ["SPEC-0002"]
