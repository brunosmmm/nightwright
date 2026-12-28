---
id: SPEC-0851
title: "A runner behind its own code holds campaigns on a project config it cannot load, and does not park them"
short_title: "Stale runner holds, does not park"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-1133
parent: none
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, runner, reliability]
---

## Context

`nw queue run` loads nightwright's code once and re-executes between ticks when a commit changes
it ([SPEC-0194](./0194-runner-follows-merged-code-re-exec-between-ticks.md)). Until then, which
includes the whole drain ([SPEC-0229](./0229-runner-exit-paths-and-draining-ticks-with-detached-runs.md)),
it reads `.nw/project.yaml` fresh from the main checkout with the old validator. A merge that adds
both a config key and the code that accepts it therefore looks like a broken config to the running
process, and every campaign it touches parks `config_invalid`.

This happened on 2026-11-09 twice (`writes`, then `resources`) and on 2026-12-28
(`post_merge_checks`, two campaigns parked from CLOSING, with `sentinel_failed`, `cadence_failed`
and `red_main_failed` in the journal for the same reason). IDEA-404 describes the same fault.
The parks end by themselves after the re-exec (tick step 0, SPEC-0194), but they should not happen.

Today two places in `src/nightwright/agentic/queue.py` write that park, both in `_apply`: the
single-step branch (`res.error and res.config_error`) and the review fan-out branch (`bad`).
The runner already knows the code it runs: `StepPool.code_sha` and `StepPool.watch_root`, and
`codewatch.code_changes` compares them with the checkout.

## Goals / Non-goals

**Goals**
- A runner that is behind its own code never parks a campaign because it cannot load a project's
  config.
- The held work continues by itself after the re-exec.
- A config that is really broken still parks, once the runner runs the current code.

**Non-goals**
- Making the validator accept unknown keys. Strict validation stays.
- Profile errors (`config_invalid` with a `profile: ` detail) and the user config, which
  [SPEC-0226](./0226-runner-reloads-user-and-project-config-on-change.md) covers.
- When or how the runner re-executes: the drain rules are unchanged.
- A runner that does not re-exec (`--no-reexec`, `--once`, not installed from a checkout): it
  parks as today.

## Decision

While the runner's code is older than its checkout, a project config that does not load is treated
as "not readable yet", not as invalid. The runner starts nothing for that project's campaigns,
parks none of them, and lets the pending re-exec happen. The new code then reads the config: it
either works, or the campaign parks `config_invalid` exactly as today.

The runner is **stale** when `pool.watch_root` is set and
`code_changes(pool.watch_root, pool.code_sha)` returns a non-empty path list, or None (a failed
diff counts as a change, SPEC-0262).

## Design

All changes are in `src/nightwright/agentic/queue.py`.

```nw-picture
part: Queue
picture: none
```

- **Staleness.** One helper answers "is the runner stale" from the pool, as defined in Decision.
  `_Ctx` gets the pool, so `_apply` can ask it, also for a flight harvested in a later tick or
  during the drain. A `_Ctx` with no pool is never stale. Git is asked only after a config load
  has failed, so a healthy tick runs no extra command.
- **Held project.** A project is held when the runner is stale and `P.project_config` raises for
  it. The first hold of a project per checkout head journals
  `config_stale_hold {project, to_sha, error}` (dedupe through `pool.deferred_noted`).
- **Tick.** For a campaign of a held project the tick admits, opens, resumes and plans nothing.
  Its state, park, counters and slot stay as they are. A QUEUED one is left out of the admission
  candidates, so it does not delay another project's campaign. This covers the admission of a
  red-base fix (`_admit_red_fix`).
- **A step that already failed.** A config can stop loading in the middle of a tick (the runner's
  own merge) or under a step in flight. In `_apply`, when the runner is stale and the failure is a
  project config error (not `profile: `):
  - single step: write no `park`. The campaign takes the state the park would have named in
    `resume_to` (a failed admission open goes back to QUEUED, anything else stays where it was),
    with reason `config_stale` when the state changes. No retry counter moves and no queue
    decision is recorded.
  - review fan-out: handle it as the `interrupted` branch does. No decision, no retry counted; a
    later tick starts the reviewers that still lack a verdict.
- **Sentinel, cadence, red main.** For a held project, `_sentinel_due`, `_cadence_scan` and
  `_red_main_step` write no `sentinel_failed`, `cadence_failed` or `red_main_failed` for the load
  failure. `config_stale_hold` is the one line about it. They try again on a later tick.
- **After the re-exec** nothing is special: the new image's pool has the current `code_sha`, so it
  is not stale. Campaigns that an older runner had already parked resume through tick step 0.
- **Limits.** A genuinely broken config committed while a code change is pending parks only after
  the re-exec. If the re-exec is deferred (`reexec_deferred`, broken user config), the hold lasts
  as long. A load that fails in the instant between the files of a merge being written and HEAD
  moving still parks and recovers as today.

## Alternatives considered

- **Re-exec at once, before validating** (the idea's first option): an exec must wait for
  in-process gates and closes (SPEC-0229), so the old code still has to get through that time.
- **Ask the checkout's code whether it accepts the config** (a subprocess): more precise, but it
  adds a second validation path, and the old code could not use a config with a new key anyway.
- **Keep the last config that loaded and run on it:** needs a cache that is empty for a project
  not yet read, and could run a campaign on gates the merge just replaced.
- **Ignore unknown keys:** typos in a gate would pass silently.

## Acceptance criteria

- [x] With a stale runner and a project config that has an unknown key, a QUEUED campaign of that
      project is still QUEUED after two ticks, has no park and no open attempt, and the journal
      holds exactly one `config_stale_hold` naming the project.
- [x] Under the same conditions a campaign in an active state gets no step, keeps its state and
      counters, and is not parked.
- [x] A step result carrying a project config error, applied while the runner is stale, writes no
      park: a failed admission open returns to QUEUED, any other step leaves the state as it was.
- [x] A review fan-out with such an error, applied while stale, writes no park and counts no retry.
- [x] While one project is held, a QUEUED campaign of a project whose config loads is admitted.
- [x] For a held project the sentinel check, the cadence scan and the red-main step journal no
      `sentinel_failed`, `cadence_failed` or `red_main_failed`.
- [x] A runner that is not stale (HEAD unchanged, only docs commits, or no re-exec) parks a broken
      config `config_invalid` as before, and the campaign recovers once the config loads.
- [x] A failed `git diff` after HEAD moved counts as stale.
- [x] In the run loop, a commit that changes code while the config stops loading leads to the
      re-exec with no `config_invalid` park, and a later tick with a loadable config admits the
      campaign.
- [x] A profile error parks `config_invalid` while the runner is stale, as before.

## Test plan

- **Automated tests:** extend `tests/test_agentic_reexec.py` (its module marker is `fast`; no new
  tier). Use its `_code_repo`, `_commit` and `_break_config` helpers and a `StepPool` with
  `watch_root` and `code_sha` set to make the runner stale.
  - held QUEUED campaign, two ticks, one journal line; held active campaign (criteria 1, 2)
  - `_apply` of a config-error step result, for an admission open and for another step, and of a
    review fan-out (criteria 3, 4)
  - two projects, one held (criterion 5)
  - sentinel check, cadence scan and red-main step on a held project (criterion 6)
  - not stale: unchanged HEAD, docs-only commit, `watch_root` None (criterion 7); failed diff
    (criterion 8); profile error while stale (criterion 10)
  - `run(reexec=True)` with `queue._EXEC` replaced (criterion 9)
- **Manual verification:** none. The tests drive the real tick and run loop.
- **Regression guard:** the existing tests of `tests/test_agentic_reexec.py`, including the
  `config_invalid` park and recovery ones, pass unchanged; `python3 tools/test_tiers.py --check`
  exits 0; the project's gates pass.

### Test record (2026-12-28)

- `uv run pytest -q` on `tests/test_agentic_reexec.py`, `test_campaign_hold.py`,
  `test_agentic_cadence_run.py`, `test_agentic_sentinel.py`, `test_redmain.py` and
  `test_gate_update_wait.py`: all passed (the existing tests of `test_agentic_reexec.py`
  unchanged). `python3 tools/test_tiers.py --check` exits 0.
- Two `SimpleNamespace` tick contexts in `test_agentic_cadence_run.py` gained
  `hold_config` (not stale); no assertion changed.
- Mutation check: with the tick's held set, the single-step hold, the fan-out hold or the
  sentinel / cadence / red-main hold removed, the matching new tests fail.
- The affected tests are left to the queue's gates.
- AC1: `tests/test_agentic_reexec.py::test_a_stale_runner_holds_a_queued_campaign`,
  `tests/test_agentic_reexec.py::test_a_newer_head_journals_the_hold_again`,
  `tests/test_agentic_reexec.py::test_a_stale_runner_holds_on_an_unreadable_config`
- AC2: `tests/test_agentic_reexec.py::test_a_stale_runner_leaves_a_started_campaign_as_it_is`,
  `tests/test_agentic_reexec.py::test_a_held_campaign_is_not_expired_or_queued_behind_a_close`,
  `tests/test_agentic_reexec.py::test_a_held_park_is_not_auto_resumed_or_given_up`
- AC3: `tests/test_agentic_reexec.py::test_a_config_error_applied_while_stale_parks_nothing`
- AC4: `tests/test_agentic_reexec.py::test_a_review_fanout_config_error_while_stale_parks_nothing`
- AC5: `tests/test_agentic_reexec.py::test_a_held_project_does_not_delay_another`
- AC6: `tests/test_agentic_reexec.py::test_a_held_project_journals_no_load_failure`
- AC7: `tests/test_agentic_reexec.py::test_a_runner_that_is_not_stale_parks_and_recovers`,
  `tests/test_agentic_reexec.py::test_apply_still_parks_config_invalid`
- AC8: `tests/test_agentic_reexec.py::test_a_failed_diff_counts_as_stale`
- AC9: `tests/test_agentic_reexec.py::test_loop_reexecs_on_a_merge_that_adds_a_config_key_without_parking`
- AC10: `tests/test_agentic_reexec.py::test_a_profile_error_parks_while_stale`,
  `tests/test_agentic_reexec.py::test_apply_still_parks_config_invalid`

### As shipped (2026-12-28)

- As designed, in `queue.py`: `_stale_head`, `_Ctx.hold_config` / `_Ctx.config_held`, and a held
  set computed once per tick after step 0. A project whose config this tick already loaded is
  not asked again. An unreadable file (`OSError`) holds like a config that does not validate.
- The held set also keeps those campaigns out of the auto-resume step, the park judge's automatic
  apply, the gate start selection (an exclusive marker does not expire) and the close train (no
  `queued_behind`).
- `_admit_red_fix` has no check of its own: `_red_main_step` fails to load a held project's config
  before it can reach the admission.
- A pending exclusive re-gate of a held campaign still counts where closes and a routine sentinel
  wait for it, so it can delay them until the re-exec.

## Rollout / migration

No data moves and no new config key. The rule works from the first re-exec onto the merged code.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions (the queue's gates pass).
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
