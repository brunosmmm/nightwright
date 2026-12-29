"""SPEC-0468: usage pause, adversarial follow-ups, resume targets, one loop
auto-resume, and a cursor review-round budget."""
import datetime as dt
import json
from pathlib import Path
from types import SimpleNamespace

from nightwright.agentic import events as EV
from nightwright.agentic import persona_gate as PG
from nightwright.agentic import queue as Q
from nightwright.agentic import redmain as RM
from nightwright.agentic import followups as FU
from nightwright.agentic import store as S
from nightwright.agentic.runner import parse_result
import pytest

from test_agentic_queue import (_apply, _rr, _review_apply, _reviewing,  # noqa: F401
                                _verdict, opened)

pytestmark = pytest.mark.fast

CONF, TEST, ADV = "conformance_reviewer", "test_reviewer", "adversarial_reviewer"
PROFILE = {"loop_max": 3, "reviewers": [CONF, TEST, ADV],
           "review": {"pass_score": 90}}


def _v(verdict, *findings, score=90):
    return {"verdict": verdict, "score": score, "ac_assessment": [], "fix_brief": "fix",
            "findings": list(findings)}


def _f(severity, title, files=("a.py",)):
    return {"severity": severity, "title": title, "files": list(files)}


def test_usage_error_message_becomes_the_result_tail():
    raw = json.dumps({
        "type": "result", "subtype": "error", "is_error": True, "result": "",
        "error_message": "Increase limits for faster responses You're out of usage.",
    })
    parsed = parse_result(raw, {}, exit_code=1)
    assert "out of usage" in parsed["result_text"]
    assert parsed["is_error"] is True
    assert EV._is_transient(parsed["result_text"])
    assert EV._is_transient("error") is False


def test_usage_pause_holds_the_gate_and_blocks_fixforward(tmp_path, monkeypatch):
    cfg = {"data_dir": str(tmp_path)}
    assert PG.usage_until(cfg) is None
    PG.note_usage(cfg, now=1_000.0)
    assert PG.usage_until(cfg, now=1_000.0) is not None
    assert PG.usage_until(cfg, now=1_000.0 + PG.USAGE_PAUSE_S + 1) is None
    PG.note_usage(cfg, now=1_000.0)
    gate = PG.Gate(cfg, ["c1"], now=1_100.0)
    assert gate.admit({"id": "c1"}, Q.Step("implement", persona="implementer")) is None
    assert gate.holds["c1"]["held_by"] == "usage_pause"
    assert PG.held_by(cfg, {"id": "c1"}, now=1_100.0, holds=gate.holds) == "usage_pause"

    monkeypatch.setattr(PG, "usage_until", lambda cfg, now=None: 5.0)
    on = {"projects": {"Meta-Tools": {"repair": True}}}          # SPEC-0856
    action, why = RM.step({"agentic": {"red_main": on}}, "Meta-Tools",
                          red={"open": True, "episode": 4, "fixes": []})
    assert action == "none" and "usage" in why

    ok = SimpleNamespace(is_error=False, interrupted=False, result_text="", raw_path=None)
    assert PG.is_usage_exhausted(ok) is False
    wall = SimpleNamespace(is_error=True, interrupted=False,
                           result_text="You're out of usage.", raw_path=None)
    assert PG.is_usage_exhausted(wall) is True


def test_adversarial_major_becomes_advisory_when_conformance_passed():
    tri = Q.triage_reviews({
        CONF: _v("pass", score=97),
        TEST: _v("pass", _f("minor", "name"), score=88),
        ADV: _v("fix", _f("major", "clip the timeline"), score=54),
    }, PROFILE)
    assert tri["outcome"] == "pass"
    assert ADV not in tri["fixing"]
    assert any(f["title"] == "clip the timeline" and f["severity"] == "major"
               for f in tri["advisory"])
    assert tri["score"] == 96                          # the minor still counts; the major does not


def test_a_test_reviewer_major_still_blocks_and_the_adversarial_one_does_not():
    tri = Q.triage_reviews({
        CONF: _v("pass", score=94),
        TEST: _v("fix", _f("major", "missing pilot", files=("t.py",)), score=70),
        ADV: _v("fix", _f("major", "clip"), score=58),
    }, PROFILE)
    assert tri["outcome"] == "fix"
    assert TEST in tri["fixing"] and ADV not in tri["fixing"]
    assert any(f["title"] == "clip" for f in tri["advisory"])
    assert any(f["title"] == "missing pilot" for f in tri["blocking"])


def test_adversarial_must_fix_and_a_failing_conformance_still_block():
    must = Q.triage_reviews({
        CONF: _v("pass", score=94),
        TEST: _v("pass", score=90),
        ADV: _v("fix", _f("must_fix", "drops the row"), score=40),
    }, PROFILE)
    assert must["outcome"] == "fix"
    assert any(f["severity"] == "must_fix" for f in must["blocking"])

    conf = Q.triage_reviews({
        CONF: _v("fix", _f("major", "ac missing"), score=70),
        TEST: _v("pass", score=90),
        ADV: _v("fix", _f("major", "clip"), score=50),
    }, PROFILE)
    assert conf["outcome"] == "fix"
    assert any(f["title"] == "clip" for f in conf["blocking"])


ALL_TARGETS = ("SPEC_WRITING", "SPEC_REVIEW", "IMPLEMENTING", "GATING", "REVIEWING",
               "DIVERGENCE_TRIAGE", "CLOSING", "TRIAGING", "QUEUED")


@pytest.mark.parametrize("reason,allowed", [("diverging_rework", "SPEC_WRITING"),
                                            ("round_budget", "SPEC_WRITING"),
                                            ("spec_status", "CLOSING")])
def test_resume_targets_follow_the_allowlist(reason, allowed):
    Q.reject_resume_target("c", reason, allowed)
    for target in ALL_TARGETS:
        if target == allowed:
            continue
        with pytest.raises(ValueError, match=reason):
            Q.reject_resume_target("c", reason, target)
    Q.reject_resume_target("c", "loop_exhausted", "IMPLEMENTING")       # other parks unchecked


def _park(cfg, cid, reason, resume_to, **counters):
    st = S.read_state(cfg, cid)
    st["counters"].update(counters)
    S.write_state(cfg, cid, dict(st, state="PARKED", park={
        "reason": reason, "detail": "x", "resume_to": resume_to}))


@pytest.mark.parametrize("reason,resume_to", [("diverging_rework", "SPEC_WRITING"),
                                              ("round_budget", "SPEC_WRITING"),
                                              ("spec_status", "CLOSING")])
def test_plan_resume_rejects_implementing_and_abandon_still_works(opened, reason, resume_to):
    cfg, cid, _ctx = opened
    _park(cfg, cid, reason, resume_to)
    for target in ("IMPLEMENTING", "GATING", "REVIEWING", "DIVERGENCE_TRIAGE", "TRIAGING"):
        with pytest.raises(ValueError, match=reason):
            Q.plan_resume(cfg, cid, to=target)
    assert Q.plan_resume(cfg, cid)["to"] == resume_to
    Q.apply_abandon(cfg, Q.plan_abandon(cfg, cid, keep_worktree=True))
    assert S.read_state(cfg, cid)["state"] == "ABANDONED"


@pytest.mark.parametrize("marker", ["You're out of usage", "You've hit your usage limit",
                                    "feature_unavailable"])
def test_each_usage_marker_pauses_the_host_for_fifteen_minutes(tmp_path, marker):
    cfg = {"data_dir": str(tmp_path)}
    wall = SimpleNamespace(is_error=True, interrupted=False, result_text=marker, raw_path=None,
                           exit_code=1)
    assert PG.is_usage_exhausted(wall) is True
    assert PG.is_rate_limit(wall) is False
    assert EV._is_transient(marker)
    PG.note_usage(cfg, now=5_000.0)
    until = PG.usage_until(cfg, now=5_000.0)
    assert until == 5_000.0 + 900 == 5_000.0 + PG.USAGE_PAUSE_S
    assert PG.usage_until(cfg, now=until - 1) == until
    assert PG.usage_until(cfg, now=until) is None


def _usage_rr():
    from nightwright.agentic.runner import RunResult
    return RunResult(exit_code=1, timed_out=False, interrupted=False, duration_s=0.1,
                     is_error=True, cost_usd=0, usage={}, session_id="s", verdict=None,
                     verdict_ok=False, result_text="You're out of usage", raw_path=None)


def test_usage_failures_spend_no_review_or_triage_retry(opened):
    cfg, cid, ctx = opened
    _reviewing(cfg, cid)
    row, st = _apply(ctx, cfg, cid, "review", persona="conformance_reviewer",
                     run_id="002-conformance_reviewer", run_result=_usage_rr(), budget=1.5)
    assert (row["to"], row["reason"]) == ("REVIEWING", "usage_paused")
    assert st["counters"]["review_retries"] == 0 and not st["counters"].get(
        "review_retries_by_persona")
    assert PG.usage_until(cfg) is not None
    st = S.read_state(cfg, cid)
    S.write_state(cfg, cid, dict(st, state="TRIAGING"))
    row, st = _apply(ctx, cfg, cid, "triage", persona="gate_triager", run_id="003-gate_triager",
                     run_result=_usage_rr(), budget=0.5)
    assert (row["to"], row["reason"]) == ("TRIAGING", "usage_paused")
    assert st["counters"]["triage_retries"] == 0


def test_adversarial_major_also_reported_by_another_reviewer_stays_blocking():
    tri = Q.triage_reviews({
        CONF: _v("pass", score=97),
        TEST: _v("fix", _f("major", "clip the timeline"), score=70),
        ADV: _v("fix", _f("major", "clip the timeline"), score=60),
    }, PROFILE)
    assert tri["outcome"] == "fix"
    assert [f["title"] for f in tri["blocking"]] == ["clip the timeline"]
    assert tri["blocking"][0]["personas"] == [TEST, ADV]
    assert not tri["advisory"] and set(tri["fixing"]) == {TEST, ADV}


def test_unmet_ac_leaves_the_adversarial_major_undemoted():
    conf = _v("pass", score=97)
    conf["ac_assessment"] = [{"ac": "does the thing", "met": False, "evidence": "no"}]
    tri = Q.triage_reviews({CONF: conf, TEST: _v("pass"),
                            ADV: _v("fix", _f("major", "clip"), score=50)}, PROFILE)
    assert tri["outcome"] == "fix"
    assert any(f["title"] == "clip" for f in tri["blocking"])


def test_demoted_major_is_filed_as_a_follow_up_at_close():
    tri = Q.triage_reviews({CONF: _v("pass", score=97), TEST: _v("pass"),
                            ADV: _v("fix", _f("major", "clip the timeline"), score=54)}, PROFILE)
    assert tri["outcome"] == "pass" and tri["fixing"] == []
    entries = FU.considered("SPEC-0001", [], {"blocking": tri["blocking"],
                                              "advisory": tri["advisory"], "waived": []})
    assert [e["title"] for e in entries] == ["clip the timeline"]


def test_loop_auto_resume_once_only_when_the_must_fix_set_shrinks():
    counters = {}
    Q.note_must_fix_baseline(counters, Q.must_fix_titles([
        {"severity": "must_fix", "title": "A"},
        {"severity": "must_fix", "title": "B"},
    ]))
    assert Q.loop_can_auto_resume(counters, ["a"]) is True
    assert Q.loop_can_auto_resume(counters, ["a", "c"]) is False        # a swapped title
    assert Q.loop_can_auto_resume(counters, Q.must_fix_titles(["  A ", "B"])) is False
    assert Q.loop_can_auto_resume(counters, ["a", "b"]) is False
    assert Q.loop_can_auto_resume(counters, ["a", "b", "c"]) is False
    assert Q._maybe_loop_auto_resume({}, counters, [{"severity": "must_fix", "title": "A"}])
    assert counters["loop_auto_resumes"] == 1 and counters["loops"] == 0
    assert Q.loop_can_auto_resume(counters, []) is False


def test_cursor_review_round_budget_is_twice_the_loop_max():
    assert Q.cursor_review_cap(PROFILE) == 6
    counters = {"review_rounds": 6}
    assert Q.review_rounds_spent(counters, PROFILE) is True
    assert Q.review_rounds_spent({"review_rounds": 5}, PROFILE) is False
    assert "round_budget" in Q.PARK_REASONS and "spec_status" in Q.PARK_REASONS


def _cursor(cfg, cid, **counters):
    st = S.read_state(cfg, cid)
    st["runner"] = "cursor"
    st["counters"].update(counters)
    S.write_state(cfg, cid, st)


def _fix_review(*titles):
    return {"verdict": "fix", "score": 50, "ac_assessment": [], "fix_brief": "do it",
            "findings": [{"severity": "must_fix", "title": t, "detail": "d", "files": ["a.py"]}
                         for t in titles]}


def test_cursor_review_fix_counts_a_round_and_parks_at_the_cap(opened):
    cfg, cid, ctx = opened
    _cursor(cfg, cid)
    cap = Q.cursor_review_cap(ctx.profile(S.read_state(cfg, cid)))
    row, st = _review_apply(ctx, cfg, cid, _fix_review("a"))
    assert row["to"] == "IMPLEMENTING" and st["counters"]["review_rounds"] == 1
    row, st = _review_apply(ctx, cfg, cid, _fix_review("a"), review_rounds=cap)
    assert st["state"] == "PARKED" and st["park"]["reason"] == "round_budget"
    assert st["park"]["resume_to"] == "SPEC_WRITING" and st["counters"]["review_rounds"] == cap


def test_other_runners_and_gate_triage_never_count_a_round(opened):
    cfg, cid, ctx = opened
    row, st = _review_apply(ctx, cfg, cid, _fix_review("a"))
    assert row["to"] == "IMPLEMENTING" and not st["counters"].get("review_rounds")
    _cursor(cfg, cid, loops=0)
    st = S.read_state(cfg, cid)
    S.write_state(cfg, cid, dict(st, state="TRIAGING"))
    row, st = _apply(ctx, cfg, cid, "triage", persona="gate_triager", run_id="003-gate_triager",
                     run_result=_rr(_verdict("fix", must_fix=["a"])), budget=0.5)
    assert row["to"] == "IMPLEMENTING" and not st["counters"].get("review_rounds")


def test_triage_path_auto_resumes_once_and_leaves_review_rounds(opened):
    cfg, cid, ctx = opened
    _cursor(cfg, cid, loops=3, review_rounds=2, must_fix_baseline=["a", "b"],
            must_fix_baseline_set=True)
    st = S.read_state(cfg, cid)
    S.write_state(cfg, cid, dict(st, state="TRIAGING"))
    row, st = _apply(ctx, cfg, cid, "triage", persona="gate_triager", run_id="003-gate_triager",
                     run_result=_rr(_verdict("fix", must_fix=["a"])), budget=0.5)
    assert (row["to"], row["reason"]) == ("IMPLEMENTING", "loop_auto_resume")
    c = st["counters"]
    assert c["loop_auto_resumes"] == 1 and c["loops"] == 0 and c["review_rounds"] == 2
    assert "must_fix_baseline" not in c
    _cursor(cfg, cid, loops=3, must_fix_baseline=["a", "b"], must_fix_baseline_set=True)
    st = S.read_state(cfg, cid)
    S.write_state(cfg, cid, dict(st, state="TRIAGING"))
    row, st = _apply(ctx, cfg, cid, "triage", persona="gate_triager", run_id="004-gate_triager",
                     run_result=_rr(_verdict("fix", must_fix=["a"])), budget=0.5)
    assert st["state"] == "PARKED" and st["park"]["reason"] == "loop_exhausted"


def test_round_budget_beats_the_auto_resume(opened):
    cfg, cid, ctx = opened
    _cursor(cfg, cid, loops=3, review_rounds=6, must_fix_baseline=["a", "b"],
            must_fix_baseline_set=True)
    row, st = _review_apply(ctx, cfg, cid, _fix_review("a"))
    assert st["state"] == "PARKED" and st["park"]["reason"] == "round_budget"
    assert not st["counters"].get("loop_auto_resumes")


def test_resume_resets_review_rounds_only_for_round_budget(opened):
    cfg, cid, ctx = opened
    _park(cfg, cid, "round_budget", "SPEC_WRITING", review_rounds=6, loop_auto_resumes=1)
    Q.apply_resume(cfg, Q.plan_resume(cfg, cid))
    st = S.read_state(cfg, cid)
    assert st["state"] == "SPEC_WRITING"
    assert st["counters"]["review_rounds"] == 0 and st["counters"]["loop_auto_resumes"] == 1
    _park(cfg, cid, "loop_exhausted", "IMPLEMENTING", review_rounds=4, loop_auto_resumes=1,
          loops=3, must_fix_baseline=["a"], must_fix_baseline_set=True)
    Q.apply_resume(cfg, Q.plan_resume(cfg, cid, reset_loops=True))
    c = S.read_state(cfg, cid)["counters"]
    assert c["review_rounds"] == 4 and c["loop_auto_resumes"] == 1 and c["loops"] == 0
    assert "must_fix_baseline" not in c and "must_fix_baseline_set" not in c


def test_operate_page_names_the_restricted_parks_with_their_resume_targets():
    from pathlib import Path
    text = Path(__file__).resolve().parents[1].joinpath(
        "docs/product/loop/operate.md").read_text(encoding="utf-8")
    para = next(p for p in text.split("\n\n") if "`round_budget`" in p)
    for park, target in (("diverging_rework", "SPEC_WRITING"), ("round_budget", "SPEC_WRITING"),
                         ("spec_status", "CLOSING")):
        assert f"`{park}`" in para
        assert target in para
    assert "abandon" in para


def test_judgement_undone_park_and_its_conductor_row():                          # SPEC-0719
    assert "judgement_undone" in Q.PARK_REASONS
    assert Q.RESUME_ALLOWLIST["judgement_undone"] == ("GATING",)
    skill = Path(__file__).parents[1] / "skills" / "nw-conduct" / "SKILL.md"
    [row] = [ln for ln in skill.read_text().splitlines()
             if ln.startswith("| `parked.judgement_undone` |")]
    assert "do not resume" in row and "undo-judgement" in row


def test_park_judge_auto_mode_conductor_rows():                                  # SPEC-0728
    text = (Path(__file__).parents[1] / "skills" / "nw-conduct" / "SKILL.md").read_text()

    def row(name):
        [got] = [ln for ln in text.splitlines() if ln.startswith(f"| `{name}` |")]
        return got

    status = row("parked.spec_status")
    for part in ("`off` and `suggest`", "do not resume and record no decision", "`park_judged`",
                 "`park_undecided`", "nw queue apply-judgement <id> --by conductor",
                 "`auto_stopped`, `human_choice` or `escalation_open`",
                 "Never pass `--by human`"):
        assert part in status, part
    judged = row("park_judged")
    assert "`auto`" in judged and "`parked.spec_status`" in judged
    undone = row("parked.judgement_undone")
    assert "never run either" not in undone
    assert "only as in the `parked.spec_status` row" in undone


# ---- SPEC-0756: the claude CLI's limit, until its reset ------------------------------------------

LIMIT = "You've hit your 5-hour limit \u00b7 resets 5:20am (America/New_York)"
AT = dt.datetime(2026, 12, 27, 9, 57, tzinfo=dt.timezone.utc).timestamp()      # 4:57 in New York
RESET = dt.datetime(2026, 12, 27, 10, 20, tzinfo=dt.timezone.utc).timestamp()
RESET_8AM = dt.datetime(2026, 12, 27, 13, 0, tzinfo=dt.timezone.utc).timestamp()   # New York
WEEKLY = "You've hit your weekly limit \u00b7 resets"


def _failed(text, **more):
    return SimpleNamespace(**{"is_error": True, "interrupted": False, "timed_out": False,
                              "result_text": text, "raw_path": None, "exit_code": 1, **more})


@pytest.mark.parametrize("text,want", [
    (LIMIT, True),
    ("Claude AI usage limit reached|1700000000", True),
    ("You've hit your session limit \u00b7 resets 3am", True),
    ("Weekly limit reached \u00b7 resets 3pm", True),
    ("You've hit your Opus limit", False),              # the other models still answer
    ("Opus weekly limit reached", False),
    ("API Error: 429 You have hit your rate limit for requests per minute", False),
    ("FAILED tests/test_x.py: 3 errors", False),
    (f"I added a test for this message:\n{LIMIT}", False),
])
def test_the_claude_wordings_of_an_account_limit(text, want):
    assert PG.is_usage_exhausted(_failed(text)) is want
    assert not PG.is_usage_exhausted(_failed(text, is_error=False))


def test_a_timed_out_run_that_mentions_a_limit_is_not_one():
    assert not PG.is_usage_exhausted(_failed("the 5-hour limit is handled", timed_out=True))


@pytest.mark.parametrize("text,now,want", [
    (LIMIT, AT, RESET + PG.RESET_MARGIN_S),
    (LIMIT, RESET + 30, RESET + PG.RESET_MARGIN_S),     # within the margin
    (LIMIT, RESET + 120, None),                         # the next 5:20 is a day away
    ("5-hour limit reached \u00b7 resets 1am (America/New_York)", AT, None),
    ("5-hour limit reached \u00b7 resets 12pm (UTC)", AT, AT + 123 * 60 + PG.RESET_MARGIN_S),
    ("5-hour limit reached \u00b7 resets 5am (Not/AZone)", AT, None),
    ("5-hour limit reached \u00b7 resets 15pm (UTC)", AT, None),
    ("You've hit your 5-hour limit", AT, None),
    (f"Claude AI usage limit reached|{int(RESET)}", AT, RESET + PG.RESET_MARGIN_S),
    # SPEC-0882: a date days ahead pauses 6 hours, a nearer one until just after it
    (f"{WEEKLY} Jan 2, 12am (America/New_York)", AT, AT + PG.MAX_RESET_WAIT_S),
    (f"{WEEKLY} Dec 27, 8am (America/New_York)", AT, RESET_8AM + PG.RESET_MARGIN_S),
    # the other forms further out than 6 hours, and "in N days", pause as before
    (f"Claude AI usage limit reached|{int(AT) + 90000}", AT, None),
    ("Weekly usage limit reached. It resets in 5 days.", AT, None),
])
def test_the_pause_ends_at_the_named_reset(tmp_path, text, now, want):
    cfg = {"data_dir": str(tmp_path)}
    assert PG.reset_at(_failed(text), now) == want
    PG.note_usage(cfg, now=now, result=_failed(text))
    assert PG.usage_until(cfg, now=now) == (want or now + PG.USAGE_PAUSE_S)


def test_a_limit_that_still_holds_pauses_6_hours_again(tmp_path):
    cfg = {"data_dir": str(tmp_path)}
    result = _failed(f"{WEEKLY} Jan 2, 12am (America/New_York)")
    PG.note_usage(cfg, now=AT, result=result)
    again = AT + PG.MAX_RESET_WAIT_S
    assert PG.usage_until(cfg, now=again) is None
    PG.note_usage(cfg, now=again, result=result)
    assert PG.usage_until(cfg, now=again) == again + PG.MAX_RESET_WAIT_S


def _cut_off():
    from dataclasses import replace
    return replace(_usage_rr(), result_text=LIMIT)


def test_a_cut_off_implementer_keeps_its_commit_and_its_brief(opened):
    cfg, cid, ctx = opened
    st = S.read_state(cfg, cid)
    brief = {"source": "review", "fix_brief": "do it", "must_fix": ["a"], "human_notes": []}
    S.write_state(cfg, cid, dict(st, pending_brief=brief))
    row, st = _apply(ctx, cfg, cid, "implement", persona="implementer", run_id="002-implementer",
                     run_result=_cut_off(), budget=1.0, commit_sha="a" * 40, commit_message="part")
    assert (row["to"], row["reason"]) == ("IMPLEMENTING", "usage_paused")
    assert st["pending_brief"] == brief and st["repo"]["head"] == "a" * 40
    assert PG.usage_until(cfg) is not None


@pytest.mark.parametrize("kind,persona,state,counter,extra", [
    ("triage", "gate_triager", "TRIAGING", "triage_retries", {}),
    ("divergence", "divergence_triager", "DIVERGENCE_TRIAGE", "divergence_retries", {}),
    ("resolve", "conflict_resolver", "CLOSING", None, {"resolution": {"failed": "no"}}),
    ("write_spec", "spec_writer", "SPEC_WRITING", "spec_write_retries",
     {"write": {"blocked": [], "problems": ["no spec written"]}}),
    ("spec_review", "spec_reviewer", "SPEC_REVIEW", "spec_review_retries",
     {"spec_review": {"sha": "a" * 64}}),
])
def test_a_cut_off_step_stays_where_it_is_and_spends_no_retry(opened, kind, persona, state,
                                                              counter, extra):
    cfg, cid, ctx = opened
    S.write_state(cfg, cid, dict(S.read_state(cfg, cid), state=state))
    for n in range(3):
        row, st = _apply(ctx, cfg, cid, kind, persona=persona, run_id=f"00{n + 2}-{persona}",
                         run_result=_cut_off(), budget=0.5, **extra)
        assert (row["to"], row["reason"]) == (state, "usage_paused")
    assert not (counter and st["counters"].get(counter))
    assert "resolve_attempts" not in (st.get("closing") or {})
    assert PG.usage_until(cfg) is not None


@pytest.mark.parametrize("text,own,want", [(LIMIT, False, True), ("You're out of usage", True, True),
                                           ("You're out of usage", False, False),
                                           ("You've hit your usage limit", False, False)])
def test_which_pauses_hold_a_spec_review(tmp_path, text, own, want):
    """Another account's pause does not hold it, unless a spec review ran into that one."""
    cfg = {"data_dir": str(tmp_path)}
    assert PG.Gate(cfg, ["c1"], now=AT).usage_holds({"id": "c1"}) is False
    PG.note_usage(cfg, now=AT, result=_failed(text), spec_review=own)
    PG.note_usage(cfg, now=AT + 1, result=_failed("You're out of usage"))     # keeps what it holds
    gate = PG.Gate(cfg, ["c1"], now=AT + 100)
    assert gate.usage_holds({"id": "c1"}) is want
    assert (gate.holds.get("c1") or {}).get("held_by") == ("usage_pause" if want else None)
