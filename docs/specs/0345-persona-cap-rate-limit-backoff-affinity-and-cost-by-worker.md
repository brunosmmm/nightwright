---
id: SPEC-0345
title: "Persona cap, rate-limit backoff, campaign affinity and cost by worker"
status: done
owner: user
created: 2026-11-01
updated: 2026-11-04
source_idea: IDEA-560
parent: SPEC-0310
tags: [agentic, remote, workers, personas, cost]
depends_on: [SPEC-0344]
---

> **Partly replaced** (2026-12-23): [SPEC-0520](./0520-retire-placement-cooldown-retry-drain-lost-paths.md) removes affinity in gate placement; persona affinity stays.

## Context

With persona jobs on workers ([SPEC-0344](./0344-remote-persona-jobs-with-bundle-write-back.md)),
adding workers adds concurrent persona runs. The queue's slot count only caps campaigns on
one host, and the `claude` rate limit belongs to the account, not to the host. This spec
assumes every host uses the same account (see Non-goals). Cost is already in each run's
result, but nothing attributes it to a worker.

This is the second part of the split of
[SPEC-0333](./0333-remote-persona-runs-with-bundle-write-back.md).

## Goals / Non-goals

**Goals**
- One campaign's runs stick to one worker while it is healthy (**affinity**), so the
  worker's object cache and tree stay warm.
- An optional host-independent cap on concurrent persona runs
  (`agentic.workers.max_personas`), so adding workers does not overrun the account's rate
  limit. On a rate-limit failure, persona dispatch backs off globally, local dispatch
  included.
- Cost is attributed per worker in `nw campaign show` and the campaign export, and remote
  costs count toward the campaign budget.

**Non-goals**
- Load-aware scheduling.
- Per-worker rate limits: the limit is the account's.
- Workers logged into a different claude account than the coordinator: the cap and
  backoff assume one account across all hosts; per-account limits are out of scope.
- The `worker` key in run records and events (SPEC-0344).
- Gating spec-review, conductor or steward runs.

## Decision

Campaign state gains `remote_affinity`. A global persona cap (unset by default) and a global
rate-limit backoff form a **dispatch gate** that every campaign persona dispatch passes
before SPEC-0344's eligibility check; a closed gate leaves the step pending, it never falls
back to local. Stuck detectors skip campaigns held by the gate. Cost attribution reads the
`worker` key SPEC-0344 puts in the run record.

## Design

- **Scope.** The cap and the backoff apply to campaign persona runs only (run dirs under
  each campaign's `runs/` plus `remote-jobs/` records with `kind: persona`); spec-review
  (`spec_review.py`), conductor and steward runs are neither counted nor gated.
- **Affinity.** Campaign state gains `remote_affinity: <worker>|null`. Only a remote persona
  run sets affinity (the first one placed on a worker while affinity is null); gate runs
  only read it. Later persona runs and gate runs of the campaign prefer the affine worker's
  pools and fall through to another eligible worker only when the affine worker is **full**
  (no free slot in its pools) or **failing**. Failing means: the worker is disabled, or
  `nw workers check` last failed for it, or it had a `worker_job_lost` for this campaign.
  Falling through because the worker is full does not clear affinity. Affinity is cleared on
  `worker_job_lost` (SPEC-0341) for this campaign.
- **Dispatch gate.** The cap and the backoff are a dispatch gate checked before eligibility,
  for local and remote runs alike. When the gate is closed, the step is not started and
  stays pending; the queue retries it on a later tick. Nothing falls back to local. A
  fan-out dispatches only as many members as the cap leaves room for, and the rest wait
  (they start on later ticks as room frees up). SPEC-0344's sentence "The global persona cap
  and the rate-limit backoff are added to this list by SPEC-0345" is superseded by this
  gate: they are not eligibility rules.
- **Global cap.** `agentic.workers.max_personas` defaults to null (no cap); when set, it
  must be an int ≥ 1 (config validation rejects other values). When set, it bounds live
  campaign persona runs across local and all workers. Live runs are counted from local live
  persona run dirs under each campaign's `runs/` plus `remote-jobs/` records with
  `kind: persona` that are not final.
- **Rate limit.** A new `events.RATE_LIMIT_MARKERS = ("rate limit", "429", "overloaded",
  "529")`, a subset of `events._TRANSIENT_MARKERS`. A run failure counts as a rate limit only
  when the claude result is an API error (`is_error` with an API-error subtype/status from
  the result JSON) and its error matches `RATE_LIMIT_MARKERS` as whole tokens (`\b429\b`,
  `\b529\b`, `rate limit`, `overloaded`) in the API error message, not anywhere in the
  transcript tail (`result_tail` contains model and test output, cf. `divergence.py:21-22`).
  `usage_limit` and `session limit` keep their existing handling and never set the backoff.
  - State lives in `<agentic_dir>/rate-limit.json {until, backoff_s}`, written atomically;
    every read-modify-write holds a lock on `<agentic_dir>/rate-limit.lock`.
  - A **backoff episode** starts with the first rate-limit failure while `now >= until`
    (or no file): it sets `until = now + backoff_s` and appends one
    `rate_limited {until, backoff_s}` queue event (added to `EVENT_TYPES`); the next
    episode's `backoff_s` is doubled, capped at 900 s. The first episode uses 60 s.
  - A rate-limit failure while `now < until` neither doubles nor extends the backoff and
    appends no event.
  - A successful persona run resets `backoff_s` to 60 only if the run started after the
    current `until`; a run that started before the episode ended does not reset it.
  - No new campaign persona run is dispatched, local or remote, while `now < until`.
- **Held campaigns and detectors.** While `rate-limit.json` `until` is in the future, or a
  step is held by the persona cap, `campaign_silent` and the conductor's stuck count
  (`state_stuck` included) skip the held campaign; the `rate_limited` event and a
  `held_by: rate_limit|persona_cap` field in `nw queue status` show why it waits.
- **Cost per worker.**
  - `RunResult` is unchanged.
  - `campaign_export` and `nw campaign show` gain `cost_by_worker` (the `worker` key from the
    run record; local runs count under `local`).
  - A remote run's cost is added to `state.cost.total_usd` exactly like a local run's, so
    the campaign cap check (`queue._cap_blocks`) parks the next run exactly as for a local
    run of the same cost; per-run `max_budget_usd` is passed to the remote `claude` the same
    way.

## Alternatives considered

- **Per-worker rate limits.** The limit belongs to the account, not to the host, so the cap
  and the backoff are global.
- **Affinity as a hard pin.** A failing worker would then stall the campaign; affinity is a
  preference and falls through.
- **Cap and backoff as eligibility rules (SPEC-0344's list).** A failed eligibility rule runs
  the persona locally, which would bypass both; a separate gate before eligibility holds the
  step instead.
- **Default cap = local queue slots.** Fan-outs already exceed the slot count today, and
  slots differ per profile; the default would throttle existing local runs. The cap is
  opt-in.

## Acceptance criteria

- [x] Affinity: three consecutive persona runs and one gate run of one campaign land on the
      affine worker while it has slots; with the worker full, the run falls through to
      another worker without clearing affinity; a failing worker (disabled, failed check, or
      `worker_job_lost` for the campaign) is skipped; affinity is cleared on loss; a gate
      run never sets affinity.
- [x] With `max_personas` set, live campaign persona runs across local and remote never
      exceed it; a fan-out dispatches only as many members as fit and the rest start on
      later ticks; a capped step stays pending and is never run locally as a fallback.
- [x] Spec-review, conductor and steward runs are neither counted toward the cap nor held by
      the backoff.
- [x] A rate-limit API error stops all campaign persona dispatch (local and remote) until
      `until`; several rate-limit failures within one episode produce one `rate_limited`
      event and no extra doubling; the next episode doubles `backoff_s` up to 900 s; a
      success from a run started after `until` resets it to 60; a `usage_limit` error, and a
      failed run whose tail merely contains `429` (e.g. `x.py:429: AssertionError`), do not
      set it.
- [x] A campaign held by the backoff or the cap raises no `campaign_silent` and is not
      counted as stuck; `nw queue status` shows `held_by: rate_limit|persona_cap`.
- [x] `nw campaign show` and the export show `cost_by_worker` (local runs under `local`), and
      a remote run's cost is added to `state.cost.total_usd` so the campaign cap check
      (`_cap_blocks`) parks the next run exactly as for a local run of the same cost.
- [x] With no workers registered and the default config, behaviour is unchanged (fan-outs run
      all members concurrently) except that the rate-limit backoff also applies to local
      dispatch.

## Test plan

- **Automated tests** (`tests/test_remote_persona_limits.py`, offline), with the loopback
  workers and `FakeRunner`:
  - **affinity:** three persona runs and one gate run land on the affine worker; with it
    full, a run falls through and `remote_affinity` is unchanged; a disabled worker, one
    whose last check failed, and one with a `worker_job_lost` for the campaign are skipped;
    affinity cleared on loss; a gate run with null affinity leaves it null;
  - **global cap:** with `max_personas: 2` and two workers plus local, only 2 run at once; a
    3-member reviewer fan-out with one slot of room dispatches one member and the others
    start on later ticks; the held step never runs locally as a fallback; invalid values
    (`0`, `"2"`) are rejected by config validation;
  - **scope:** a live spec-review run is not counted toward the cap and starts during a
    backoff;
  - **rate limit:** a fake API-error 429 sets the backoff with `backoff_s` 60, nothing
    dispatches before `until`, a success from a run started after `until` resets it, a
    success from a run started before does not; three runs failing with 429 within one
    second produce `backoff_s` 60 and one `rate_limited` event; a second episode doubles to
    120, and repeated episodes stop at 900; a `usage_limit` error does not set it; a failed
    run whose tail contains `x.py:429: AssertionError` does not set the backoff;
  - **detectors:** with a frozen clock, a campaign held through a 900 s backoff raises no
    `campaign_silent` and is not in the stuck count, and `nw queue status` shows
    `held_by: rate_limit`; a cap-held step shows `held_by: persona_cap`;
  - **cost:** `cost_by_worker` in `campaign show` and the export; a remote run's cost raises
    `state.cost.total_usd` and `_cap_blocks` parks the next run as for an equal local cost;
  - **no workers:** with no workers and the default config, a reviewer fan-out runs all
    members concurrently as before.
- **Manual verification:**
  1. Run one real campaign with persona jobs on `box` and check `nw campaign show` for
     `cost_by_worker`.
  2. Observe one 429 backoff on the real account if it occurs (see SPEC-0346), and check
     `nw queue status` for `held_by: rate_limit`.
- **Regression guard:** affected tests while iterating; the persona-run, queue and
  `events` detector tests run unchanged.

### Test record (2026-11-02)

- `uv run pytest -q -n 4 tests/test_remote_persona_limits.py`: 41 passed. This covers the
  affinity, global cap, scope, rate-limit, detector, cost and no-workers cases of the Test
  plan.
- `uv run pytest -q -n 4 tests/test_remote_personas.py tests/test_remote_gates.py
  tests/test_agentic_quiet*.py tests/test_agentic_watchdog*.py`: 281 passed.
- Related files, 30 in all (queue, reviewers, review triage, e2e, events, quiet, adopt,
  autopark, campaign export and CLI, dashboard, TUI models, workers, remote job records,
  skills, split queue): 1226 passed, 2 skipped, 2 failed. Both failures were the export
  column pins, which did not yet list the new `cost_by_worker` column. After updating them,
  `tests/test_agentic_campaign_export.py` gives 66 passed, 2 skipped.
- Full suite left to gating (`tools/affected_tests.py` selects the full suite).
- Gate fix (helper move): `tests/test_remote_persona_limits.py` imported helpers from test
  modules that reference `.nw/project.yaml`, so the replay case
  `test_recorded_fallback[SPEC-0338 .nw/project.yaml]` reached 91/227 files and fell back to
  the full suite. The loopback `World`/`Remote` helpers moved from `test_remote_gates.py`, and
  the persona-job helpers from `test_remote_personas.py`, into the non-test module
  `tests/remote_support.py`; both test files import them back. The e2e and reviewer fan-out
  helpers are copied into `tests/fanout_support.py`, which writes the temp repo's config via
  `P.CONFIG_RELPATH`. The selection is back to 90/227: the same set as before minus the new
  file. `uv run pytest -q -n 4 tests/test_affected_tests_replay.py
  tests/test_remote_persona_limits.py`: 46 passed. The affected-tests, remote gate, remote
  persona, worker drain/retry, remote job record, e2e and reviewer files: 482 passed.
- Full suite `uv run pytest -q -n 4` after the helper move: 5782 passed, 5 skipped, 1 failed.
  The failure was `test_test_waits.py::test_no_bare_join_before_result_read`, caused by a
  numeric `th.join(10)` in the new file. It now uses `waits.join`. After that,
  `tests/test_test_waits.py`, `tests/test_remote_persona_limits.py` and
  `tests/test_affected_tests_replay.py` give 50 passed.
- Manual verification was **not** performed. This host's only worker, `box`, takes gates
  only and has no cached `async`/`persona` feature, and a real 429 cannot be produced on
  demand. Both steps are left to the human and to SPEC-0346.

### Test record (2026-11-02, review loop 2)

- New tests in `tests/test_remote_persona_limits.py`:
  - `test_capped_fan_out_member_failing_twice_escalates`: `max_personas: 1` leaves room for
    1 of 2 reviewers, and the first reviewer keeps failing. The campaign parks
    `review_escalated` after the second failure. The held reviewer never runs. Without the
    fix the test fails (the campaign merged after the failing reviewer was re-run).
  - `test_capped_fan_out_charges_a_retry_only_to_the_member_that_ran`: a member that ran
    without a valid verdict while its sibling was held uses one retry and the held member uses
    none (`review_retries_by_persona == {A: 1}`). The retry then passes, the held member runs
    on a later tick, and the campaign merges.
  - `test_spec_review_is_neither_counted_nor_gated` now drives a campaign `SPEC_REVIEW` step
    while the backoff runs and the cap is full (another campaign's live persona job): the
    `spec_reviewer` run starts and nothing is held. The same closed gate then holds the
    campaign's implementer step (`held_by: rate_limit`).
  - `test_conductor_and_steward_launch_during_a_backoff_and_are_not_counted` (conductor and
    steward): `launch.run` reaches the `claude` exec while the backoff runs and the cap is
    full, and the live persona count does not change.
  - `test_failing_affine_worker_first_in_the_registry_is_demoted_for_gates` and
    `test_adopted_trimmed_fan_out_keeps_its_held_members`.
- `uv run pytest -q -n 4 tests/test_remote_persona_limits.py`: 47 passed.
- `uv run pytest -q -n 6` on the reviewers, adopt, remote gates, remote personas, e2e, review
  triage, affected-tests replay and test-waits files: 380 passed.
- Full suite left to gating.

### Test record (2026-11-02, gate loop 3)

- The gate failure `test_worker_jobs.py::test_reattach_after_a_dropped_connection_loses_and_repeats_nothing`
  (60 s loopback timeout) was not caused by this spec. It passes in this worktree when run
  alone, with its whole file, and with `-n 2` (90 passed). It fails only when pytest runs with
  SIGHUP ignored, as it is under a remote gate job: `worker_job.main` sets `SIG_IGN`, children
  inherit it, and the loopback's SIGHUP "connection drop" never ends the first attach.
  Reproduced locally: with SIGHUP ignored, the branch's old `tests/remote_loopback.py` fails the
  same way (`TimeoutExpired`, 63 s). Campaign SPEC-0334 hit the identical failure on `box`.
- Main already fixed this in a257d16f ("loopback ssh-command gets default SIGHUP"), after this
  branch's merge base. That commit was applied here unchanged (`tests/remote_loopback.py` now
  matches main, and `tests/test_worker_jobs.py` gains its regression test).
- With SIGHUP ignored, `uv run pytest -q -n 4 tests/test_worker_jobs.py
  tests/test_remote_persona_limits.py tests/test_remote_gates.py tests/test_remote_personas.py
  tests/test_test_waits.py`: 310 passed.
- Full suite left to gating. The manual verification steps are still not performed (see above).

### Test record (2026-11-02, review loop 4)

- New queue-driven tests in `tests/test_remote_persona_limits.py`, through `Q.tick` with the
  e2e harness and loopback workers:
  - `test_a_tick_places_the_implementer_remotely_and_stores_the_affinity`: the implementer
    runs on `box` (`run.end.worker`), and the tick stores `remote_affinity: box`.
  - `test_a_remote_rate_limit_starts_the_backoff_and_holds_the_next_step`: a 429 API error from
    the worker's run sets `rate-limit.json` (`backoff_s` 60) and one `rate_limited` event. The
    next three ticks start no run, and the hold reads `rate_limit`.
  - `test_cap_of_two_across_two_workers_and_local_runs_two_at_once`: `max_personas: 2`, workers
    `box` and `box2` plus local, a 3-reviewer fan-out. At most 2 reviewer runs are open at once
    (the test fails with 3 when the cap is removed). The first two land on `box` and `box2`, the
    third waits (`persona cap:` note) and then lands on the affine worker. The campaign merges.
- `_do_write_spec` and `_do_resolve` folding: `test_rate_limited_spec_writer_starts_the_backoff_and_holds_the_rewrite`
  (`tests/test_agentic_spec_writer.py`) and
  `test_rate_limited_resolver_starts_the_backoff_and_holds_the_next_attempt`
  (`tests/test_agentic_resolver.py`). Both fail when the `_note_rate_limit` call is removed.
- Logic fixes, each with a test that fails without the fix:
  `test_affine_worker_that_lost_a_job_of_the_campaign_is_demoted_for_gates`,
  `test_the_cap_counts_the_open_run_of_a_campaign_parked_mid_run`,
  `test_a_cap_hold_older_than_the_mute_limit_is_reported_again`.
- The reviewer barrier already has a timeout (`fanout_support.PersonaRunner.run`,
  `barrier.wait(timeout=10)`), so a serial regression fails with `BrokenBarrierError`.
- `uv run pytest -q -n 6` on the persona-limits, remote gates and personas, resolver, spec
  writer, quiet, watchdog, events, affected-tests replay, test-waits and worker-job files:
  723 passed.
- Full suite left to gating.
- Manual verification is still **not** performed: `nw workers list` shows `box` with
  `kinds: [gate]` and no cached features, so no persona job can run on it. Both manual steps
  are left to the human (step 2 to SPEC-0346).

### Test record (2026-11-02, gate loop 4)

- No code changes in this loop. The manual verification steps were **not** performed:
  `box` takes gates only and has no persona features, and a real 429 cannot be produced on
  demand. They are left to the human (step 2 to SPEC-0346).
- Setting `status: done` was tried and reverted. `python3 tools/spec_lint.py` (the required
  `spec-lint` gate, rule 5) then fails with "status 'done' but '## Definition of done' has
  unchecked boxes", because one DoD box covers "automated tests pass" and "manual steps
  performed" together. The spec stays `in-progress` until the manual steps are done or the
  human waives them.

### Test record (2026-11-03, waiver)

- The two manual steps (a real campaign with persona jobs on the worker box, and a real 429
  backoff, deferred to SPEC-0346) were waived by the human on 2026-11-03. Automated tests and
  review pass; the spec is set `done`.

### Test record (2026-11-03, gate loop 5)

- The gate failure `test_gate_slots.py::test_acquire_waits_for_whichever_pool_frees_first`
  was a race in the test, which this branch does not change. Main had already fixed it
  (7372e51a/61a7e947: the test frees only the box slot before it asserts). Main's
  `tests/test_gate_slots.py` was copied here unchanged. `uv run pytest -q -n 2
  tests/test_gate_slots.py`: 24 passed. Full suite left to gating.

### Test record (2026-11-03, review loop 5)

- New tests in `tests/test_remote_persona_limits.py`, each failing without its fix:
  `test_a_loss_from_before_any_affinity_stops_failing_the_worker`,
  `test_a_loss_after_the_affinity_stops_failing_the_worker_after_the_window`,
  `test_a_run_or_job_record_past_its_deadline_frees_its_cap_slot`, and four new
  `test_is_rate_limit` cases (status 429 with "5-hour limit reached ∙ resets 3am", "You've hit
  your limit · resets 3am", "Opus weekly limit reached", and an `API Error: 429` naming a usage
  limit, all not a rate limit).
- `uv run pytest -q -n 4 tests/test_remote_persona_limits.py`: 60 passed.
- `uv run pytest -q -n 6` on the remote gates and personas, resolver, spec writer, quiet,
  watchdog, events, test-waits, affected-tests replay and worker-job files: 631 passed.
- Full suite left to gating.

### Test record (2026-11-03, review loop 6)

- New tests in `tests/test_remote_persona_limits.py`. Each of these fails without its fix:
  four new `test_is_rate_limit` cases (status 429 or 529, or no status, with "Rate limit
  reached for requests", "limit resets in 30s" or "capacity resets in 10s": all a rate
  limit), `test_a_local_rerun_after_a_late_loss_keeps_its_cap_slot`,
  `test_capped_fan_out_member_failing_to_prepare_is_charged_and_escalates`,
  `test_a_job_lost_during_the_backoff_is_not_rerun_locally`,
  `test_a_remote_429_whose_write_back_failed_starts_the_backoff_and_holds_the_rerun`, and the
  `run_id` assertion added to `test_lost_persona_job_clears_affinity` (9 failed with the
  source changes reverted).
- Guard tests for existing behavior (they pass before and after):
  `test_a_429_status_counts_only_on_an_error_result_that_was_not_interrupted` (a non-error
  result with status 429 and an interrupted 429 are not rate limits),
  `test_flush_keeps_since_while_the_hold_lasts_and_resets_it_on_a_change`,
  `test_a_job_lost_with_no_backoff_still_runs_locally` and
  `test_a_write_back_rerun_runs_locally_with_no_backoff`.
- `uv run pytest -q -n 4 tests/test_remote_persona_limits.py`: 72 passed.
- `uv run pytest -q -n 6` on the affected-tests replay, adopt, e2e, quiet, resolver,
  reviewers, review triage, spec writer, watchdog, remote gates, remote job records, remote
  personas, test-waits, worker-job and events files: 883 passed.
- Full suite left to gating.

### Test record (2026-11-03, review loop 7)

- Steward-scoped pass: only the two findings named by the human were fixed.
- New tests in `tests/test_remote_persona_limits.py`. Each fails with the source changes
  reverted (3 failed):
  - `test_a_backoff_begun_after_the_gate_holds_the_dispatch` (with a worker, and with none):
    a backoff that starts after the tick's gate admitted the step holds the run in
    `remote_personas.dispatch`. No job is submitted, no local run starts, the affinity stays
    unset, and the run ends interrupted. A `spec_review` dispatch is not held.
  - `test_an_uncharged_loss_restarts_the_cap_clock_of_the_local_rerun`: a rotation loss late
    in the run appends `worker_job_lost` with the `run_id` and `charged: false`. The local
    re-run still counts after the remote run's own deadline and stops counting after its own.
    The worker stays affine and is not failing.
- `test_pull_workers_security.py::test_a_rotated_persona_job_goes_local_without_a_recorded_loss`:
  its stub runner gains the campaign `state` (a real `RemoteRunner` always has one), and it
  now checks the `charged: false` loss event.
- `tests/test_test_waits.py::test_no_bare_join_before_result_read` failed on this branch's
  `tests/test_pull_workers.py` and `tests/test_pull_workers_security.py` (numeric
  `th.join(N)`). Main had already fixed both files (`waits.join`), so main's versions were
  copied here, with the stub change above reapplied.
- `uv run pytest -q -n 6` on the persona-limits, remote personas and gates, pull workers (and
  their security tests), reviewers, e2e, events, test-waits and affected-tests replay files:
  478 passed. `python3 tools/spec_lint.py`: exit 0.
- Full suite left to gating.

### Test record (2026-11-04, review loop 8)

- New tests, each failing with the source changes reverted (7 failed):
  - `tests/test_remote_persona_limits.py`: three `test_is_rate_limit` cases ("API Error: 429
    You have hit your rate limit for requests per minute" with and without status, and
    "You've hit your request limit" with status 429: all rate limits) plus two guards ("hit
    your session limit", "hit your Opus limit": account limits);
    `test_an_automatic_check_failure_does_not_make_the_worker_failing`;
    `test_set_affinity_keeps_an_affinity_stored_from_another_snapshot`.
  - `test_a_backoff_begun_after_the_gate_holds_the_resolver_at_its_start`
    (`tests/test_agentic_resolver.py`) and
    `test_a_backoff_begun_after_the_gate_holds_the_spec_writer_at_its_start`
    (`tests/test_agentic_spec_writer.py`).
- `test_workers_check_records_its_outcome` now passes `record=True`.
- `uv run pytest -q -n 4` on the persona-limits, resolver and spec-writer files: 271 passed.
  `uv run pytest -q -n 6` on the workers registry, bootstrap, drain, update, remote personas
  and gates, persona-limits, spec-writer, resolver, test-waits and affected-tests replay files:
  684 passed, 5 failed. All five were `test_workers_check_auth_with_fake_claude` cases, whose
  `WK.check` stub did not accept the new `record` keyword. After fixing the stub,
  `tests/test_remote_personas.py`, `tests/test_workers_registry.py` and
  `tests/test_worker_disk_guard.py` give 126 passed. `python3 tools/spec_lint.py`: exit 0.
- Full suite left to gating.

### Test record (2026-11-04, review loop 9)

- New tests in `tests/test_remote_persona_limits.py`, both failing with the source changes
  reverted (2 failed): `test_an_automatic_pass_keeps_a_claude_check_failure` (`nw workers
  check` with a failing `claude_check` records `check_ok: false`, `check_failed: claude`; a
  following passing `WK.check(cfg, rec)` leaves the worker failing; the next passing `nw
  workers check` clears it; an SSH failure, `check_failed: probe`, is still cleared by an
  automatic pass) and `test_set_affinity_leaves_the_snapshot_when_the_store_write_fails`.
- `uv run pytest -q -n 6` on the persona-limits, remote personas and gates, workers
  registry, bootstrap, drain, update (command and schedule) and disk-guard files: 459 passed.
- Full suite left to gating.

### Test record (2026-11-04, gate loop 3)

- The gate failure `test_agentic_nonblocking.py::test_heartbeat_spans_many_ticks` (a stale
  heartbeat sample with `lease_ttl_s: 2` under `-n 2` load) is a timing margin in the test;
  this branch does not touch the lease or `_heartbeat_while`. Main had already fixed it
  (b319caaf: ttl 8, a 7 s run, `max(age) < 8`). Main's `tests/test_agentic_nonblocking.py`
  was copied here unchanged. `uv run pytest -q -n 2 tests/test_agentic_nonblocking.py
  tests/test_tui_campaign_screen.py::test_park_runs_end_to_end_through_the_screen`: 8 passed.
  Full suite left to gating.

### Test record (2026-11-04, gate loop 4)

- The gate failure `test_agentic_dashboard.py::test_existing_payload_keys_and_values_are_unchanged`
  was the SPEC-0410 key pin not listing this spec's new `held_by` queue-item key. `held_by` was
  added to the pin's `_ADDED` set. `uv run pytest -q -n 4` on the dashboard, TUI, queue, queue
  CLI, queue visibility and logs files: 405 passed, 1 skipped; on all `tests/test_dashboard_*.py`,
  `tests/test_tui_*.py` and `tests/test_agentic_dashboard*.py`: 929 passed, 2 skipped. Full suite
  left to gating.

### Test record (2026-11-04, review loop 10)

- Steward-scoped pass: only the review's major (held runs charged their budget) and the
  optional spec-review skip were fixed.
- `tests/test_remote_persona_limits.py`: `_apply_held` applies a held step's result through
  `Q._apply` and asserts that `state.cost.total_usd`, the persona's `by_persona` entry and the
  `local` entry of `cost_by_worker` do not change, and that the run's `run.end` has
  `charged_usd: 0.0` with `cost_estimated: false`. It is used by
  `test_a_backoff_begun_after_the_gate_holds_the_dispatch` (`HeldRunner`, with and without a
  worker), `test_a_job_lost_during_the_backoff_is_not_rerun_locally` (`_local`) and
  `test_a_remote_429_whose_write_back_failed_starts_the_backoff_and_holds_the_rerun`
  (`_rerun_locally`). With the source changes reverted, these tests fail (4 failed).
- `test_a_backoff_begun_after_the_gate_holds_the_spec_writer_at_its_start` and
  `test_a_backoff_begun_after_the_gate_holds_the_resolver_at_its_start` (`_gated_runner`) now
  assert `charged_usd: 0.0` and an unchanged `total_usd`. With `HeldRunner` reverted, both
  fail.
- New: `test_an_ungated_spec_review_run_neither_starts_nor_resets_the_backoff`.
- `uv run pytest -q -n 4 tests/test_remote_persona_limits.py`: 85 passed. `uv run pytest -q
  -n 6` on the spec writer, resolver, remote personas and gates, pull workers (and their
  security tests), runner, test-waits and affected-tests replay files: 497 passed.
  `python3 tools/spec_lint.py`: exit 0.
- Full suite left to gating.

### Test record (2026-11-04, gate loop 5)

- The gate failures `test_agentic_adopt.py::test_unrecorded_commit_only_for_adopted` and
  `test_agentic_index_lock.py::test_fresh_flight_never_calls_the_helper` came from review loop
  10: `_do_persona` read `req.persona`, and a fresh flight or an adopted run may carry no
  request. The four `_note_rate_limit` calls now take the persona from `queue._run_persona`
  (the request's, else the step's).
- New: `test_a_persona_run_with_no_request_still_folds_its_429` (fresh and adopted, `req=None`):
  the run does not crash and its 429 starts the backoff. Both cases fail with the fix reverted.
- `uv run pytest -q -n 4 tests/test_agentic_adopt.py tests/test_agentic_index_lock.py
  tests/test_remote_persona_limits.py`: 138 passed. The gate's affected set
  (`tools/affected_tests.py --guards`, run with `-n 6`): 5575 passed, 7 skipped.

### Test record (2026-11-04, review loop 11)

- New tests in `tests/test_remote_persona_limits.py`, failing with the source changes reverted
  (7 failed): `test_a_backoff_mutes_only_the_campaigns_the_gate_held`,
  `test_holds_of_a_runner_that_stopped_ticking_stop_muting_the_detectors` (`rate_limit` and
  `persona_cap`), `test_a_held_run_detached_before_collect_is_adopted_at_no_cost` (with and
  without a worker: the adopting `ClaudeRunner` and `_close_stale` both charge 0.0),
  `test_a_local_fallback_held_by_the_backoff_and_detached_is_adopted_at_no_cost`, and the
  `at` assertion added to `test_flush_keeps_since_while_the_hold_lasts_and_resets_it_on_a_change`.
  The detector tests that write the holds file now write a fresh `at`.
- `uv run pytest -q -n 6 tests/test_remote_persona_limits.py`: 93 passed. `uv run pytest -q
  -n 6` on the affected-tests replay, adopt, dashboard, e2e, events (and settings), queue
  visibility, quiet, resolver, reviewers, runner, spec writer, watchdog gaps, pull workers
  (and their security tests), remote gates and personas, test-waits and index-lock files:
  872 passed. `python3 tools/spec_lint.py`: exit 0.
- Full suite left to gating.

### As shipped (2026-11-02)

- **Waiver (2026-11-03).** The real-persona-campaign-on-box and real-429 manual steps were
  never performed (box is gate-only; a real 429 cannot be produced on demand) and were
  waived by the human; the real-429 check is deferred to SPEC-0346. Shipped behavior is
  covered by automated tests only.

- **Module.** `agentic/persona_gate.py` holds the gate (`Gate`), the backoff
  (`is_rate_limit`, `note_run`, `rate-limit.json` under `rate-limit.lock`), the holds
  (`persona-holds.json`, `held_by`), affinity (`affinity`, `failing`, `order`,
  `set_affinity`, `clear_affinity`) and `cost_by_worker`.
- **Gated steps.** The gate runs in the tick after `plan_step` (so after the campaign cost-cap
  park) and before `_prepare_run`, which is before SPEC-0344's eligibility check in
  `_do_persona`. Gated step kinds: `implement`, `triage`, `review` (the review triager
  included), `write_spec` and `resolve`. The campaign's `spec_review` step is not gated, and
  `spec_reviewer` runs are not counted. Gate, close, open and finalize steps are not persona
  runs and are never held.
- **Counting live runs.** The live count is taken once per tick, and only when `max_personas`
  is set. It is the union, keyed by `(campaign, run_id)`, of the open runs of every active
  campaign (a `run.start` with no `run.end`, which covers local runs, detached runs and the
  local side of remote runs) and the live `kind: persona` remote-job records. Runs the tick
  admits are added to it as they are admitted.
- **A partly capped fan-out.** The trimmed step carries the held members in `Step.held`.
  When the flight is applied, `_apply_reviews` stores the valid verdicts and stays in
  `REVIEWING` with reason `persona_cap` and a `persona cap: … wait …` note, without routing.
  Members that were held use no retry. A member that ran without a valid verdict uses its one
  retry, as in a full pass. A member that ran without a valid verdict and had already used its
  retry parks the campaign `review_escalated`, as `decide_reviews` would in a full pass. The
  next ticks plan the pending reviewers again. When the queue adopts a fan-out after a restart
  while `max_personas` is set, the pending reviewers outside the adopted members are carried as
  `held` (`_adopted_held`), so they are not charged a retry.
- **Rate-limit detection.** `api_error_status` decides when the result JSON has it: 429 or
  529 counts. Without it, the result message must start with `API Error` and its first line
  must match `\b429\b`, `\b529\b`, `rate[ _]limit` or `\boverloaded\b`.
  `rate_limit` also matches because it is the API's error type name. A message naming
  an account limit never counts, whatever its status: `usage_limit`, `usage limit`, `session
  limit`, `weekly limit`, `<n>-hour limit`, `hit your … limit` or a time-of-day reset
  (`resets 3am`, `resets at 3:30 pm`) (`_ACCOUNT_LIMIT_RE`, which covers the claude CLI's
  "5-hour limit reached ∙ resets 3am" and "You've hit your limit · resets 3am"). A bare
  "limit reached" or "resets in 30s" is not an account limit (review loop 6).
  `events.RATE_LIMIT_MARKERS` is the documented subset of `_TRANSIENT_MARKERS`.
- **Backoff file.** `{until (ISO), backoff_s, reset?}`. A reset writes `backoff_s: 60` plus
  `reset: true`, so the next episode uses 60 s instead of doubling the stored value. A run's
  start time is taken just before `runner.run`. An adopted run's start time is unknown, so it
  never resets the backoff. Every campaign persona run's result is folded in:
  `_do_persona` (after any write-back re-run), `_do_write_spec` and `_do_resolve`.
- **`rate_limited` event.** It is a queue event (`EVENT_TYPES`) carrying the failing run's
  campaign. The quiet conductor holds it (`quiet.RULES` and the `nw-conduct` skill's
  always-held list), because dispatch resumes on its own.
- **`nw queue status`.** No such command existed, so `status` is registered as an alias of
  `nw queue list`. `nw.queue.v1` items gain `held_by` (`rate_limit`, `persona_cap` or null;
  null while a run is in flight), and the payload gains `personas`:
  `{max_personas, rate_limit: {until, backoff_s, active}}`. The table shows
  `STATE [held: …]`.
- **Holds and detectors.** The tick rewrites `persona-holds.json` with the campaigns it held
  (each with `held_by` and `since`). `campaign_silent` (`watchdog_checks`) and
  `stuck_items` (`state_stuck`, and the conductor ping's stuck list and count) skip a
  campaign with no run in flight in either of two cases. Case 1: the backoff is running and
  the campaign has a `rate_limit` hold. Case 2: the campaign has a `persona_cap` hold. (Until
  review loop 11, case 1 also covered every campaign in a persona state; see below.)
- **Affinity.** State gains `remote_affinity` and `remote_affinity_at`. `dispatch` sets them,
  under the item lock, when it places the first persona run while the affinity is null.
  `failing` means one of: the worker is disabled; the worker's `check_ok` is false (`nw
  workers check` now records `check_ok` and `checked_at` on the registry record); or the
  campaign's ledger has a `worker_job_lost` on that worker at or after
  `remote_affinity_at`. Such a loss also voids the affinity when it is read, which covers gate
  losses without writing campaign state from the gate thread. A persona job's loss now also
  appends `worker_job_lost` to the campaign ledger (gate losses already did) and clears the
  stored affinity. Gate runs reorder `pools_for`'s pools so that the affine worker comes
  first, unless it is failing; a failing affine worker goes after the other remote pools, even
  when the registry order put it first. A full pool falls through in `gate_slots.acquire`.
  Gate runs never set the affinity. A `worker_job_lost` keeps that worker failing for the
  campaign (the Design's "had a `worker_job_lost` for this campaign") until a new affinity is
  set or for at most `persona_gate.LOSS_FAILING_S` (1800 s) after the loss, whichever comes
  first; the persona run then goes to another worker or runs locally. A loss from before any
  affinity counts the same way.
- **Cost.** `campaign_export` gains the `cost_by_worker` campaign column. `nw campaign show`
  gains `cost_by_worker` in its JSON output and a `cost by worker` line in the text output.
  Both sum `charged_usd` of `run.end` by `worker`, with no worker counted as `local`. Remote
  costs already went through `_record_run`, so `_cap_blocks` treats them like local costs.
- **Review loop 4.** Gate runs now put every failing worker after the healthy remote pools,
  not only the affine one. This includes a worker that lost a job of this campaign since the
  affinity was set, even though the loss voids the affinity. The tick's gate also counts the
  open runs of campaigns that still have a step in flight but are no longer active (for
  example, a human parked one mid-run). The detectors skip a `persona_cap` hold for at most
  `persona_gate.CAP_MUTE_MAX_S` (2 h) from its `since`, then report the campaign again, so a
  live count inflated by a run that never ends cannot mute them forever. `nw queue status`
  still shows the hold. `nw queue status` has its own help line naming it as the alias of
  `list`.
- **Review loop 5.** Three fixes. (1) A loss stops making the worker failing after
  `LOSS_FAILING_S` (see Affinity), so a gate job lost before any affinity no longer keeps a
  single persona worker off the campaign for its whole life. (2) The live count ignores an
  open run past its deadline (its `run.start` time plus its `timeout_s`, or the longest job
  timeout when absent, plus the worker TTL) and a live `kind: persona` record past its
  `deadline_at` (absent: `submitted_at` plus the longest job timeout plus the TTL). A run that
  never gets its `run.end`, or a record that never goes final, therefore frees its cap slot
  once the run's timeout would have killed it or the job would have been lost.
  (3) The wider account-limit match above.
- **Review loop 6.** Four fixes. (1) The account-limit match no longer treats a bare `limit
  reached` or `resets` as an account limit, so "API Error: Rate limit reached for requests"
  with status 429 starts the backoff. (2) A persona job's `worker_job_lost` names the
  `run_id`, and the live count restarts that run's deadline at the loss: the local re-run
  under the same run id keeps its cap slot for its own full timeout. (3) In a capped fan-out,
  a dispatched member whose `_prepare_run` failed (no `run.start`, not a config error) is
  charged a retry like a member whose run failed, and parks `review_escalated` once out of
  retries. (4) The local fallback of a remote persona run (`remote_personas._local`: a lost
  job or a failure before submission) and the re-run after a failed write-back
  (`queue._rerun_locally`) do not start while the backoff runs. The run ends interrupted
  (the re-run after its own `run.start`, closed by the `run.end`), no retry is charged, and
  the tick's gate holds the step. Before the write-back re-run, the remote run's own result
  is folded into the backoff (a 429 there starts it), and the re-run's start time is its own.
- **Review loop 7.** Two fixes. (1) `remote_personas.dispatch` checks the backoff again for
  a gated persona step (not `spec_reviewer`) before it places the run. A backoff begun after
  the tick's gate read it returns a `HeldRunner`: the run starts neither on a worker nor
  locally, ends interrupted (no retry charged), and the next tick's gate holds the step.
  (2) An uncharged loss (`remote_gates.UNCHARGED`, a rotation) now appends `worker_job_lost`
  with the `run_id` and `charged: false` before the local re-run, so the cap restarts that
  run's clock as it does for a charged loss. `persona_gate.lost_since` ignores `charged:
  false` losses, so a rotation neither makes the worker failing nor voids the affinity, and no
  loss is recorded on the worker, as before.
- **Review loop 8.** Four fixes. (1) Only `nw workers check` (`WK.check(..., record=True)`)
  records a failed check as `check_ok: false`, including a missing `claude` on a persona
  worker. An automatic probe (an update's preflight or post-update check, bootstrap, `add`)
  records only a pass, which clears an earlier failure. A transient SSH failure during an
  update therefore never takes the worker off persona work. (2) `set_affinity` re-reads the
  stored state under the item lock: when another dispatch already stored a valid affinity,
  it stays (with its `remote_affinity_at`) and the caller's snapshot takes it over. (3)
  `_do_write_spec` and `_do_resolve` check the backoff again at run start
  (`queue._gated_runner`): a backoff begun after the tick's gate returns a `HeldRunner`, so
  the run ends interrupted with no retry or attempt charged, and the next tick's gate holds
  the step. (4) The account-limit match takes "hit your limit" only bare or with a usage,
  session, weekly, daily, monthly, model or `<n>-hour` qualifier. "hit your rate limit" and
  "hit your request limit" are rate limits.
- **Review loop 9.** A failed check now also records `check_failed`: `claude` when `nw workers
  check`'s claude check failed, `probe` for an SSH or info failure. An automatic probe's pass
  clears only a `probe` failure; a `claude` failure stays until the next `nw workers check`
  passes, since the automatic probe never checks claude. `set_affinity` returns False and
  leaves the snapshot unchanged when the stored write fails.
- **Review loop 10.** A run held by the backoff never started, so it costs nothing.
  `runner._synthetic` takes `cost_usd`, and `HeldRunner.run`, the backoff branch of
  `remote_personas._local` and the backoff branch of `queue._rerun_locally` pass `0.0`. The
  run is then not charged its budget as an estimate: `total_usd`, `by_persona`, `charged_usd`
  and `cost_by_worker` do not change, and a held run cannot cause a `cost_cap` park. The other
  `_synthetic` callers (stale or orphaned runs) still report an unknown cost.
  `queue._note_rate_limit` skips `UNGATED_PERSONAS` (spec-review) runs, so they neither start
  nor reset the backoff.
- **Review loop 11.** Three fixes. (1) `held_by` returns `rate_limit` only for a campaign
  the last tick's gate held on the backoff, not for every campaign in a persona state while a
  backoff runs, so a campaign stuck for another reason during another campaign's backoff is
  still reported. (2) `Gate.flush` stamps the holds file with `at` (the tick's time) on every
  tick with a hold, and `read_holds` returns no holds when `at` is missing or older than
  `persona_gate.HOLDS_FRESH_S` (600 s). Holds left by a runner that stopped ticking therefore
  mute the detectors for at most 10 minutes, not up to `CAP_MUTE_MAX_S`. `nw queue status`
  then shows no `held_by` either. (3) A held run (`HeldRunner`, the backoff branches of
  `remote_personas._local` and `queue._rerun_locally`) claims its run dir with `proc.json`
  `{orphaned: true, held: true}` (`runner.mark_held`). When it detaches at `enter_collect`
  because a stop or restart races it, the next runner's adoption sees an orphaned run, and
  `runner._synthetic` charges a `held` run dir 0.0 whoever closes it, so the run is not
  charged its budget as an estimate.
- **Test support.** A `FakeRunner` script entry may carry
  `api_error: {status, message}`, which yields an API-error result.

## Clock Log

Use `nw idea clock-in IDEA-560` / `nw idea clock-out IDEA-560`.

## Rollout / migration

1. `max_personas` is unset by default, so local concurrency is unchanged; set it when
   persona workers are enabled (SPEC-0344).
2. The rate-limit backoff is active from the start; it only triggers on API-error rate
   limits, so ordinary failures behave as before.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass (`uv run pytest`); manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None. Decided while splitting SPEC-0333 and in review d5154998fba3:
- The persona cap and the rate-limit backoff are global, with a 60 s to 15 min backoff, and
  form a dispatch gate rather than eligibility rules.
- The cap is opt-in (default null).
- Affinity is a preference, cleared on `worker_job_lost`.
