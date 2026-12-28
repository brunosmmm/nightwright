"""SPEC-0742: repeated test failures and doubled stage times file bugs. Ledgers, states and red
records are written by hand over the SPEC-0176 harness (temp repo + temp org); `now` is injected."""
import datetime as dt
import itertools
import json
import os
import shutil
import subprocess
import sys
import threading

import pytest
import waits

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


def test_same_file_with_no_shared_campaign_is_another_idea(env):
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


# ---- one cause, one bug (SPEC-0826) --------------------------------------------------------------

SCOUT = "thread still running after 60s"
A, B, C_ = (f"tests/test_a.py::test_{n}" for n in "abc")


def section(test, *errors, phase="setup"):
    """A pytest section of `test` with one `E ` line per error."""
    name = test.split("::", 1)[1].replace("::", ".")
    title = name if phase == "call" else f"ERROR at {phase} of {name}"
    return "".join([f"_________ {title} _________\n", "    def x():\n",
                    *(f"E   {e}\n" for e in errors), "_ _ _ _ _ _\n", "t.py:1: Error\n"])


def write_log(cfg, cid, rel, text):
    path = S.campaign_dir(cfg, cid) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def failed(cfg, cid, at, errors, *, project=P):
    """One gate of campaign `cid` in which `errors` (`{test: error text or None}`) failed."""
    seq = next(_seq)
    ledger(cfg, [gate(at, list(errors), seq=seq)], cid=cid, project=project)
    write_log(cfg, cid, f"gates/{seq:03d}-test.log",
              "".join(section(t, e) for t, e in errors.items() if e is not None))


def both(cfg, errors, cids=("X-1", "X-2"), *, at=None, **kw):
    for cid, days in zip(cids, (2, 1)):
        failed(cfg, cid, at or ago(days=days), errors, **kw)


def listed_tests(cfg):
    """The `- test:` lines of each repeat bug."""
    return sorted(R._values(summary(cfg, i), "- test: ") for i in ideas(cfg))


def error_lines(cfg, idea):
    return R._values(summary(cfg, idea), "- error: ")


SETS = {
    "2007": "1736 1795 1833 1852 1853 1879 1887 1894 1908 1930 1943 1967 1984",
    "2008": "1736 1795 1833 1852 1853 1879 1887 1894 1908 1930 1936 1943 1984",
    "2009": "1736 1846 1852 1879 1887 1894 1895 1908 1930 1943 1967 2003",
}


@pytest.mark.parametrize("logs", [True, False])
def test_replay_of_one_cause_in_four_tests_is_one_bug(env, logs):
    cfg, _ = env
    sets = dict(zip(("a", "b", "c", "d"), ("2007", "2007", "2008", "2009")))
    tests = {f"tests/test_order_scout_integration.py::test_{n}": set(SETS[k].split())
             for n, k in sets.items()}
    for hours, number in enumerate(sorted(set().union(*tests.values())), 1):
        errors = {t: f"AssertionError: {SCOUT}" for t, have in tests.items() if number in have}
        if logs:
            failed(cfg, f"C-{number}", ago(hours=hours), errors)
        else:
            fail(cfg, ago(hours=hours), *errors, cid=f"C-{number}")
    R.tick(cfg, now=NOW)
    [idea] = ideas(cfg)
    assert listed_tests(cfg) == [sorted(tests)]
    assert error_lines(cfg, idea) == (
        ["AssertionError: thread still running after <n>s"] if logs else [])
    assert len(campaigns(cfg)) == 1


@pytest.mark.parametrize("first,second,bugs", [
    ("AssertionError: assert False", "KeyError: 'b'", 2),
    ("Boom: 3 of 10 at 0x7f1a in /tmp/pytest-1/x.py", "Boom: 4 of 7 at 0xbeef in /home/u/y", 1)])
def test_errors_decide_between_overlapping_tests(env, first, second, bugs):
    cfg, _ = env
    failed(cfg, "X-1", ago(days=3), {A: first})
    failed(cfg, "X-2", ago(days=2), {A: first, B: second})       # one campaign shared
    failed(cfg, "X-3", ago(days=1), {B: second})
    R.tick(cfg, now=NOW)
    assert len(ideas(cfg)) == bugs
    if bugs == 1:
        assert error_lines(cfg, ideas(cfg)[0]) == ["Boom: <n> of <n> at <addr> in <path>"]


def test_other_files_stay_separate(env):
    cfg, _ = env
    both(cfg, {"tests/test_a.py::t": "Boom", "tests/test_b.py::t": "Boom"})
    R.tick(cfg, now=NOW)
    assert listed_tests(cfg) == [["tests/test_a.py::t"], ["tests/test_b.py::t"]]


@pytest.mark.parametrize("errors,groups", [
    ((None, "X", "Y"), [[A, B], [C_]]),
    (("X", None, "Y"), [[A, B], [C_]]),
    (("X", "Y", None), [[A, C_], [B]])])
def test_a_test_without_error_text_does_not_join_two_causes(env, errors, groups):
    cfg, _ = env
    both(cfg, dict(zip((A, B, C_), errors)))
    R.tick(cfg, now=NOW)
    assert listed_tests(cfg) == groups


def test_tests_join_through_a_third(env):
    cfg, _ = env
    both(cfg, {A: "Boom"}, ("X-1", "X-2"))
    both(cfg, {C_: "Boom"}, ("X-3", "X-4"))
    both(cfg, {B: "Boom"}, ("X-1", "X-3"))            # shares one with each of the others
    R.tick(cfg, now=NOW)
    assert listed_tests(cfg) == [[A, B, C_]]


def test_new_bug_lists_the_errors_of_all_failures(env):
    cfg, _ = env
    failed(cfg, "X-1", ago(days=3), {A: "Zed"})          # not the latest of its campaign
    failed(cfg, "X-1", ago(days=2), {A: "Mid"})
    failed(cfg, "X-2", ago(days=1), {A: "Mid", B: "Mid"})
    failed(cfg, "X-3", ago(days=1), {B: "Ab " + "x" * 300})
    R.tick(cfg, now=NOW)
    [idea] = ideas(cfg)
    assert error_lines(cfg, idea) == [("Ab " + "x" * 300)[:200], "Mid", "Zed"]


def test_new_bug_lists_at_most_ten_errors(env):
    cfg, _ = env
    words = [f"Error{c}" for c in "abcdefghijkl"]
    both(cfg, {f"tests/test_a.py::test_{w}": None for w in words})
    for word in words:
        failed(cfg, "X-1", ago(hours=1), {f"tests/test_a.py::test_{word}": "Common"})
        failed(cfg, "X-1", ago(hours=1), {f"tests/test_a.py::test_{word}": word})
    R.tick(cfg, now=NOW)
    [idea] = ideas(cfg)
    assert error_lines(cfg, idea) == ["Common", *words[:9]]


def open_bug(cfg, *, errors="Boom"):
    """A filed and queued bug for `A`, failed in X-1 and X-2."""
    both(cfg, {A: errors})
    R.tick(cfg, now=NOW)
    [idea] = ideas(cfg)
    return idea


def test_a_later_test_is_added_to_the_open_bug(env):
    cfg, _ = env
    idea = open_bug(cfg)
    for name in "de":                                    # the daily limit is now reached
        two_failures(cfg, f"tests/test_{name}.py::t")
    R.tick(cfg, now=later(minutes=16))
    assert len(ideas(cfg)) == 3 and len(campaigns(cfg)) == 3
    iid = idea.properties["ID"]
    [bug] = [i for i in ideas(cfg) if i.properties["ID"] == iid]
    old = summary(cfg, bug)
    queued = state_doc(cfg)["markers"][R.marker(P, "test", A)]["campaign"]
    failed(cfg, "X-2", later(minutes=20), {B: "Boom"})
    failed(cfg, "X-2", later(minutes=21), {B: "Other"})
    failed(cfg, "X-9", later(minutes=22), {B: "Boom"})
    now = later(minutes=32)
    R.tick(cfg, now=now)
    assert len(ideas(cfg)) == 3 and len(campaigns(cfg)) == 3
    [bug] = [i for i in ideas(cfg) if i.properties["ID"] == iid]
    text = summary(cfg, bug)
    assert text.startswith(old + "\n\n")
    added = text[len(old):].strip().splitlines()
    assert added[0] == f"Added {S.now_iso(now)}: this test has the same cause."
    assert added[1:5] == [f"- test: {B}", "- error: Other", "",
                          "Latest failing gate per campaign:"]
    assert added[5].startswith(f"- X-2: {later(minutes=21).isoformat()}, gate ")
    assert added[6].startswith(f"- X-9: {later(minutes=22).isoformat()}, gate ")
    assert len(added) == 7
    doc = state_doc(cfg)
    assert doc["markers"][R.marker(P, "test", B)] == {
        "project": P, "idea_id": iid, "filed_at": S.now_iso(now), "campaign": queued,
        "cutoff": None}
    assert len(doc["filed"]) == 3
    R.tick(cfg, now=later(minutes=48))
    assert summary(cfg, bug) == text and len(ideas(cfg)) == 3


def test_an_added_test_is_part_of_the_bug_for_the_next_one(env):
    cfg, _ = env
    open_bug(cfg)
    both(cfg, {B: "Boom"}, ("X-2", "X-3"), at=ago(hours=1))
    both(cfg, {C_: "Boom"}, ("X-3", "X-4"), at=ago(hours=1))     # shares none with `A`
    R.tick(cfg, now=later(minutes=16))
    assert listed_tests(cfg) == [[A, B, C_]]


def test_the_lowest_numbered_of_two_matching_bugs_gets_the_test(env):
    cfg, _ = env
    both(cfg, {A: "Boom", B: "Other"})
    R.tick(cfg, now=NOW)
    first, second = sorted(ideas(cfg), key=lambda i: int(i.properties["ID"].split("-")[1]))
    first_id, second_id = first.properties["ID"], second.properties["ID"]
    both(cfg, {C_: None}, at=ago(hours=1))
    R.tick(cfg, now=later(minutes=16))
    marks = state_doc(cfg)["markers"]
    assert marks[R.marker(P, "test", C_)]["idea_id"] == first_id != second_id


@pytest.mark.parametrize("lost", ["error_lines", "state"])
@pytest.mark.parametrize("error,bugs", [("Boom", 1), ("Other", 2)])
def test_an_old_bug_is_compared_by_its_logs(env, lost, error, bugs):
    cfg, _ = env
    idea = open_bug(cfg)
    [queued] = campaigns(cfg)
    if lost == "error_lines":                            # filed before this spec
        text = "\n".join(ln for ln in summary(cfg, idea).splitlines()
                         if not ln.startswith("- error: "))
        EX.set_summary(cfg, idea.properties["ID"], text, apply_markup=False)
        assert error_lines(cfg, ideas(cfg)[0]) == []
    else:
        R.path(cfg).unlink()
        R.tick(cfg, now=later(minutes=16))               # sets `since`
    both(cfg, {B: error}, at=later(minutes=20))
    R.tick(cfg, now=later(minutes=32))
    assert len(ideas(cfg)) == bugs
    assert listed_tests(cfg) == ([[A, B]] if bugs == 1 else [[A], [B]])
    if bugs == 1:
        assert state_doc(cfg)["markers"][R.marker(P, "test", B)]["campaign"] == queued["id"]
        assert len(campaigns(cfg)) == 1


@pytest.mark.parametrize("source", ["summary_lines", "window_failures"])
def test_the_campaigns_of_an_open_bug(env, source):
    cfg, _ = env
    open_bug(cfg)
    if source == "summary_lines":                       # `A`'s failures left the window
        now = later(days=9)
        both(cfg, {B: "Boom"}, at=later(days=8))
    else:                                               # campaigns the Summary does not have
        now = later(minutes=16)
        failed(cfg, "X-7", ago(hours=1), {A: "Boom", B: "Boom"})
        failed(cfg, "X-8", ago(hours=1), {B: "Boom"})
    R.tick(cfg, now=now)
    assert listed_tests(cfg) == [[A, B]]


@pytest.mark.parametrize("case", ["other_error", "no_shared_campaign", "other_file",
                                  "other_project", "same_id_other_project", "closed"])
def test_cases_that_do_not_join_the_open_bug(env, case):
    cfg, _ = env
    idea = open_bug(cfg)
    old = summary(cfg, idea)
    # `A` is on a `- test:` line of the open bug
    test = {"other_file": "tests/test_b.py::t", "same_id_other_project": A}.get(case, B)
    project = "Other" if case.endswith("other_project") else P
    if case == "closed":
        close(cfg, idea.properties["ID"])
    apart = case == "no_shared_campaign" or project != P
    both(cfg, {test: "Other" if case == "other_error" else "Boom"},
         ("Y-1", "Y-2") if apart else ("X-1", "X-2"), at=ago(hours=1), project=project)
    R.tick(cfg, now=later(minutes=16))
    first, new = ideas(cfg)
    assert summary(cfg, first) == old
    assert R._values(summary(cfg, new), "- test: ") == [test]
    assert state_doc(cfg)["markers"][R.marker(new.properties["PROJECT"], "test", test)][
        "idea_id"] == new.properties["ID"]


def test_an_appended_block_lists_at_most_ten_new_errors(env):
    cfg, _ = env
    open_bug(cfg)
    words = [f"Error{c}" for c in "abcdefghijkl"]
    for word in words:
        failed(cfg, "X-1", ago(hours=1), {B: word})
    both(cfg, {B: "Boom"}, at=ago(hours=1))
    R.tick(cfg, now=later(minutes=16))
    [idea] = ideas(cfg)
    assert error_lines(cfg, idea) == ["Boom", *words[:10]]


def test_a_failure_outside_the_window_gives_an_open_bug_no_error(env):
    cfg, _ = env
    open_bug(cfg)
    failed(cfg, "X-1", ago(days=9), {A: "Other"})
    both(cfg, {B: "Other"}, at=ago(hours=1))
    R.tick(cfg, now=later(minutes=16))
    assert listed_tests(cfg) == [[A], [B]]


def test_a_failure_that_does_not_count_gives_a_new_bug_no_error(env):
    cfg, _ = env
    R.path(cfg).write_text(json.dumps({**R._fresh(), "since": ago(days=3).isoformat()}))
    failed(cfg, "X-1", ago(days=9), {A: "Outside the window"})
    failed(cfg, "X-1", ago(days=4), {A: "Before the cutoff"})
    both(cfg, {A: "Boom"})
    R.tick(cfg, now=NOW)
    [idea] = ideas(cfg)
    assert error_lines(cfg, idea) == ["Boom"]


def test_logs_of_a_bug_with_no_shared_campaign_are_not_read(env):
    cfg, _ = env
    idea = open_bug(cfg)
    iid = idea.properties["ID"]
    found = [{"at": ago(hours=1), "logs": ["a.log"]}]
    cache: dict = {}
    assert R._matching_bug(P, B, {"Y-1": None}, {"Boom"}, {iid: (P, summary(cfg, idea))},
                           {A: {"X-1": found}}, cache, NOW) is None
    assert cache == {}


def test_a_summary_write_during_an_append_is_not_lost(env, monkeypatch):
    cfg, _ = env
    iid = open_bug(cfg).properties["ID"]
    both(cfg, {B: "Boom"}, at=ago(hours=1))
    real = EX.set_summary

    def note():
        with OW.org_write_lock(cfg):
            old = EX.read_idea_enrichment(cfg, EX.resolve_selector(cfg, iid))["summary"]
            real(cfg, iid, old + "\nHuman note", apply_markup=False)

    writer = threading.Thread(target=note)

    def interleaved(*a, **k):                        # the runner has read the Summary
        writer.start()
        writer.join(timeout=1)                       # the lock holds it back
        return real(*a, **k)

    monkeypatch.setattr(EX, "set_summary", interleaved)
    R.tick(cfg, now=later(minutes=16))
    waits.join(writer)
    text = summary(cfg, ideas(cfg)[0])
    assert f"- test: {B}" in text and "Human note" in text


def test_a_failed_summary_write_is_retried(env, monkeypatch):
    cfg, _ = env
    idea = open_bug(cfg)
    old = summary(cfg, idea)
    both(cfg, {B: "Boom", "tests/test_b.py::t": "Boom"}, at=ago(hours=1))
    real = EX.set_summary

    def refuse(c, selector, text, **kw):
        if selector == idea.properties["ID"]:
            raise ValueError("no")
        return real(c, selector, text, **kw)

    with monkeypatch.context() as mp:
        mp.setattr(EX, "set_summary", refuse)
        R.tick(cfg, now=later(minutes=16))
    assert listed_tests(cfg) == [[A], ["tests/test_b.py::t"]]    # the pass went on
    assert summary(cfg, ideas(cfg)[0]) == old
    assert R.marker(P, "test", B) not in state_doc(cfg)["markers"]
    R.tick(cfg, now=later(minutes=32))
    assert listed_tests(cfg) == [[A, B], ["tests/test_b.py::t"]]


PYTEST_MODULE = """\
import pytest


def helper():
    raise ValueError("call boom 17")


def test_call():
    helper()


@pytest.fixture
def broken():
    raise AssertionError("thread still running after 60s")


def test_setup(broken):
    pass


class TestThing:
    def test_method(self):
        raise KeyError("in a class")

    @pytest.mark.parametrize("value", ["a::b"])
    def test_param(self, value):
        raise ValueError("param " + value)


@pytest.fixture
def leaky():
    yield
    raise RuntimeError("left over 3")


def test_teardown(leaky):
    pass
"""


def test_error_texts_of_real_pytest_output(tmp_path):
    (tmp_path / "test_real.py").write_text(PYTEST_MODULE)
    env = {k: v for k, v in os.environ.items() if k != "PYTEST_ADDOPTS"}
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--rootdir", ".",
         "test_real.py"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)
    assert run.returncode == 1, run.stdout + run.stderr
    log = tmp_path / "gate.log"
    log.write_text(run.stdout)

    def texts(name):
        return R._error_texts(f"test_real.py::{name}", [{"logs": [str(log)]}], {})

    assert texts("test_call") == {"ValueError: call boom <n>"}
    assert texts("test_setup") == {"AssertionError: thread still running after <n>s"}
    assert texts("TestThing::test_method") == {"KeyError: 'in a class'"}
    assert texts("TestThing::test_param[a::b]") == {"ValueError: param a::b"}
    assert texts("test_teardown") == {"RuntimeError: left over <n>"}


@pytest.mark.parametrize("own,used", [
    ("no sections here\n", "Right: from the retry"),
    (section(A, "First: from the result"), "First: from the result")])
def test_a_retry_log_gives_the_text_the_result_log_lacks(env, own, used):
    cfg, _ = env
    for day, cid in ((2, "X-1"), (1, "X-2")):
        attempts = [{"failing": [B], "log": "gates/001-test.r1.log"},
                    {"failing": [A], "log": "gates/001-test.r2.log"}]
        ledger(cfg, [gate(ago(days=day), [A], attempts=attempts)], cid=cid)
        write_log(cfg, cid, "gates/001-test.log", own)
        write_log(cfg, cid, "gates/001-test.r1.log", section(A, "Wrong: not named"))
        write_log(cfg, cid, "gates/001-test.r2.log", section(A, "Right: from the retry"))
    R.tick(cfg, now=NOW)
    [idea] = [i for i in ideas(cfg) if f"- test: {A}" in summary(cfg, i)]
    assert error_lines(cfg, idea) == [used]


@pytest.mark.parametrize("kind", ["missing", "directory", "not_pytest", "empty_e_line"])
def test_a_log_without_texts(tmp_path, kind):
    log = tmp_path / "gate.log"
    if kind == "directory":
        log.mkdir()
    elif kind == "not_pytest":
        log.write_bytes(b"\xff\xfe make: *** [all] Error 1\nE not in a section\n")
    elif kind == "empty_e_line":
        log.write_text("___ test_a ___\nE   \n=== short test summary info ===\nE later\n")
    assert R._error_texts(A, [{"logs": [str(log)]}], {}) == set()


def test_only_the_end_of_a_large_log_is_read_and_only_once(tmp_path, monkeypatch):
    log = tmp_path / "gate.log"
    end = section(B, "Late")
    log.write_text(section(A, "Early") + "x\n" * 100 + end)
    monkeypatch.setattr(R, "LOG_MAX", len(end))
    cache: dict = {}
    found = [{"logs": [str(log)]}]
    assert R._error_texts(A, found, cache) == set()
    log.unlink()
    assert R._error_texts(B, found, cache) == {"Late"}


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
