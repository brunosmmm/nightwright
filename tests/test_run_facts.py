"""SPEC-0647: `runfacts.facts` over hand-built ledgers."""
import datetime as dt

import pytest

from nightwright.agentic import runfacts as RF

pytestmark = pytest.mark.fast

NOW = dt.datetime(2026, 12, 25, 12, 0, tzinfo=dt.timezone.utc)
REVIEWERS = ("conformance_reviewer", "test_reviewer", "adversarial_reviewer")


def ts(minute, second=0):
    return f"2026-12-25T10:{minute:02d}:{second:02d}+00:00"


class Ledger(list):
    def add(self, etype, minute, /, by="tick", **payload):
        self.append({"seq": len(self) + 1, "ts": ts(minute), "type": etype, "by": by, **payload})
        return self

    def move(self, minute, frm, to, reason="x"):
        return self.add("transition", minute, **{"from": frm}, to=to, reason=reason)

    def start(self, minute, persona, run_id):
        return self.add("run.start", minute, persona=persona, run_id=run_id)

    def end(self, minute, persona, run_id, verdict="pass", score=90, findings=(), ok=True):
        return self.add("run.end", minute, persona=persona, run_id=run_id, verdict_ok=ok,
                        verdict={"verdict": verdict, "score": score, "findings": list(findings)})

    def outcome(self, minute, score, outcome, pass_score=80):
        return self.add("review_outcome", minute, loop=0, score=score, pass_score=pass_score,
                        outcome=outcome)


def reviewing():
    led = Ledger()
    led.move(0, "QUEUED", "IMPLEMENTING")
    led.start(1, "implementer", "001-implementer")
    led.move(5, "IMPLEMENTING", "GATING")
    led.move(8, "GATING", "REVIEWING")
    return led


def facts(led, state="REVIEWING", **kw):
    return RF.facts({"id": "c", "state": state, "created_at": ts(0)}, led, now=NOW, **kw)


def passed_reviews(led, minute, round_=1):
    for i, persona in enumerate(REVIEWERS):
        led.start(minute, persona, f"{round_}-{i}-{persona}")
    for i, persona in enumerate(REVIEWERS):
        led.end(minute + 1, persona, f"{round_}-{i}-{persona}", findings=[{}] * i)
    return led


def test_every_reviewer_passed_but_the_score_failed_stays_so_after_a_resume():
    led = passed_reviews(reviewing(), 9)
    led.outcome(11, 64, "fix").move(11, "REVIEWING", "PARKED")
    led.add("park", 11, reason="loop_exhausted", detail="d", resume_to="CLOSING")
    led.add("resume", 20, by="conductor", to="CLOSING", note="ship it", cap_usd=None,
            loops_reset=False).move(20, "PARKED", "CLOSING")
    got = facts(led, "CLOSING")
    (r,) = got["rounds"]
    assert (r["n"], r["loop"], r["started_at"], r["ended_at"]) == (1, 1, ts(9), ts(11))
    assert (r["score"], r["pass_score"], r["outcome"], r["passed"]) == (64, 80, "fix", False)
    assert r["all_reviewers_passed"] is True and r["failed_on_score"] is True
    assert [(x["persona"], x["verdict"], x["score"], x["findings"]) for x in r["reviewers"]] == [
        (p, "pass", 90, i) for i, p in enumerate(REVIEWERS)]
    assert got["parks"] == [{"seq": got["parks"][0]["seq"], "ts": ts(11), "by": "tick",
                             "reason": "loop_exhausted", "detail": "d", "resume_to": "CLOSING"}]
    (resumed,) = got["resumes"]
    assert (resumed["by"], resumed["to"], resumed["note"], resumed["ts"]) == (
        "conductor", "CLOSING", "ship it", ts(20))
    assert resumed["cap_usd"] is None and resumed["loops_reset"] is False


def test_a_passing_round_and_the_loop_number_of_the_next():
    led = passed_reviews(reviewing(), 9)
    led.outcome(11, 50, "fix").move(11, "REVIEWING", "IMPLEMENTING", "review_fix")
    led.move(15, "IMPLEMENTING", "REVIEWING")
    passed_reviews(led, 16, 2).outcome(18, 92, "pass").move(18, "REVIEWING", "CLOSING")
    first, second = facts(led, "CLOSING")["rounds"]
    assert (first["n"], first["loop"], second["n"], second["loop"]) == (1, 1, 2, 2)
    assert second["passed"] is True and second["failed_on_score"] is False
    assert second["reviewers"][0]["run_id"] == "2-0-conformance_reviewer"


def test_an_unscored_round_closes_on_leaving_review_but_not_on_a_park_or_slot_wait():
    led = passed_reviews(reviewing(), 9)
    led.move(11, "REVIEWING", "PARKED").move(12, "PARKED", "WAITING")
    led.move(13, "WAITING", "REVIEWING")
    (r,) = facts(led)["rounds"]
    assert r["ended_at"] is None
    led.move(14, "REVIEWING", "PARKED").move(15, "PARKED", "GATING")
    led.move(16, "GATING", "REVIEWING")
    passed_reviews(led, 17, 2)
    first, second = facts(led)["rounds"]
    assert first["ended_at"] == ts(15) and second["started_at"] == ts(17)
    assert first["outcome"] is None and first["passed"] is None
    assert first["all_reviewers_passed"] is False and first["failed_on_score"] is False


def test_an_open_round_with_a_running_or_unusable_reviewer_did_not_all_pass():
    led = reviewing()
    for i, persona in enumerate(REVIEWERS):
        led.start(9, persona, f"r{i}")
    led.end(10, REVIEWERS[0], "r0")
    led.end(10, REVIEWERS[1], "r1", ok=False)
    (r,) = facts(led)["rounds"]
    assert r["all_reviewers_passed"] is False
    one, bad, running = r["reviewers"]
    assert one["verdict"] == "pass"
    for entry in (bad, running):
        assert (entry["verdict"], entry["score"], entry["findings"]) == (None, None, None)
        assert entry["run_id"]
    led.outcome(11, 90, "pass")                        # scored, yet one verdict is unusable
    assert facts(led)["rounds"][0]["all_reviewers_passed"] is False


def test_an_open_round_whose_only_started_reviewer_passed_did_not_all_pass():
    led = reviewing().start(9, REVIEWERS[0], "r0").end(10, REVIEWERS[0], "r0")
    assert facts(led)["rounds"][0]["all_reviewers_passed"] is False


def test_the_latest_run_of_a_persona_counts_and_a_declared_reviewer_is_listed():
    led = reviewing().start(9, "perf_reviewer", "p1").end(10, "perf_reviewer", "p1", "fail", 10)
    led.start(11, "perf_reviewer", "p2").end(12, "perf_reviewer", "p2").outcome(13, 90, "pass")
    assert facts(led)["rounds"] == [facts(led)["rounds"][0]]
    assert facts(led)["rounds"][0]["reviewers"] == []               # undeclared: not a reviewer
    (r,) = facts(led, reviewers=("perf_reviewer",))["rounds"]
    assert [(x["run_id"], x["verdict"]) for x in r["reviewers"]] == [("p2", "pass")]


def test_an_outcome_without_an_open_round_makes_one_with_no_reviewers():
    (r,) = facts(reviewing().outcome(9, 90, "pass"))["rounds"]
    assert (r["reviewers"], r["started_at"], r["score"]) == ([], None, 90)
    assert r["all_reviewers_passed"] is False


def test_gate_checks_name_result_and_seconds():
    def check(name, **kw):
        return {"name": name, "required": True, "ok": False, "duration_s": 2.5,
                "timed_out": False, **kw}

    led = reviewing().add("gate", 6, gate_seq=3, ok=False, started_at=ts(5), duration_s=60.0,
                          results=[check("tests"), check("slow", timed_out=True),
                                   check("lint", ok=True), check("cut", interrupted=True),
                                   check("disk", infra="disk_full"),
                                   check("host", infra_error="no log"), "junk", {"ok": True}])
    (gate,) = facts(led)["gates"]
    assert (gate["gate_seq"], gate["ok"], gate["duration_s"], gate["worker"]) == (3, False, 60.0,
                                                                                  None)
    assert gate["checks"][0] == {"name": "tests", "required": True, "result": "fail",
                                 "seconds": 2.5, "error": None}
    assert [(c["name"], c["result"]) for c in gate["checks"]] == [
        ("tests", "fail"), ("slow", "timeout"), ("lint", "pass"), ("cut", "interrupted"),
        ("disk", "infra"), ("host", "infra")]


def test_a_campaign_with_no_review_yet():
    led = Ledger().move(0, "QUEUED", "IMPLEMENTING").start(1, "implementer", "001")
    got = facts(led, "IMPLEMENTING")
    assert got["schema"] == "nw.campaign.facts.v1"
    assert got["rounds"] == got["gates"] == got["decisions"] == got["commits"] == []


def test_visits_have_times_rounds_and_each_run_once():
    led = reviewing()
    led.start(8, REVIEWERS[0], "r0")                       # the second GATING ends and it starts
    led.move(10, "REVIEWING", "IMPLEMENTING", "review_fix").start(10, "implementer", "002")
    visits = facts(led, "IMPLEMENTING")["visits"]
    assert [(v["state"], v["round"], v["runs"]) for v in visits] == [
        ("QUEUED", 1, []), ("IMPLEMENTING", 1, ["001-implementer"]), ("GATING", 1, []),
        ("REVIEWING", 1, ["r0"]), ("IMPLEMENTING", 2, ["002"])]
    assert [v["open"] for v in visits] == [False] * 4 + [True]
    assert dt.datetime.fromisoformat(visits[-1]["end"]) == NOW
    assert dt.datetime.fromisoformat(visits[1]["start"]) == dt.datetime.fromisoformat(ts(0))
    closed = facts(led.move(12, "IMPLEMENTING", "ABANDONED"), "ABANDONED")["visits"]
    assert not any(v["open"] for v in closed)


def test_decisions_and_commits():
    led = reviewing()
    led.add("note", 9, by="agent:conductor", text="decision wait (R1): because",
            decision={"seq": 1, "kind": "wait", "rule": "R1"})
    led.add("note", 9, text="a plain note")
    led.add("human_decision", 10, by="human", kind="choose", label="Ship it", choice=1)
    led.add("human_decision", 11, kind="text", label=None, text="do this")
    led.add("human_decision", 12, kind="waive", label=None, text=None, reason="not real",
            choice=None)
    led.add("human_decision", 13, kind="choose", choice=2)
    led.add("commit", 14, sha="abc", message="subject line\n\nbody").add("commit", 15, sha="def")
    got = facts(led)
    assert [(d["kind"], d["text"]) for d in got["decisions"]] == [
        ("wait", "decision wait (R1): because"), ("choose", "Ship it"), ("text", "do this"),
        ("waive", "not real"), ("choose", "2")]
    assert (got["decisions"][1]["by"], got["decisions"][1]["ts"]) == ("human", ts(10))
    assert [(c["sha"], c["subject"], c["ts"]) for c in got["commits"]] == [
        ("abc", "subject line", ts(14)), ("def", None, ts(15))]


def test_free_text_is_cut():
    led = reviewing().add("park", 9, reason="human", detail="x" * 25_000, resume_to="GATING")
    assert len(facts(led)["parks"][0]["detail"]) == 20_000


def test_malformed_events_do_not_raise():
    led = reviewing()
    led.extend(["junk", None, {}, {"type": "transition", "ts": "garbage"}])
    led.add("run.start", 9, persona=["x"], run_id=None)
    led.add("run.start", 9, persona=REVIEWERS[0])
    led.add("run.end", 10, run_id="zzz", verdict_ok=True, verdict="pass")
    led.add("review_outcome", 10, score="high", pass_score=None, outcome="fix")
    led.add("gate", 11, results="oops").add("note", 11, decision="nope")
    led.add("commit", 12, message=7).add("park", 12, detail={"a": 1})
    got = facts(led)
    assert got["rounds"][0]["failed_on_score"] is False
    assert got["gates"][0]["checks"] == [] and got["decisions"] == []
    assert got["commits"][0]["subject"] is None and got["parks"][0]["detail"] is None


# ---- SPEC-0657 ----

def test_a_failed_check_keeps_the_end_of_its_output_without_ansi():
    tail = "head " + "\x1b[31mred\x1b[0m\x07 " * 1000 + "the end"
    led = Ledger().add("gate", 1, ok=False, results=[
        {"name": "pytest", "ok": False, "tail": tail}, {"name": "lint", "ok": True, "tail": "fine"},
        {"name": "slow", "timed_out": True}])
    failed, passed, slow = facts(led)["gates"][0]["checks"]
    assert len(failed["error"]) == 4000 and failed["error"].endswith("the end")
    assert "[31m" not in failed["error"] and "[0m" not in failed["error"] and "\x07" not in failed["error"]
    assert passed["error"] is None and slow["error"] is None


def test_review_triage_divergence_close_and_followup_events():
    led = reviewing()
    led.add("spec_review", 9, verdict="approve", round=2, run_id="r0")
    led.add("triage", 10, persona="review_triager", kind="review", run_id="r1", disposition="waive",
            waive=[{"key": "k", "reason": "\x1b[1mwhy\x1b[0m"}])
    led.move(11, "REVIEWING", "IMPLEMENTING", reason="review_fix")
    led.add("triage", 12, persona="gate_triager", kind="gate", run_id="r2", disposition="fix",
            routed_to="implement", confidence="high", suspected_flaky=False, fix_keys=["k2"])
    led.add("loop_divergence", 13, loop=1, signals=[{"name": "recurrence", "evidence": []}])
    led.add("close", 14, mode="merged", merged_sha="abc", pr_url=None)
    led.add("followup", 15, idea_id="IDEA-9", key="k3")
    out = facts(led)
    assert [(r["round"], r["verdict"], r["run_id"]) for r in out["spec_reviews"]] == [(2, "approve", "r0")]
    review, gate = out["triages"]
    assert review["waive"] == [{"key": "k", "reason": "why"}] and review["fix_keys"] == []
    assert review["routed_to"] is None
    assert (gate["round"] - review["round"], gate["routed_to"], gate["fix_keys"]) == (1, "implement", ["k2"])
    assert out["divergences"][0]["signals"] == ["recurrence"]
    assert (out["closes"][0]["merged_sha"], out["followups"][0]["idea_id"]) == ("abc", "IDEA-9")


# ---- SPEC-0672: the cleaned fields of the campaign page ----

def test_a_commit_title_drops_the_queue_prefixes_trailer_ansi_and_controls():
    led = reviewing()
    for message in ("nw(c): implementer run 007 — fix the thing\n\nCo-Authored-By: X <x@y>",
                    "nw(c): implementer run 008 Co-Authored-By: X", "\x1b[31mred\x1b[0m\x07 subject", None):
        led.add("commit", 9, sha="abc", message=message)
    got = facts(led)["commits"]
    assert [c["title"] for c in got] == ["fix the thing", "work saved", "red subject", "work saved"]
    assert got[0]["subject"] == "nw(c): implementer run 007 — fix the thing"      # unchanged


def test_steps_are_the_storys_lines_shortened_and_clean():
    led = reviewing()
    led.add("park", 9, reason="loop_exhausted", detail="d \x1b[1mbold\x1b[0m\x07", resume_to="CLOSING")
    led.add("resume", 10, by="conductor", to="CLOSING", note="ship \x1b[1mit\x1b[0m\x07")
    led.add("note", 11, by="tick", author="queue", text="close queued \x1b[2mbehind\x1b[0m")
    steps = facts(led, "CLOSING")["steps"]
    by_kind = {s["kind"]: s for s in steps}
    assert by_kind["park"]["text"].startswith("Parked")
    assert not by_kind["park"]["text"].startswith("Parked by tick")
    assert by_kind["resume"]["text"] == "Resumed by conductor and went on to closing"
    assert by_kind["note"]["text"] == "Queue: close queued behind"
    assert by_kind["resume"]["ts"] == ts(10) and "run" not in by_kind
    assert by_kind["resume"]["detail"] == "ship it"                              # a note short enough to sit inline
    assert [by_kind[k]["warn"] for k in ("park", "resume", "note")] == [True, False, False]
    for step in steps:
        assert not any(ord(c) < 32 for c in step["text"] + step["detail"] + step["line"])


def test_a_finding_step_is_cut_cleaned_and_warns_only_when_must_fix():
    led = reviewing()
    for severity in ("must_fix", "minor"):
        led.add("finding", 9, gate="close", severity=severity, title="\x1b[31m" + "long " * 60 + "\x07")
    got = [s for s in facts(led)["steps"] if s["kind"] == "finding"]
    assert [s["warn"] for s in got] == [True, False]
    assert all("…" in s["text"] and len(s["text"]) < 180 for s in got)
    assert not any(ord(c) < 32 for s in got for c in s["text"] + s["line"])


def test_text_no_pattern_matches_is_served_as_it_is():
    assert RF._short_line("Something else: entirely") == "Something else: entirely"
    assert RF._short_line("Conductor decision resume (parked.x): go") == "Conductor: go"
    assert RF._short_line("Parked by tick: budget_cap — out of money (resume to GATING)") == "Parked: out of money"


def test_lines_quote_the_runs_too_cleaned():
    led = reviewing()
    led.add("note", 9, by="tick", author="queue", text="seen \x1b[2mit\x1b[0m\x07")
    got = facts(led)["lines"]
    assert any("Implementer" in x["line"] for x in got)
    assert any("seen it" in x["line"] for x in got)
    assert not any(ord(c) < 32 for x in got for c in x["line"])
    assert all(x["kind"] not in ("event", "bookkeeping") for x in got)


def test_a_review_sort_keeps_its_lists_and_an_old_event_has_none():                  # SPEC-0688 AC13
    led = reviewing()
    old = {"persona": "review_triager", "kind": "review", "run_id": "r1", "disposition": "waive"}
    led.add("triage", 10, **old, waive=[{"key": "k", "reason": "r"}])
    led.add("triage", 11, **old, waive=[], later=[{"key": "l", "reason": "\x1b[1mwhy\x1b[0m"}],
            fix_now=[{"key": "f", "reason": "x"}, "junk"], unsorted=[{"key": "u"}])
    before, after = facts(led)["triages"]
    assert not {"fix_now", "later", "unsorted"} & set(before)
    assert after["later"] == [{"key": "l", "reason": "why"}]
    assert after["fix_now"] == [{"key": "f", "reason": "x"}] and after["unsorted"] == [{"key": "u"}]
