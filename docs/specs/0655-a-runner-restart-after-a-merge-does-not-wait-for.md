---
id: SPEC-0655
title: "A runner restart after a merge does not wait for remote sentinel and cadence jobs: the new runner re-attaches to them"
short_title: "Restart re-attaches sentinel jobs"
status: done
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, workers, gates]
depends_on: [SPEC-0341, SPEC-0633, SPEC-0634]
source_idea: IDEA-1630
---

## Context

After a merge that changes nightwright's own code, the runner drains (starts no gate, close,
resolve, `write_spec` or `finalize_split` step for any project) and then re-execs
([SPEC-0194](./0194-runner-follows-merged-code-re-exec-between-ticks.md)). In `runner.jsonl`,
38 drains ran from 2026-12-22 to 2026-12-25 13:01: 20 took 9 s or less and 18 took 192 s or
more (four over 10 minutes: 702, 714, 746 and 1281 s). In 14 of the 18 long ones the last thing
waited for was a cadence test job (`tui`, `remote`, `integration`, `fast-full`), in 4 a close.
Cadence jobs take a median of 294 s (`tui`) to 744 s (`integration`).

[SPEC-0633](./0633-a-red-episode-sentinel-run-is-submitted-as-slurm.md) makes the exec wait for
a sentinel or cadence run (`_exec_held` in `src/nightwright/agentic/queue.py`; up to
`REEXEC_ROUTINE_WAIT_S = 1800` s for a routine run, without limit for one a red episode waits
on), because cutting it wasted the run.
[SPEC-0634](./0634-nw-gate-run-sentinel-and-cadence-jobs-should.md) submits such a job and
attaches to it, but keeps the job record in memory (`remote_gates._run_standalone`) and lists
adoption by a new process as a non-goal. So a new process cannot find the job. Remote campaign
gates already have durable records and are detached and adopted
([SPEC-0341](./0341-coordinator-re-attach-job-records-and-adoption.md)).

## Goals / Non-goals

**Goals**
- A code-change re-exec does not wait for a sentinel or cadence run that is attached to a
  remote job, whether the run is routine or awaited by a red episode. Nor does it wait out a
  remote-placed run's wait for a gate slot.
- The new runner re-attaches to that job and finishes it as the old one would have, without
  starting it again.
- A runner that died (crash, SIGKILL, reboot) leaves a job the next runner re-attaches to.

**Non-goals**
- A run executing locally: it cannot be adopted and keeps the SPEC-0633 hold and cut.
- Runs started from a CLI process (`nw gate run`, `nw queue sentinel`, the CLI cadence run):
  they write no record and behave as today.
- Starting campaign work while the drain still waits for something else (IDEA-1132, built
  after this one), a flaky test holding merges (IDEA-1637) and the held close restarting every
  few seconds (IDEA-1638).
- Changing what a signal stop does.

## Decision

A sentinel or cadence run that the runner starts on a remote worker gets a durable job record
in `remote-jobs/`. A code-change exec detaches from the job and leaves the record live; the new
runner adopts the record, takes the project's run lock and the single `pool.sentinel` slot,
re-attaches, and applies the outcome. This amends SPEC-0633 (its exec hold now covers only runs
that cannot be adopted) and SPEC-0634 (it removes the "adoption by a new process" non-goal for
the runner's own runs). Both specs stay in force otherwise.

## Design

### The record

`SN.run` and `CAD.run` take `durable: bool = False`; only `_sentinel_step` and `_cadence_scan`
pass `True`. It reaches `remote_gates.run_detached` and `_run_standalone`, which write the record
through `remote_jobs.create` / `update` **before** `_submit` (so a submit the worker accepted
is never unrecorded) and set `accepted_at` after it. Fields beyond SPEC-0341's:

| Field | Value |
|---|---|
| `kind` | `"standalone"` |
| `campaign` | the run's `state["id"]` |
| `project`, `job` | project name; cadence job name, `null` for a sentinel |
| `sha`, `seq_or_run`, `reason` | tested sha, gate seq, cadence reason (`null` for a sentinel) |
| `logs_dir` | the directory the logs are written to |
| `started_at` | run start, for the cadence event's `duration_s` |
| `gates`, `gate_defs` | gate names and the gate definitions submitted |
| `timeout_s`, `lease` | as for campaign jobs |

`gate_defs` is stored so that the adopted result is judged by what was submitted, even when the
merge that caused the restart changed the project's `gates:` or `cadence:`.

One helper builds a run's id (`sentinel-<project>`, or `cadence.campaign_id(project, job)`) and
is used for `state["id"]`, the record's `campaign` and the attach registry. The job id stays
`<id>-gate-NNN-t<epoch>`. It matches neither `_GATE_ID` nor `_PERSONA_ID`, so
`remote_jobs.campaigns()` does not list it and `_settle_ended_remote_jobs` never cancels or
prunes these records, which have no campaign directory. A test pins this.

`live()` includes the record, so `workers.draining_jobs`, `_drained` and the job count in
`nw workers` output count the job with no new code.

`_run_standalone` deletes the record (new `remote_jobs.remove`) on every exit except a detach:
result, give-up, failure or stop. Deletion happens **before** the outcome is applied. A process
that dies between the two leaves a cadence `inflight` row that reconciles as `crashed`, which is
today's behaviour; an outcome is never applied twice.

### Detach

`_run_standalone` registers a detach event in `remote_gates._ATTACHED` under the run's id around
`_attach_until_done`, and follows the job with `_Either(stop, detach_ev)`, as `_follow` does.
**A claim is final.** Once the run is claimed (`_leave` is checked however the attach loop
ended), `_run_standalone` sets the record `detached` and raises a new `remote_gates.Detached`,
even if the `done` frame has already arrived, a `RemoteFailure` raced the claim or `stop` is
set. It neither cancels the job, removes the record nor applies the outcome: the `finally` that
cancels a job without a result is skipped on this path only, and the new runner replays the
finished job. This differs from `_follow`, which returns a result that arrived, because here the
exec may kill the thread after `pool.end`'s bounded join, leaving the outcome half applied.

`Detached` passes through, before the broad handlers, in `run_detached` (no log unlink, no
cooldown), `SN.run` (no `_note_run`) and `CAD.run` (no `abort`, `finish` or event; the
`inflight` row stays).

`StepPool.try_detach_all` treats an attached standalone run in `pool.sentinel` like an attached
remote gate: it adds the run's id to the set passed to `detach_all_attached` (all or none),
also when there are no campaign flights, lists `{campaign: <id>, run_ids: []}` in its result and
frees `pool.sentinel`, so the detached future is never harvested as a failure. A busy
`pool.sentinel` that is not attached makes it return None. `pool.end` then joins the thread
before the exec.

`_exec_held` returns False, journalling no `reexec_held` and setting no cut, when the run in
flight is attached. A run that is preparing or submitting is held until it attaches (seconds). A
local run, including one that placement sent to the local pool, keeps today's hold and cut.

A remote-placed run still waiting for its gate slot has submitted no job. That wait has no short
bound: the slots may be held by attached campaign gates that are detached only at the exec this
run is blocking. `SN.run` and `CAD.run` mark the run as waiting around `gate_slots.acquire` when
it has worker pools. On a code change `_exec_held` sets the cut of such a run at once, routine
or red-awaited, journals `sentinel_cut` and holds only until it returns. The run ends
interrupted: nothing is settled, a cadence job gets `abort` so it is due again, and the new
runner starts it (a red-awaited one included). The cut is part of the run's `stop`, so a slot
granted just as the cut is set still ends interrupted. An adoption in its slot wait is already
detachable and is not cut.

The stop path (`_drain`) does not detach: a signal cancels the job and aborts the run, as today.
If a signal arrives after the claim and before the exec, the record stays live and the next
runner adopts it, as for persona runs. On the crash path (`run()`'s `finally` with `crashed`)
the runner claims an attached standalone run with `detach_all_attached` **before**
`stop.set()`, not merely before `_crash_sweep`, because the run's follow loop watches `stop` and
would cancel the job. A claim wins over a stop.

### Adoption

`_sentinel_step`, after harvesting and when `pool.sentinel` is free and the tick is not
stopping, first looks for any `standalone` record file, **whatever its `state`** (oldest
`submitted_at`; a new `remote_jobs.standalone(cfg, project=None)`, since `live()` omits final
states). With `pool.sentinel` free, no run in this process owns one. If there is one it
submits the adoption on `pool.sentinel` (a 3-tuple for a cadence job) and starts nothing else.
This comes **before** the checks for waiting campaigns and gate-slot waiters, because the job is
already running. It journals `sentinel_adopted` (`project`, `job`, `job_id`, `worker`, `sha`).

A record that another path made final is not attached to. `workers._reconcile_worker`
(SPEC-0534) marks a record of a draining worker `lost` when the worker reports the job gone, and
it can do so between the exec and the adoption, when nothing is attached. Adoption settles a
`lost` record as a failed run with no verdict and a `cancelled` one as interrupted (cadence
`abort`), and removes the record.

Otherwise `SN.adopt` and `CAD.adopt` take the project run lock (they take it to settle a final
record too), then `remote_gates.adopt_standalone`:

- takes a slot in the record's worker pool and renews the job lease while waiting, sharing the
  slot-wait and watch code of `remote_gates.adopt`; a `done` poll ends the wait with a replay;
- is registered in `_ATTACHED` from its start, so another code change can detach it during the
  slot wait too;
- attaches from frame 0, rebuilding every `GateResult` from `gate_defs` and writing only files
  past the record's cursor into `logs_dir`.

It does not need the sentinel worktree to match: the job was built from its own bundle. As
`_run_standalone` does, it deletes the record on every exit except a detach, so a failing
adoption is not retried forever. A `Busy` run lock is the one case that keeps the record without
a detach, for a later tick.

A signal stop and a detach are told apart, both during the slot wait and while attached. Only
the detach keeps the record. A signal stop cancels the job on the worker, removes the record and
aborts the run (cadence `abort`), unlike `remote_gates.adopt`, which detaches on a stop; so the
shared slot-wait code takes what to do on a stop from its caller. As in `_run_standalone`,
every adoption exit without a result from the job's frames, other than a detach, sends a
best-effort `cancel` before the record is removed. The claim is final here too.

The outcome then goes through the same code as a fresh run, factored out of
`sentinel._run_locked` / `run` (`settle`, `_note_run`) and `cadence.run` (`finish`,
`redmain.on_green` / `on_red`, the `cadence` event). The runner harvests it as
`sentinel_done` or `cadence_done`. The result counts for the record's `sha` even when the base
branch has moved, as today.

| End of the job | Result |
|---|---|
| green / red | as a fresh run |
| lost, unreachable, deadline passed, worker no longer registered, protocol failure | failed run with no verdict (`ok: None`); never red |
| `unaccepted` (the runner died during the submit) | interrupted: cadence `abort`, so the job is due again |
| record already `lost` (drain reconcile) | failed run with no verdict |
| record already `cancelled`, or a signal stop during adoption | interrupted: cadence `abort` |
| interrupted or cancelled on the worker | as today for a standalone job |
| project unregistered or config unloadable, or the record lacks a needed field | cancel the job, remove the record, abort the cadence row when known, journal `sentinel_adopt_failed` |

### No double start, no early reconcile

- `sentinel.run_lock(cfg, project, adopting=None)` raises `Busy` while the project has a
  `standalone` record, in any state, whose job id is not `adopting`. So `running()` is True between the exec
  and the adoption, and neither the runner nor a CLI run can reset the worktree, reuse the gate
  seq or start the job again. The `Busy` message names the job and says `nw queue run`
  re-attaches to it. It applies however old the record is: the runner settles it (a passed
  deadline ends as a failed run) and removes it.
- `cadence._reconcile_locked` skips the `inflight` row of a job that has a `standalone` record,
  in any state, until the record is removed.

## Alternatives considered

- **Cut routine runs at once** — wastes the run and repeats the churn of IDEA-1337.
- **Keep the wait** — it is the measured cost.
- **Only let other steps start during the wait** — IDEA-1132 does that for the waits that
  remain; it does not shorten the restart.
- **Apply the outcome before removing the record** — a crash between the two would apply a red,
  an event and the merge counters twice.

## Acceptance criteria

- [x] A runner-started remote sentinel or cadence run has a `standalone` record with the fields
      above from before its submit; CLI-started and local runs write none.
- [x] A code change during an attached remote run, routine or red-awaited, execs without
      waiting for it and journals no `reexec_held` or `sentinel_cut`; no `cancel` reaches the
      worker, the record is left `detached`, and a cadence row keeps its `inflight`. A code change
      while a remote-placed run, routine or red-awaited, still waits for its gate slot cuts it at
      once: it submits no job, ends interrupted, and a cadence job is due again.
- [x] A claimed run never removes its record or applies its outcome in the old process, also when
      the `done` frame had already arrived; the new runner replays it.
- [x] A code change during a local run holds and cuts as SPEC-0633 describes.
- [x] The new runner adopts the record and, for a green job, writes the same state rows and
      events as an uninterrupted run; for a red one it also calls `redmain.on_red` with the
      record's `sha`, also after the base branch moved.
- [x] A lost job or a passed deadline ends as a failed run without a verdict and opens no red
      episode; an `unaccepted` job leaves the cadence job due.
- [x] A record marked `lost` by the drain reconcile before adoption produces exactly one failed
      outcome with no verdict and is removed.
- [x] While a `standalone` record exists, in any state, no second run of that project starts (runner or CLI), no
      second sentinel or cadence job starts in the runner, and no reconcile clears `inflight`.
- [x] Adoption starts even while a campaign waits for a gate slot.
- [x] `_settle_ended_remote_jobs` leaves the record alone; `workers.draining_jobs` counts it.
- [x] The record is gone after a result, a give-up, a failure or a signal stop; a signal stop
      still cancels the job, also during an adoption's slot wait. Every adoption exit without a
      result, other than a detach, sends `cancel`.
- [x] A runner that crashes while the run is attached, or is killed at any time after the record
      is written, leaves the record, and the next runner adopts it.
- [ ] A real merge during a real cadence job drains in under 30 s and the job's result is
      recorded once. (AC13 live check pending after release: not verified. The first restart
      after release still waits, so it needs the second code merge, landing during a running
      cadence job; the steward checks runner.jsonl for it. See As shipped.)

## Test plan

- **Automated tests**, in a new module `tests/test_remote_standalone_adopt.py` with exactly one
  marker, `pytestmark = pytest.mark.remote`, using a fake worker:
  - the record exists with its fields before the submit, and not for `durable=False` or a local
    run;
  - detach: no `cancel` sent, record `detached`, logs kept, no `_note_run`, `abort`, `finish`
    or event; the same when the `done` frame races the claim (claimed after it arrived), after
    which the new runner records the result once;
  - adoption of a green, a red (base moved, gate definitions changed in the config) and a lost
    job: state row, event, `redmain` call, record removed; also deadline, `unaccepted`,
    unregistered worker and unloadable project;
  - a record marked `lost` by `_reconcile_worker` on a draining worker before adoption gives one
    failed outcome and is removed; a `cancelled` one aborts and is removed;
  - no double start: `run_lock` / `running()` busy with a live record, `_sentinel_step` adopts
    instead of starting, also with a gate-slot waiter, and `inflight` survives `CAD.pick`;
  - `_settle_ended_remote_jobs` leaves the record; `draining_jobs` counts it;
  - `try_detach_all` is all or none with a campaign flight that cannot detach, and claims the
    run when there are no flights; a second detach during the adoption's slot wait works;
  - a signal stop cancels and removes, both while attached and during the adoption's slot wait;
    a give-up and a protocol failure during adoption send `cancel`;
  - an unhandled exception in `queue.run`'s loop, driven through `run()`'s `finally` (not
    `_crash_sweep` alone), leaves the record `detached` and sends no `cancel`;
  - one end-to-end test that really execs a runner during a remote cadence job and checks that
    the new image adopts it, the fake worker saw one `submit` and no `cancel`, and one
    `cadence` event was written.
- Extend `tests/test_agentic_reexec.py` (keeps its one marker): `_exec_held` is False for an
  attached run, routine and red-awaited, and still holds and cuts a local one; a remote-placed
  run waiting for its slot, routine and red-awaited, is cut at once, holds until it returns and
  submits nothing.
- `python3 tools/test_tiers.py --check` exits 0 (when `tools/test_tiers.py` exists).
- **Manual verification:** after the release has restarted the runner once, merge a nightwright
  code change while a cadence job runs on a real worker. In `runner.jsonl`, `draining` to the
  new start takes under 30 s, then `sentinel_adopted` and later one `cadence_done` for that sha;
  `nw workers` counted the job throughout. Note the result here.
- **Regression guard:** the existing `tests/test_agentic_cadence_run.py`,
  `tests/test_agentic_sentinel.py`, `tests/test_agentic_adopt.py`,
  `tests/test_remote_gates_detached.py` and `tests/test_gate_jobs.py` pass.

### Test record (2026-12-25)

- `tests/test_remote_standalone_adopt.py` (new, `remote` tier) and `tests/test_agentic_reexec.py`
  (extended), with the regression guard files `test_agentic_cadence_run.py`,
  `test_agentic_sentinel.py`, `test_agentic_adopt.py`, `test_remote_gates_detached.py` and
  `test_gate_jobs.py`: one `pytest -n 4` run of all seven gave 298 passed and 15 failed, the
  15 on test stand-ins without the new `durable` argument. After updating those stand-ins, the
  three files holding them passed (124 passed). The new module's last edit (a stricter
  one-at-a-time assertion) was rerun on its own.
- `python3 tools/test_tiers.py --check`: exit 0.
- The affected tests were left to gating.
- Manual verification: **not performed**. It needs the released code in the live runner and a
  real worker, so its acceptance criterion stays unticked.

### Test record (2026-12-25, review loop 1)

- Added to `tests/test_remote_standalone_adopt.py`: the runner's sentinel step starts a durable
  run; a run granted a local slot (workers configured) clears its slot-wait mark and is held,
  not cut; a fresh durable run that fails at submit or gives up while attached removes its
  record, sends `cancel` and records one failed outcome; a record left `submitted` or
  `attached` is adopted through `_sentinel_step` once.
- Each of the four was checked by removing the production line it guards: it failed.
- The whole module: 45 passed. `python3 tools/test_tiers.py --check`: exit 0.
- Manual verification: still not performed (needs the released runner and a real worker).

### As shipped (2026-12-25)

- `run_detached` takes `durable` as the dict of the run's record fields (`None`: no record);
  `SN.run` / `CAD.run` take the boolean.
- The run id helper is `sentinel.run_id`; the sentinel form keeps the job ids of before
  (characters outside `A-Za-z0-9._-` become `-`).
- The slot wait is marked on the run's `cut` Event (`sentinel.slot_waiting`).
- `sentinel_done` carries `error` for an adopted run that failed without a verdict.
- An adopted job that passes its deadline while pending in Slurm reports `deadline`, not
  `slurm_pending`.
- AC13 live check pending after release (not verified; a steward deferral, not a waiver): a
  real merge during a real cadence job must drain in under 30 s, show `sentinel_adopted`, then
  one `cadence_done` for that sha. Per Rollout the first restart after release still waits, so
  it needs the second code merge during a running cadence job. The steward checks
  `runner.jsonl`, mails the result to record, and files a fix idea if it fails. The re-attach
  paths are covered by the automated tests.

## Rollout / migration

1. No data or config migration.
2. The first restart after release still waits: the old process wrote no record.
3. A new runner may adopt a record written by older code; a record lacking a needed field takes
   the `sentinel_adopt_failed` path.
4. Rolling back with a live `standalone` record: the old code never adopts it but counts it in
   worker drains, so delete `remote-jobs/sentinel-*.json` after the rollback.

## Definition of done

- [ ] Acceptance criteria all met. (AC13 pending the post-release live check.)
- [ ] Test plan executed; affected tests pass; manual step performed and noted. (Manual step pending after release.)
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated and `python3 tools/spec_lint.py` exits 0.

## Open questions

None.
