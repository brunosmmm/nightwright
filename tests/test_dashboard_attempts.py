"""SPEC-0640: attempts, send-backs and where a campaign stands (`dashboard/attempts.py`).
The files under `fixtures/dashboard_attempts/` are cut from real campaigns."""
import json
from pathlib import Path

import pytest

from fixtures.dashboard_data import seed_flow
from nightwright.agentic.dashboard import attempts as AT
from nightwright.agentic.dashboard import flowcards as FC
from nightwright.agentic.profiles import resolve_profile

pytestmark = pytest.mark.fast

FIXTURES = Path(__file__).parent / "fixtures" / "dashboard_attempts"


def load(name):
    doc = json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))
    return doc["state"], doc["ledger"]


def cut(ledger, seq):
    return [e for e in ledger if e["seq"] <= seq]


def ends(got):
    return [a["end"] for a in got["attempts"]]


def scores(got):
    return [a["score"] for a in got["attempts"]]


def mk(*steps, state=None, **over):
    """A ledger from state names, `(state, reason)` pairs and review outcomes (`fix:44`)."""
    ledger, cur = [], "QUEUED"
    for seq, step in enumerate(steps, 1):
        if isinstance(step, str) and ":" in step:
            outcome, score = step.split(":")
            ledger.append({"seq": seq, "type": "review_outcome", "outcome": outcome,
                           "score": int(score), "pass_score": 80,
                           "major": 1 if outcome == "fix" else 0, "must_fix": 1 if outcome == "fix" else 0})
            continue
        to, reason = step if isinstance(step, tuple) else (step, None)
        ledger.append({"seq": seq, "type": "transition", "from": cur, "to": to, "reason": reason})
        cur = to
    return {"kind": "idea", "state": state or cur, "counters": {"loops": 0}, **over}, ledger


def got_of(*steps, **over):
    state, ledger = mk(*steps, **over)
    return AT.progress(state, ledger, loop_max=3, pass_score=80)


START = ("OPENING", "SPEC_WRITING", "SPEC_REVIEW", "IMPLEMENTING", "GATING")


@pytest.mark.parametrize("name,want", [
    ("never_sent_back", [None]),
    ("one_review_send_back", ["review", None]),
    ("one_tests_send_back", ["tests", None]),
])
def test_real_campaigns(name, want):
    state, ledger = load(name)
    got = AT.progress(state, ledger, loop_max=3, pass_score=80)
    assert ends(got) == want
    assert [a["n"] for a in got["attempts"]] == list(range(1, len(want) + 1))
    assert got["stages"] == list(AT.STAGES) and got["at"] == "delivered"


def test_idea_1573_five_attempts_and_its_cuts():
    state, ledger = load("idea_1573")
    got = AT.progress(state, ledger, loop_max=3, pass_score=80)
    assert scores(got) == [29, 72, 85, 70, 81]
    assert ends(got) == ["review"] * 4 + [None]
    assert got["spec_rounds"] == 2

    # before the fourth attempt's review
    early = {**state, "state": "REVIEWING", "counters": {"loops": 3}}
    got = AT.progress(early, cut(ledger, 167), loop_max=3, pass_score=80)
    assert scores(got) == [29, 72, 85, None] and ends(got) == ["review"] * 3 + [None]
    assert got["at"] == "review" and got["fix_rounds_left"] == 0

    parked = {**state, "state": "PARKED", "counters": {"loops": 4},
              "park": {"reason": "loop_exhausted", "resume_to": "IMPLEMENTING"}}
    got = AT.progress(parked, cut(ledger, 191), loop_max=3, pass_score=80)
    assert scores(got) == [29, 72, 85, 70] and ends(got) == ["review"] * 4
    assert got["park_reason"] == "loop_exhausted" and got["fix_rounds_left"] == 0


def test_idea_1160_ten_attempts_all_sent_back():
    state, ledger = load("idea_1160")
    got = AT.progress(state, ledger, loop_max=3, pass_score=80)
    assert len(got["attempts"]) == 10 and all(ends(got))
    assert ends(got)[8] == "tests" and scores(got)[9] == 54
    # after the seventh send-back: the eighth is building, whatever the loop counter says
    early = {**state, "state": "IMPLEMENTING", "counters": {"loops": 0}}
    got = AT.progress(early, cut(ledger, 322), loop_max=3, pass_score=80)
    assert ends(got) == ["review"] * 7 + [None]
    assert scores(got) == [0, 0, 0, 0, 37, 49, 74, None]
    assert got["at"] == "build" and got["fix_rounds_left"] == 3


def test_retry_wait_and_resume_start_nothing():
    for steps in (("TRIAGING", ("GATING", "retry_gate")),
                  ("WAITING", "GATING"),
                  (("PARKED", "human"), "IMPLEMENTING"),
                  ("TRIAGING", ("PARKED", "triage_escalated"), "GATING")):
        assert ends(got_of(*START, *steps)) == [None], steps


def test_send_backs_after_failed_tests_and_closing_checks():
    assert ends(got_of(*START, "TRIAGING", "IMPLEMENTING")) == ["tests", None]
    assert ends(got_of(*START, "REVIEWING", "pass:90", "CLOSING", "TRIAGING",
                       "IMPLEMENTING")) == ["closing", None]
    # a triage park resumed by a human, or a slot wait on the way, is still that triage fix
    assert ends(got_of(*START, "TRIAGING", ("PARKED", "triage_escalated"),
                       "IMPLEMENTING")) == ["tests", None]
    assert ends(got_of(*START, "WAITING", "TRIAGING", "WAITING", "IMPLEMENTING")) == ["tests", None]
    assert ends(got_of(*START, "TRIAGING", "DIVERGENCE_TRIAGE")) == ["tests"]


def test_waiver_pass_reopens_with_its_score():
    got = got_of(*START, "REVIEWING", "fix:70", ("PARKED", "human"), "pass:70", "CLOSING")
    assert got["attempts"] == [{"n": 1, "end": None, "score": 70, "to_fix": 0}]
    # the other event order: the transition first, then the waiver's outcome
    got = got_of(*START, "REVIEWING", "fix:70", ("PARKED", "human"), "CLOSING", "pass:70")
    assert got["attempts"] == [{"n": 1, "end": None, "score": 70, "to_fix": 0}]
    # a second fix with no open attempt is ignored
    assert got_of(*START, "REVIEWING", "fix:44", "fix:10")["attempts"] == \
        [{"n": 1, "end": "review", "score": 44, "to_fix": 2}]


def test_limit_parks_end_the_attempt():
    got = got_of(*START, "TRIAGING", ("PARKED", "loop_exhausted"))
    assert ends(got) == ["tests"]
    for reason in ("loop_exhausted", "round_budget", "diverging"):
        # no `fix` ended it: no chip may claim that a review did
        assert ends(got_of(*START, "REVIEWING", ("PARKED", reason))) == ["limit"], reason
        assert ends(got_of("OPENING", "IMPLEMENTING", ("PARKED", reason))) == ["limit"], reason
        assert ends(got_of(*START, ("PARKED", reason))) == ["tests"], reason
        assert ends(got_of(*START, "CLOSING", ("PARKED", reason))) == ["closing"], reason
        assert ends(got_of(*START, "REVIEWING", "fix:44", ("PARKED", reason))) == ["review"], reason
    assert ends(got_of(*START, "REVIEWING", ("PARKED", "cost_cap"))) == [None]


@pytest.mark.parametrize("ruling", [("GATING", "retry_gate"), ("REVIEWING", "gate_waiver")])
def test_a_retry_or_waiver_drops_the_failure_mark(ruling):
    steps = (*START, "TRIAGING", ruling, ("PARKED", "human"), "IMPLEMENTING")
    assert ends(got_of(*steps)) == [None]


@pytest.mark.parametrize("escalated,want", [("loop_exhausted", ["tests"]), ("cost_cap", [None]),
                                            (None, [None])])
def test_a_limit_park_recorded_as_human_decision(escalated, want):
    state, ledger = mk(*START, "TRIAGING", ("PARKED", "human_decision"))
    ledger.insert(-1, {"seq": ledger[-1]["seq"], "type": "park", "reason": "human_decision",
                       "escalated_from": escalated})
    assert ends(AT.progress(state, ledger)) == want


@pytest.mark.parametrize("resume", ["REVIEWING", "CLOSING"])
def test_a_resume_that_waited_for_a_slot_stays_reopened_when_parked_again(resume):
    state, ledger = mk(*START, "REVIEWING", "fix:44", ("PARKED", "loop_exhausted"), "WAITING",
                       ("PARKED", "human"))
    seq = ledger[-2]["seq"]                             # the queue records it before WAITING
    ledger.insert(-2, {"seq": seq, "type": "resume", "to": resume})
    assert ends(AT.progress(state, ledger)) == [None]


@pytest.mark.parametrize("resume", ["REVIEWING", "GATING", "CLOSING"])
def test_a_resume_past_a_limit_park_reopens_the_attempt(resume):
    head = (*START, "REVIEWING", "fix:44", ("PARKED", "loop_exhausted"), resume)
    got = got_of(*head)
    assert got["attempts"] == [{"n": 1, "end": None, "score": None, "to_fix": None}]
    assert got_of(*head, "pass:88")["attempts"] == [{"n": 1, "end": None, "score": 88, "to_fix": 0}]
    again = got_of(*head, "REVIEWING", "fix:50", "IMPLEMENTING")
    assert ends(again) == ["review", None] and scores(again) == [50, None]


def test_a_failed_gate_after_that_resume_ends_it_again():
    got = got_of(*START, "TRIAGING", ("PARKED", "loop_exhausted"), "GATING", "TRIAGING",
                 "IMPLEMENTING")
    assert ends(got) == ["tests", None]


def test_waiting_to_resume_past_a_send_back_counts_as_entering():
    steps = (*START, "REVIEWING", "fix:44", ("PARKED", "loop_exhausted"), "WAITING")
    assert ends(got_of(*steps, waiting={"resume_to": "GATING"})) == [None]
    assert ends(got_of(*steps, waiting={"resume_to": "IMPLEMENTING"})) == ["review"]


def test_legacy_notes():
    state, ledger = mk(*START, "REVIEWING")
    ledger += [{"seq": 20, "type": "note", "author": "queue", "text": "review score 44/80 fix"},
               {"seq": 21, "type": "transition", "from": "REVIEWING", "to": "IMPLEMENTING"}]
    got = AT.progress(state, ledger)
    assert ends(got) == ["review", None] and scores(got) == [44, None]
    assert got["pass_score"] == 80                      # no profile: the latest outcome's
    assert got["fix_rounds_left"] is None


def test_spec_rounds_and_where_it_stands():
    assert got_of("OPENING", "IMPLEMENTING")["spec_rounds"] == 0
    assert got_of("OPENING", "SPEC_WRITING", "SPEC_REVIEW",
                  ("SPEC_WRITING", "spec_revise"))["spec_rounds"] == 2
    assert got_of(state="QUEUED")["at"] is None
    assert got_of(*START, "TRIAGING")["at"] == "tests"
    parked = got_of(*START, "CLOSING", ("PARKED", "rebase_conflict"),
                    park={"reason": "rebase_conflict", "resume_to": "CLOSING"})
    assert (parked["at"], parked["park_reason"]) == ("close", "rebase_conflict")
    # no working state to resume at: where it stopped
    assert got_of(*START, ("PARKED", "x"), park={"resume_to": "QUEUED"})["at"] == "tests"


@pytest.mark.parametrize("kind,stages", [
    ("idea", ["spec", "build", "tests", "review", "close", "delivered"]),
    ("merge", ["close", "delivered"]),
    ("revert", ["close", "delivered"]),
    ("split", ["spec", "close", "delivered"]),
    ("fixforward", ["build", "tests", "close", "delivered"]),
    ("spec", ["build", "tests", "review", "close", "delivered"]),
])
def test_stages_per_kind(kind, stages):
    assert AT.progress({"kind": kind, "state": "QUEUED"}, [])["stages"] == stages


def test_a_visited_stage_is_added():
    assert got_of("CLOSING", "TRIAGING", kind="merge")["stages"] == ["tests", "close", "delivered"]


def test_fix_rounds_left():
    for loops, left in ((0, 3), (2, 1), (3, 0), (9, 0)):
        assert got_of(*START, counters={"loops": loops})["fix_rounds_left"] == left


PASSED = (*START, "REVIEWING")


@pytest.mark.parametrize("steps,over,passed", [
    (("OPENING", ("PARKED", "human")), {}, False),
    (PASSED, {}, True),
    ((*START, "CLOSING"), {}, True),                                  # no review step
    ((*START, "TRIAGING"), {}, False),                                # a failed gate
    ((*START, ("PARKED", "human"), "REVIEWING"), {}, False),          # not from the gate
    ((*START, "WAITING", "REVIEWING"), {}, True),
    ((*PASSED, "fix:44", "IMPLEMENTING"), {}, False),
    ((*PASSED, "GATING"), {}, False),
    ((*PASSED, "CLOSING", "TRIAGING", ("PARKED", "human")),
     {"park": {"resume_to": "CLOSING"}}, False),
])
def test_tests_passed(steps, over, passed):
    assert got_of(*steps, **over)["tests_passed"] is passed


def test_ran_names_the_stages_entered():
    assert got_of("OPENING", ("PARKED", "human"))["ran"] == []
    assert got_of(*PASSED)["ran"] == ["spec", "build", "tests", "review"]
    assert AT.progress({"state": "IMPLEMENTING"}, [])["ran"] == ["build"]


@pytest.mark.parametrize("profile,pass_score", [("balanced", 80), ("frugal", 70), ("thorough", 90)])
def test_pass_score_follows_the_campaigns_profile(tmp_path, profile, pass_score):
    cfg = seed_flow(tmp_path)["cfg"]
    loop_max, got = FC._limits(cfg, {"profile": profile}, {})
    assert got == pass_score and loop_max == resolve_profile(cfg, profile)["loop_max"]
    assert FC._limits(cfg, {"profile": "no-such-profile"}, {}) == (None, None)
    assert AT.progress({"state": "QUEUED"}, [])["pass_score"] is None
