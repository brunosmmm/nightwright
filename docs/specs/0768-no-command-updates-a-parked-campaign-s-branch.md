---
id: SPEC-0768
title: A resume is refused when the campaign's worktree is half merged or holds uncommitted work
short_title: "Resume refuses a broken worktree"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1788
parent: SPEC-0651
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, resume]
---

## Context

`queue.plan_resume` and `queue.apply_resume` do not look at the campaign's worktree. On 2026-12-27
BOARDWRIGHT-0007 was resumed to `GATING` with `tests/layout.test.ts` unmerged. The implementer's
commit is `git add -A`, so such a resume can also commit conflict markers.

Only the open step checks today: it refuses a leftover rebase, and uncommitted changes to tracked
files when the branch is behind
([SPEC-0668](./0668-a-campaign-queued-after-another-dependency-starts.md)). A resume into an active
state skips open.

This spec is the first of three parts of IDEA-1788. Updating the branch on resume and a steward's
wait on the user are under *Split remainders*.

## Goals / Non-goals

**Goals**
- A resume never starts a step on a half-merged or half-rebased worktree.
- There is one stated rule for uncommitted changes to tracked files.
- A refused resume changes nothing and says which files block it and how to clear them.

**Non-goals**
- Repairing the worktree from `nw`. A person or a conductor's sub-agent does it.
- Checking untracked files.

## Decision

Every path out of `PARKED` into a working state or `QUEUED` first looks at the worktree. An
unfinished git operation or unmerged files refuse it for every target. Uncommitted changes to
tracked files refuse it except where the next step takes them up or the open step already rules on
them. The refusal names the files.

## Design

### The check

One helper in `queue.py`, `_refuse_broken_worktree(state, target)`, raises `ValueError`. It reads
the checkout at `repo.worktree`; a campaign with no checkout on disk is not checked.

| Target | Unfinished rebase, merge, cherry-pick, revert, sequence or bisect, or unmerged index entries | Uncommitted changes to tracked files |
|---|---|---|
| `IMPLEMENTING`, `DIVERGENCE_TRIAGE` | refused | allowed (an interrupted implementer leaves them, and the next one commits them) |
| `SPEC_WRITING`, `SPEC_REVIEW`, `GATING`, `REVIEWING`, `CLOSING` | refused | refused |
| `QUEUED` | refused | left to the open step (SPEC-0668 refuses them when behind) |

The operations are detected with `gitops.rebase_in_progress`, `sequencer_in_progress` and
`bisect_in_progress`, unmerged entries with `git ls-files -u`, and changes with
`status_porcelain_paths(worktree, untracked=False)`. A failing git command refuses the resume with
git's output.

The message names the campaign, the worktree, the operation if any, and every unmerged or changed
path. It says how to clear it: finish or abort the operation; for changes alone, commit or discard
them, or resume to `IMPLEMENTING` where the park allows that target, which takes them up.

### Where it runs

- `plan_resume`, so the dry run shows the refusal.
- `apply_resume`, before the decision record is written, and again under the item lock before
  `plan["under_lock"]` or any other change.
- `_waive_spec_review_finish` (target `IMPLEMENTING`) and `apply_waive_advisory` (its target),
  before either writes a decision record or a waiver commit.

CLI, TUI, dashboard, federation and park-judge resumes go through these, and show the message as
they show any other `ValueError`. The queue's own automatic resumes catch the refusal, journal it,
leave the campaign parked and finish the tick.

### Skill

`skills/nw-conduct/SKILL.md`: a refused resume is not retried as it is. The conductor sends the
worktree repair (finish or abort the operation, commit or discard the changes) to a sub-agent, then
resumes. Where only tracked changes block, it may resume to `IMPLEMENTING` instead.

### As shipped

- The check is `queue._refuse_broken_worktree`; `gitops.operations_in_progress` names the
  operation. A checkout counts as on disk when `<worktree>/.git` exists.
- Two more paths leave `PARKED` without going through `apply_resume`, and are checked too: the
  `config_invalid` recovery in the tick (journals `config_resume_refused`) and the resume phase of
  `nw queue restart` (journals `restart_resume_refused` and lists the campaign under `skipped`,
  marked `refused`). A refused restart resume also puts the reason in the park detail and in a
  ledger note, once per restart, and the command's output shows `!` instead of the green check,
  counts the campaigns left parked and prints each with its reason and `nw queue resume <id>`.
- A refused scheduled auto-resume takes the existing give-up path (`auto_resume_failed`). A refused
  cost-cap policy resume journals `cost_policy_resume_failed`, on every tick while it stays blocked.
- In both waivers the spec file's uncommitted text is left to the waiver's own stricter dirty check,
  so a retry that finds its waiver subsection uncommitted still works.
- Existing tests that resumed a dirty worktree now expect the refusal: `test_park_apply` (an edit
  between check and write; a `judgement_undone` park with uncommitted changes), `test_park_rework`
  (an uncommitted reworked spec), `test_agentic_spec_writer` (a resume after a failed rollback) and
  `test_agentic_spec_review_loop` (the tick's own dirty check now needs the edit after the resume).

## Alternatives considered

- **Refuse all uncommitted changes**: would block resuming an interrupted implementer, whose next
  run commits them.
- **Clean the worktree on resume** (abort, stash or reset): the unfinished merge may be a hand
  resolution, and the changes may be the only copy of someone's work.
- **Let the next step find out**: the implementer would commit conflict markers, and a gate run
  would be spent on a broken tree.

## Acceptance criteria

- [x] With an unfinished merge or rebase, or unmerged files, a resume is refused for every target,
      with and without `--yes`. The message names the worktree and the files, and campaign state,
      ledger, decision records and worktree are unchanged.
- [x] The same holds for an unfinished cherry-pick, revert, sequence or bisect.
- [x] Uncommitted changes to tracked files refuse a resume into `SPEC_WRITING`, `SPEC_REVIEW`,
      `GATING`, `REVIEWING` or `CLOSING`, naming the files and how to clear them.
- [x] The same changes do not refuse a resume into `IMPLEMENTING` or `DIVERGENCE_TRIAGE`, or into
      `QUEUED`, where the open step's rule applies as before.
- [x] A clean worktree, one with only untracked files, and a campaign with no checkout on disk
      resume as before.
- [x] A spec-review waiver and an advisory waiver on a blocked worktree are refused before any
      decision record or waiver commit is written.
- [x] A refused park-judge apply records no applied judgement.
- [x] A refused automatic resume leaves the campaign parked, is journaled, and the tick completes.
- [x] `skills/nw-conduct/SKILL.md` states the rule under *Skill*.

## Test plan

- **Automated tests:** `tests/test_queue_resume_worktree.py` (new,
  `pytestmark = pytest.mark.fast`), real git repositories:
  - a conflicted merge and a stopped rebase against every resumable target, dry run and apply;
  - a resolved but uncommitted merge, a cherry-pick, a revert, a multi-commit sequence and a
    bisect;
  - dirty tracked files against every target; untracked files only; clean; missing checkout;
  - a worktree that breaks between plan and apply (no decision record, no `under_lock` call);
  - both waivers (no decision record, no commit) and the park-judge apply;
  - both automatic resume call sites with a blocked worktree.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** with `uv run nw` from this worktree, run `nw queue resume <id>` without
  `--yes` on a live parked campaign with a clean worktree and check that the plan prints as before.
  Nothing is written.
- **Regression guard:** existing resume, waiver, park-judge and SPEC-0668 open tests pass; the
  queue's gates run the fast, tui and integration suites.

### Test record (2026-12-27)

- `tests/test_queue_resume_worktree.py` (new, 48 tests): passed.
- Passed after the updates listed under *As shipped*: `test_park_apply`, `test_park_rework`,
  `test_agentic_spec_writer`, `test_agentic_spec_review_loop`.
- Also passed, run as the existing resume, waiver, park-judge, restart, auto-resume and SPEC-0668
  regression set: `test_advisory_waiver`, `test_park_auto`, `test_park_judge`, `test_skills`,
  `test_identity`, `test_roadmap_map`, `test_queue_conflict_resolve`, `test_dashboard_parked`,
  `test_tui_queue_tab`, `test_federation_actions`, `test_federation_mail`, `test_campaign_hold`,
  `test_deferred_park_escalation`, `test_thrash_brakes`, `test_cost_policy_e2e` and the
  `test_agentic_*` files that resume a campaign.
- `python3 tools/test_tiers.py --check`: exit 0.
- Manual: no campaign was parked on this machine, so the dry run ran on a copy of a real campaign's
  state (IDEA-1842, its real clean checkout), set to `PARKED` in a temporary data dir.
  `uv run nw queue resume <id>` without `--yes` printed the plan, said `not written`, and changed
  no file in that data dir.
- The affected tests and the no-regressions suites were left to gating.

## Rollout / migration

No data migration. It takes effect when the runner restarts on the new code; CLI resumes use it at
once. A parked campaign with a blocked worktree needs the repair before its next resume.

## Split remainders

- IDEA-1858 — A resume updates a parked campaign's branch — `nw queue resume` of an opened campaign into
  `SPEC_WRITING`, `SPEC_REVIEW`, `IMPLEMENTING`, `GATING`, `REVIEWING` or `DIVERGENCE_TRIAGE`
  (also after a spec-review waiver) sets `base_update` and runs a queue step `update` before the
  state's own step: if the branch is behind, commit leftover tracked changes, rebase with
  generated-file regeneration, run setup and regeneration as SPEC-0668 does at open, and record it
  in the ledger. A conflict runs the close step's conflict resolver with its limits and cost cap,
  including adoption after a runner restart. A `REVIEWING` target whose head changed is gated
  first, also when an earlier update attempt parked. Failures park `rebase_conflict`,
  `base_moving` or `open_failed` with `resume_to` the step the campaign was in. `CLOSING` is left
  to the close step; `split`, `revert` and red-main kinds are excluded as in SPEC-0668. The
  `nw-conduct` skill resumes such a park on its own without asking the user (decided by
  steward:Meta-Tools on 2026-12-27), never updates a branch with raw git, withdraws an open
  escalation that only asked about such a merge, and resumes a `rebase_conflict` park to its
  `resume_to`. (needs: this; SPEC-0668)
- IDEA-1846 — A steward's reply that waits on the user reaches the dashboard — a reply from a `steward:<P>` to
  the conductor about a parked campaign needs `--needs-user yes|no`; `no` with "asking the user"
  or "waiting for the user" in the text is refused. With `yes`, the send first opens a human-only
  escalation (kind `steward_asks`), one per cause, listing the parked campaigns, with the reply's
  text, options and recommendation, and without duplicating an open human record. It is grouped,
  pruned, withdrawn by a later `no` reply and shown (`park_view`, inbox) as `steward_silent`
  records are, and a `yes` reply is not an answer under SPEC-0718. The record has every field a
  `steward_silent` record has: `steward`; `asked_at` = the time of the reply; `questions` = the
  ids of the conductor questions the reply answers or that are pending for its campaigns; `parks`
  = `{cid: {at, line}}`; `intro` naming the steward and saying it waits for you; `asked` = the
  reply text; `question` is built from these by the same `_text`, so pruning keeps the reply.
  Tests include that an earlier `answer` mail does not withdraw the record and that pruning one of
  two campaigns keeps the reply text. The `nw-steward` skill states the flag rule.
  (needs: SPEC-0718)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
