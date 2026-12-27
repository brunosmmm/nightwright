---
id: SPEC-0768
title: A resume updates a parked campaign's branch, refuses a broken worktree, and a wait on the user reaches the dashboard
short_title: "Resume updates a parked branch"
status: proposed
owner: user
created: 2026-12-27
source_idea: IDEA-1788
parent: SPEC-0651
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, resume]
depends_on: [SPEC-0668, SPEC-0718]
---

## Context

On 2026-12-26 four boardwright campaigns parked on a test that main fixed soon after. No `nw`
command brought a parked branch up to its base. The conductor tried plain git, was denied, and the
work stayed stopped for hours.

- [SPEC-0668](./0668-a-campaign-queued-after-another-dependency-starts.md) rebases an existing
  checkout in the open step only. `queue.apply_resume` into `SPEC_WRITING`, `SPEC_REVIEW`,
  `IMPLEMENTING`, `GATING`, `REVIEWING` or `DIVERGENCE_TRIAGE` skips open, so the branch keeps its
  old base (SPEC-0476 was 165 commits behind). The close step rebases, with the conflict resolver.
- `plan_resume` and `apply_resume` do not look at the worktree. BOARDWRIGHT-0007 was resumed to
  `GATING` with `tests/layout.test.ts` unmerged. The implementer's commit is `git add -A`, so such a
  resume can also commit conflict markers.
- A steward answered a park question with "I am asking the user" in its own chat.
  [SPEC-0718](./0718-a-question-to-a-steward-nobody-is-running-for-is.md) counted that as answered,
  and nothing reached the dashboard. The skill rule of
  [SPEC-0704](./0704-everything-assigned-to-the-human-appears-under-needs-you.md) has no check.

## Goals / Non-goals

**Goals**
- A resumed campaign starts its step from the current base, with no human input and no raw git.
- A resume never starts a step on a half-merged or half-rebased worktree.
- A steward's "this waits for the user" is on the dashboard when the mail is sent.

**Non-goals**
- Updating a branch while the campaign stays parked. The update is part of the resume.
- `split`, `revert` and red-main campaigns: SPEC-0668's update does not apply to them, and this one
  does not either. Their close step rebases as today. `merge` campaigns resume only to `CLOSING` or
  `QUEUED`, which already update.
- Resuming by itself when main fixes a failure. The conductor decides to resume.
- Reading a steward's chat session.

## Decision

`nw queue resume` updates the branch. There is no new command. A resume of an opened campaign into
an active step first runs a queue step, `update`, which does what SPEC-0668 does at open and, on a
conflict, runs the close step's conflict resolver. The campaign then continues at the step it was
parked from; a review whose branch changed is gated again first. A resume into `CLOSING` is left to
the close step, which already does this.

The conductor uses it on its own, without asking the user (decided by steward:Meta-Tools on
2026-12-27): the change stays on the campaign's own branch and is gated again.

A resume is refused, with the files named, when the worktree has an unfinished git operation or
unmerged files. A steward's reply to a park question must say whether it waits on the user; if it
does, sending the reply opens the dashboard question.

This amends SPEC-0668 (the update also runs on resume, with the resolver) and SPEC-0718 (a reply
that waits on the user is not an answer).

## Design

### 1. Refusing a resume

One helper in `queue.py`, `_refuse_broken_worktree(state, target)`, raises `ValueError`. It runs in
`plan_resume` (so the dry run shows it), again in `apply_resume` under the item lock, and in
`_waive_spec_review_finish`, the other path out of `PARKED`. CLI, TUI, dashboard, federation and
park-judge resumes go through these. A campaign with no checkout on disk is not checked.

| Target | Unfinished rebase, merge, cherry-pick, revert, sequence or bisect, or unmerged index entries | Uncommitted changes to tracked files |
|---|---|---|
| `IMPLEMENTING`, `DIVERGENCE_TRIAGE` | refused | allowed (an interrupted implementer leaves them) |
| `SPEC_WRITING`, `SPEC_REVIEW`, `GATING`, `REVIEWING`, `CLOSING` | refused | refused |
| `QUEUED` | refused | left to the open step (SPEC-0668 refuses them when behind) |

The message names the operation, the worktree and every unmerged or changed path, and says how to
clear it: finish or abort the operation; for changes alone, commit or discard them, or resume to
`IMPLEMENTING`, which takes them up. Untracked files do not count. The queue's own automatic resumes
catch the refusal, journal it, leave the campaign parked and finish the tick.

### 2. The `update` step

`apply_resume` and `_waive_spec_review_finish` set `state["base_update"]` when the target is
`SPEC_WRITING`, `SPEC_REVIEW`, `IMPLEMENTING`, `GATING`, `REVIEWING` or `DIVERGENCE_TRIAGE`, the
kind is one SPEC-0668 updates, and the checkout exists. It holds `resume_to` and, once the step has
run, `head_before`. An unfinished earlier `base_update` keeps its `head_before`; its resolver
record and counters are reset. Any other target removes the key. `plan_resume` reports
`updates_branch: true|false`, and the printed plan says the branch is updated first when behind.

`next_step` returns `Step("update")` while `base_update` is set, before the state's own step,
including after a wait for a slot. The step runs no persona and costs nothing:

1. Record `head_before` if absent.
2. If the branch is behind the start ref (`_open_start`, so `pr` and `draft-pr` fetch) and tracked
   files have uncommitted changes (possible only for the targets that allow them), commit them as
   `nw(<id>): uncommitted work at resume` (`git add -u`, with the project's commit trailer).
3. Call `_refresh_resumed_checkout`: rebase with generated-file regeneration, then setup,
   regeneration and `base_sha_at_open`. It is changed to return a conflict as data (start ref, sha,
   paths, pre-rebase head) so the open step keeps its message and this step can dispatch the
   resolver. Its ledger finding (`gate: rebase`) reads "at resume" here.
4. Set `repo.head`, and handle the `spec_at_open` snapshot as open does after its rebase, through
   one shared helper.
5. Remove `base_update`. If `resume_to` is `REVIEWING` and the head differs from `head_before`, move
   to `GATING` (reason `base_updated`), so the change is gated and then reviewed with a full packet.

A branch that is not behind passes through with no finding. A step interrupted by a runner stop
runs again.

**Conflict.** `_dispatch_resolver` writes the resolve record to `base_update.resolve`, and the next
plan is `Step("resolve")`. One helper returns the holder of the record and its attempt counters,
`base_update` when set and `closing` otherwise; `next_step`, the cost-cap check, `_do_resolve`,
`_apply_resolve` and restart adoption (SPEC-0750) use it. The limits, the cost cap and the
verification are the close step's. A verified resolution records `rebase_resolved`, keeps the
campaign in its state and runs `update` again, which finishes setup and regeneration. A resolver run
from `GATING` holds no campaign slot, as `GATING` does not.

**Failure.** When the resolver is off or spent, the campaign parks `rebase_conflict`; after too many
moving-base resolutions, `base_moving`. A fetch, setup, regeneration or other git failure parks
`open_failed`. Each has `resume_to` set to the step the campaign was in, not `CLOSING` or `QUEUED`.
No new park reason, config key or ledger event type.

### 3. A reply that waits on the user

A **park reply** is a `nw mailbox send` from a local `steward:<P>` to `conductor`, of kind `answer`
or with `--re` a conductor question, where a campaign it or the question names is `PARKED`.

- A park reply needs `--needs-user yes|no`; without it the send is a usage error that explains both.
  The flag is stored as `needs_user` and is a usage error on any other message.
- With `no`, a text matching (ignoring case) `ask/asks/asking/asked` or `wait/waits/waiting for/on`
  followed by `(the) user` or `(the) human` is refused: send with `yes`, or reword.
- With `yes`, the send opens a human-only escalation (kind `steward_asks`, topic `scope`) before it
  appends the mail; if that fails, nothing is sent. It has no campaign binding, lists the parked
  campaigns in `campaigns`, and carries the project, the cause key, the reply text as the question,
  and `--option` / `--recommend` (now allowed on such a reply; without them the SPEC-0718 default
  options). Campaigns already in an open human record are left to it; when all are, no record is
  opened and the output names the record.
- `steward_questions` treats `steward_asks` records as it does `steward_silent` ones (`park_view`
  owner `human`, the drilldown, one "Needs you" card, pruning, no second record for the same park,
  the steward's `info` mail on the answer).
- A reply with `needs_user: true` is not an answer: it does not withdraw a record or end a pending
  ask. A later reply with `--needs-user no` withdraws an open record as today.

### 4. Skills

`skills/nw-conduct/SKILL.md`: when a park's cause is fixed on main, or its branch is behind, resume
it (with the usual `--decision` and `--rule`); the resume updates the branch. Never update a branch
with raw git, never ask the user before this, and withdraw an open escalation that only asked
whether to do it. On a refused resume, send the worktree repair to a sub-agent. The
`parked.rebase_conflict` row resumes to the park's `resume_to`.

`skills/nw-steward/SKILL.md`: every park reply carries `--needs-user`; "I am asking the user" is
`--needs-user yes`, with the options.

## Alternatives considered

- **A separate `nw queue update` command** — a second thing to remember before every resume, and the
  forgotten case is the one that failed.
- **Rebase inside the `resume` command** — setup and the resolver are long, and the resolver is a
  paid run that belongs to the runner.
- **Refuse all uncommitted changes** — would block resuming an interrupted implementer, whose next
  run commits them.
- **Detect a wait on the user from the text alone** — misses phrasings such as a person's name. The
  required flag is the check; the pattern only catches a contradiction.

## Acceptance criteria

- [ ] A resume into `IMPLEMENTING` or `GATING` of a branch behind its base rebases it before the
      step runs, runs setup and regeneration, and records a `gate: rebase` finding with both heads.
- [ ] The same holds for `SPEC_WRITING`, `SPEC_REVIEW` and `DIVERGENCE_TRIAGE`, and after a
      spec-review waiver; under `pr` the start ref is the fetched remote base.
- [ ] A resume into `REVIEWING` whose branch changes is gated before review, also when a first
      update attempt parked after the rebase. An unchanged branch goes straight to review.
- [ ] A current branch resumes to its step with no rebase, finding or extra run.
- [ ] A resume into `CLOSING` adds no `update` step, and the close rebases a behind branch.
- [ ] A conflicting update runs the conflict resolver; a verified resolution records
      `rebase_resolved` and the campaign continues at its step. This also works when a new runner
      adopts the resolver run.
- [ ] With the resolver off or failed twice, the campaign parks `rebase_conflict` with `resume_to`
      the step it was in.
- [ ] A setup or fetch failure in `update` parks `open_failed` with that `resume_to`.
- [ ] A resume with an unfinished merge or rebase, or unmerged files, is refused for every target,
      names the files, and changes nothing (dry run and `--yes`).
- [ ] Uncommitted tracked changes are refused for the targets in the table and allowed for
      `IMPLEMENTING` and `DIVERGENCE_TRIAGE`, where a behind branch gets them committed before the
      rebase.
- [ ] A refused automatic resume leaves the campaign parked and the tick completes.
- [ ] A park reply without `--needs-user` is refused; so is `--needs-user no` with "asking the user"
      in the text. Other mail needs no flag.
- [ ] A park reply with `--needs-user yes` puts one card listing its campaigns under "Needs you",
      makes their park owner `human`, and withdraws no `steward_silent` record. An existing open
      human record is not duplicated.
- [ ] A later `--needs-user no` reply withdraws the `steward_asks` record.
- [ ] Both skills state the rules of §4.

## Test plan

- **Automated tests:**
  - `tests/test_queue_resume_update.py` (new, `pytestmark = pytest.mark.fast`), real git
    repositories and fake personas: each update target behind and current; `REVIEWING` to
    `GATING`, including after a failed setup; `CLOSING`; `pr` policy; resolver success, adoption,
    failure and opt-out; setup failure; dirty `IMPLEMENTING` behind; the refusal table with a
    conflicted merge, a stopped rebase and dirty files, dry run and apply; a refused automatic
    resume.
  - `tests/test_steward_needs_user.py` (new, `pytestmark = pytest.mark.fast`): flag required,
    pattern refusal, record contents, no duplicate, `steward_silent` kept, later `no` withdraws,
    `park_view` and inbox.
  - `tests/test_queue_conflict_resolve.py`: the SPEC-0668 open cases still pass.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** with `uv run nw` from the worktree, run `nw queue resume <id>` without
  `--yes` on a live parked campaign and check that the plan states whether the branch is updated, or
  names the files that block it. Nothing is written.
- **Regression guard:** existing resume, close-resolver and steward-question tests pass; the queue's
  gates run the fast, tui and integration suites.

## Rollout / migration

No data migration: `base_update` and `needs_user` are optional. It takes effect when the runner
restarts on the new code. Campaigns parked before that get the update on their next resume. A
steward session with the old skill gets the usage error, which names the flag.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
