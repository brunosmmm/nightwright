"""SPEC-0757: `nw queue order scout` and the runner tick's call, on real campaigns with a fake
runner."""
import json
import threading
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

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


def scout_threads():
    return [t for t in threading.enumerate() if t.name == "nw-order-scout"]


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
    env.cfg["agentic"]["ordering"] = {"scout": {"auto": True}}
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
    tick(env, pool)                                      # auto is off by default
    env.cfg["agentic"]["ordering"] = {"scout": {"auto": True}}
    once = Q.StepPool()                                  # a one-shot tick
    try:
        tick(env, once)
    finally:
        once.shutdown()
    assert started == [] and not scout_threads()
