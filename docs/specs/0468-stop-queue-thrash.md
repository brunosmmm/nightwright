---
id: SPEC-0468
title: Stop the queue from thrashing a finished campaign
status: done
owner: user
created: 2026-11-08
updated: 2026-11-16
tags: [agentic]
depends_on: [SPEC-0203, SPEC-0207, SPEC-0345, SPEC-0420, SPEC-0462]
source_idea: IDEA-1033
parent: none
---

## Context

Campaigns that are done from the spec's point of view keep spending implement and review
rounds, then park on a verdict that was never a verdict. Across the live Meta-Tools queue
on 2026-11-08: IDEA-1024 had 12 review rounds and 0 unanimous passes, with the adversarial
reviewer returning `fix` on every round; SPEC-0335 passed review at 100 twice and was
resumed into implementing until the score fell to 0; eight campaigns parked together
because Cursor returned `You're out of usage`, which the queue recorded as
`error=error` and treated as two unusable verdicts. A cursor campaign has no dollar
signal (`cost_usd` stays 0), so the cost cap never stops it. The worker that rejected
`NW_AFFECTED_FULL` was an old build; this checkout's allowlist already lists the key
(SPEC-0420).

## Goals / Non-goals

**Goals**

- A Cursor usage-limit failure pauses the host. It does not spend a review or triage retry
  and it does not open a red-base fix-forward.
- An adversarial `major` does not send the campaign back to implementing once conformance
  passed with no must-fix and no unmet acceptance criterion. It is filed as a follow-up.
- A `diverging_rework` park, a `round_budget` park and a close whose only failure is
  `spec-dod` can resume only to the targets in the table under Decision 4.
- `loop_exhausted` auto-resumes once, only when the must-fix set shrank. The second
  exhaustion stays parked.
- A cursor campaign has a review-round budget that a resume to implement, review or close
  cannot zero. Only a spec rewrite after a `round_budget` park starts a fresh budget. The
  dollar cap stays off.

**Non-goals**

- No numeric dollar cap on a cursor campaign.
- Test-reviewer majors still block.
- An adversarial must-fix still blocks.
- The conductor's abandon path stays available for every park reason, including
  `diverging_rework`, `round_budget` and `spec_status`.

## Decision

Five brakes, in the queue, the runner and the persona gate, none of them a new persona:

1. Copy a failed run's `error_message` into the result tail when `result` is empty. Treat
   `out of usage`, `usage limit`, and `feature_unavailable` on an error result as a host
   usage pause of 15 minutes (`usage-pause.json`). While it holds, the persona gate admits
   nothing and `redmain.step` does not open a fix-forward. A review or gate triage whose
   missing verdicts are all usage failures stays in place and does not increment its retry
   counter.
2. In `triage_reviews`, a finding is demoted when all of these hold: the conformance
   reviewer's verdict is `pass`; the must-fix set after waiver is empty; the conformance
   verdict's unmet-AC list is empty; the finding's severity is `major`; and the set of
   reviewers that reported it is exactly `{adversarial_reviewer}`. A demoted finding is
   removed from the score and from `fixing` and appended to `advisory`. The existing
   follow-up filer records it at close. A finding that another reviewer also reported is
   never demoted.
3. `plan_resume` checks the resume target against an allowlist per park reason. A target
   not in the row raises. Abandon is a separate action, is not checked against these rows,
   and works from every park reason.

   | Park reason | Allowed resume targets |
   |---|---|
   | `diverging_rework` | `SPEC_WRITING` |
   | `round_budget` | `SPEC_WRITING` |
   | `spec_status` | `CLOSING` |

   `diverging_rework` parks with `resume_to: SPEC_WRITING`. A close whose synthetic gate is
   `spec-dod` parks `spec_status` with `resume_to: CLOSING` and never enters `TRIAGING`.
4. The must-fix titles of the first fix round in a loop window are the baseline. A loop
   window runs from the campaign's start, or from the last loop-counter reset, to the next
   `loop_exhausted`. Titles are trimmed and case-folded; shrinking is measured by the
   cardinality of the normalized title set, and a new title that appears counts toward the
   size. On `loop_exhausted`, if the current set's cardinality is strictly smaller than the
   baseline's and `loop_auto_resumes` is 0, the queue returns to `IMPLEMENTING` with the
   loop counter cleared and `loop_auto_resumes` set to 1. Otherwise it parks. Any loop-counter
   reset, whether a resume or this automatic one, clears the baseline. It does not clear
   `loop_auto_resumes` or `review_rounds`.
5. When the campaign's runner is `cursor`, each review-driven implement round increments
   `review_rounds`; no other runner increments it, and gate-triage fixes never do. The cap
   is `2 * loop_max`. The next review fix at the cap parks `round_budget`
   (`resume_to: SPEC_WRITING`) instead of implementing. The exits from `round_budget` are
   two: a resume to `SPEC_WRITING` resets `review_rounds` to 0 (a rewritten spec is a new
   design basis; `loop_auto_resumes` is left alone), or abandon. No resume flag raises the
   budget, and a resume from any other park reason does not reset `review_rounds`.

## Design

`persona_gate.usage_until` / `note_usage` sit beside the rate-limit backoff and do not
change it. `is_rate_limit` still excludes account limits. `Gate.admit` holds with
`usage_pause` first. `runner.parse_result` fills `result_text` from `error_message` when
the error result's `result` is empty, so `events._is_transient` can see the new markers.

`queue.triage_reviews` performs the demotion after waiver and before the score. Demoted
findings are advisory on both `pass` and `fix`, so a later close files them and the
implementer is not briefed to chase them.

`queue.plan_resume` holds the allowlist table from Decision 3 and is the only place that
resets `review_rounds` (on a `round_budget` resume to `SPEC_WRITING`).

`queue._route_reviews` applies the round budget before the one automatic loop resume, and
the automatic resume before the `loop_exhausted` park. The triage path applies the same
automatic resume, using the triager verdict's `must_fix` list, and does not increment
`review_rounds`.

## Alternatives considered

- **A dollar cap estimated from run duration.** Cursor still reports no price. A fake
  number would park campaigns for the wrong reason.
- **Demote every non-conformance major.** The test reviewer is the one that kept a real
  hole open on IDEA-1015. Only the adversarial major is demoted.
- **Auto-resume `loop_exhausted` whenever a fix was committed.** That is the resume the
  conductor has been doing by hand, and it is how SPEC-0335 went from 100 to 0.
- **A `--extend-rounds N` resume flag.** It is the by-hand resume under another name; the
  budget exists to stop that. A spec rewrite or abandon is the exit.

## Acceptance criteria

- [x] An error result with an empty `result` and `error_message` "You're out of usage"
      stores that sentence as the run's result text, and the text is transient.
- [x] For each of the markers `out of usage`, `usage limit` and `feature_unavailable` on
      an error result, `usage-pause.json` holds until now + 15 minutes, and `is_rate_limit`
      stays false for it.
- [x] While `usage-pause.json` is in the future, the persona gate admits no campaign step
      and `redmain.step` returns `none` instead of `open_fixforward`.
- [x] A review or gate triage whose failed runs are usage exhaustion does not increment
      `review_retries` or `triage_retries`.
- [x] Conformance `pass`, empty must-fix set after waiver, empty unmet-AC list, and a
      `major` reported only by `adversarial_reviewer`, with no other major: outcome is
      `pass`, the finding is in `advisory` and not in `fixing`, and it is filed as a
      follow-up at close.
- [x] The same inputs plus a `major` from the test reviewer: outcome is `fix`, `fixing`
      holds only the test-reviewer finding, and the adversarial major is still in
      `advisory`.
- [x] The same inputs, but the adversarial major is also reported by another reviewer:
      the finding is not demoted and stays in `fixing`.
- [x] An adversarial must-fix, or a conformance verdict that is not `pass`, or a non-empty
      unmet-AC list, leaves the adversarial major undemoted.
- [x] `plan_resume` for `diverging_rework` accepts `SPEC_WRITING` and raises for each of
      `IMPLEMENTING`, `GATING`, `REVIEWING`, `DIVERGENCE_TRIAGE`, `CLOSING` and
      `TRIAGING`; `diverging_rework` parks with `resume_to` `SPEC_WRITING`.
- [x] `plan_resume` for `round_budget` accepts `SPEC_WRITING` and raises for each of the
      same six other targets.
- [x] A close outcome whose only synthetic gate is `spec-dod` parks `spec_status` with
      `resume_to` `CLOSING` and does not enter `TRIAGING`. `plan_resume` for `spec_status`
      accepts `CLOSING` and raises for every other target.
- [x] Abandon moves a campaign parked on each of `diverging_rework`, `round_budget` and
      `spec_status` to `ABANDONED`.
- [x] With a baseline of titles `{a, b}`, the first `loop_exhausted` with `{a}` returns to
      `IMPLEMENTING` and sets `loop_auto_resumes` to 1; a second exhaustion parks.
      Equal-size `{a, c}` (a swapped title) and larger sets park the first time, and
      `{A , b}` after trimming and case-folding equals `{a, b}` in cardinality and parks.
- [x] The triage path auto-resumes once when the triager verdict's `must_fix` list is
      smaller than the baseline, and `review_rounds` is unchanged by it.
- [x] A cursor campaign at `review_rounds == 2 * loop_max` parks `round_budget` on the
      next review fix. A non-cursor campaign never increments `review_rounds`, a
      gate-triage fix never increments it, and a cursor review-driven implement round
      increments it by 1.
- [x] A cursor campaign at the cap whose `loop_exhausted` also has a smaller must-fix set
      parks `round_budget`, not the auto-resume, and leaves `loop_auto_resumes` at 0.
- [x] A resume to `SPEC_WRITING` from `round_budget` sets `review_rounds` to 0 and leaves
      `loop_auto_resumes`; a loop-resetting resume from `loop_exhausted` leaves both
      `review_rounds` and `loop_auto_resumes` unchanged and clears the baseline.
- [x] `docs/product/loop/operate.md` names `spec_status` and `round_budget`, with the
      allowed resume targets from the Decision 3 table.

## Test plan

- **Automated tests:** `tests/test_thrash_brakes.py` is new and carries exactly one
  module-level marker, `pytestmark = pytest.mark.fast` (its name matches no `tui`,
  `remote`, `perf` or `integration` rule in the SPEC-0490 taxonomy, and it imports no
  `tui_harness`, `remote_loopback` or similar). It has one test group per acceptance
  criterion above: result tail; the three usage markers and the 15-minute hold; gate
  admit and `redmain.step`; retry counters; the three demotion cases and the
  not-demoted cases; the resume-target allowlist for each of the three park reasons,
  each rejected target, and abandon; the auto-resume predicate including the swapped
  title and the case-fold case; the triage-path auto-resume; the cursor round cap,
  non-cursor and gate-triage non-increment; the budget-before-auto-resume order; the
  `round_budget` resume reset; and `reset_loops` clearing the baseline only.
  `tests/test_agentic_queue.py::test_apply_close_outcomes` expects `spec_status`.
  `tests/test_agentic_divergence.py::test_e2e_gate_repeat_rework_parks` expects
  `resume_to` `SPEC_WRITING`. `tests/test_docs_two_pillars.py` keeps the park table
  complete. Run `python3 tools/test_tiers.py --check`; it exits 0.
- **Manual verification:** `nw workers check box` reports the build that contains
  `NW_AFFECTED_FULL` in `ENV_ALLOWLIST`. After the runner reloads this code, a usage
  failure writes `usage-pause.json` and holds the persona gate instead of parking
  `review_escalated`.
- **Regression guard:** existing review tests still require a test-reviewer or
  conformance major to block. The rate-limit backoff tests are unchanged.

### Test record (2026-11-16)

- `uv run pytest -q tests/test_thrash_brakes.py`: 26 passed (the last checks that `operate.md` names the three restricted parks with their targets) (usage marker pauses, retry
  counters, demotion cases, per-reason resume allowlist and abandon, auto-resume predicate,
  triage-path auto-resume, round cap and order, `round_budget` resume reset).
- `uv run pytest -q -n 4` over the queue, divergence, review, redmain, runner, security and docs
  modules (the directly related set): 550 passed. The full suite is left to gating.
- `python3 tools/test_tiers.py --check` exits 0; `python3 tools/spec_lint.py` exits 0.
- Manual verification (`nw workers check box`) was not re-run in this loop; Rollout records
  the worker update.

### As shipped (2026-11-16)

The first implementation (commit 26071e53) already carried the usage pause, demotion, resume
guard and round budget. This loop made the guard an allowlist (`queue.RESUME_ALLOWLIST`,
so `CLOSING`, `TRIAGING` and the other targets are rejected for `diverging_rework` and
`round_budget`), made a `round_budget` resume to `SPEC_WRITING` reset `review_rounds`, and
added the tests above. The park table of the full manual is now
`docs/product/loop/operate-reference.md`; `docs/product/loop/operate.md` carries a short
paragraph naming `diverging_rework`, `round_budget` and `spec_status` with their targets.

## Rollout / migration

The live worker is updated to this checkout's build, which already allowlists
`NW_AFFECTED_FULL` (SPEC-0420). This is an operational step with no code change, and it
already ran (`nw workers update box`, build `b1:4777e63f1`). The queue code takes effect
when this commit is what the running `nw` imports. Campaigns already parked
`review_escalated` on the usage message stay parked until a resume; the pause stops the
next occurrence. `review_rounds` and `loop_auto_resumes` start at 0 on old state.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated.

## Open questions

None.

## Clock Log

CLOCK-IN: [2026-11-08 Sun 10:31] via `nw idea clock-in IDEA-1033`
