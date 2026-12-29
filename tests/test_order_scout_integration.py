"""SPEC-0757: `nw queue order scout` and the runner tick's call, on real campaigns with a fake
runner."""
import json
import os
import threading
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from nightwright import explore as EX
from nightwright import org_write as OW
from nightwright.agentic import ordering_facts as F
from nightwright.agentic import ordering_scout as SC
from nightwright.agentic import queue as Q
from nightwright.agentic import runner as R
from nightwright.agentic import store as S
from nightwright.cli import cli

from test_agentic_e2e import SPEC_ACCEPTED, _git, _write, make_cfg, make_repo, script, write_review
import waits

pytestmark = pytest.mark.integration


@pytest.fixture
def env(tmp_path, monkeypatch):
    """SPEC-0001 queued, SPEC-0002 queued after it."""
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    for name in ("NW_MAILBOX_ADDR", "NW_AGENTIC_RUNNER", "NW_AGENTIC_FAKE_SCRIPT"):
        monkeypatch.delenv(name, raising=False)
    path = _write(repo, "docs/specs/0002-second.md",
                  SPEC_ACCEPTED.format(id="SPEC-0002", extra="")
                  + "\n## Design\n\nThe second one.\n")
    write_review(cfg, path, "SPEC-0002")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "second spec")
    nw("add", "SPEC-0001", "--yes")
    nw("add", "SPEC-0002", "--yes")
    a, b = cid(cfg, "SPEC-0001"), cid(cfg, "SPEC-0002")
    nw("after", b, "--add", "SPEC-0001", "--yes")
    return SimpleNamespace(cfg=cfg, repo=repo, a=a, b=b, tmp=tmp_path)


def nw(*args):
    r = CliRunner().invoke(cli, ["queue", *args])
    assert r.exit_code == 0, r.output
    return r.output


@pytest.fixture
def _no_background_scout():
    """SPEC-0824: these tests run the real `ordering_scout.start`, which conftest.py replaces."""


_earlier: set[threading.Thread] = set()        # the scout threads this test did not start


@pytest.fixture(autouse=True)
def _no_background_order_scout():
    """SPEC-0825: replaces the shared fixture of the same name; these tests run the real `start`."""


@pytest.fixture
def _no_tick_scout():
    """SPEC-0823: these are the scout's own tests, so the tick's call stays on (conftest)."""


@pytest.fixture(autouse=True)
def _no_leftover_scout():
    """A scout thread may already be running in this process; the thread counts here are of this
    test's own. It is not joined: it holds the call lock of another data dir."""
    ignore_running_scouts()


def cid(cfg, spec_id):
    (st,) = S.list_campaigns(cfg, spec_id=spec_id, include_terminal=True)
    return st["id"]


def answer(env, **over):
    return {"persona": SC.PERSONA, "cost_usd": 0.02, "verdict": {
        "campaigns": [{"id": env.a, "files": ["gates/test.sh"]},
                      {"id": env.b, "files": ["gates/lint.sh", "nowhere/x.py"]}],
        "pairs": [{"waits": env.b, "on": env.a, "needs": "no"}]}, **over}


def rescript(env, *entries):
    script(env.tmp, list(entries))


def calls(env):
    path = Q.runner_journal_path(env.cfg)
    if not path.is_file():
        return []
    return [r for r in map(json.loads, path.read_text().splitlines())
            if r["kind"] == "ordering_scout"]


def listing():
    return json.loads(nw("order", "list", "--json"))


def scout(*args):
    r = CliRunner().invoke(cli, ["queue", "order", "scout", "--json", *args])
    return r.exit_code, json.loads(r.output)


def test_scout_fills_the_missing_entries_once(env):
    rescript(env, answer(env))
    assert listing()["scout_missing"] == {"files": 2, "needs": 1}
    assert "order scout: 3 entries missing" in nw("order")

    code, out = scout()
    assert code == 0 and out["stopped"] is None
    assert (len(out["calls"]), out["files"], out["needs"], out["cost_usd"]) == (1, 2, 1, 0.02)
    assert out["missing"] == {"files": 0, "needs": 0}
    files, needs = SC.answers(env.cfg)
    assert sorted(files.values()) == [["gates/lint.sh"], ["gates/test.sh"]]
    assert list(needs.values()) == ["no"]
    assert len(calls(env)) == 1
    assert "scout_missing" not in listing()

    code, out = scout()                                  # the script is exhausted: no call
    assert code == 0 and out["calls"] == [] and len(calls(env)) == 1
    (run_dir,) = (p for p in (S.Path(env.cfg["data_dir"]) / SC.RUNS).iterdir() if p.is_dir())
    assert list((run_dir / "cwd").iterdir()) == []


def test_a_failed_call_stops_the_command(env):
    rescript(env, answer(env, exit_code=1), answer(env))
    code, out = scout()
    assert code == 1 and len(out["calls"]) == 1 and out["stopped"]
    assert out["missing"] == {"files": 2, "needs": 1} and SC.answers(env.cfg) == [{}, {}]


def partial(env):
    """A first answer that leaves out the files of `b` and the pair."""
    return answer(env, verdict={"campaigns": [{"id": env.a, "files": ["gates/test.sh"]}],
                                "pairs": []})


def test_scout_calls_until_nothing_is_missing(env):
    rescript(env, partial(env), answer(env, cost_usd=0.03))
    code, out = scout()
    assert code == 0 and out["stopped"] is None
    assert (len(out["calls"]), out["files"], out["needs"], out["cost_usd"]) == (2, 2, 1, 0.05)
    assert out["missing"] == {"files": 0, "needs": 0}
    assert [c["asked"] for c in out["calls"]] == [3, 2]


def test_the_daily_limit_stops_the_command_between_two_calls(env):
    env.cfg["agentic"]["ordering"] = {"scout": {"daily_usd": 0.25}}
    rescript(env, partial(env), answer(env))
    code, out = scout()
    assert (code, len(out["calls"]), out["stopped"]) == (0, 1, "daily limit")
    assert out["missing"] == {"files": 1, "needs": 1}


def test_an_answer_that_stores_nothing_stops_the_command(env):
    rescript(env, answer(env, verdict={"campaigns": [], "pairs": []}), answer(env))
    code, out = scout()
    assert (code, len(out["calls"]), out["stopped"]) == (0, 1, "a call stored nothing")
    assert out["missing"] == {"files": 2, "needs": 1}


def test_scout_makes_no_call_while_another_holds_the_call_lock(env):
    rescript(env, answer(env))
    with SC._flock(env.cfg, SC.CALL_LOCK):
        code, out = scout()
    assert (code, out["calls"], out["stopped"]) == (0, [], "another scout call is running")
    assert calls(env) == []


def test_a_base_that_cannot_be_listed_asks_nothing(env, pool):
    env.cfg["agentic"]["ordering"] = {"scout": {"auto": True}}
    yaml = env.repo / ".nw" / "project.yaml"
    text = yaml.read_text()
    assert "  base: main\n  remote" in text
    yaml.write_text(text.replace("  base: main\n  remote", "  base: gone\n  remote"))
    rescript(env, answer(env))
    assert F.collect(env.cfg)["repo_files"] == {}
    code, out = scout()
    assert (code, out["calls"]) == (0, [])
    assert any("no file list on the base" in p for p in out["problems"])
    before = set(scout_threads())
    tick(env, pool)
    assert not set(scout_threads()) - before
    assert calls(env) == [] and SC.answers(env.cfg) == [{}, {}]


def test_facts_carry_the_idea_heading_and_summary_that_key_the_answers(env):
    idea = OW.add_idea(env.cfg, "slow path")[2]
    EX.set_summary(env.cfg, idea, "Make it fast.")
    S.write_state(env.cfg, env.b, {**S.read_state(env.cfg, env.b), "idea": {"id": idea}})
    campaigns = F.collect(env.cfg)["campaigns"]
    assert (campaigns[env.a]["title"], campaigns[env.a]["summary"]) == ("Trivial feature", "")
    assert (campaigns[env.b]["title"], campaigns[env.b]["summary"]) == ("slow path",
                                                                        "Make it fast.")
    assert "The second one." in campaigns[env.b]["body"]
    assert "status:" not in campaigns[env.b]["body"]

    rescript(env, answer(env))
    assert scout()[1]["missing"] == {"files": 0, "needs": 0}
    EX.set_summary(env.cfg, idea, "Make it faster.")
    assert listing()["scout_missing"] == {"files": 1, "needs": 1}


def test_nothing_calls_when_off_and_project_yaml_changes_nothing(env):
    rescript(env)
    yaml = env.repo / ".nw" / "project.yaml"
    yaml.write_text(yaml.read_text()
                    + "ordering: {mode: off, scout: {daily_usd: 0, auto: true}}\n")
    assert SC.settings_for(env.cfg) == (SC.DEFAULTS, [])
    assert listing()["scout_missing"] == {"files": 2, "needs": 1}
    agentic = env.cfg["agentic"]
    for ordering, stopped in (({"scout": {"daily_usd": 0}}, "daily limit"),
                              ({"scout": {"call_usd": "x"}}, "the scout is off"),
                              ({"mode": "off"}, None)):
        agentic["ordering"] = ordering
        code, out = scout()
        assert (code, out["calls"], out["stopped"]) == (0, [], stopped)
    agentic["ordering"] = {}
    agentic["project_runners"] = {"Meta-Tools": "cursor"}
    code, out = scout()
    assert out["calls"] == [] and "not cursor" in out["problems"][0]
    assert "not cursor" in listing()["problems"][0]


def test_list_and_apply_call_no_model(env, monkeypatch):
    def boom(*a, **kw):
        raise AssertionError("a model call")

    monkeypatch.setattr(R, "select_runner", boom)
    env.cfg["agentic"]["ordering"] = {"scout": {"auto": True}}
    nw("order", "list")
    nw("order", "apply", "--yes")
    assert calls(env) == []


class Held:
    """The fake runner, held until released."""

    def __init__(self, monkeypatch):
        self.release = threading.Event()
        self.started = 0
        real = R.select_runner

        def select(cfg, runner=None):
            inner = real(cfg, runner=runner)

            def run(req, **kw):
                self.started += 1
                assert self.release.wait(waits.WAIT_S)
                return inner.run(req, **kw)

            return SimpleNamespace(run=run)

        monkeypatch.setattr(R, "select_runner", select)


def running_scouts():
    return [t for t in threading.enumerate() if t.name == "nw-order-scout"]


def ignore_running_scouts():
    _earlier.clear()
    _earlier.update(running_scouts())


def scout_threads():
    return [t for t in running_scouts() if t not in _earlier]


def finish(held):
    held.release.set()
    for thread in scout_threads():
        waits.join(thread)


def tick(env, pool):
    Q.tick(env.cfg, pool=pool, admit=False)


@pytest.fixture
def pool():
    pool = Q.StepPool()
    pool.runner_since = S.now_iso()
    yield pool
    pool.wait_all()
    pool.shutdown()


def test_tick_calls_off_its_thread_and_refreshes_on_the_answer(env, monkeypatch, pool):
    rescript(env, answer(env))
    held = Held(monkeypatch)
    gathered = []
    real = F.gather
    monkeypatch.setattr(F, "gather", lambda cfg, **kw: gathered.append(1) or real(cfg, **kw))
    try:
        tick(env, pool)                                  # returns while the call is held
        assert len(scout_threads()) == 1
        S.write_state(env.cfg, env.a, {**S.read_state(env.cfg, env.a), "priority": 1})
        tick(env, pool)                                  # one at a time
        assert len(scout_threads()) == 1
    finally:
        finish(held)
    assert held.started == 1 and len(calls(env)) == 1
    before = len(gathered)
    tick(env, pool)
    assert len(gathered) > before                        # the answer moved the change key
    assert not scout_threads() and held.started == 1


def test_tick_chains_a_partial_answer_to_a_second_call(env, monkeypatch, pool):
    env.cfg["agentic"]["ordering"] = {"scout": {"auto": True}}
    rescript(env, partial(env), answer(env))
    free = []                        # the call lock, as each stored answer becomes visible
    save = SC._save

    def saving(cfg, doc):
        if doc["files"]:
            with SC._flock(cfg, SC.CALL_LOCK, wait=False) as held:
                free.append(held)
        save(cfg, doc)

    monkeypatch.setattr(SC, "_save", saving)
    for _ in range(2):
        tick(env, pool)
        for thread in scout_threads():
            waits.join(thread)
    assert [c["status"] for c in calls(env)] == ["ok", "ok"]
    assert len(SC.answers(env.cfg)[0]) == 2 and len(SC.answers(env.cfg)[1]) == 1
    assert free and free[0]          # a tick refreshing on the first answer can call at once


@pytest.fixture
def forked(monkeypatch):
    """A duplicate of every call lock the scout takes stays open, as a forked child's does."""
    dups, acquire = [], SC._acquire

    def duplicating(*a, **kw):
        fd = acquire(*a, **kw)
        if fd is not None:
            dups.append(os.dup(fd))
        return fd

    monkeypatch.setattr(SC, "_acquire", duplicating)
    yield dups
    for fd in dups:
        os.close(fd)


def lock_is_free(cfg):
    with SC._flock(cfg, SC.CALL_LOCK, wait=False) as held:
        return held


def test_a_ticks_call_frees_the_lock_while_a_duplicate_of_it_is_open(env, monkeypatch, pool,
                                                                     forked):
    env.cfg["agentic"]["ordering"] = {"scout": {"auto": True}}
    rescript(env, answer(env))
    free = []                        # the call lock, as the stored answer becomes visible
    save = SC._save

    def saving(cfg, doc):
        if doc["files"]:
            free.append(lock_is_free(cfg))
        save(cfg, doc)

    monkeypatch.setattr(SC, "_save", saving)
    tick(env, pool)
    for thread in scout_threads():
        waits.join(thread)
    assert forked and free == [True]


def test_a_start_that_makes_no_call_frees_the_lock_while_a_duplicate_of_it_is_open(env, forked):
    env.cfg["agentic"]["ordering"] = {"scout": {"auto": True, "daily_usd": 0}}
    assert SC.start(env.cfg, {}) is None
    assert len(forked) == 1 and lock_is_free(env.cfg)


def test_tick_does_not_retry_a_failed_call_on_unchanged_facts(env, monkeypatch, pool):
    env.cfg["agentic"]["ordering"] = {"scout": {"auto": True}}
    rescript(env, answer(env, exit_code=1))
    held = Held(monkeypatch)
    held.release.set()
    tick(env, pool)
    finish(held)
    tick(env, pool)
    finish(held)
    assert held.started == 1 and [c["status"] for c in calls(env)] == ["failed"]


def test_tick_is_not_stopped_by_an_error_of_the_call(env, monkeypatch, pool):
    env.cfg["agentic"]["ordering"] = {"scout": {"auto": True}}

    def boom(*a, **kw):
        raise RuntimeError("broken")

    monkeypatch.setattr(SC, "call", boom)
    tick(env, pool)
    for thread in scout_threads():
        waits.join(thread)
    (rec,) = [json.loads(line) for line in Q.runner_journal_path(env.cfg).read_text().splitlines()
              if '"ordering_scout_failed"' in line]
    assert "broken" in rec["error"]
    tick(env, pool)


def test_tick_starts_none_without_auto_or_without_a_runner(env, monkeypatch, pool):
    started = []
    monkeypatch.setattr(SC, "prepare", lambda *a: started.append(a))
    env.cfg["agentic"]["ordering"] = {"scout": {"auto": False}}
    tick(env, pool)
    env.cfg["agentic"]["ordering"] = {"scout": {"auto": True}}
    once = Q.StepPool()                                  # a one-shot tick
    try:
        tick(env, once)
    finally:
        once.shutdown()
    assert started == [] and not scout_threads()


def blocked_scout():
    """A thread named like a scout's that runs until the event is set."""
    release = threading.Event()
    thread = threading.Thread(target=release.wait, daemon=True, name="nw-order-scout")
    thread.start()
    return thread, release


def test_a_scout_left_running_elsewhere_is_not_counted(env, monkeypatch, pool):
    rescript(env, answer(env))
    held = Held(monkeypatch)
    thread, release = blocked_scout()
    try:
        ignore_running_scouts()
        assert scout_threads() == []
        try:
            tick(env, pool)
            assert len(scout_threads()) == 1
        finally:
            finish(held)                                 # does not wait for the blocked one
        assert thread.is_alive()
        assert held.started == 1 and len(calls(env)) == 1
    finally:
        release.set()
        waits.join(thread)


@pytest.fixture(scope="module")
def left_running():
    """Module scope: it starts before the function's autouse fixtures, as a leftover would."""
    thread, release = blocked_scout()
    yield thread
    release.set()
    waits.join(thread)


def test_the_file_fixture_ignores_an_earlier_scout_without_joining_it(left_running):
    assert left_running.is_alive() and scout_threads() == []
