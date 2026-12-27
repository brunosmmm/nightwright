---
id: SPEC-0654
title: Cadence test jobs get a full rerun, so one flaky test no longer opens a red episode and holds every merge
short_title: "Full rerun for flaky cadence reds"
status: done
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
source_idea: IDEA-1637
tags: [cadence, gates, flaky, red-main]
depends_on: [SPEC-0289, SPEC-0293, SPEC-0493]
parent: none
---

## Context

A red cadence run ([SPEC-0493](./0493-cadence-runner-trigger-red-main-and-nightwright-jobs.md))
opens a red episode at once: every merge that is not a fix is held, and a fix campaign is
opened. Recent reds look like flaky tests. From 2026-12-21 to 2026-12-25 there were 9 red
cadence runs and 8 episodes (22 to 29), each run with one failing test. In all 9 the runner's
targeted rerun of that test passed, yet the run was still recorded red. Episodes 24, 26, 28
and 29 later went green on a sha that had been red, so no code change fixed them. They stayed
open 65 to 90 minutes, because a red job is retried only after an hour (`sentinel.RETRY_S`).
On 2026-12-25 episode 29 held a campaign close, opened two fix campaigns and delayed a runner
restart by 21 minutes.

The cause: all five jobs under `cadence:` in `.nw/project.yaml` set `retries: 1`. In the
[SPEC-0289](./0289-gate-ladder-v2.md) ladder (`gates._run_ladder`,
`src/nightwright/agentic/gates.py:749`) the first retry reruns only the failing tests, and a
pass there cannot turn the gate green; only a full rerun can. With `retries: 1` a run that gets
a targeted rerun can never change its verdict (`fast-full`, which has none today because of the
parentheses in its `cmd`, gets one full rerun instead). The `pytest` campaign gate uses
`retries: 2`. SPEC-0493 set 1 without discussing this; this spec amends that value and gives
`fast-full` a `retry_cmd`.

Separately, `cadence.py` never writes to the cross-campaign flaky-test record
([SPEC-0293](./0293-gate-ladder-v2-cross-campaign-flaky-test-record.md)): only the queue's
campaign gate path (`queue._flaky_events`) does.

## Goals / Non-goals

**Goals**
- A cadence run whose failure does not repeat, in its targeted rerun and then in a full rerun,
  is green and opens no red episode.
- A failure that repeats in the targeted rerun is still red at once.
- A flake that went green this way stays visible: on the `cadence` event and in
  `nw queue flaky`.

**Non-goals**
- Accepting a targeted pass as green.
- Changing the ladder (`gates.py`), `redmain.py` or `sentinel.RETRY_S`.
- Letting a merge through when the failing test cannot be affected by its files. That is an
  acceptance criterion of the epic [SPEC-0651](./0651-nw-scheduling.md); every recent
  targeted rerun passed, so there is no evidence yet that this spec needs it.
- Fixing individual flaky tests (IDEA-1361, IDEA-1460).

## Decision

Set `retries: 2` on the five cadence jobs and give `fast-full` a `retry_cmd`, so that every job
runs first the targeted rerun, then, only if it passed, one full rerun whose result is the
verdict. When a cadence run ends green with flaky test ids,
`cadence.py` records them in the flaky-test record with source `rerun` and lists them on the
`cadence` event.

## Design

### Config (`.nw/project.yaml`)

`retries: 1` becomes `retries: 2` on `fast-full`, `integration`, `tui`, `remote` and `perf`.
`fast-full` also gets
`retry_cmd: uv run pytest -q -n 0 -m "not (integration or tui or remote or perf)" {failing}`.
Without it, the parentheses in its `cmd` match `gates._SHELL_OPS_RE`, `_targeted_ids` returns no
ids, and the job would get two full reruns, no targeted rerun and no flaky record. The other
four commands have no shell operators, so the ids are appended to `cmd`.

`project.cadence_gate` (`src/nightwright/agentic/project.py:351`) already copies `retries` and
`retry_cmd` into the gate dict, so local runs, remote worker runs and a red-main fix campaign's close
re-run of its job (`gates.cadence_job_of`) all pick it up.

The ladder then behaves as follows (unchanged code):

| Attempt 0 | Retries | Verdict |
|---|---|---|
| green | none | green |
| red, complete failing-id list | targeted red | red, no full rerun |
| red, complete failing-id list | targeted green, full green | green, `flaky` = the ids |
| red, complete failing-id list | targeted green, full red | red, with the full rerun's failing ids |
| red, no usable failing ids | up to two full reruns | green at the first that passes, else red |
| timed out or interrupted | none | as today |

A targeted rerun that exits with a pytest usage or no-tests code is inconclusive, and the full
rerun decides; no flaky id is recorded then. The same holds for the "no usable failing ids"
row, which gains a second full rerun compared with today.

### Recording flakes (`src/nightwright/agentic/cadence.py`)

In `_run_locked`, once `out["ok"]` is `True`:

- `ids` = the distinct `flaky` ids of all results, in order. The local path returns them on
  `GateResult.flaky`, and a remote result already carries them (`remote_gates.py`).
- If `ids` is not empty, call
  `flaky.record(cfg, project, ids, campaign=campaign_id(project, job), source="rerun")`.
  `record` stamps the time itself. No new source value and no schema change. The job's id
  (`sentinel-<project>-<job>`) counts in the record's `campaigns` column like one campaign.
- A failed write (`OSError`, `ValueError`, `TypeError`, `AttributeError`, as in
  `queue._flaky_events`) is journalled with `SN._journal` and changes nothing else: the run
  stays green.
- The `cadence` event gets an optional `flaky` key, capped at `FAILING_EVENT_MAX` ids and
  absent when there are none. `schemas.EVENT_KEYS` lists required keys only, so it does not
  change. The flaky ids are passed to `_event`; the return value of `cadence.run` keeps its
  keys.

The event carries `flaky` even when the record write failed. A red or interrupted run records
nothing.

### Time budget

- `remote_gates.job_timeout_s` is `gate_budget_s` + `timeout_s` x (1 + `retries`), capped at
  4 h: 3600 + 3 x 2400 = 10800 s with the default budget, under the cap. The deadline in
  `_run_standalone` derives from that header value plus the worker TTL, so it covers three
  attempts. No change.
- A worker does not start a full rerun that would, going by attempt 0's duration, end after
  `gate_budget_s` (3600 s by default) from the job's start. A run that slow stays red, as
  today. The observed jobs (about 5 minutes for `tui`, 12 for `integration`) fit.
- A stop or cut during the ladder gives an interrupted result: `cadence.abort`, never red.

### Known limit

The fix brief of a red run takes its log tail from the gate result's `log`, which is attempt
0's, while the failing ids are the verdict attempt's. When the full rerun fails on a different
test, the tail can show the first failure; the ids in the brief are still correct and the
`.r2.log` sits next to it. The `pytest` gate already behaves this way, and this spec does not
change it.

## Alternatives considered

- **Accept a targeted pass as green** — SPEC-0289 explains why it proves too little: test
  order and leaked state.
- **A separate confirmation step in `redmain.py`** — the ladder already does this.
- **A shorter `RETRY_S`** — merges are still held and a fix campaign is opened first.
- **Let unrelated merges through a red** — a larger change, left to SPEC-0651.

## Acceptance criteria

- [x] All five jobs under `cadence:` in `.nw/project.yaml` set `retries: 2`, each of them
      yields targeted ids for a complete pytest failing list (so a targeted rerun runs), and the
      project config validates.
- [x] A cadence run whose first attempt is red and whose targeted and full reruns pass is
      green: `ok` is `True`, no red episode opens, and there are three attempts.
- [x] That run's `cadence` event lists the flaky ids in `flaky`, and the flaky-test record
      counts each of them once under the project with source `rerun`.
- [x] A passing targeted rerun followed by a failing full rerun opens a red episode, and
      records no flaky id.
- [x] A failing targeted rerun opens a red episode with no full rerun.
- [x] A remote cadence result carrying `flaky` ids is recorded and reported the same way.
- [x] A failed write of the flaky-test record leaves the run green, with the ids still on the
      event and the failure journalled.
- [x] A green run with no flake has no `flaky` key on its event and writes nothing to the
      record.
- [x] A stop between attempts makes the run interrupted: no episode and no flaky record.
- [x] The remote job timeout of each cadence job covers three attempts of `timeout_s`.

## Test plan

- **Automated tests:**
  - `tests/test_agentic_dogfood_config.py`, extend
    `test_dogfood_cadence_declares_the_five_heavy_jobs`: every job has `retries == 2`, and
    `remote_gates.job_timeout_s` of its `cadence_gate` is at least `3 * timeout_s` plus
    `gate_budget_s` and below `MAX_JOB_TIMEOUT_S` (default settings). Also, for every job,
    `gates._targeted_ids(P.cadence_gate(job), {'failing': ['tests/test_x.py::test_a'],
    'failed': 1, 'errors': 0}, job['cmd'])` returns that id, and for `fast-full` the
    `retry_cmd` keeps the marker expression and holds `{failing}`.
  - `tests/test_agentic_cadence_run.py` (keeps its one `fast` marker). New cases use a job
    with `results: {format: pytest}`, `retries: 2` and a shell script, kept outside the
    worktree, that prints a pytest-style short summary (like `PY_FAIL` in
    `tests/test_agentic_gates.py`) and counts its calls, with a `retry_cmd` holding
    `{failing}`:
    - `test_flaky_run_is_green_recorded_and_opens_no_episode`: red, green, green. Asserts the
      verdict, the three attempts in the sidecar, no episode, the event's `flaky` and the
      record entry.
    - `test_full_rerun_red_opens_an_episode`: red, green, red. Episode open, no record.
    - `test_targeted_rerun_red_opens_an_episode_without_a_full_rerun`: red, red. Two calls
      only, episode open.
    - `test_remote_flaky_result_is_recorded`: `run_detached` stubbed to return a green result
      with `flaky` ids.
    - `test_flaky_record_write_failure_keeps_the_run_green`: `flaky.record` raises `OSError`.
    - `test_stop_between_attempts_is_interrupted`: `stop` is set after attempt 0. No episode,
      no record.
    - Extend `test_green_local_run_events_logs_and_state`: no `flaky` key and no record file.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** after the merge, on the next cadence run that reports a flake,
  check that `nw queue flaky --project Meta-Tools` lists the test with source `rerun` and that
  `nw queue events` shows `flaky` on that `cadence` event. Note the result under *As shipped*
  if one has occurred by then; the automated cases are the proof otherwise.
- **Regression guard:** the existing tests of `tests/test_agentic_cadence_run.py` and the
  ladder tests of `tests/test_agentic_gates.py` pass unchanged apart from the extension above;
  `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-25)

- `uv run pytest -q tests/test_agentic_cadence_run.py tests/test_agentic_dogfood_config.py
  tests/test_agentic_gates.py`: 136 passed.
- `python3 tools/test_tiers.py --check`: exit 0. `python3 tools/spec_lint.py`: exit 0.
- `fast-full`'s `retry_cmd`, expanded by `gates.targeted_cmd` with one real test id, run against
  real pytest: 1 passed.
- The affected tests were left to gating.

### As shipped

As designed. The manual verification (a real flaky cadence run after the merge) is still to be
observed; the automated cases are the proof until then.

## Rollout / migration

No data migration. The config and code take effect once merged and the runner has picked them
up. Cost: one extra full run of a job only after a red whose targeted rerun passed (9 times in
5 days), against an hour or more of held merges. After release, compare red episodes per week,
and how many went green on a sha that had been red, with the 8 episodes and 4 such cases of
2026-12-21 to 25. A test that often fails under load can also fail the full rerun; the episode
then opens as before, and `nw queue flaky` names the candidates to fix.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the added and changed test files pass, as do the queue's gates.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
