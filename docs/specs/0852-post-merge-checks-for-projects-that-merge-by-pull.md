---
id: SPEC-0852
title: "Post-merge checks for projects that merge by pull request"
short_title: "Post-merge checks with pull requests"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2079
parent: SPEC-0552
kind: feature
tags: [agentic, queue]
depends_on: [SPEC-0827]
---

## Context

[SPEC-0827](./0827-the-queue-runs-post-merge-checks-an-agent-can-do.md) makes the queue run pending
post-merge checks and commit each result on the base branch. It does so only when the project's
`merge.policy` is `merge`: `why_not` (`src/nightwright/agentic/postcheck.py`) answers
`merge policy` for `pr` and `draft-pr`, so those checks are never run.

Three things are missing for such a project:

- The queue may not commit a result to the base branch there; a change reaches it by a pull
  request that a person merges.
- The work arrives on the remote base branch. The local one can be old, and nothing fetches.
- A campaign becomes `MERGED` only through the pull request sweep (`sweep_handed_off`,
  `queue.py`), which followers and `nw queue sweep-prs` run and the runner does not.

The close step already writes the `pending` line for every merge policy, and the sweep already
captures the check ideas.

## Goals / Non-goals

**Goals**
- The queue runs the pending checks of a `pr` or `draft-pr` project once its work is merged.
- A verdict takes effect at once: a pass closes the check's idea, a failure files a bug. Nothing
  waits for a person.
- The result reaches the spec through a pull request, at most one open per repository and base
  branch. The queue never commits to or pushes the base branch.

**Non-goals**
- Merging the result pull request, or turning on auto-merge for it.
- Changing anything for `merge` projects.
- Changing the checker run, its limits, its allow list or its verdicts (SPEC-0827).
- Updating the local base branch or the main checkout of a pull request project, or restarting
  the runner to make a check live.

```nw-picture
part: Queue
pictures:
  - type: order of events
    title: "Pull request projects, if turned on, get check results as a PR"
    actors: [Person, Your repositories, Queue, Post-merge checks]
    steps:
      - {from: Person, to: Your repositories, says: "merges the work's pull request"}
      - {from: Queue, to: Your repositories, says: "asks whether it merged", mark: changed}
      - {from: Post-merge checks, to: Your repositories, says: "fetches the remote base branch", mark: new}
      - {at: Post-merge checks, says: "runs the check and acts on the verdict", mark: changed}
      - {from: Post-merge checks, to: Your repositories, says: "opens a pull request with results", mark: new}
      - {from: Person, to: Your repositories, says: "merges it at any time; nothing waits", mark: new}
```

## Decision

A project with `merge.policy` `pr` or `draft-pr` gets post-merge checks under the same
`enabled` setting. Its checks read the **remote** base branch. The queue takes the verdict into
its own records at once, so SPEC-0827's existing `settle_postmerge` closes the idea or files the
bug, and it proposes the spec lines in one results pull request. A person merges that pull request
when they like; no campaign, idea, check or bug depends on it.

## Design

### The base a check reads

A new `base_ref(cfg, state)` in `postcheck.py` gives `refs/heads/<base>` for the policy `merge`
and `refs/remotes/<merge.remote or origin>/<base>` for `pr` and `draft-pr`. The policy is the
project's current one. `_live`, `_pending` and the checker's throwaway worktree use this ref.
`why_not` no longer answers `merge policy`. The other due rules of SPEC-0827 are unchanged; a
merged commit that is not in the fetched ref reads as `not live`.

### Seeing the merge

In the tick, before it looks for a due check, the runner does two things for enabled pull request
projects, both at most once per `agentic.pr_sweep.interval_s` (0 turns both off):

- when such a project has a `HANDED_OFF` campaign with `deferrals`, it calls the shared
  `events._maybe_sweep_prs`, which gains a `budget_s` argument (passed to `sweep_handed_off`,
  30 here) and returns the sweep's rows, or an `error` row for an exception it caught; the runner
  journals each `error` row as `postmerge_check_sweep_failed`. Followers ignore the return value.
  The stamp it shares with the followers keeps the sweep from running twice;
- for each repository with a `MERGED` campaign that has a check without a result, or a result
  still to be proposed, it runs `gitops.fetch` of the base branch. This changes only the
  remote-tracking ref.

A failure of either is journaled (a failed fetch as `postmerge_check_fetch_failed`) and never
reaches the rest of the tick.

Every network call the runner makes for this (fetch, the remote-tip read and push of
`push_leased`, `gh pr view`, `gh pr create`) has a timeout of at most 60 seconds; `gitops.fetch`
and `gitops.gh_pr_create` gain a `timeout_s` argument whose default is unchanged. A timeout is a
failure like any other.

### Taking the verdict

For a pull request project `record` does not call `_commit_result`, and does not wait for a
`CLOSING` campaign or look at the main checkout. When the spec on `base_ref` still has the
`pending` line, it sets on the record `passed: {date, ref}` or `failed: {date, ref, evidence}`,
the marks `_find_passed` sets, with `ref` naming the queue's verdict. It keeps `check.result`,
sets the state `recorded` and sets `check.propose: true`. `settle_postmerge` then closes the
check's idea or files the one `bug` idea, unchanged. A line already recorded, or gone, drops the
result as before.

`_find_passed` (`auto_decisions.py`) also reads the configured remote's tracking ref, so a result
a person records by hand is seen when the remote is not `origin`.

### The results pull request

The records to propose are those with `check.propose` whose line on `base_ref` is still
`pending`; one whose line is no longer `pending` loses the flag. A new `publish(cfg)` in
`postcheck.py` runs right after a verdict and then at the fetch interval, per repository and base:

1. It reads the stored pull request, if any, with `gitops.gh_pr_view`. If that fails, it does
   nothing more for this repository and base until the next interval.
   - `CLOSED`: a person declined it. The stored address and record keys are cleared; the records
     it held lose `check.propose`, get `check.declined: true` and are not proposed again. Each
     campaign gets a `note` event.
   - `MERGED`: the stored address, record keys and base tip are cleared, and the remote branch's
     tip counts as the queue's own.
2. Before it chooses the records to propose, `publish` fetches the remote base branch. If the
   fetch fails it builds and pushes nothing, journals `postmerge_check_publish_failed` and tries
   again at the next interval.
3. When there are records to propose and the set or the base tip differs from the last build, it
   builds the branch `nw/postcheck-results/<base>` anew in a temporary worktree of `base_ref`:
   `record_result` for each record, the project's ledger command, one commit
   `nw: post-merge check results`. A record that `record_result` refuses is journaled and skipped.
4. It pushes the branch with the new `gitops.push_leased`. A missing remote branch is created. An
   existing one is overwritten only with `--force-with-lease` against the queue's last pushed
   commit. Any other tip, such as a commit a person added, is left alone, and the records wait with
   that reason.
5. Without an open pull request it calls `gitops.gh_pr_create` as the close step does (title
   prefix, labels, draft for `draft-pr`). The title is `post-merge check results`; the body lists
   spec, criterion, result and evidence.
6. It removes the worktree and the local branch.

`<data_dir>/postcheck/results.json` keeps, per repository and base, the pull request address, the
last pushed commit, the base tip and record keys of the last build, the time of the last fetch and
the reason of the last failure. The last pushed commit is stored as soon as a push succeeds. The
last build's record keys and base tip are stored only once the branch is pushed and an open pull
request exists, so a failed or refused push and a failed `gh pr create` are done again at the next
interval. A failed push or `gh` call is journaled as `postmerge_check_publish_failed`, keeps the
records to propose and is retried then, without a new agent run. No publish step parks, escalates
or queues anything, and none pushes the base branch.

### What people see

`view` (`postcheck.py`) adds to the reason of a `recorded` check, while it is to be proposed or
was declined: `result pull request <url>`, `result not proposed yet: <why>` or
`result pull request closed unmerged`. It reaches `nw campaign show`, the idea reader and the run
page through the existing lines. No panel or column is added.

`_records.yaml` and the map's parts are unchanged: the flags are part of the queue item, and
`results.json` is the runner's bookkeeping, as `spend.json` is.

## Alternatives considered

- **Keep results only in the queue's records** — the spec and the ledger would say `pending` for
  ever, and the evidence would not travel with the repository.
- **One pull request per result** — many small pull requests for a person to handle.
- **Close the idea and file the bug only after the pull request merges** — the work would wait on
  a person.
- **Auto-merge the result pull request** — it commits to the base branch without a person, which
  is what these projects rule out.

## Acceptance criteria

- [x] With the feature on, a pending check of a `MERGED` campaign of a `pr` or `draft-pr` project
      is run in a worktree of the remote base branch, although the local base branch does not
      hold the merged commit; it is not run while the fetched remote base does not hold it.
- [x] The runner by itself, with no follower, moves a `HANDED_OFF` campaign with deferrals of an
      enabled project to `MERGED` once its pull request is merged, and fetches the base branch, at
      most once per sweep interval; an interval of 0 does neither.
- [x] A `passed` verdict closes the check's idea and a `failed` verdict files exactly one unqueued
      `bug` idea before any result pull request is merged, also when publishing fails.
- [x] The queue neither commits to nor pushes the base branch of a pull request project, and
      changes nothing in its main checkout.
- [x] Results reach one open pull request per repository and base, whose branch holds the recorded
      lines, ticked boxes and regenerated ledger on the current remote base; a later result is
      added to the same pull request, and after a merge the next result opens a new one. For
      `draft-pr` it is a draft.
- [x] A closed, unmerged result pull request is not reopened and its results are not proposed
      again.
- [x] A results branch with a tip the queue did not push is not overwritten.
- [x] A failed or timed-out fetch, push or `gh` call that the runner makes is journaled, parks or
      holds no campaign, order or idea, and is retried without a second agent run. Each of these
      network calls has a timeout of at most 60 seconds.
- [x] `nw campaign show`, the idea reader and the run page show the result pull request, why a
      result is not proposed yet, or that it was declined, in the existing check line.
- [x] A `merge` project's checks behave as before.

## Test plan

- **Automated tests**, added to `tests/test_postmerge_run_e2e.py` (it keeps its one marker,
  `pytestmark = pytest.mark.integration`), with the fake runner, a temporary clone of a local bare
  remote with real `git`, and `gh_pr_view` / `gh_pr_create` replaced:
  - from a `HANDED_OFF` campaign: a tick sweeps it to `MERGED`, fetches and starts the check while
    the local base is old; no start before the remote base holds the commit; no sweep or fetch
    within the interval or with interval 0;
  - `passed` and `failed` through to the closed idea, the single bug and the pushed branch's spec
    and ledger, with the local and remote base branch tips unchanged by the queue;
  - a second result joins the open pull request; a moved base rebuilds the branch; merged, closed
    and `draft-pr` cases; a result recorded by hand is dropped, with a remote not named `origin`;
  - a foreign commit on the results branch survives; a failing fetch, push and `gh` call change no
    campaign state, are journaled (the sweep's `gh pr view` included) and are retried without a
    second run;
  - a verdict that follows a merged result pull request, with no fetch in between, proposes only
    the new result;
  - `gh_pr_create` fails after a successful push and the next interval opens the pull request;
  - each network call the runner makes is passed a timeout of at most 60 seconds, and a timeout is
    handled as a failure;
  - the `view` / `show_lines` text for an open, a waiting and a declined result;
  - the existing `merge policy` expectation is replaced, and the `merge` tests pass otherwise
    unchanged.
- **Manual verification:** none. `git` is real in the tests, and the two `gh` calls are the ones
  the close step and the sweep already make.
- **Regression guard:** `tests/test_postmerge_checks.py` passes unchanged, and the project's gates
  pass.
- `python3 tools/test_tiers.py --check` exits 0 and `python3 tools/spec_lint.py` reports no error
  for this spec.

### Test record (2026-12-28)

`uv run pytest -q -n 4 tests/test_postmerge_run_e2e.py tests/test_agentic_pr_sweep.py
tests/test_postmerge_checks.py`: 275 passed. `python3 tools/test_tiers.py --check` and
`python3 tools/spec_lint.py` pass. The affected tests were left to gating.

Tests are in `tests/test_postmerge_run_e2e.py`:

- AC1: `test_pr_tick_sweeps_fetches_and_checks_the_remote_base`,
  `test_pr_no_check_until_the_fetched_base_holds_the_commit`
- AC2: `test_pr_tick_sweeps_fetches_and_checks_the_remote_base`,
  `test_pr_sweep_and_fetch_once_per_interval_and_never_at_zero`
- AC3: `test_pr_verdict_takes_effect_before_the_results_merge`
- AC4: `test_pr_verdict_takes_effect_before_the_results_merge`,
  `test_pr_a_verdict_ignores_a_close_and_the_main_checkout`,
  `test_pr_an_unreadable_project_file_never_commits_on_the_base`
- AC5: `test_pr_a_later_result_joins_and_a_moved_base_rebuilds`,
  `test_pr_a_verdict_after_a_merged_result_proposes_only_the_new_one`,
  `test_pr_a_result_recorded_by_hand_is_read_from_the_configured_remote`,
  `test_pr_draft_takes_the_projects_prefix_and_labels`
- AC6: `test_pr_a_closed_result_is_not_proposed_again`
- AC7: `test_pr_a_foreign_commit_on_the_results_branch_survives`,
  `test_push_leased_creates_and_overwrites_only_its_own_tip`,
  `test_pr_a_local_branch_of_the_results_name_is_left_alone`
- AC8: `test_pr_a_failed_call_is_journaled_and_retried_without_a_run`,
  `test_pr_a_failed_fetch_of_a_waiting_check_is_journaled`,
  `test_pr_a_failed_sweep_is_journaled_and_changes_nothing`,
  `test_pr_every_network_call_has_a_short_timeout`
- AC9: `test_pr_verdict_takes_effect_before_the_results_merge` (URL and why, `show`, idea reader,
  run page), `test_pr_a_closed_result_is_not_proposed_again` (declined)
- AC10: `test_a_merge_project_makes_no_sweep_or_fetch`, the unchanged `merge` tests of the file and
  `tests/test_postmerge_checks.py`

### As shipped (2026-12-28)

As designed, with these details:

- `postcheck.follow_remotes(cfg, verdicts)` does the sweep, the fetch and the timing;
  `publish(cfg, root, base, mcfg)` handles one repository and base.
- `_find_passed` keeps its arguments: `settle_postmerge` passes the configured remote in `cache`.
- `record` reads the project file strictly. While it cannot be read, a result waits, so a pull
  request project is never treated as a `merge` one there.
- A verdict also waits while the remote base ref is missing, instead of being dropped.
- The results commit is made in a detached worktree and pushed to the remote branch
  `nw/postcheck-results/<base>`. The queue creates and deletes no local branch (Design steps 3
  and 6), so a person's local branch of that name is left alone.
- `results.json` also keeps the records the spec refused (`refused`), so they do not rebuild the
  branch at every interval. A refused record shows its own reason.

## Rollout / migration

No data is migrated and no setting is added. A pull request project that already has the feature
on starts to be checked after the runner loads the code, including checks that are pending now.
Meta-Tools uses `merge` and is not affected. A project turns it on with
`post_merge_checks: {enabled: true}` in `.nw/project.yaml` or in user config, and off the same way.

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
