---
id: SPEC-0722
title: "Apply and undo the rework park judgement"
short_title: "Park judge, apply and undo rework"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
source_idea: IDEA-1761
parent: none
depends_on: [SPEC-0719, SPEC-0710, SPEC-0214]
tags: [agentic, queue, close]
---

## Context

[SPEC-0710](./0710-park-judge-in-suggest-mode-a-read-only-deep-tier.md) records a park judge
suggestion for each `spec_status` park cause.
[SPEC-0719](./0719-applying-park-judgements-an-optional-auto-mode.md) lets a person apply and
undo `implement` and `defer` (`agentic/park_apply.py`). `rework` is still blocked as
`choice_unsupported`.

`rework` rewrites governing text while code already exists on the branch, so it can lower the bar
the work is judged against. Today's spec-review flow
([SPEC-0214](./0214-campaign-spec-review-phase-gate-the.md)) does not protect against that:

- it reviews a campaign once; after a `revise` the rewrite is accepted with no second review
  (`_spec_review_precheck`, `agentic/queue.py`);
- a campaign that already has `spec_accepted`, or is not an `idea` campaign, is never reviewed
  again;
- the reviewer does not know what the criteria said before.

## Goals / Non-goals

**Goals**
- A person can apply a recorded `rework` suggestion with `nw queue apply-judgement`, for a spec
  that is not on the base branch.
- The rewrite is accepted only by an `approve` verdict or a human waiver, after a code check.
- A person can undo it with `nw queue undo-judgement`.

**Non-goals**
- Auto mode, the `apply` list, the queue or the conductor applying anything (IDEA-1762).
- Reworking a spec that is on the base branch (that is a superseding spec).
- Applying `escalate`; undoing a merge.
- Changing spec review for campaigns with no pending rework.

## Decision

Extend `apply-judgement` and `undo-judgement` with `rework`. Apply resumes the campaign to
`SPEC_WRITING` with a note. Until the rewrite is accepted, it is reviewed with the old criteria
beside it, only `approve` or a human waiver accepts it, and code checks on every accept path that
nothing outside the named criteria got weaker. Undo restores the spec and the spec-change guard's
copy, then follows SPEC-0719's `judgement_undone` rule. There are no new settings.

## Design

### Apply

`TRANSITIONS` gains `rework: SPEC_WRITING`, so `choice_unsupported` now covers `escalate` only.
Every other row of SPEC-0719's apply check applies, including once per choice and the re-check
under the item lock. Three rows are added for `rework`:

| Code | Blocks when |
|---|---|
| `spec_on_base` | the base branch has the spec file, or any `docs/specs/` file with the spec's number |
| `rework_no_criteria` | the judgement names no criterion, or a name that is not a criterion of the spec |
| `spec_drifted` | `spec_drift` finds a governing difference between the guard's copy (`spec_at_open.md`) and the worktree spec, or that copy is not trusted |

In one state write with the transition, apply:

- appends the `applied_judgements` entry (SPEC-0719's fields, plus `commits: []` and the state
  values undo restores: `spec.sha256_at_open`, `spec_review`, `admission`);
- saves the worktree spec at apply (governing-equal to the guard's copy, by `spec_drifted`) as
  `rework_before.md`, and the guard's copy as `rework_guard.md`, both in the campaign directory,
  with each file's sha256 in the entry. `rework_before.md` therefore carries the ticks present at
  apply, which `spec_drift` ignores and the guard's copy may lack;
- sets `state.judge_rework = {cause, run_id, acs, reason, reviews: 0}`;
- adds the brief note: starts `Park judge (a model, not a person):`, gives the reason and the
  named criteria, and says to rewrite only those, keep what they ask for, tick nothing, add no
  `(post-merge)` marker, keep every Definition of done box, and leave the Test plan alone unless
  a named criterion requires a change.

It never raises a cost cap or resets a loop counter.

### While the rewrite is unaccepted

`judge_rework` being set means unaccepted. Then:

- `SPEC_WRITING` uses `revise` mode, never `amend`, whatever `admission` says.
- `SPEC_REVIEW` runs the reviewer for every campaign kind, even with an earlier `spec_accepted`.
  The one-review-per-campaign rule (`_prior_revision`) does not apply, and only `spec_review`
  events newer than the apply count (no older `approve` is reused).
- `nw queue resume`, automatic resumes and the status-based phase pick allow only
  `SPEC_WRITING` and `SPEC_REVIEW`. Abandon is unchanged.
- Every `spec_writer` brief built while `judge_rework` is set carries the apply note again (from
  `judge_rework.reason` and `acs`), plus the named criteria's old text from `rework_before.md`.
  It is added once, not duplicated. A successful write clears `pending_brief`, so without this
  the second writer run would not know the limits.

**Review request.** The campaign's `spec_reviewer` context gains a section with: the judge's
reason, marked as a model's claim; the named criteria and their text from `rework_before.md`;
the diff of Acceptance criteria, Definition of done and Test plan against that copy; and the
instruction to report as `must_fix` any criterion that is weaker, replaced or no longer asks for
the same result, and any Test plan change that no named criterion requires.

**Verdicts.**

| Result | What happens |
|---|---|
| `approve`, no `must_fix` finding, code check passes | accept |
| `approve` with a `must_fix` finding, or a failed code check | handled as `revise`; the check's problems join the brief as `must_fix` |
| `revise` | `SPEC_WRITING` with the findings, then `SPEC_REVIEW` again |
| `split` | park `spec_review_exhausted`, `resume_to: SPEC_WRITING` |
| writer leaves the spec unchanged after a non-accepting review | park `spec_review_exhausted`, `resume_to: SPEC_WRITING`, detail `the revision did not change the spec` |

After the second review since apply that does not accept (`REWORK_REVIEW_MAX = 2`, counted in
`judge_rework.reviews`), the campaign parks `spec_review_exhausted`, `resume_to: SPEC_WRITING`,
detail `rework review limit reached`, with the review's findings in the brief. Each later resume
allows one more write and review.

**Unchanged rewrite.** `validate_spec_change` reports `no change made to <path>`, which today is
retried and then parks `spec_write_failed`. While `judge_rework` is set, a `revise`-mode run
whose only problem is that one, after a non-accepting review since apply (`reviews >= 1`), parks
`spec_review_exhausted` as in the table, without a write retry (`_apply_spec_write`). When the
first write after apply changes nothing, there has been no review: the existing retry and
`spec_write_failed` park apply, and `judge_rework` stays.

**Waiver** (`nw queue waive-advisory`). While `judge_rework` is set, `classify_advisory_park`
also offers a waiver to a `spec_review_exhausted` park with `resume_to: SPEC_WRITING` from the
review limit or an unchanged rewrite, for `by: human` only. It waives only `minor` and `nit`
findings of the last review since apply, whose stored payload `_load_spec_review_for_park` loads
for both details. That review's verdict must be `revise` with at least one finding, and any
`major` or `must_fix` finding refuses, as for other advisory waivers. A `split` park is not
waivable. The other routes out are a resume to `SPEC_WRITING` and undo. The `by` refusal and
`rework_problems`, run on the spec text the waiver would commit (the waiver subsection applied
in memory), happen in `_apply_waive_advisory` before the waiver subsection, the commit or the
decision record is written.

### Code check

`rework_problems(before, after, acs, *, reviewed: bool)` in `park_apply.py` is pure and returns a list of problems.
`before` is `rework_before.md`; criteria are parsed with `postmerge.criteria`, by position.

- `after` has at least as many criteria as `before`; new ones are only appended.
- Each unnamed criterion has the same text, marker and tick at the same position.
- No criterion has a `(post-merge)` marker unless the one at that position in `before` had it.
- No criterion or Definition of done box is newly ticked; a reworded or appended criterion is
  unticked.
- Every Definition of done box of `before` is still there, in order, with the same text.
- The Test plan section is unchanged, unless `reviewed` is true: the accept rests on a review of
  that exact file or on a human waiver. Whether a named criterion requires the change is the
  reviewer's question.

It runs on every accept path while `judge_rework` is set. On a failure nothing is accepted and
the guard's copy does not change.

| Accept path | `reviewed` | On failure |
|---|---|---|
| approve (`_accept_spec`) | true | handled as `revise` (table above) |
| amend: `_finish_amend` and the unreviewed `after_revision` accept (both unreachable by the rules above, checked anyway) | false | park `spec_review_exhausted`, `resume_to: SPEC_WRITING`, problems in the detail and the brief |
| waiver (`_apply_waive_advisory`) | true | refused with the problems; nothing is written |

**Accept.** The existing path commits the spec as `accepted` and replaces `spec_at_open.md`, so
the guard compares against the new text. It also removes `judge_rework`, and the implementer's
brief says which criteria were rewritten.

### Undo

SPEC-0719's undo table and refusals apply unchanged. A full undo of `rework`, accepted or not:

1. restores the spec file to its content at the entry's `head` and commits it
   (`nw(<campaign>): undo park judge rework`);
2. restores `spec_at_open.md` from `rework_guard.md`, and `spec.sha256_at_open`,
   `spec_review` and `admission` from the entry;
3. removes `judge_rework`, the note and any rework review brief.

A missing or mismatching `rework_before.md` or `rework_guard.md` blocks with `snapshot_missing`
and changes nothing.
Then SPEC-0719's rule decides: any other difference since apply parks `judgement_undone`
(`resume_to: GATING`), else the replaced park returns. The queue records in the entry's `commits`
the shas of its own spec-write, accept, waiver and undo commits; those count only through the net
difference, so the rewrite itself does not count as a change.

For `HANDED_OFF` undo is record only and names the PR as the manual step.

### Records and surfaces

SPEC-0719's decision records (`park_judge.apply.rework`, `park_judge.undo`), events
(`judgement_applied`, `judgement_undone`) and listings cover `rework`.
`skills/nw-conduct/SKILL.md` says a conductor must not waive a spec review of a reworked spec
(`--by human` only),
and `docs/product/loop/operate.md` describes applying, reviewing and undoing a `rework`.

## Alternatives considered

- **Reuse the one-review flow** — a `revise` would accept a second rewrite nobody reviewed.
- **Review alone, no code check** — a waiver or a lenient verdict could drop a criterion.
- **Code check alone** — code cannot tell whether reworded text asks for the same result.
- **Undo by resetting the branch** — it destroys work.

## Acceptance criteria

- [x] `apply-judgement --yes` by a person on a `rework` suggestion enters `SPEC_WRITING` with the
      note; no cost cap or loop counter changes; without `--yes` nothing is written.
- [x] `spec_on_base`, `rework_no_criteria`, `spec_drifted`, `not_human` and `already_applied`
      each block and change nothing.
- [x] While unaccepted, every campaign kind gets the rewrite reviewed, and neither a resume nor
      the phase pick reaches any state but `SPEC_WRITING` and `SPEC_REVIEW`.
- [x] The review request holds the judge's reason, the named criteria, their old text, the diff
      and the `must_fix` instruction.
- [x] Only a clean `approve` or a human waiver accepts; `revise` leads to another write and
      review, never an unreviewed accept or amend, and later writer briefs still carry the note
      and old text. A waiver is offered only as *Waiver* says; a conductor's, or one failing the
      code check, is refused before any write.
- [x] `split` and the second non-accepting review park `spec_review_exhausted`, as does an
      unchanged rewrite after a non-accepting review (`_apply_spec_write`); an unchanged first
      write parks `spec_write_failed`.
- [x] Each *Code check* rule other than the Test plan rule rejects its violation on approve,
      amend and waiver; a Test plan change is rejected only on a path with no review of that file
      and no human waiver. A rejection leaves the spec unaccepted and the guard's copy unchanged,
      with the outcome in the accept-path table.
- [x] After an accept the guard's copy and `sha256_at_open` are the accepted text and close's
      spec-change guard passes.
- [x] A full undo, before or after accept, restores the spec and the guard's copy; with no other
      change it restores the replaced park, otherwise it parks `judgement_undone`.
- [x] A missing snapshot blocks undo; undo of a `HANDED_OFF` campaign only records.
- [x] Apply and undo of `rework` have their decision record, event and listing entry, and the
      conductor skill and `operate.md` describe them.

## Test plan

- **Automated tests:**
  - New `tests/test_park_rework.py` (`pytestmark = pytest.mark.fast`), with a temporary repo,
    data dir and the fake runner: apply and its new blockers, including a change under the lock;
    the resume and phase-pick limits; `idea` and `spec` campaigns reviewed despite an earlier
    `spec_accepted`; the review request content; each verdict row and the review limit;
    human and conductor waivers, each waivable and refused park and severity, and that a refused
    waiver writes no subsection, commit or decision record; a rework of a spec with ticked unnamed
    criteria and ticked Definition of done boxes is accepted with those ticks kept; the second
    writer brief holds the note and old text once; an unchanged first write and an unchanged
    rewrite after a `revise`; one case per code-check rule, on each accept path, and the Test plan
    rule with `reviewed` true and false; the guard's copy and close after accept; undo before accept, after accept, after an implement run, with
    a missing snapshot and in `HANDED_OFF`; records, events and listings.
  - Update the `tests/test_park_apply.py` case that expects `rework` to be `choice_unsupported`,
    and the conductor-skill test for the new text.
  - `python3 tools/test_tiers.py --check` exits 0 (when `tools/test_tiers.py` exists).
  - `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** on a scratch config, data dir and repo with `mode: suggest` and the
  real model backend, park an idea campaign `spec_status` with a badly worded open criterion and
  run `uv run nw queue tick` until it is judged `rework`. Run
  `nw queue apply-judgement <id> --yes`, confirm the review request and the accept, then
  `nw queue park <id> --reason test` and `nw queue undo-judgement <id> --yes`, and confirm the
  old spec text and guard copy. Record the model, cost and results here; if the judge never
  answers `rework`, set the recorded choice by hand and say so.
- **Regression guard:** `tests/test_park_apply.py`, `tests/test_park_judge.py`,
  `tests/test_agentic_spec_review_loop.py`, `tests/test_agentic_spec_review.py`,
  `tests/test_agentic_close.py` and `tests/test_thrash_brakes.py` pass.

### Test record (2026-12-27)

- `tests/test_park_rework.py` (new, `fast`) passes. `tests/test_park_apply.py` no longer expects
  `rework` to be `choice_unsupported`. The conductor-skill and `operate.md` text test is in the
  new file.
- The last run after the final edits, 668 passed: `test_park_rework`, `test_park_apply`,
  `test_park_judge`, `test_agentic_personas`, `test_agentic_decisions`, `test_thrash_brakes`,
  `test_agentic_spec_review_loop`, `test_agentic_spec_review`, `test_agentic_close`,
  `test_skills` and `test_docs_two_pillars`.
- Earlier, before the writer note and persona prompt edits, a wider run of the test files that
  touch waivers, resumes, spec review or the conductor skill had 3394 passed and 1 error in
  `test_history_fixture`, which passed on its own (189).
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- The affected-test selection and the full suite were left to gating.
- Manual verification on a scratch config, data dir and repo with `mode: suggest` and the real
  `claude` backend, profile `balanced`. The idea campaign's `spec_status` park was set up
  directly, not reached through a real close. The judge (`claude-opus-5-5`, $0.08) answered
  `rework` but named no criterion, which led to the persona prompt change below; on a fresh
  run it named `AC2` ($0.08). `apply-judgement --yes`; the writer (`sonnet`) was rejected once for
  leaving `status: in-progress` ($0.14), then rewrote only `AC2` ($0.11), keeping the ticked box.
  The review request held the old text and the diff; the reviewer (`sonnet`, $0.09) approved and
  the accept updated the guard's copy. Then `park --reason test` and `undo-judgement --yes`: back
  to the `spec_status` park, the spec and the guard's copy as before the apply, worktree clean.

### As shipped

- `agentic/personas/park_judge.md` now says that for `rework` the judge names every criterion
  that must be rewritten. Without it the real judge left `acs` empty and apply was always blocked
  by `rework_no_criteria`.
- The rework note also tells the writer to set `status: proposed`; the real writer otherwise kept
  `in-progress` and its first write was rejected.
- A rework's waiver is recorded under a new decision rule, `park_judge.waive.rework`, because
  `--by human` is accepted only for `park_judge.*` rules. `waive-advisory` without `--yes`
  refuses a non-human and a failed code check too.
- The review section is appended to the built `spec_reviewer` prompt.
- Undo of a rework (not the record-only one) also blocks with `worktree_dirty`, in the preview
  and under the item lock, so that restoring and committing never touch uncommitted or staged
  work.
- Undo fails on a `merge.regenerate` command that fails; an undeclared path a command changes is
  left in the tree, where it counts as a change since apply.

- After review (loop 1): added the undo block on a dirty worktree, and cases for a reworded
  ticked named criterion, moved Definition of done boxes, `revise_pending` admission, an approve
  older than the apply, changed snapshots, a failing regenerate during undo and a waiver preview.
  `test_park_rework`, `test_park_apply`, `test_park_judge`, `test_advisory_waiver`,
  `test_campaign_hold` and `test_skills`: 508 passed. The manual run above was not repeated.

## Rollout / migration

No state migration: `judge_rework` and the new entry fields are optional. A `rework` suggestion
recorded before this change can be applied if it is still current.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
