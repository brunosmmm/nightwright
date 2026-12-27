---
id: SPEC-0679
title: "A manual sentinel run also runs the cadence job that opened the red episode, so a green base ends it"
short_title: "Manual sentinel run ends a cadence red"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
kind: feature
source_idea: IDEA-1217
depends_on: [SPEC-0493, SPEC-0655]
tags: [agentic, gates, sentinel, cadence, redmain]
parent: SPEC-0651
---

## Context

IDEA-1217: on 2026-11-11 00:47 `nw queue sentinel run` was green on Meta-Tools main HEAD
`d3f40ddb`, red episode 8 stayed open, and a human ended it at 06:56 with `sentinel clear`.

The queue's events show why. Episode 8 was opened at 2026-11-10 18:58 by the cadence job
`integration` (source `cadence:integration`), not by the sentinel. Its `last_green_sha`
`c4f43ec4` was that job's last green. [SPEC-0493](./0493-cadence-runner-trigger-red-main-and-nightwright-jobs.md)
decided that a cadence episode is confirmed by its own job: `redmain.on_green`
(`src/nightwright/agentic/redmain.py`) returns without writing for a green of another source.
That rule is right. A cadence project's close gates exclude the heavy tiers
(`.nw/project.yaml`, `--exclude-marks integration,tui,remote,perf`), so a green close-gate run
proves nothing about the two failing integration tests.

The defect is that `nw queue sentinel run` does not run what the open episode waits for, and
says nothing about it: it prints `green`, exits 0, and the episode is still open. A sentinel
episode already closes on a green manual run (`sentinel.settle` calls `on_green`).

The effect on merges is narrower than on 2026-11-11, because `redmain.holding` now holds only
while the base tip equals `last_red_sha`. That is still the case that needs a manual run (a red
that was flaky or environmental, with every non-fix merge held, so the base cannot move). After
the base moves, the episode still stays open until its source is green.

## Goals / Non-goals

**Goals**
- A green `nw queue sentinel run` on the base HEAD ends an open red episode, whichever source
  opened it, after running the tests that source runs.
- The close is recorded in the queue's events.
- When the episode stays open, the command says so, says why, and does not exit 0.

**Non-goals**
- Closing a cadence episode from close gates alone (see *Alternatives considered*).
- Changes to the runner's own sentinel and cadence scheduling, to the hold rule
  (`redmain.holding`), or to `sentinel clear` and `sentinel resume-fix`.
- Running more than one cadence job in one command.

## Decision

`nw queue sentinel run` keeps running and settling the close gates as today. When a red episode
with source `cadence:<job>` is open after that, the same command then runs `<job>` on the base
HEAD, under the same run lock. The job's result is settled by the existing cadence path, so a
green job closes the episode (`red_main_cleared`, escalation withdrawn, holds released).

This reads the idea's "a green close-gate run must close the episode" as "a green run of the
base must close it": where the close gates do not cover the episode's tests, the command runs
the job that does. The runner's sentinel runs are unchanged.

## Design

### `sentinel.run`

`run(...)` (`src/nightwright/agentic/sentinel.py`) gets a keyword `confirm_episode: bool =
False`. Only the CLI command `queue sentinel run` passes True; the runner's call and `adopt`
do not.

With `confirm_episode`, inside the one `run_lock` held for the whole command:

1. Run, settle and note the close gates as today.
2. Stop here if that run was interrupted, `stop` is set, or `redmain.enabled(cfg)` is False.
3. Read the red record **after** step 1. If no episode is open, or its source is `sentinel`,
   stop. Reading after step 1 also covers a green close run that closed a sentinel episode and
   promoted a pending `cadence:<job>` red: that job runs now.
4. Take `<job>` from `redmain.cadence_job(source)` and run it with the lock already held:
   `cadence._run_locked` is exposed as `cadence.run_held` (and `cadence.run` calls it under its
   own `run_lock`). Arguments: the same `project_cfg`, `stop`, `cut` and `now`,
   `reason="manual"`, `durable=False`. The run lock is not released and retaken in between, and
   `run_held` takes no lock of its own (a second `flock` in one process raises `Busy`).

`run_held` settles as any cadence run does: `cadence.finish`, `redmain.on_green` or `on_red`
with source `cadence:<job>`, and one `cadence` event. So a red job updates the open episode,
and a job that did not finish (`ok` None) changes no episode. Only one job runs: an episode
promoted by this job's green is reported, not run.

A job step that cannot start or raises an `Exception` (the job is no longer in the project's
`cadence:` list, the worktree cannot be prepared) does not discard the close run's result. It
is reported as `ok` None with `error`, and the episode stays open.

The job tests the base HEAD at the time it starts, which can be newer than the close run's sha.
Both shas are reported.

### Result and CLI

With `confirm_episode` the result dict has two more keys, which `--json`
(`nw.queue.sentinel.v1`, additive) emits:

- `episode_job`: null when no job was needed, else `{episode, job, ok, sha, interrupted,
  error, failing, logs}`, where `episode` is the number of the episode the job was run for.
- `red_episode`: null when no episode is open at the end, else `{episode, source}`. It is read
  when the command ends, on every path, including those that stop at step 2 or 3.
  `red_episode` is null when `agentic.red_main.enabled` is false.

The text output (`cli_queue.py`, `queue_sentinel_run`) adds one line for `episode_job`, naming
the job and the episode number:

| Job result | Line says |
|---|---|
| green, that episode closed | episode closed; "held merges are released" only when `red_episode` is null |
| green, but that episode is still open (the close was not written) | episode stays open; see the `red_main_failed` journal entry |
| red | episode stays open, with the failing ids |
| not finished or interrupted | episode stays open, with the error or "interrupted" |
| job not configured | episode stays open; `nw queue sentinel clear --project P` |

If `red_episode` is not null and `episode_job` is null or names another episode, one more line
says that the episode is open, with its source.

Exit code: with `confirm_episode`, exit 0 only when the close run is green, `episode_job` is
either null or has `ok` True, and `red_episode` is null. Otherwise 1. A green run can leave an
episode open in two ways: `on_green` promoted a pending red of another source, or the close was
not written (`redmain.on_green` raised `OSError` or `ValueError`, which `cadence._finished` and
`sentinel.settle` only journal as `red_main_failed`).

The command's help says that it also runs the cadence job of an open cadence episode.

### Conduct skill

In `skills/nw-conduct/SKILL.md`, the `red_main_fix_opened` / `red_main_cleared` and
`close_held` rows say "a green run of the episode's source" instead of "green sentinel", and
that `nw queue sentinel run --project <P>` runs that source by hand.

## Alternatives considered

- **Let a green close-gate run close any episode.** It would release held merges on a base
  whose failing heavy-tier tests never ran, and reverses SPEC-0493's decision.
- **Close it when the close run's selection happens to contain the failing ids.** Close runs
  report failures, not the ids they ran, and remote results would need a new field.
- **Run only the cadence job when a cadence episode is open.** The same command would then
  sometimes not settle the reuse state or `force_full_close`.
- **Only print a hint to run `nw gate cadence run <job>`.** That command only sets the job's
  `forced` flag and needs a live runner; the human would still have no direct green-to-closed
  step.

## Acceptance criteria

- [x] With an open `cadence:<job>` episode, no pending red, a green close run and a green job,
      `nw queue sentinel run` closes the episode, appends `red_main_cleared` (with
      `source: cadence:<job>` and the tested sha) and a `cadence` event with `reason: manual`,
      withdraws the episode's escalation, and exits 0.
- [x] A red job leaves the episode open with the job's failing ids, and the command exits 1.
- [x] A job that does not finish, raises, or is not configured leaves the episode open, keeps
      the close run's result in the output, and the command exits 1.
- [x] A red close run with a green job closes the cadence episode, opens the deferred sentinel
      episode, reports it in `red_episode`, and exits 1.
- [x] If any red episode is open when the command ends (one promoted by the job's green, or one
      whose close failed to write), the output names it and the command exits 1.
- [x] A green close run that closes a sentinel episode runs no job when nothing is pending, and
      runs the promoted job when a `cadence:<job>` red was pending.
- [x] No job runs when the close run was interrupted, when `agentic.red_main.enabled` is false,
      or when `sentinel.run` is called without `confirm_episode` (the runner's path).
- [x] The run lock is held without a gap from the start of the close run to the end of the job.
- [x] `--json` carries `episode_job` and `red_episode` as described, and the text output says
      whether the episode closed or stays open and why.
- [x] The command's help and the two conduct-skill rows describe the new behavior.

## Test plan

- **Automated tests:** extend `tests/test_agentic_cadence_run.py` (already marked
  `pytestmark = pytest.mark.fast`; no second marker), using its `cw` fixture and `_cli` helper
  to invoke `queue sentinel run` against a real git repo and real local gates:
  - green job closes a cadence episode: record, both events, escalation withdrawn, exit 0,
    JSON keys and text line;
  - red job, `RemoteFailure`, raising worktree preparation and unconfigured job: episode open,
    close result still printed, exit 1;
  - red close gates with a green job: cadence episode closed, sentinel episode open and
    reported, exit 1;
  - green job with a pending red of a second cadence job: the first episode closes, the
    promoted one is named in `red_episode` and the text output, its job does not run, "held
    merges are released" is not printed, exit 1;
  - failed write: `redmain.on_green` raising `OSError`, once after a green job on a cadence
    episode and once inside `sentinel.settle` on a sentinel episode: the episode stays open and
    is named in the output, `red_main_failed` is journalled, exit 1;
  - sentinel episode: closed by the close run, no job; with a pending cadence red, the job runs
    and closes the promoted episode;
  - interrupted close run, red-main disabled, and `SN.run` without `confirm_episode`: no job;
  - the job's gate sees `SN.running` true and no other caller can take the run lock between the
    two runs.
- **Skill guard:** `tests/test_skills.py` passes.
- **Manual verification:** none required; the CLI tests run the real command path. On the next
  natural cadence red, `nw queue sentinel run --project Meta-Tools` may be used to confirm it.
- **Regression guard:** `tests/test_agentic_sentinel.py`, `tests/test_agentic_cadence.py`,
  `tests/test_redmain.py` and the existing `tests/test_agentic_cadence_run.py` tests pass
  unchanged. `python3 tools/test_tiers.py --check` exits 0.

### Test record (2026-12-26)

- `uv run pytest -q tests/test_agentic_cadence_run.py`: 55 passed, including the new SPEC-0679
  tests (the module's tests sum to about 16 s, under the 20 s limit of the `fast` tier).
- `uv run pytest -q tests/test_agentic_sentinel.py tests/test_agentic_cadence.py
  tests/test_redmain.py tests/test_skills.py`: 216 passed, none of them edited.
- `python3 tools/test_tiers.py --check`: exit 0. `python3 tools/spec_lint.py`: run after the
  ledger was regenerated.
- The affected tests were left to gating, which also serves as the no-regressions check. No
  manual verification (none required).

### Test record (2026-12-26, after review)

- Added tests for the command help and the two conduct-skill rows, for `stop` and `cut` reaching
  `cadence.run_held`, and for the text line of an interrupted job. No production change.
- `uv run pytest -q tests/test_agentic_cadence_run.py`: 58 passed.
  `python3 tools/test_tiers.py --check`: exit 0.

### As shipped (2026-12-26)

Built as designed. Two review findings that the accepted text does not spell out:

- Two product pages were also updated:
  `docs/product/loop/close-reuse-and-sentinel.md` (the `nw queue sentinel run` bullet: the
  cadence job and the new exit conditions) and `docs/product/loop/operate-reference.md` ("When
  the base turns red": a green run of the episode's source closes the episode).
- An interrupted job (not listed in the third criterion) also leaves the episode open and exits
  1, and is tested: `episode_job.interrupted` is true and the job row has no `inflight`.

## Rollout / migration

No data migration. The behavior applies to the next `nw queue sentinel run`, including on an
episode already open. A project without `cadence:` sees no change. On a cadence project with an
open cadence episode the command takes longer, by the job's duration.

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
