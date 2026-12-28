---
id: SPEC-0820
title: "nw queue amend: accept a human-ordered edit of a campaign's accepted spec"
short_title: "Amend a campaign's accepted spec"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1211
parent: none
kind: feature
tags: [agentic, queue, spec, close]
---

## Context

At open or at acceptance the queue keeps a copy of the spec in the campaign folder
(`spec_at_open.md`, hash `spec.sha256_at_open`). At close, `spec_guard`
(`src/nightwright/agentic/close.py`, [SPEC-0186](./0186-spec-change-guard-at-close-no-merge-when-the.md))
refuses any change to the worktree spec beyond ticks, `status:` / `updated:`, Test record,
As shipped and the Clock Log.

The copy is replaced only when a spec is accepted, and by the `revise_pending` amend
(`_finish_amend`, [SPEC-0279](./0279-spec-revisions-must-not-depend-on-a-steward-a.md)). So when
the human decides to change an accepted spec while its campaign is unfinished, the change cannot
be recorded. The finished work fails `spec-changed`, and a resume to `SPEC_WRITING` or
`SPEC_REVIEW` can park `spec_review_exhausted`. This stranded SPEC-0537, and on IDEA-1910 /
SPEC-0793 the campaign had to be abandoned and its branch merged by hand.

## Goals / Non-goals

**Goals**
- One command records a human-ordered change to a campaign's accepted spec and lets the campaign
  finish with it.
- The change, who made it and why are in the campaign's history.
- The changed text is built, gated and code-reviewed like the rest of the spec.

**Non-goals**
- Loosening the close-time guard: an edit that nobody amended still fails `spec-changed`.
- A new spec review of the amended text: the human's decision is the acceptance.
- Writing the amendment. The human, or the conductor on the human's order, edits the spec file
  in the campaign's worktree first.
- Changing what a resume to `SPEC_WRITING` or `SPEC_REVIEW` does.
- Specs of finished campaigns: a `done` spec is still changed by superseding it.

```nw-picture
part: Queue
picture: none
```

## Decision

Add `nw queue amend CAMPAIGN --reason TEXT`. It takes the spec as it stands in the campaign's
worktree as the new accepted text: it commits it, replaces the campaign's copy and hash, records
a `spec_amend` event and resumes the campaign to `IMPLEMENTING`. It runs only on a `PARKED`
campaign (park a running one first with `nw queue park`). Only the human, or the conductor acting
on the human's order, may run it. No spec writer or spec reviewer runs.

## Design

### Command

`nw queue amend CAMPAIGN --reason TEXT [--rule ID] [--by ACTOR] [--yes] [--json]`, in
`agentic/cli_queue.py`. Like `resume`, it is a dry run unless `--yes`. It prints the diff of the
governing changes and the criteria it will untick. `--json` emits `nw.queue.amend.v1` with
`campaign`, `from_sha`, `diff`, `unticked`, `to`, `by` and `written`.

`--reason` is required and records the human's decision. The actor is resolved as for `resume`
(`--by`, else `$NW_MAILBOX_ADDR`, else `human`). `human` passes no `--rule`. `conductor` must
pass `--rule` (normally `parked.amend`), and `--reason` is written as its decision record
(kind `resume`).

### Refusals

All are checked at planning, so the dry run shows them, and nothing is written:

- `NW_PERSONA_RUN` or `NW_PERSONA` is set (an agent run may not accept its own spec, whatever
  `--by` says). This stops accidents and is not a security boundary.
- the actor is neither `human` nor `conductor`, or `--reason` is blank;
- the campaign is not `PARKED` (the message names `nw queue park`);
- the hold, unfinished-rework (`judge_rework`) and broken-worktree refusals of `resume`;
- there is no trusted copy (`sha256_at_open`), or its `status:` is not `accepted` or
  `in-progress`: nothing has been accepted yet;
- the worktree spec is missing or unreadable, its front matter is not a mapping, its `id`,
  `size` or `tone` differ from the copy's, or its `status:` is not `accepted`, `in-progress` or
  `done` (an unaccepted writer revision stays `proposed`);
- `spec_drift` of the copy and the worktree spec is empty: there is nothing to amend.

### Applying

`plan_amend` and `apply_amend` in `agentic/queue.py` reuse `plan_resume` / `apply_resume` with
target `IMPLEMENTING` and `reset_loops`. The park's resume-target allowlist
(`RESUME_ALLOWLIST`) does not apply, because a changed spec is a new design basis; the
allowlist of `nw queue resume` is unchanged. The work below runs in `apply_resume`'s
`under_lock` hook, so the state is written once:

1. Re-run the refusals and check that the worktree spec still has the bytes that were planned.
2. Untick every ticked Acceptance criteria box whose criterion text (box and whitespace ignored)
   is not in the copy, since new or reworded text has not been verified. If a box was unticked
   and `status:` is `done`, set it to `in-progress`.
3. Run the merge `regenerate` entries and commit only the spec and the regenerated files as
   `nw(<campaign>): amend <spec id> — <first line of the reason>`. An edit that is already
   committed needs no new commit.
4. Replace `spec_at_open.md` and `sha256_at_open` with the committed bytes
   (`_replace_spec_at_open_snapshot`). This is the last step that can fail; if anything after it
   raises, the previous copy is restored. A process killed in between leaves an untrusted copy,
   which close refuses.

The same write:

- replaces `pending_brief` with an empty human brief that keeps the earlier human notes, so an
  old "revert the spec" fix brief cannot reach the implementer (gates and review find any other
  open findings again);
- turns `admission: revise_pending` into `after_revision`, so no writer amends it again;
- sets `counters.review_rounds` to 0.

The resume note tells the implementer that the accepted spec was amended, with the reason and
the diff (cut at the length the `spec-changed` gate uses), and to check the changed criteria.
The reason alone goes into `human_notes`
([SPEC-0795](./0795-a-human-s-park-note-can-be-lost-before-the-spec.md)).

The `spec_amend` event (`from_sha`, `to_sha`, `reason`, `unticked`) is added to
`agentic/schemas.py`, carries `by`, comes before `resume`, and is shown in the campaign
timeline like other transitions.

### After a failed amend

A refusal or a failed commit or copy write leaves the campaign `PARKED` with the old copy, and
the command can be run again. A later change, including one that arrives from the base branch,
takes another `amend`.

### Conductor skill

`skills/nw-conduct/SKILL.md` says: when the human orders a change to the accepted spec of an
unfinished campaign, park it if needed, edit the spec in its worktree, and run
`nw queue amend <id> --by conductor --rule parked.amend --reason "<the human's words>" --yes`.
Never amend without the human's order, including to get past a `spec-changed` failure caused by
an agent's edit.

## Alternatives considered

- **Run the spec writer in amend mode** — the human's text already exists; a writer run costs
  money and can change what was ordered.
- **Refresh the copy automatically when a decision record exists** — an unrelated decision would
  accept an agent's edit.
- **Resume straight to `CLOSING`** — the new text would merge without gates or review against it.
- **Keep the ticks** — a reworded criterion would pass the close audit unverified.

## Acceptance criteria

- [x] On a `PARKED` campaign whose worktree spec has a changed criterion, `nw queue amend` with
      `--yes` leaves the campaign resumed to `IMPLEMENTING`, the change committed,
      `spec_at_open.md` and `sha256_at_open` equal to the committed spec, and `spec_guard`
      passing.
- [x] It works for an uncommitted and for an already committed edit, and the commit holds only
      the spec and regenerated files.
- [x] Without `--yes` the command prints the diff and writes nothing: no commit, state, event or
      decision record.
- [x] Each refusal under *Refusals* exits non-zero with its reason and writes nothing.
- [x] Ticked new or reworded criteria are unticked and unchanged ones keep their ticks; a
      `done` status with an unticked box becomes `in-progress`.
- [x] A campaign parked for a reason whose `RESUME_ALLOWLIST` excludes `IMPLEMENTING`, and one
      parked `spec_review_exhausted`, can both be amended, while `nw queue resume` still refuses
      the former.
- [x] After an amend the brief holds no earlier fix brief or `must_fix` entry, keeps earlier
      human notes and carries the reason and diff; `human_notes` has the reason; loop counters
      and `review_rounds` are reset; `revise_pending` admission is `after_revision`.
- [x] The history has a `spec_amend` event with both hashes, the reason, the unticked criteria
      and the actor; a conductor's amend also has a decision record.
- [x] A failure while writing the copy, or after it, leaves the campaign `PARKED` with the
      previous trusted copy.
- [x] An edit made after an amend still fails `spec-changed`.
- [x] `skills/nw-conduct/SKILL.md` describes when and how to run the command.

## Test plan

- **Automated tests:** new `tests/test_agentic_spec_amend.py`, with
  `pytestmark = pytest.mark.fast`, using the campaign helpers of `tests/test_agentic_e2e.py`.
  It removes `NW_PERSONA_RUN`, `NW_PERSONA` and `NW_MAILBOX_ADDR` from the environment except
  where a case sets them. It asserts:
  - the applied amend for uncommitted and committed edits, the commit's file list, the copy and
    hash, the passing guard and the resumed state;
  - the dry run writes nothing;
  - one case per refusal;
  - unticking and the status change;
  - an allowlisted park and a `spec_review_exhausted` park;
  - the brief, notes, counters, admission, event and conductor decision record;
  - a forced copy-write failure and a forced failure after it;
  - a later unamended edit fails the guard;
  - the conductor skill names `nw queue amend`.
- **Regression guard:** `tests/test_agentic_spec_drift.py` and
  `tests/test_queue_resume_worktree.py` pass, and `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.

### Test record (2026-12-27)

Ran `uv run pytest -q` on `tests/test_agentic_spec_amend.py`, `tests/test_agentic_spec_drift.py`,
`tests/test_queue_resume_worktree.py`, `tests/test_completion.py`, `tests/test_advisory_waiver.py`,
`tests/test_test_waits.py`, the TUI campaign model tests, the conductor guard, brief and decision
tests: all pass. `python3 tools/test_tiers.py --check` exits 0 and `python3 tools/spec_lint.py`
passes. The affected tests were left to the queue's gates.

All in `tests/test_agentic_spec_amend.py`:

- AC1: `::test_an_uncommitted_edit_is_committed_alone_and_trusted`
- AC2: the same test and `::test_an_already_committed_edit`
- AC3: `::test_the_dry_run_shows_the_change_and_writes_nothing`
- AC4: `::test_every_refusal_writes_nothing`, `::test_a_spec_edited_after_planning_is_refused`
- AC5: `::test_new_and_reworded_criteria_are_unticked_and_done_becomes_in_progress`,
  `::test_done_stays_only_with_every_box_ticked`
- AC6: `::test_the_park_allowlist_does_not_apply`
- AC7, AC8: `::test_the_brief_counters_event_and_decision` (cut diff:
  `::test_a_long_diff_is_cut_in_the_note`)
- AC9: `::test_a_failure_leaves_the_previous_trusted_copy`,
  `::test_a_failed_commit_puts_the_files_back`; a failure after the state write keeps the new copy:
  `::test_a_failure_after_the_state_write_keeps_the_new_copy`
- AC10: `::test_a_later_unamended_edit_still_fails_the_guard`
- AC11: `::test_the_conductor_skill_says_when_and_how`

The default actor, `--json --yes` and a multi-line reason:
`::test_the_actor_defaults_from_the_mailbox_address`,
`::test_an_applied_amend_as_json_with_a_multi_line_reason`.

## Rollout / migration

No data moves. It works on campaigns opened before this change, since they already have the copy
and hash. A campaign already stranded this way, such as SPEC-0537's, can be amended once this is
merged if it is still `PARKED` and its worktree holds the amended spec with an accepted status.

### As shipped

- The regenerate step also runs the implicit ledger entry of
  [SPEC-0399](./0399-pr-mode-with-auto-merge-merge-policy-pr-opens-a.md), as close does. It commits only the spec
  and the declared generated files. A command that changes another, until then clean, file refuses
  the amend and that file is put back, also when a command fails. Other uncommitted work is left
  alone.
- `done` becomes `in-progress` when any Acceptance criteria box is unticked, including a new one
  added unticked.
- An amend that makes a commit also records a `commit` event, before `spec_amend`.
- A campaign the human parked is held by the human
  ([SPEC-0631](./0631-a-request-to-hold-a-campaign-must-always-win.md)), so the conductor cannot
  amend it. The skill row has the conductor park under its own name when it parks for an amend.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
