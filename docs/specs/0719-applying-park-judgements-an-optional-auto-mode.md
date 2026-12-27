---
id: SPEC-0719
title: "Applying park judgements by hand: apply and undo the park judge's implement and defer choices"
short_title: "Park judge, apply and undo"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
source_idea: IDEA-1683
parent: none
depends_on: [SPEC-0710, SPEC-0675]
tags: [agentic, queue, close]
---

## Context

[SPEC-0710](./0710-park-judge-in-suggest-mode-a-read-only-deep-tier.md) added the park judge in
`suggest` mode: for each `spec_status` park cause it records `defer`, `implement`, `rework` or
`escalate`, and code checks the verdict. Nothing is applied, so a person has to carry out the
choice with other commands.

[SPEC-0468](./0468-stop-queue-thrash.md) lets a plain resume of a `spec_status` park go only to
`CLOSING` (`RESUME_ALLOWLIST`, `agentic/queue.py`). Carrying out `implement` therefore needs its
own checked path.

The third part of [SPEC-0675](./0675-optional-configurable-automatic-decisions-for.md) is built
in three steps. This spec is the first: a person applies and undoes `implement` and `defer`. The
`rework` action and the auto mode are under *Split remainders*.

## Goals / Non-goals

**Goals**
- Until a person runs `apply-judgement`, behavior is what it is today.
- A person can apply a recorded `implement` or `defer` suggestion with one command, once per
  choice, after code checks that the judgement is still current.
- A person can undo it without letting unreviewed work reach close.
- Every applied judgement is listed with the judge's reason and how to undo it.

**Non-goals**
- Applying or undoing `rework` (first split remainder).
- `mode: auto`, the `apply` list, the queue applying anything, the conductor applying anything,
  the conductor's `parked.spec_status` row and the campaign page listing (second split
  remainder).
- Applying `escalate`, or answering a scope or product question.
- Ticking a box, attesting a check, editing or dropping a criterion, or adding a `(post-merge)`
  marker.
- Undoing a merge.

## Decision

Add `nw queue apply-judgement` and `nw queue undo-judgement`, for a person only. Apply carries
out the latest accepted suggestion when its choice is `implement` or `defer`. Each choice applies
at most once per campaign. Unmarked criteria are never deferred. There are no new settings.

## Design

### Commands

```
nw queue apply-judgement <campaign> [--by human|conductor] [--yes] [--json]
nw queue undo-judgement  <campaign> [--by human|conductor] [--yes] [--json]
```

Without `--yes` each prints what it would do and writes nothing. A blocked command exits 1 and
prints the codes. `--by` defaults to `human`; `conductor` is always blocked. Both commands
register shell completion.

### Apply check

A new module `agentic/park_apply.py` holds the check, the actions and the undo.
`apply_blockers(cfg, state, record, by)` is read-only and returns codes for the latest
judgement. An empty list means it may be applied.

| Code | Blocks when |
|---|---|
| `not_human` | `by` is not `human` |
| `not_suggested` | there is no judgement, or its status is not `suggested` |
| `choice_unsupported` | the choice is `rework` or `escalate` |
| `human_choice` | the record has a non-null `human` block |
| `stale` | not PARKED `spec_status`, or `_park_key` or `cause_key` differs from the record's |
| `held` | a hold or a pending park request |
| `escalation_open` | the campaign has an open escalation |
| `red_base` | `park.red_main`, or a red-base fix campaign |
| `campaign_kind` | a `merge`, `split` or `revert` campaign |
| `worktree_dirty` | tracked files have uncommitted changes |
| `already_applied` | this choice was applied on this campaign, undone or not |
| `defer_unmarked` | `defer` and an unticked criterion has no `(post-merge)` marker |
| `defer_not_recordable` | `defer` and SPEC-0675's record conditions would yield no record for some unticked criterion |
| `implement_post_merge_only` | `implement` and every named criterion is marked `(post-merge)` |

**Unmarked criteria.** That a criterion cannot be observed before merge is only the judge's
assertion (SPEC-0710), and the marker is governing text. A person who agrees adds the marker
themselves.

### Actions

Apply re-runs the check under the item lock and writes, in one state write with the transition,
an entry in `state.applied_judgements`:
`{choice, cause, run_id, at, by, status: "applied", reason, acs, to, park, head, untracked,
spec_status, undone_at, undone_by}`. `park` is the park it replaced; `head`, `untracked` (the
untracked, non-ignored files) and `spec_status` are the worktree's at apply time.

| Choice | Transition | What the queue does |
|---|---|---|
| `defer` | `CLOSING` | stores `state.judge_defer = {cause, sha256: [<unticked criteria>]}` |
| `implement` | `IMPLEMENTING` | adds a brief note from the judgement |

The transition goes through the resume path. Only this action skips the SPEC-0468 allowlist;
`nw queue resume` of a `spec_status` park is unchanged. Apply never raises a cost cap and never
resets a loop counter.

**defer.** Wherever SPEC-0675 reads `accept_postmerge` for a campaign (review marking, close
records, prompts), a `judge_defer` grant counts as on while every unticked criterion's hash is in
the grant. All other SPEC-0675 rules hold: its records, `## Post-merge checks` lines, follow-up
ideas and `nw spec postmerge`. The `how_to_check` of a record is the spec's `Check:` text, not
the judge's.

**implement.** The note starts `Park judge (a model, not a person):`, gives the reason and the
named criteria, and says: meet them by more work or by running the check; do not tick or attest
a check that was not run; do not edit, remove or mark a criterion. The queue ticks nothing, and
the campaign passes gates and review again as usual.

### Undo

`undo-judgement` acts on the latest applied entry that is not undone.

| Campaign state | Undo |
|---|---|
| `PARKED`, `QUEUED`, `WAITING` | full undo, below; the campaign ends `PARKED` |
| `HANDED_OFF` | record only: marks the entry undone; the PR is not touched |
| any active state | refused: park it first (`nw queue park`) |
| `MERGED` | refused: record the check with `nw spec postmerge`, or revert the merge |
| `ABANDONED` | refused: nothing will merge |

A hold binds as it does for `resume`, `--by conductor` is refused (`not_human`), and undo is
refused while a run is open.

Full undo removes an unused brief note. For `defer` it also removes the grant, its records and
section lines and restores `spec_status`, in a commit. Records that `accept_postmerge` itself
now supports stay, and the output says so. For `implement`, commits stay on the branch.

Then, if after that restore the worktree or any commit since `head` differs from the state at
apply time in any file but the ledger (the spec included), the campaign parks `judgement_undone`
with `resume_to: GATING`. Otherwise it returns to the replaced park. `judgement_undone` joins
`PARK_REASONS`, and `RESUME_ALLOWLIST` allows it only `GATING`, so changed work is gated and
reviewed before close. An open escalation is withdrawn.

For `HANDED_OFF` the output names the manual step: close the PR or edit its branch. A `defer`
keeps its records, so the check still gets a follow-up idea if the PR merges.

An undone entry stays in `applied_judgements` with `status: undone`. The auto mode reads it to
stop applying on that campaign.

### Records and surfaces

- Each apply and undo adds one decision record (SPEC-0301): apply is kind `resume`, rule
  `park_judge.apply.<choice>`, undo is kind `other`, rule `park_judge.undo`. The apply text
  holds the judge's reason and the undo command.
- Events `judgement_applied` (`choice, cause, run_id, by, to, undo`) and `judgement_undone`
  (`choice, cause, run_id, by, manual_step`), registered in `schemas.py` and `events.py`, and
  held by the conductor's quiet stream.
- `nw queue auto-decisions` (text and `--json`) and `nw campaign show` list every applied entry:
  choice, who, when, status, the named criteria, and `undo:` with the command or manual step for
  the current state. The reason is shown whole, newlines collapsed, as `judge's reason:`; a
  `defer` also carries "judge's assertion: not observable before merge".
- `skills/nw-conduct/SKILL.md` gets the row `parked.judgement_undone` (the human decides; do not
  resume) and says that both commands are the human's.
- `docs/product/loop/operate.md` names the `judgement_undone` park, its resume target and the two
  commands.

## Alternatives considered

- **Let the conductor apply by hand** — with no `apply` list yet, an unattended model would
  apply choices nobody configured.
- **Defer unmarked criteria by adding the marker** — it lets a model's unverifiable claim move a
  check past merge.
- **Widen the `spec_status` resume allowlist** — it would let any resume skip SPEC-0468.
- **Undo by resetting the branch** — it destroys work.

## Acceptance criteria

- [x] Without an `apply-judgement --yes` run by a person, no judgement is applied, in every
      `mode`; a tick applies nothing.
- [x] Each row of the *Apply check* table blocks with its code, a blocked attempt changes
      nothing, and `--by conductor` is blocked for apply and undo in `off` and `suggest` mode.
- [x] A park, spec, gate or review that changed after the judgement, including between check and
      write, prevents the apply.
- [x] Each choice applies at most once per campaign, `defer` included, across restarts and after
      an undo.
- [x] An applied `defer` reaches close with `accept_postmerge` off and produces SPEC-0675's
      records, section and follow-up ideas; it never defers an unmarked or ungranted criterion.
- [x] An applied `implement` enters `IMPLEMENTING` with the note; the queue changes no box,
      criterion, cost cap or loop counter; and `nw queue resume` of a `spec_status` park still
      allows only `CLOSING`.
- [x] Both commands write nothing without `--yes`, and undo accepts exactly `PARKED`, `QUEUED`,
      `WAITING` and `HANDED_OFF` (record only).
- [x] A full undo with no other change restores the replaced park and, for `defer`, removes the
      grant, records and section lines and restores the spec status.
- [x] Any other change since apply, a spec-only or uncommitted one included, makes undo park
      `judgement_undone`, which resumes only to `GATING` and is reviewed before close; the
      conductor skill and `operate.md` describe it.
- [x] Every apply and undo has its decision record and event, and `nw queue auto-decisions` and
      `nw campaign show` list it with the judge's reason and its undo, a `defer` with the
      assertion words.

## Test plan

- **Automated tests:**
  - New `tests/test_park_apply.py` (`pytestmark = pytest.mark.fast`), with a temporary repo,
    data dir and the fake runner: a tick that applies nothing in each mode; one case per blocker
    code, with `--by conductor` in `off` and `suggest`; a park changed between check and write;
    once per choice across a restart and an undo; each action end to end, `defer` through close;
    the resume allowlists; undo in every campaign state and for both choices; an `implement` run
    that changes only the spec, and one that leaves an uncommitted change, both parking
    `judgement_undone`; a `judgement_undone` resume that reaches review before close; decision
    records, events and both listings in text and `--json`; previews that write nothing.
  - Extend the existing event-schema, completion, post-merge and conductor-skill tests for the
    new events, commands, park reason and row.
  - `python3 tools/test_tiers.py --check` exits 0 (when `tools/test_tiers.py` exists).
  - `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** on a scratch config, data dir and repo with `mode: suggest`, park a
  campaign `spec_status` with one open `(post-merge)` criterion and run `uv run nw queue tick`
  with the real model backend until it is judged `defer`. Run
  `nw queue apply-judgement <id> --yes`, confirm the close writes the pending line and
  `nw queue auto-decisions` shows the reason and undo. On a second such campaign, park it after
  the apply and before close, run `nw queue undo-judgement <id> --yes`, and confirm the park,
  spec status and clean worktree. Record the model, cost and results here.
- **Regression guard:** `tests/test_park_judge.py`, `tests/test_postmerge_checks.py` and
  `tests/test_agentic_close.py` pass.

### Test record (2026-12-27)

- `tests/test_park_apply.py` (new, `fast`) passes. Added cases in `tests/test_agentic_events.py`
  (the two events), `tests/test_completion.py` (the two commands) and
  `tests/test_thrash_brakes.py` (park reason, resume target, conductor row).
- Last run, 807 passed: those files and `test_park_judge`, `test_postmerge_checks`,
  `test_agentic_close`, `test_skills`, `test_docs_two_pillars`, `test_agentic_decisions`,
  `test_agentic_personas`, `test_dashboard_campaign`, `test_cli_startup`, `test_agentic_quiet`.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- The affected-test selection and the full suite were left to gating.
- Manual verification, on scratch config, data dir and repos with `mode: suggest` and the real
  backend (`claude-opus-5-5`, judge budget $1): both campaigns parked `spec_status` from a real
  close and were judged `defer` ($0.18 and $0.10). First: `apply-judgement --yes`, the close
  merged with the pending line and `status: done`, one follow-up idea was captured, and
  `auto-decisions --all` showed the reason and undo. Second: applied, then `nw queue park
  --reason`, then `undo-judgement --yes`: back to `spec_status`, spec `in-progress`, worktree
  clean.

- After review (loop 1): added cases for a state change between check and write (apply and undo
  leave state, ledger, spec and decision log unchanged), a failed undo commit, a `defer` undone
  after a later spec edit or a reverted commit, review marking and prompts under the grant, holds
  on undo, listings of finished campaigns and an edited untracked file. `test_park_apply`,
  `test_park_judge`, `test_postmerge_checks`, `test_agentic_close` and `test_agentic_decisions`:
  308 passed. The manual run above was not repeated.

### As shipped

- Decision records were `conductor`, `queue` or `steward:<P>` only. `by: human` is now accepted
  for `park_judge.*` rules and no others (`decisions.validate_request`).
- `--by` defaults to `$NW_MAILBOX_ADDR`, then `human`, as on `nw queue resume`, so a conductor
  session that omits it is still blocked.
- "Changed since apply" is the net difference from the apply-time commit, the worktree and the
  untracked files, plus what each later commit changed. A `defer`'s own record and undo commits
  count only through the net difference.
- The decision record is written after the state write succeeds, so a blocked or failed apply
  or undo leaves none, and no note.
- The entry's `untracked` maps each untracked file to its sha256, so an edit to one counts as a
  change.
- A hold made by parking the campaign before an undo stays on the restored park.
- `implement_post_merge_only` needs at least one named criterion.
- The grant is read through `auto_decisions.accept_on`; its `close.postmerge` record names the
  undo command instead of the setting.
- `nw queue auto-decisions` lists a campaign with applied entries even when it is finished.
- Also updated: the park table in `operate-reference.md` and the conductor's "Always held" list.

## Rollout / migration

No state migration: `applied_judgements` and `judge_defer` are new and optional. A suggestion
recorded before this change can be applied if it is still current.

## Split remainders

- IDEA-1761 — Apply and undo the rework park judgement — `rework` resumes to `SPEC_WRITING` with a note, only
  for a spec not on the base branch. While it is unaccepted, the `SPEC_REVIEW` request carries the
  judge's reason, the named criteria and their text before the rewrite, and has the reviewer
  report as `must_fix` any criterion that is weaker, replaced or no longer asks for the same
  result. Only an `approve` verdict or a human waiver accepts it; a `revise` leads to another
  write and review, never an unreviewed amend. A code check runs on every accept path (approve,
  amend, waiver): unnamed criteria unchanged, no fewer criteria, no `(post-merge)` marker added,
  nothing newly ticked, reworded criteria unticked, every Definition of done box kept with the
  same text, and the Test plan unchanged unless a named criterion requires it, which review
  checks. The spec-change guard's copy becomes the accepted one. Undo restores the spec and that
  copy, then follows the `judgement_undone` rule. (needs: this)
- IDEA-1762 — Park judge auto mode — `mode: auto` and an `apply` list of `defer`, `implement`, `rework`
  (empty by default; a bad value reads as empty), a restart-safe tick apply step, and blockers
  `mode`, `not_listed` and `auto_stopped` (after any undo) that bind the queue and the conductor;
  only `--by human` skips them, and `not_human` is relaxed only that far. Unmarked criteria are
  never deferred. Also the conductor's `parked.spec_status` row, the campaign page listing and
  the mode in `operate.md`. (needs: this; Apply and undo the rework park judgement)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
