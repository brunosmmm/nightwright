"""SPEC-0829: the runner tick's check and `nw queue suggest` on a real repository with a fake
runner."""
import datetime as dt
import json
import shlex
import threading
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from nightwright import completion as C_
from nightwright.agentic import queue as Q
from nightwright.agentic import runner as R
from nightwright.agentic import schemas as SCH
from nightwright.agentic import suggest as S
from nightwright.agentic import suggest_check as C
from nightwright.cli import cli

from suggest_support import PROJECT, answer, idea, make_env, now, spec
from test_agentic_e2e import _git
import waits

pytestmark = pytest.mark.integration

POOL = SimpleNamespace(runner_since="start")


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Two candidates: `first` (an idea of priority A) ranks before SPEC-0001."""
    repo, cfg = make_env(tmp_path)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    for name in ("NW_MAILBOX_ADDR", "NW_AGENTIC_RUNNER", "NW_AGENTIC_FAKE_SCRIPT",
                 "NW_PERSONA_RUN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(S, "_last_start", {})
    monkeypatch.setattr(S, "_threads", {})
    first = idea(cfg, "first idea", priority="A")

    def answers(*entries):
        (tmp_path / "script.json").write_text(json.dumps(list(entries)))

    return SimpleNamespace(cfg=cfg, repo=repo, first=first, answers=answers, tmp=tmp_path)


def nw(*args, code=0):
    r = CliRunner().invoke(cli, list(args))
    assert r.exit_code == code, r.output
    return r.output


def make_idle(cfg):
    doc = S.load(cfg)
    doc["idle"] = {"since": (now() - dt.timedelta(minutes=11)).isoformat(),
                   "seen_at": now().isoformat()}
    S._save(cfg, doc)


def tick(env):
    """One idle tick and its check, waited for."""
    S._last_start.clear()
    thread = S.on_tick(env.cfg, POOL)
    if thread:
        waits.join(thread)
    return thread


def snapshot(root):
    return {str(p): p.read_bytes() for p in root.rglob("*")
            if p.is_file() and ".git" not in p.parts}


def test_checks_only_when_idle_and_lists_without_writing(env, monkeypatch):
    env.answers(answer(files=["gates/test.sh"]), answer("unclear"))
    head = _git(env.repo, "rev-parse", "HEAD")
    (env.repo / "scratch.txt").write_text("a person's work")

    assert S.on_tick(env.cfg, POOL) is None                  # free, but not for 10 minutes yet
    assert S.on_tick(env.cfg, SimpleNamespace(runner_since=None)) is None
    make_idle(env.cfg)
    assert S.on_tick(env.cfg, SimpleNamespace(runner_since=None)) is None    # one-shot tick
    assert tick(env) and tick(env)

    checkout = env.tmp / "data" / "suggest_runs" / "checkout" / PROJECT
    assert _git(checkout, "rev-parse", "HEAD") == head and not (checkout / "scratch.txt").exists()
    assert _git(checkout, "rev-parse", "--abbrev-ref", "HEAD") == "HEAD"    # detached
    assert _git(env.repo, "status", "--porcelain") == "?? scratch.txt"
    assert _git(env.repo, "rev-parse", "HEAD") == head
    doc = S.load(env.cfg)
    assert doc["spend"]["usd"] == pytest.approx(0.2)
    journal = [json.loads(line) for line in
               next(env.tmp.rglob("runner.jsonl")).read_text().splitlines()]
    assert [(r["candidate"], r["verdict"], r["cost_usd"]) for r in journal
            if r["kind"] == "suggest_check"] == [
        (env.first, "still_wanted", 0.1), ("SPEC-0001", "unclear", 0.1)]

    assert [p for r in journal for p in SCH.runner_problems(r)] == []
    monkeypatch.setattr(R, "select_runner", lambda *a, **kw: pytest.fail("a model call"))
    before = snapshot(env.tmp)
    out = json.loads(nw("queue", "suggest", "--json"))
    text = nw("queue", "suggest")
    assert snapshot(env.tmp) == before
    assert out["schema"] == "nw.queue.suggest.v1" and out["idle"]["idle"] is True
    (entry,) = out["suggestions"]
    assert (entry["key"], entry["verdict"], entry["command"], entry["evidence"]) == (
        env.first, "still_wanted", f"nw queue add {env.first}", "seen")
    assert entry["reasons"] == ["priority A", "size s (estimate)"]
    assert out["counts"] == {"unchecked": 0, "unclear": 1, "hidden": 0}
    for shown in ("idle since", env.first, "priority A", "evidence: seen", "1 unclear",
                  f"run: nw queue add {env.first}"):
        assert shown in text
    named = json.loads(nw("queue", "suggest", "--project", "other", "--json"))
    assert named["suggestions"] == [] and "other is not suggested for" in named["problems"][0]


def test_one_check_at_a_time_without_blocking_and_not_while_busy(env, monkeypatch):
    env.answers(answer())
    make_idle(env.cfg)
    entered, release = threading.Event(), threading.Event()
    real = R.FakeRunner.run

    def held(self, req, **kw):
        entered.set()
        release.wait(waits.WAIT_S)
        return real(self, req, **kw)

    monkeypatch.setattr(R.FakeRunner, "run", held)
    thread = S.on_tick(env.cfg, POOL)                       # returns while the check runs
    try:
        assert entered.wait(waits.WAIT_S) and thread.is_alive()
        S._last_start.clear()
        S._threads.clear()
        assert S.on_tick(env.cfg, POOL) is None             # the call lock
    finally:
        release.set()
    waits.join(thread)
    monkeypatch.setattr(S, "busy_why", lambda cfg: "busy")
    assert tick(env) is None
    assert S.check_next(env.cfg) is None                    # busy by the time it would start
    assert S.load(env.cfg)["idle"]["since"] is None


def test_at_most_one_thread_a_minute(env):
    env.answers(answer(), answer())
    make_idle(env.cfg)
    thread = S.on_tick(env.cfg, POOL)
    waits.join(thread)
    assert S.on_tick(env.cfg, POOL) is None


@pytest.mark.parametrize("off", [{"daily_usd": 0}, {"daily_usd": 0.4}, {"model": ""}])
def test_no_check_past_the_daily_limit_or_with_a_bad_setting(env, off):
    env.cfg["agentic"]["suggest"].update(off)
    make_idle(env.cfg)
    assert tick(env) is None and S.load(env.cfg)["checks"] == {}


def test_failed_check_is_not_retried_that_day(env):
    env.answers(answer(timed_out=True, cost_usd=None), answer(evidence=""))
    make_idle(env.cfg)
    assert tick(env) and tick(env)
    doc = S.load(env.cfg)
    today = now().date().isoformat()
    assert doc["checks"] == {env.first: {"failed": today}, "SPEC-0001": {"failed": today}}
    assert doc["spend"]["usd"] == pytest.approx(0.5 + 0.1)  # an unknown cost counts as call_usd
    tick(env)                                               # nothing left to try today
    assert S.load(env.cfg)["spend"] == doc["spend"]
    assert json.loads(nw("queue", "suggest", "--json"))["counts"]["unchecked"] == 2


def test_tick_survives_errors_and_queue_tick_calls_it(env, monkeypatch):
    make_idle(env.cfg)
    monkeypatch.setattr(S, "candidates", lambda *a: 1 / 0)
    assert tick(env)
    monkeypatch.setattr(S, "busy_why", lambda cfg: 1 / 0)
    assert S.on_tick(env.cfg, POOL) is None
    assert S.on_tick(env.cfg, POOL) is None                 # journaled once
    log = next(env.tmp.rglob("runner.jsonl")).read_text()
    assert log.count('"suggest_failed"') == 2
    assert [p for line in log.splitlines() for p in SCH.runner_problems(json.loads(line))] == []
    seen = []
    monkeypatch.setattr(S, "on_tick", lambda cfg, pool: seen.append(cfg))
    Q.tick(env.cfg)
    assert seen == [env.cfg]


@pytest.mark.parametrize("sourced", [True, False])
def test_close_entry_and_its_command(env, sourced):
    spec(env.repo, "0002", status="done")
    source = idea(env.cfg, "spec source", state="SPECCED") if sourced else None
    spec(env.repo, "0003", extra=f"source_idea: {source}\n" if sourced else "size: xs\n")
    built = answer("already_built", built_by=["SPEC-0002"])
    unclear = answer("unclear")
    S.hide(env.cfg, env.first, by="human")
    S.hide(env.cfg, "SPEC-0001", by="human")
    env.answers(built, unclear)
    make_idle(env.cfg)
    tick(env)
    (entry,) = json.loads(nw("queue", "suggest", "--json"))["suggestions"]
    assert (entry["key"], entry["action"]) == ("SPEC-0003", "close")
    assert "SPEC-0003 by hand (done, superseded or rejected)" in entry["note"]
    if not sourced:
        assert entry["command"] is None
        return
    assert entry["command"] == f'nw idea close {source} --as drop --reason "already built: SPEC-0002"'
    nw(*shlex.split(entry["command"])[1:])
    assert json.loads(nw("queue", "suggest", "--json"))["suggestions"] == []


def test_hide_commands_and_refusal_inside_an_agent_run(env, monkeypatch):
    env.answers(answer(), answer())
    make_idle(env.cfg)
    tick(env)

    def listed():
        return [e["key"] for e in json.loads(nw("queue", "suggest", "--json"))["suggestions"]]

    assert listed() == [env.first]
    assert "until " in nw("queue", "suggest", "hide", env.first)
    assert listed() == []
    nw("queue", "suggest", "unhide", env.first)
    assert listed() == [env.first]
    assert "until its text changes" in nw("queue", "suggest", "hide", env.first, "--never")
    nw("queue", "suggest", "hide", "IDEA-999", code=1)
    assert "is not hidden" in nw("queue", "suggest", "unhide", "SPEC-0001", code=1)
    monkeypatch.setenv("NW_PERSONA_RUN", "1")
    before = S.load(env.cfg)["hidden"]
    for args in (("hide", "SPEC-0001"), ("unhide", env.first)):
        assert "refused inside an agent run" in nw("queue", "suggest", *args, code=1)
    assert S.load(env.cfg)["hidden"] == before


def test_unreadable_store_and_unresolvable_project_are_named(env):
    env.cfg["agentic"]["suggest"]["projects"]["ghost"] = "on"
    idea(env.cfg, "no repo", project="ghost")
    S.store_path(env.cfg).write_text("{nope")
    problems = json.loads(nw("queue", "suggest", "--json"))["problems"]
    assert any("queue_suggestions.json" in p for p in problems)
    assert any(p.startswith("ghost: no resolvable repository") for p in problems)


def test_stale_entry_leaves_the_list(env):
    env.answers(answer(files=["gates/test.sh"]))
    make_idle(env.cfg)
    tick(env)
    assert len(json.loads(nw("queue", "suggest", "--json"))["suggestions"]) == 1
    (env.repo / "gates" / "test.sh").write_text("true\n")
    _git(env.repo, "commit", "-q", "-am", "change a cited file")
    out = json.loads(nw("queue", "suggest", "--json"))
    assert out["suggestions"] == [] and out["counts"]["unchecked"] == 2


def test_check_without_a_call_reserves_nothing(env, monkeypatch):
    settings = S.settings_for(env.cfg)[0]
    base = C.base_for(env.cfg, PROJECT)
    cand = next(c for c in S.candidates(env.cfg, settings, now()) if c["key"] == env.first)
    got = S.check(env.cfg, {**settings, "daily_usd": 0.1}, "fake", cand, base)
    assert got["status"] == "limit" and S.load(env.cfg)["checks"] == {}

    def broken(cfg, base):
        raise OSError("no room")

    monkeypatch.setattr(C, "checkout", broken)
    got = S.check(env.cfg, settings, "fake", cand, base)
    assert (got["status"], got["error"]) == ("failed", "OSError: no room")
    doc = S.load(env.cfg)
    assert doc["spend"]["usd"] == 0 and list(doc["checks"][env.first]) == ["failed"]


def test_switched_off_project_is_named(env):
    env.cfg["agentic"]["suggest"]["projects"][PROJECT] = "off"
    out = json.loads(nw("queue", "suggest", "--project", PROJECT, "--json"))
    assert out["suggestions"] == [] and out["counts"]["unchecked"] == 0
    assert out["problems"] == [f"{PROJECT} is not suggested for: switched off in "
                               "agentic.suggest.projects"]


def test_key_completion_reads_only(env):
    env.answers(answer())
    make_idle(env.cfg)
    tick(env)
    ctx = SimpleNamespace(obj=env.cfg, parent=None)

    def offered(completer, incomplete=""):
        return [item.value for item in completer(ctx, None, incomplete)]

    group = cli.commands["queue"].commands["suggest"]
    for name, completer in (("hide", C_.complete_suggestion),
                            ("unhide", C_.complete_hidden_suggestion)):
        assert group.commands[name].params[0]._custom_shell_complete is completer
    before = snapshot(env.tmp)
    assert offered(C_.complete_suggestion) == [env.first]
    assert offered(C_.complete_suggestion, "nope") == []
    assert offered(C_.complete_hidden_suggestion) == []
    assert snapshot(env.tmp) == before
    S.hide(env.cfg, env.first, by="human")
    assert offered(C_.complete_suggestion) == []
    assert offered(C_.complete_hidden_suggestion) == [env.first]
    S.store_path(env.cfg).write_text("{nope")
    assert offered(C_.complete_hidden_suggestion) == []


def test_tick_launches_the_check_in_the_checkout_with_the_settings(env, monkeypatch):
    env.cfg["agentic"]["suggest"].update(call_usd=0.3, model="opus")
    env.answers(answer())
    make_idle(env.cfg)
    launched = []
    real = R.FakeRunner.run

    def capture(self, req, **kw):
        launched.append(req)
        return real(self, req, **kw)

    monkeypatch.setattr(R.FakeRunner, "run", capture)
    tick(env)
    (req,) = launched
    assert req.cwd == env.tmp / "data" / "suggest_runs" / "checkout" / PROJECT != env.repo
    assert (req.max_budget_usd, req.model, req.timeout_s, req.read_only, req.tools) == (
        0.3, "opus", 600, True, ("Read", "Grep", "Glob"))


def test_cached_entries_are_listed_while_busy(env, monkeypatch):
    env.answers(answer())
    make_idle(env.cfg)
    tick(env)
    monkeypatch.setattr(S, "busy_why", lambda cfg: "no campaign slot is free")
    out = json.loads(nw("queue", "suggest", "--json"))
    assert (out["idle"]["idle"], out["idle"]["why"]) == (False, "no campaign slot is free")
    assert [e["key"] for e in out["suggestions"]] == [env.first]
    text = nw("queue", "suggest")
    assert "not idle: no campaign slot is free" in text and env.first in text
