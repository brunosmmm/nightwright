"""SPEC-0829: the runner tick's check and `nw queue suggest` on a real repository with a fake
runner; SPEC-0840: the check of a clean-up group and `nw queue suggest cleanup`."""
import datetime as dt
import json
import os
import shlex
import threading
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from nightwright import completion as C_
from nightwright import explore as EX
from nightwright import idea_origin as IO
from nightwright import org_write as OW
from nightwright.agentic import cli_suggest as CS
from nightwright.agentic import metered as M
from nightwright.agentic import queue as Q
from nightwright.agentic import runner as R
from nightwright.agentic import schemas as SCH
from nightwright.agentic import suggest as S
from nightwright.agentic import suggest_check as C
from nightwright.agentic import suggest_cleanup as CL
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
    assert out["counts"] == {"unchecked": 0, "unclear": 1, "too_few": 0, "hidden": 0}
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


def test_a_thread_that_cannot_start_frees_the_lock_while_a_duplicate_of_it_is_open(
        env, monkeypatch):
    make_idle(env.cfg)
    dups, acquire = [], M.acquire

    def duplicating(cfg, name, wait=True):
        fd = acquire(cfg, name, wait)
        if fd is not None and name == S.CALL_LOCK:       # as a forked child has until its exec
            dups.append(os.dup(fd))
        return fd

    def unstartable(*a, **kw):
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(M, "acquire", duplicating)
    monkeypatch.setattr(S.threading, "Thread", unstartable)
    try:
        assert S.on_tick(env.cfg, POOL) is None
        assert len(dups) == 1
        with M.flock(env.cfg, S.CALL_LOCK, wait=False) as held:
            assert held
    finally:
        for fd in dups:
            os.close(fd)


@pytest.mark.parametrize("off", [{"daily_usd": 0}, {"daily_usd": 0.4}, {"model": ""}])
def test_no_check_past_the_daily_limit_or_with_a_bad_setting(env, off):
    env.cfg["agentic"]["suggest"].update(off)
    make_idle(env.cfg)
    assert tick(env) is None and S.load(env.cfg)["checks"] == {}


def test_failed_check_is_not_retried_that_day(env):
    env.cfg["agentic"]["idea_care"] = {"daily_sorts": 0}    # SPEC-0896: no sort runs after it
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
    if source:                                      # created before the spec that names it
        OW.set_property(env.cfg, OW.resolve_selector(env.cfg, source), "CREATED",
                        "[2026-10-01 Thu]")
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


# ---- clean-ups of review leftovers (SPEC-0840) ------------------------------------------------

LINE = "- [ ] nwfu:{n:012x} major tests/x: gap {n} (files: gates/test.sh)"


@pytest.fixture
def group(env):
    """Four review follow-up ideas on one file; the other candidates are hidden."""
    ids = [idea(env.cfg, f"nwfug:c{n} [SPEC-0001] review follow-ups (1 finding)",
                summary=LINE.format(n=n), origin=IO.review_leftover(f"c{n}"))
           for n in range(1, 5)]
    S.hide(env.cfg, env.first, by="human")
    S.hide(env.cfg, "SPEC-0001", by="human")
    env.ids = ids
    env.head = _git(env.repo, "rev-parse", "HEAD")
    return env


def group_answer(env, *verdicts):
    rows = [{"id": iid, "verdict": verdict, "evidence": f"evidence {n}", "files": [],
             "built_by": [env.head] if verdict == "already_built" else []}
            for n, (iid, verdict) in enumerate(zip(env.ids, verdicts), 1)]
    return {"persona": "backlog-checker", "cost_usd": 0.1,
            "verdict": {"members": rows, "size": "s"}}


def checked(env, *verdicts, then=()):
    """The group checked with `verdicts`; its key. `then` answers the later calls."""
    env.answers(group_answer(env, *verdicts), *then)
    make_idle(env.cfg)
    assert tick(env)
    (key,) = S.load(env.cfg)["checks"]
    return key


MIXED = ("still_wanted", "partly_built", "already_built", "unclear")


def listing():
    return json.loads(nw("queue", "suggest", "--json"))


def ideas_file(env):
    return open(env.cfg["org_ideas_file"], encoding="utf-8").read()


def task_of(env, iid):
    return EX.resolve_selector(env.cfg, iid)


def test_group_is_checked_in_one_call_and_listed(group, monkeypatch):
    launched = []
    real = R.FakeRunner.run

    def capture(self, req, **kw):
        launched.append(req)
        return real(self, req, **kw)

    monkeypatch.setattr(R.FakeRunner, "run", capture)
    key = checked(group, *MIXED)
    (req,) = launched
    assert all(iid in req.prompt for iid in group.ids) and req.json_schema["required"] == [
        "members", "size"]
    assert (req.persona, req.max_budget_usd, req.read_only, req.tools) == (
        "backlog-checker", 0.5, True, ("Read", "Grep", "Glob"))
    assert S.load(group.cfg)["spend"]["usd"] == pytest.approx(0.1)
    log = next(group.tmp.rglob("runner.jsonl")).read_text()
    assert [p for ln in log.splitlines() for p in SCH.runner_problems(json.loads(ln))] == []

    out = listing()
    (entry,) = out["suggestions"]
    assert (entry["key"], entry["action"], entry["verdict"], entry["path"]) == (
        key, "cleanup", "partly_built", "gates/test.sh")
    assert entry["title"] == "Clean up review leftovers in gates/test.sh (4 ideas)"
    assert [(m["id"], m["verdict"]) for m in entry["members"]] == list(zip(group.ids, MIXED))
    assert entry["members"][2] == {"id": group.ids[2], "verdict": "already_built",
                                   "evidence": "evidence 3", "built_by": [group.head]}
    assert entry["evidence"] == "1 still_wanted, 1 already_built, 1 partly_built, 1 unclear"
    assert entry["command"] == f"nw queue suggest cleanup {key}"
    assert out["counts"] == {"unchecked": 0, "unclear": 0, "too_few": 0, "hidden": 2}
    text = nw("queue", "suggest")
    for n, (iid, verdict) in enumerate(zip(group.ids, MIXED), 1):
        assert f"    {iid}  {verdict}: evidence {n}\n" in text


def test_cleanup_files_one_chore_and_closes_members(group, monkeypatch):
    # a ticked line and a line of prose on the first member
    EX.set_summary(group.cfg, group.ids[0],
                   LINE.format(n=1) + "\n- [x] nwfu:00000000000f done already\nA note.")
    key = checked(group, *MIXED)
    monkeypatch.setattr(R, "select_runner", lambda *a, **kw: pytest.fail("a model call"))
    still, partly, built, unclear = group.ids
    out = nw("queue", "suggest", "cleanup", key)

    new = out.split()[1].rstrip(":")
    task = task_of(group, new)
    assert task.heading == "Clean up review leftovers in gates/test.sh (2 ideas)"
    assert (task.state, task.properties["KIND"], task.properties["EPIC"]) == (
        "IDEA", "chore", "none")
    assert new not in group.ids
    summary = EX.idea_summary_text(group.cfg, task)
    for shown in (still, partly, "Verdict: still_wanted — evidence 1",
                  "Verdict: partly_built — evidence 2", "nwfug:c2 [SPEC-0001] review follow-ups",
                  LINE.format(n=1), LINE.format(n=2), "A note."):
        assert shown in summary
    assert "done already" not in summary and built not in summary and unclear not in summary
    assert LINE.format(n=3) not in summary

    for iid in (still, partly):
        closed = task_of(group, iid)
        assert (closed.state, closed.properties["FOLDED_INTO"]) == ("DROPPED", new)
        assert f"closed {iid} (folded into {new})" in out
    closed = task_of(group, built)
    assert (closed.state, closed.properties["CLOSE_REASON"]) == (
        "DROPPED", f"already built: {group.head}")
    assert "FOLDED_INTO" not in closed.properties
    assert f"closed {built} (already built: {group.head})" in out
    assert task_of(group, unclear).state == "IDEA" and unclear not in out
    assert Q.store.list_campaigns(group.cfg, include_terminal=True) == []
    assert "is not a clean-up candidate" in nw("queue", "suggest", "cleanup", key, code=1)


def refused(env, key, why):
    before = ideas_file(env)
    out = nw("queue", "suggest", "cleanup", key, code=1)
    assert why in out
    assert ideas_file(env) == before


def test_cleanup_refusals_change_nothing(group, monkeypatch):
    refused(group, "cleanup-0000000000", "is not a clean-up candidate")
    refused(group, group.first, "is not a clean-up candidate")
    env = group
    key = CL.key_for(PROJECT, "gates/test.sh")
    refused(env, key, "has no fresh check")                 # never checked
    assert checked(env, *MIXED) == key

    monkeypatch.setenv("NW_PERSONA_RUN", "1")
    refused(env, key, "hiding or cleaning up a suggestion is a person's choice")
    monkeypatch.delenv("NW_PERSONA_RUN")

    real = OW.add_idea

    def broken(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(OW, "add_idea", broken)
    refused(env, key, "was not filed, nothing changed: disk full")
    monkeypatch.setattr(OW, "add_idea", real)

    (env.repo / "gates" / "test.sh").write_text("true\n")
    _git(env.repo, "commit", "-q", "-am", "change a named file")
    refused(env, key, "has no fresh check")                 # stale


def test_cleanup_without_a_repository_or_a_readable_store_is_refused(group, monkeypatch):
    key = checked(group, *MIXED)

    def gone(cfg, project):
        raise ValueError("no base branch")

    with monkeypatch.context() as patch:
        patch.setattr(C, "base_for", gone)
        refused(group, key, "has no fresh check: Meta-Tools: no resolvable repository")
    S.store_path(group.cfg).write_text("{nope")
    refused(group, key, "work suggestion store unreadable")


def test_cleanup_waits_for_its_lock(group):
    key = checked(group, *MIXED)
    before = ideas_file(group)
    done = []
    thread = threading.Thread(target=lambda: done.append(CS.file_cleanup(group.cfg, key)),
                              daemon=True)
    with M.flock(group.cfg, CS.CLEANUP_LOCK):
        thread.start()
        thread.join(0.5)
        assert thread.is_alive() and ideas_file(group) == before
    waits.join(thread)
    assert done[0]["left"] == [] and len(done[0]["closed"]) == 3


def test_too_few_group_is_counted_not_listed_and_refused(group):
    key = checked(group, "still_wanted", "already_built", "unclear", "unclear")
    out = listing()
    assert out["suggestions"] == []
    assert out["counts"] == {"unchecked": 0, "unclear": 0, "too_few": 1, "hidden": 2}
    assert "1 clean-ups with too few left" in nw("queue", "suggest")
    refused(group, key, "fewer than two of its members")


def test_summary_that_cannot_be_written_closes_nothing(group, monkeypatch):
    key = checked(group, *MIXED)

    def broken(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(EX, "set_summary", broken)
    out = nw("queue", "suggest", "cleanup", key, code=1)
    new = out.split("filed ")[1].split()[0]
    assert f"nw idea close {new} --as drop" in out and "no member was closed" in out
    assert task_of(group, new).heading.startswith("Clean up review leftovers")
    assert [task_of(group, iid).state for iid in group.ids] == ["IDEA"] * 4


def test_failed_close_is_reported_with_the_command_that_finishes_it(group, monkeypatch):
    key = checked(group, *MIXED)
    still, partly, built, _ = group.ids
    real = EX.close_idea

    def flaky(cfg, selector, *a, **kw):
        if selector in (still, built):
            raise ValueError("file changed")
        return real(cfg, selector, *a, **kw)

    monkeypatch.setattr(EX, "close_idea", flaky)
    out = nw("queue", "suggest", "cleanup", key, code=1)
    new = out.split()[1].rstrip(":")
    assert f"closed {partly} (folded into {new})" in out
    commands = [ln.split("finish with: ")[1] for ln in out.splitlines() if "finish with: " in ln]
    assert commands == [
        f"nw idea close {still} --as drop --folded-into {new}",
        f"nw idea close {built} --as drop --reason 'already built: {group.head}'"]
    assert task_of(group, partly).state == "DROPPED"
    monkeypatch.setattr(EX, "close_idea", real)
    for command in commands:
        nw(*shlex.split(command)[1:])
    assert task_of(group, still).properties["FOLDED_INTO"] == new
    assert task_of(group, built).properties["CLOSE_REASON"] == f"already built: {group.head}"


def test_hidden_clean_up_can_still_be_filed(group):
    key = checked(group, *MIXED)
    nw("queue", "suggest", "hide", key)
    assert listing()["suggestions"] == []
    assert listing()["counts"]["hidden"] == 3
    nw("queue", "suggest", "unhide", key)
    assert [e["key"] for e in listing()["suggestions"]] == [key]
    nw("queue", "suggest", "hide", key, "--never")
    assert "filed IDEA-" in nw("queue", "suggest", "cleanup", key)


def test_cleanup_key_completion(group):
    env = group
    key = checked(env, *MIXED, then=[answer()])
    nw("queue", "suggest", "unhide", env.first)
    S.check_next(env.cfg)                                   # the first idea is listed too
    assert len(listing()["suggestions"]) == 2
    ctx = SimpleNamespace(obj=env.cfg, parent=None)
    command = cli.commands["queue"].commands["suggest"].commands["cleanup"]
    assert command.params[0]._custom_shell_complete is C_.complete_cleanup_suggestion
    before = snapshot(env.tmp)
    assert [i.value for i in C_.complete_cleanup_suggestion(ctx, None, "")] == [key]
    assert key in [i.value for i in C_.complete_suggestion(ctx, None, "")]
    assert C_.complete_cleanup_suggestion(ctx, None, "nope") == []
    assert snapshot(env.tmp) == before
