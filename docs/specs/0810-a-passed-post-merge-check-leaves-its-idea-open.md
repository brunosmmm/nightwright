---
id: SPEC-0810
title: A passed post-merge check closes its idea and releases what waits for it
short_title: "Passed check closes its idea"
status: done
owner: user
kind: feature
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1959
parent: none
---

## Context

With `accept_postmerge` on ([SPEC-0675](./0675-optional-configurable-automatic-decisions-for.md)),
a merged campaign files one idea per post-merge check, titled
`Run post-merge check AC<n> of SPEC-NNNN [postmerge <campaign> AC<n>]`
(`capture_followups`, `src/nightwright/agentic/auto_decisions.py:376`). The campaign keeps a
record of it in `deferrals` (`key`, `idea_id`).

`nw spec postmerge … --passed` only edits the spec file. Nothing reads the result back, so the
check idea stays open. The wait rule for an idea (`_idea_itself_met`,
`src/nightwright/agentic/queue.py`) looks at the idea's campaign and spec, and a check idea
usually has neither. An item that waits for it therefore stays blocked: IDEA-1930 waited on
IDEA-1941 on 2026-12-27 after the passed result was on main. Closing the idea alone would not
help, because the wait rule does not read the idea's state.

## Goals / Non-goals

**Goals**
- A check idea whose `passed` line is on the project's main branch counts as finished for waits.
- The same idea is closed, with a pointer to the line.
- A `failed` or `pending` line leaves the idea open and the wait in place.

**Non-goals**
- Changing how a result is recorded (`nw spec postmerge` still edits the file and does not commit).
- Running the check.
- Reopening an idea when a passed result is later reverted or edited away.
- Changing how waits treat other ideas, including a check idea closed by hand with no passed line.

## Decision

The runner's tick reads the spec of every merged campaign that has an unsettled check record, as
committed on the project's main branch. When it finds the record's `passed` line there, it marks
the record as passed and then closes the check idea as `RESEARCHED`, with a reason and a Log line
that point to the result. The idea wait rule treats an idea named by a passed record as met.
Uncommitted edits and results that exist only on another branch do not count.

## Design

```nw-picture
part: Queue
picture: none
```

**Finding results** (new function next to `settle_followups` in `auto_decisions.py`).

- Candidates: campaigns in `MERGED` with a `deferrals` record that has an `idea_id` and no
  `closed` mark.
- "Main" is `repo.base` of the campaign state, in the repository `repo.root`. Both
  `refs/heads/<base>` and `refs/remotes/origin/<base>` are read (the second covers a PR merged on
  the remote and fetched but not yet in the local branch). No fetch is made.
- The text is `git show <ref>:<spec.rel_path>` (`gitops.git(..., check=False)`), never the
  checkout's file. One read per repository, ref and path in a pass.
- A record passes when `PM.entries` of that text has a `passed` line with the record's `key`
  **and** the campaign's id. A missing ref or file, or a git error, leaves the record as it is
  for the next tick.

**Record.** A passing record gets `passed: {date, ref}` (from the line and the ref that held it),
saved before the idea is touched. A record that already has `passed` is not read from git again.

**Closing the idea.**

- The idea is closed only if its heading contains `[postmerge <campaign> <key>]` of the record.
  An idea with this id and no marker is not written to; the record gets `closed: true`. The
  marker is checked on the same entry that `close_idea` would write, and on a retry too.
- If the idea has a campaign that is not terminal, it is not closed yet. A later tick closes it
  once that campaign is terminal. The wait is released either way.
- If the idea is open (an active idea state), call `explore.close_idea(cfg, idea_id,
  "researched", reason=…)`. The reason is
  `post-merge check AC<n> of SPEC-NNNN passed <date>: <rel_path>, section "Post-merge checks", on
  <ref>`. `close_idea` writes it as `:CLOSE_REASON:` and as a Log line.
- An idea that is already closed or cannot be found is left as it is.
- Then set `closed: true` on the record and add a `note` event to the campaign naming the idea.
- A failure to close stores `close_error` on the record, adds one `major` `bookkeeping` finding
  for it (no repeat while `close_error` stays), and is retried. A retry also calls `close_idea`
  for an idea that the failed attempt already left closed.

**Tick.** `_tick` runs this before it evaluates the waits of queued items (before
`resolve_dependency_conflicts`), so an item can start in the same tick that finds the result. An
exception is journaled as `postmerge_settle_failed` and never ends the tick. One campaign's error
does not stop the others, as in `settle_followups`. The first tick after this ships also handles
results that are already on main.

**Wait rule.** In `queue.py`, when `_idea_itself_met` would answer "not met", it first asks
whether a campaign's `deferrals` record has this `idea_id` (compared with `_canon_id`) and
`passed`. If so the answer is met, with no spec id. This needs no git and no open idea, so it
holds after the idea is archived, and it also covers a check idea that has a campaign of its own.
Ids can be reused: if the idea is found and its heading does not contain
`[postmerge <that campaign> <key>]`, the record is ignored. All users of `after_whys` / `after_met`
(admission, `nw queue add`, the roadmap) get the same answer.

## Alternatives considered

- **`nw spec postmerge` closes the idea** — the result is not on main at that moment, and it may
  be recorded in a worktree that is never merged.
- **The wait rule treats any closed idea as met** — changes waits for every dropped idea.
- **Read git inside the wait rule** — waits are evaluated per queued item and on each dashboard
  refresh; the stored mark is cheaper.

## Acceptance criteria

- [x] With a `passed` line for a record's key and campaign committed on the base branch, one tick
      closes the check idea as `RESEARCHED`; `:CLOSE_REASON:` and the Log name the spec file, the
      criterion, the date and the ref.
- [x] An item whose `after` names that idea is no longer blocked, in the same tick.
- [x] A `pending` or `failed` line leaves the idea open and the item blocked. A `failed` line
      later replaced by `passed` on the base branch closes it.
- [x] A passed line that is only in the working tree, only on another branch, or names another
      campaign changes nothing.
- [x] A passed line that is only on `origin/<base>` counts.
- [x] The wait stays met after the closed idea is archived, and for a check idea that has a live
      campaign; that idea is closed only after the campaign is terminal.
- [x] An idea whose id matches a passed record but whose heading lacks the record's marker is
      not closed or rewritten, and its waits are judged by the ordinary rules.
- [x] A check idea already closed by hand is not rewritten, and its wait is released.
- [x] A failing close yields one `major` `bookkeeping` finding, does not stop the tick or other
      campaigns, and succeeds on a later tick with the reason written.
- [x] A merged campaign whose result was recorded before this shipped is handled by the first
      tick.

## Test plan

- **Automated tests:**
  - `tests/test_postmerge_checks.py`: a temporary repository with a base branch, a merged campaign
    with records, and real idea files. Cases: passed (closed, reason, record marks, note event),
    pending, failed then passed, uncommitted, other branch, other campaign id, `origin/<base>`
    only, live campaign on the check idea, reused id without the marker (idea file unchanged),
    closed by hand, close failure and retry, one
    campaign's error not stopping another, result present before the first pass, and a tick that
    releases a waiting item.
  - `tests/test_idea_after.py`: the wait rule with a passed record (no idea campaign, archived
    idea, live campaign), without one, and with a reused id whose heading lacks the marker.
  - Both modules already have their speed-tier marker.
- **Manual verification:** none.
- **Regression guard:** the existing tests in the two files still pass, and the project's gates
  pass.

### Test record (2026-12-27)

`uv run pytest tests/test_postmerge_checks.py tests/test_idea_after.py tests/test_test_waits.py`:
141 passed. `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` pass. The
affected tests and the other tiers were left to gating.

`PMC` is `tests/test_postmerge_checks.py`, `IA` is `tests/test_idea_after.py`.

- AC1: `PMC::test_a_passed_line_on_base_closes_the_check_idea_once`,
  `PMC::test_each_check_of_a_campaign_is_settled_by_its_own_line` (two checks, one campaign),
  `PMC::test_the_passed_mark_is_stored_before_the_idea_is_closed`
- AC2: `PMC::test_the_tick_releases_a_waiting_item_when_the_result_is_there`
- AC3: `PMC::test_an_unpassed_line_leaves_the_idea_open_until_passed`
- AC4: `PMC::test_a_passed_line_elsewhere_changes_nothing`
- AC5: `PMC::test_a_passed_line_only_on_origin_counts`
- AC6: `PMC::test_a_live_campaign_delays_the_close_but_not_the_wait`,
  `IA::test_wait_on_a_passed_check_idea_holds_once_it_is_gone`
- AC7: `PMC::test_a_reused_id_without_the_marker_is_not_written`,
  `IA::test_wait_ignores_a_passed_record_of_a_reused_id`
- AC8: `PMC::test_an_idea_closed_by_hand_is_not_rewritten`
- AC9: `PMC::test_a_failed_close_is_reported_once_and_retried`,
  `PMC::test_one_campaigns_failure_does_not_stop_the_other_checks`,
  `PMC::test_one_checks_failed_close_does_not_stop_the_other`,
  `PMC::test_the_tick_journals_a_settle_failure_and_goes_on`
- AC10: `PMC::test_the_tick_releases_a_waiting_item_when_the_result_is_there`
  (`before the first tick`)

## Rollout / migration

No migration. Records without the new keys are read as unsettled, so earlier passed results (for
example the one behind IDEA-1941) are picked up by the first tick after the runner restarts on the
new code.

### As shipped (2026-12-27)

- A retry after a failed close rewrites a closed idea only when it is `RESEARCHED` and its
  `:CLOSE_REASON:` is absent or equals the check's reason (what a failed attempt leaves). Any other
  closed idea, such as one closed by hand between the two attempts, is left as it is.
- The note event says what happened: closed, left as it was, or not closed because no idea with
  the id carries the marker.
- An id that several ideas carry, with the marker on one of them, is a failed close (`close_error`
  and one finding), since `close_idea` cannot name the entry.
- The wait rule builds its list of passed records from all campaigns, once per `read_once` view.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
