"""SPEC-0742: repeated test failures and doubled stage times file bugs. Ledgers, states and red
records are written by hand over the SPEC-0176 harness (temp repo + temp org); `now` is injected."""
import datetime as dt
import itertools
import json
import os
import shutil

import pytest

from nightwright import explore as EX
from nightwright import org_write as OW
from nightwright.agentic import flow as FL
from nightwright.agentic import queue as Q
from nightwright.agentic import redmain as RM
from nightwright.agentic import repeats as R
from nightwright.agentic import store as S

from test_agentic_e2e import make_cfg, make_repo, script

pytestmark = pytest.mark.fast

P = "Meta-Tools"
NOW = dt.datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
T = "tests/test_a.py::test_one"
_seq = itertools.count()


@pytest.fixture
def env(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    started(cfg)
    return cfg, repo


def started(cfg):
    """A state whose first pass was long ago, so every failure of a test counts (SPEC-0748)."""
    R.path(cfg).parent.mkdir(parents=True, exist_ok=True)
    R.path(cfg).write_text(json.dumps({**R._fresh(), "since": ago(days=30).isoformat()}))


def ago(**delta):
    return NOW - dt.timedelta(**delta)


def later(**delta):
    return NOW + dt.timedelta(**delta)


def ledger(cfg, events, *, cid=None, project=P, state="MERGED"):
    """A campaign written by hand; events are appended when `cid` exists."""
    cid = cid or f"C-{next(_seq):04d}"
    d = S.campaign_dir(cfg, cid)
    d.mkdir(parents=True, exist_ok=True)
    (d / "state.json").write_text(json.dumps({
        "schema": "nw.campaign.v1", "id": cid, "state": state, "project": project,
        "created_at": ago(days=20).isoformat(), "repo": {"root": cfg["nw_checkout"]}}))
    with open(d / "ledger.jsonl", "a", encoding="utf-8") as f:
        f.writelines(json.dumps(e) + "\n" for e in events)
    return cid


def gate(at, failing=(), *, flaky=(), seq=1, **extra):
    result = {"name": "test", "ok": not failing, "log": f"gates/{seq:03d}-test.log",
              "summary": {"failing": list(failing)}, **extra}
    if flaky:
        result["flaky"] = list(flaky)
    return {"type": "gate", "ts": at.isoformat(), "gate_seq": seq, "results": [result]}


def fail(cfg, at, *tests, **kw):
    return ledger(cfg, [gate(at, tests)], **kw)


def two_failures(cfg, *tests, **kw):
    return [fail(cfg, ago(days=2), *tests, **kw), fail(cfg, ago(days=1), *tests, **kw)]


def visit(at, seconds):
    return [{"type": "transition", "ts": at.isoformat(), "to": "GATING"},
            {"type": "gate", "ts": at.isoformat(), "duration_s": seconds, "results": []},
            {"type": "transition", "ts": at.isoformat(), "to": "REVIEWING"}]


def stage(cfg, before, after, *, n_before=5, n_after=5):
    for _ in range(n_before):
        ledger(cfg, visit(ago(days=10), before))
    return [ledger(cfg, visit(ago(days=2), after + i)) for i in range(n_after)]


def ideas(cfg):
    return [t for t in Q._ideas(cfg) if R.PREFIX in t.heading]


def summary(cfg, task):
    return EX.read_idea_enrichment(cfg, task)["summary"]


def campaigns(cfg):
    return [s for s in S.list_campaigns(cfg) if s.get("state") == "QUEUED"]


def close(cfg, idea_id):
    path = cfg["org_ideas_file"]
    with open(path, encoding="utf-8") as f:
        lines = f.read().split("\n")
    at = next(i for i, ln in enumerate(lines) if ln.strip() == f":ID: {idea_id}")
    head = next(i for i in range(at, -1, -1) if lines[i].startswith("* "))
    lines[head] = lines[head].replace("* IDEA ", "* DROPPED ")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def state_doc(cfg):
    return json.loads(R.path(cfg).read_text(encoding="utf-8"))


# ---- failing tests -------------------------------------------------------------------------------

def test_two_campaigns_file_one_queued_bug_with_evidence(env):
    cfg, _ = env
    a = ledger(cfg, [gate(ago(days=3), [T])])
    ledger(cfg, [gate(ago(days=2), [T], seq=2)], cid=a)          # the latest one is the evidence
    b = ledger(cfg, [gate(ago(days=1), flaky=[T], seq=4)])
    R.tick(cfg, now=NOW)
    [idea] = ideas(cfg)
    assert idea.heading.startswith(f"Test fails across campaigns: {T} nwrep:")
    assert "(+" not in idea.heading
    assert idea.properties["KIND"] == "bug" and idea.properties["PROJECT"] == P
    text = summary(cfg, idea)
    assert f"- test: {T}" in text
    assert (f"- {a}: {ago(days=2).isoformat()}, gate 2, failed, log "
            f"{S.campaign_dir(cfg, a) / 'gates/002-test.log'}") in text
    assert (f"- {b}: {ago(days=1).isoformat()}, gate 4, flaky, log "
            f"{S.campaign_dir(cfg, b) / 'gates/004-test.log'}") in text
    [queued] = campaigns(cfg)
    assert queued["priority"] == Q.PRIORITY_DEFAULT and queued["project"] == P
    assert queued["idea"]["id"] == idea.properties["ID"]


def test_ids_keep_their_markup_characters(env):
    cfg, _ = env
    test = "tests/test_a.py::test__x__[**a**-`q`]"
    two_failures(cfg, test)
    R.tick(cfg, now=NOW)
    assert f"- test: {test}" in summary(cfg, ideas(cfg)[0])


def test_attempt_ids_count(env):
    cfg, _ = env
    for day in (1, 2):
        ledger(cfg, [gate(ago(days=day), attempts=[{"failing": [T]}])])
    R.tick(cfg, now=NOW)
    assert len(ideas(cfg)) == 1


@pytest.mark.parametrize("case", ["same_campaign", "too_far_apart", "two_projects",
                                  "interrupted", "infra_error", "infra", "broken_tree"])
def test_cases_that_file_nothing(env, case):
    cfg, _ = env
    if case == "same_campaign":
        ledger(cfg, [gate(ago(days=2), [T]), gate(ago(days=1), [T])])
    elif case == "too_far_apart":
        fail(cfg, ago(days=9), T)
        fail(cfg, ago(days=1), T)
    elif case == "two_projects":
        fail(cfg, ago(days=2), T)
        fail(cfg, ago(days=1), T, project="Other")
    else:
        fail(cfg, ago(days=2), T)
        if case == "broken_tree":
            fail(cfg, ago(days=1), T, *[f"t.py::t{i}" for i in range(20)])
        else:
            extra = {"interrupted": True} if case == "interrupted" else {case: "host"}
            ledger(cfg, [gate(ago(days=1), [T], **extra)])
    R.tick(cfg, now=NOW)
    assert ideas(cfg) == []


def test_one_file_same_campaigns_is_one_idea(env):
    cfg, _ = env
    tests = [f"tests/test_a.py::test_{n}" for n in ("b", "a", "c")]
    two_failures(cfg, *tests)
    R.tick(cfg, now=NOW)
    [idea] = ideas(cfg)
    assert f"{sorted(tests)[0]} (+2 more) {R.marker(P, 'test', sorted(tests)[0])}" in idea.heading
    assert all(f"- test: {t}" in summary(cfg, idea) for t in tests)
    R.tick(cfg, now=later(minutes=16))
    assert len(ideas(cfg)) == 1


def test_same_file_with_other_campaigns_is_another_idea(env):
    cfg, _ = env
    two_failures(cfg, "tests/test_a.py::test_a")
    two_failures(cfg, "tests/test_a.py::test_b")
    R.tick(cfg, now=NOW)
    assert len(ideas(cfg)) == 2


@pytest.mark.parametrize("bad", ["ledger", "state", "no_project"])
def test_a_bad_campaign_does_not_stop_the_pass(env, bad):
    cfg, _ = env
    if bad == "no_project":                          # two, so they would qualify if counted
        two_failures(cfg, "tests/test_z.py::t", project=None)
    else:
        cid = fail(cfg, ago(days=1), T, cid="A-bad")             # sorts before the good ones
        name = "ledger.jsonl" if bad == "ledger" else "state.json"
        (S.campaign_dir(cfg, cid) / name).write_bytes(b"\xff{not json\n")
    two_failures(cfg, T)
    R.tick(cfg, now=NOW)
    [idea] = ideas(cfg)
    assert f"- test: {T}" in summary(cfg, idea) and idea.properties["PROJECT"] == P
    assert "A-bad" not in summary(cfg, idea)


def test_a_ledger_not_written_for_14_days_is_not_read(env):
    cfg, _ = env
    fail(cfg, ago(days=2), T)
    cid = fail(cfg, ago(days=1), T)
    old = ago(days=15).timestamp()
    os.utime(S.campaign_dir(cfg, cid) / "ledger.jsonl", (old, old))
    R.tick(cfg, now=NOW)
    assert ideas(cfg) == []


@pytest.mark.parametrize("first_drops_out", [False, True])
def test_lost_state_does_not_double_file(env, first_drops_out):
    cfg, _ = env
    first, second = "tests/test_a.py::test_a", "tests/test_a.py::test_b"
    two_failures(cfg, first, second)
    R.tick(cfg, now=NOW)
    started(cfg)
    if first_drops_out:                              # only the second still qualifies
        real = R._test_failures
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(R, "_test_failures",
                       lambda *a: {t: v for t, v in real(*a).items() if t != first})
            R.tick(cfg, now=later(minutes=16))
    else:
        R.tick(cfg, now=later(minutes=16))
    assert len(ideas(cfg)) == 1 and len(campaigns(cfg)) == 1
    assert len(state_doc(cfg)["filed"]) == 1          # still counted against the day


def test_failures_before_the_first_pass_do_not_count(env):
    cfg, _ = env
    R.path(cfg).unlink()
    a, b = two_failures(cfg, T)
    R.tick(cfg, now=NOW)
    assert not ideas(cfg) and state_doc(cfg)["since"] == NOW.isoformat()
    ledger(cfg, [gate(later(minutes=5), [T])], cid=a)
    R.tick(cfg, now=later(minutes=20))
    assert not ideas(cfg)                                    # one campaign since then
    ledger(cfg, [gate(later(minutes=30), [T])], cid=b)
    R.tick(cfg, now=later(minutes=40))
    assert len(ideas(cfg)) == 1


@pytest.mark.parametrize("flaked, filed", [(False, 0), (True, 1)])
def test_a_failure_the_campaign_fixed_itself_does_not_count(env, flaked, filed):
    cfg, _ = env
    for cid in (fail(cfg, ago(days=2), T), fail(cfg, ago(days=1), T)):
        if flaked:
            ledger(cfg, [gate(ago(hours=20), flaky=[T])], cid=cid)
        ledger(cfg, [gate(ago(hours=2))], cid=cid)           # the same gate, green
    R.tick(cfg, now=NOW)
    assert len(ideas(cfg)) == filed


def test_after_close_only_new_failures_file_again(env):
    cfg, _ = env
    two_failures(cfg, T)
    R.tick(cfg, now=NOW)
    first = ideas(cfg)[0].properties["ID"]
    close(cfg, first)
    R.tick(cfg, now=later(minutes=16))
    assert len(ideas(cfg)) == 1
    fail(cfg, later(minutes=20), T)
    R.tick(cfg, now=later(minutes=32))
    assert len(ideas(cfg)) == 1                       # one campaign after the cutoff
    fail(cfg, later(minutes=40), T)
    R.tick(cfg, now=later(minutes=48))
    assert len(ideas(cfg)) == 2


def test_red_episode(env):
    cfg, _ = env
    two_failures(cfg, T)
    red = {**RM._blank(), "episode": 1, "open": True, "failing": [T], "failing_last": [T]}
    RM._save(cfg, P, red)
    R.tick(cfg, now=NOW)
    assert ideas(cfg) == []
    # closed and replaced before any pass saw it closed
    RM._save(cfg, P, {**RM._blank(), "episode": 2, "open": True, "failing": ["x.py::y"]})
    R.tick(cfg, now=later(minutes=16))
    assert ideas(cfg) == []
    fail(cfg, later(minutes=20), T)
    R.tick(cfg, now=later(minutes=32))
    assert ideas(cfg) == []
    fail(cfg, later(minutes=40), T)
    R.tick(cfg, now=later(minutes=48))
    assert len(ideas(cfg)) == 1


def test_red_episode_holds_back_failing_last(env):
    cfg, _ = env
    two_failures(cfg, T)
    RM._save(cfg, P, {**RM._blank(), "episode": 1, "open": True, "failing": [],
                      "failing_last": [T]})
    R.tick(cfg, now=NOW)
    assert ideas(cfg) == []


@pytest.mark.parametrize("seen_open", [True, False])
def test_red_episode_cuts_at_closed_at(env, seen_open):
    cfg, _ = env
    two_failures(cfg, T)
    red = {**RM._blank(), "episode": 1, "open": True, "failing": [T]}
    if seen_open:
        RM._save(cfg, P, red)
        R.tick(cfg, now=ago(minutes=30))
    RM._save(cfg, P, {**red, "open": False, "closed_at": ago(hours=36).isoformat()})
    R.tick(cfg, now=NOW)
    assert ideas(cfg) == []                           # one campaign after closed_at
    fail(cfg, ago(hours=1), T)
    R.tick(cfg, now=later(minutes=16))
    assert len(ideas(cfg)) == 1


# ---- stages --------------------------------------------------------------------------------------

def test_doubled_stage(env):
    cfg, _ = env
    cids = stage(cfg, 100, 200, n_after=12)
    R.tick(cfg, now=NOW)
    [idea] = ideas(cfg)
    mark = R.marker(P, "stage", "gate_run")
    assert idea.heading == f"Stage gate_run doubled: 100s to 206s {mark}"
    text = summary(cfg, idea)
    day = lambda n: ago(days=n).date().isoformat()                          # noqa: E731
    assert f"current window {day(7)} to {day(0)}: median 206s, 12 samples" in text
    assert f"previous window {day(14)} to {day(7)}: median 100s, 5 samples" in text
    slowest = [ln for ln in text.splitlines() if ln.startswith("- C-")]
    assert slowest == [f"- {c}: {200 + i}s" for i, c in reversed(list(enumerate(cids)))][:10]
    assert len(campaigns(cfg)) == 1


@pytest.mark.parametrize("before,after,n_before,n_after", [
    (100, 300, 4, 5), (100, 300, 5, 4), (100, 190, 5, 5), (10, 60, 5, 5)])
def test_stage_that_files_nothing(env, before, after, n_before, n_after):
    cfg, _ = env
    stage(cfg, before, after, n_before=n_before, n_after=n_after)
    R.tick(cfg, now=NOW)
    assert ideas(cfg) == []


def test_one_looping_campaign_is_one_sample(env):
    cfg, _ = env
    stage(cfg, 100, 300, n_after=0)
    ledger(cfg, [e for _ in range(5) for e in visit(ago(days=2), 300)])
    R.tick(cfg, now=NOW)
    assert ideas(cfg) == []


def test_stage_after_close_needs_new_samples(env):
    cfg, _ = env
    stage(cfg, 100, 300)
    R.tick(cfg, now=NOW)
    close(cfg, ideas(cfg)[0].properties["ID"])
    R.tick(cfg, now=later(minutes=16))
    R.tick(cfg, now=later(minutes=32))
    assert len(ideas(cfg)) == 1
    for _ in range(5):
        ledger(cfg, visit(later(minutes=40), 300))
    R.tick(cfg, now=later(minutes=48))
    assert len(ideas(cfg)) == 2


def test_open_stage_bug_is_not_filed_again(env):
    cfg, _ = env
    stage(cfg, 100, 300)
    R.tick(cfg, now=NOW)
    R.tick(cfg, now=later(minutes=16))
    assert len(ideas(cfg)) == 1 and len(campaigns(cfg)) == 1
    R.path(cfg).unlink()
    R.tick(cfg, now=later(minutes=32))
    assert len(ideas(cfg)) == 1 and len(campaigns(cfg)) == 1


def test_node_samples_carry_end_times_and_durations_are_unchanged():
    events = [{"type": "run.end", "run_id": "r1", "ts": "end-1"}, *visit(NOW, 5)]
    runs = [{"run_id": "r1", "persona": "implementer", "duration_s": 7, "status": "ok"},
            {"run_id": "r2", "persona": "conformance_reviewer", "duration_s": 3,
             "started_at": "start-2"}]
    leaves = FL._persona_leaves(["conformance_reviewer"])
    assert FL.node_samples(events, runs, leaves) == {
        "implement": [("end-1", 7)], "reviewers": [("start-2", 3)],
        "gate_run": [(NOW.isoformat(), 5.0)]}
    assert FL.node_durations(events, runs, leaves) == {
        "implement": [7], "reviewers": [3], "gate_run": [5.0]}


# ---- limit, switch, queue, pacing ----------------------------------------------------------------

def test_daily_limit_and_order(env):
    cfg, _ = env
    names = [f"tests/test_{n}.py::t" for n in "abcde"]
    two_failures(cfg, names[0], names[1])               # two files, so two ideas
    fail(cfg, ago(days=2), names[2])
    fail(cfg, ago(hours=2), names[2])                   # the latest of the two-campaign ones
    two_failures(cfg, names[3])
    fail(cfg, ago(hours=1), names[3])                   # three campaigns: goes first
    fail(cfg, ago(days=3), names[4])
    fail(cfg, ago(days=4), names[4])                    # oldest latest failure: goes last
    stage(cfg, 100, 300)
    R.tick(cfg, now=NOW)
    filed = [t.heading.split()[4] for t in ideas(cfg)]
    assert filed == [names[3], names[2], names[0]]      # latest failure, then id
    close(cfg, ideas(cfg)[0].properties["ID"])
    R.tick(cfg, now=later(minutes=16))
    assert len(ideas(cfg)) == 3
    R.tick(cfg, now=later(days=1))
    headings = [t.heading for t in ideas(cfg)]
    assert len(headings) == 6
    assert names[1] in headings[3] and names[4] in headings[4]
    assert headings[5].startswith("Stage gate_run doubled")


def test_daily_limit_is_per_project(env):
    cfg, _ = env
    for name in "abc":
        two_failures(cfg, f"tests/test_{name}.py::t")
    R.tick(cfg, now=NOW)
    assert len(ideas(cfg)) == 3
    two_failures(cfg, "tests/test_d.py::t", project="Other")
    R.tick(cfg, now=later(minutes=16))
    assert [i.properties["PROJECT"] for i in ideas(cfg)] == [P, P, P, "Other"]


@pytest.mark.parametrize("orders,files", [
    ({"file_repeats": False}, 0), ({}, 1), ({"enabled": False}, 1)])
def test_switch(env, orders, files):
    cfg, _ = env
    cfg["agentic"]["orders"] = orders
    two_failures(cfg, T)
    R.tick(cfg, now=NOW)
    assert len(ideas(cfg)) == files


def test_queue_failure_is_retried(env, monkeypatch):
    cfg, _ = env
    two_failures(cfg, T)
    with monkeypatch.context() as mp:
        def refuse(*a, **k):
            raise ValueError("no")
        mp.setattr(Q, "plan_add_idea", refuse)
        R.tick(cfg, now=NOW)
    assert len(ideas(cfg)) == 1 and campaigns(cfg) == []
    R.tick(cfg, now=later(minutes=16))
    assert len(ideas(cfg)) == 1 and len(campaigns(cfg)) == 1
    R.tick(cfg, now=later(minutes=32))
    assert len(campaigns(cfg)) == 1


@pytest.mark.parametrize("known_by", ["idea_property", "campaign_store"])
def test_an_existing_campaign_is_not_queued_again(env, monkeypatch, known_by):
    """A crash between queuing and saving: the marker has no campaign, but one exists. Each
    case leaves one of the two places that know it; the campaign is terminal, so `plan_add_idea`
    itself would allow another."""
    cfg, _ = env
    two_failures(cfg, T)
    R.tick(cfg, now=NOW)
    [queued] = campaigns(cfg)
    cid = queued["id"]
    doc = state_doc(cfg)
    for m in doc["markers"].values():
        m["campaign"] = None
    R.path(cfg).write_text(json.dumps(doc))
    if known_by == "idea_property":
        shutil.rmtree(S.campaign_dir(cfg, cid))
    else:
        S.write_state(cfg, cid, {**S.read_state(cfg, cid), "state": "ABANDONED"})
        OW.clear_property(cfg, ideas(cfg)[0], "CAMPAIGN")
    planned = []
    monkeypatch.setattr(Q, "plan_add_idea", lambda *a, **k: planned.append(a))
    R.tick(cfg, now=later(minutes=16))
    assert planned == []
    assert [m["campaign"] for m in state_doc(cfg)["markers"].values()] == [cid]


def test_an_idea_that_gained_a_spec_is_not_queued(env, monkeypatch):
    cfg, _ = env
    two_failures(cfg, T)
    planned = []

    def refuse(*a, **k):
        planned.append(a)
        raise ValueError("no")

    monkeypatch.setattr(Q, "plan_add_idea", refuse)
    R.tick(cfg, now=NOW)
    OW.set_property(cfg, ideas(cfg)[0], "SPEC", "SPEC-0001")
    R.tick(cfg, now=later(minutes=16))
    assert len(planned) == 1 and len(ideas(cfg)) == 1 and campaigns(cfg) == []


def test_runs_at_most_every_15_minutes(env):
    cfg, _ = env
    R.tick(cfg, now=NOW)
    two_failures(cfg, T)
    R.tick(cfg, now=later(minutes=14))
    assert ideas(cfg) == []
    R.tick(cfg, now=later(minutes=15))
    assert len(ideas(cfg)) == 1


def test_unreadable_state_is_moved_aside(env):
    cfg, _ = env
    R.path(cfg).parent.mkdir(parents=True, exist_ok=True)
    R.path(cfg).write_text("{")
    for hours in (1, 2):
        fail(cfg, later(hours=hours), T)
    R.tick(cfg, now=NOW)
    R.tick(cfg, now=later(hours=3))
    assert len(ideas(cfg)) == 1
    assert list(R.path(cfg).parent.glob("repeats.json.bad-*"))


def test_runner_tick_calls_the_pass_and_survives_its_failure(env, monkeypatch):
    cfg, _ = env
    called = []

    def boom(cfg, now):
        called.append(1)
        raise RuntimeError("boom")

    monkeypatch.setattr(R, "_pass", boom)
    Q.tick(cfg)
    assert called
