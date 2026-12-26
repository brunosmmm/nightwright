---
id: SPEC-0633
title: A sentinel run that a red episode waits on is class campaign, and a merge does not restart it
status: done
owner: user
created: 2026-12-22
updated: 2026-12-22
kind: feature
source_idea: IDEA-1216
parent: none
---

## Context

While main is red, a project's non-fix merges are held until a run of the episode's source
(the full-suite sentinel, or one `cadence:<job>`) is green (SPEC-0420, SPEC-0493). That run
has the lowest priority in the queue:

- **Class.** `remote_gates.job_class` classes every `sentinel-*` id as `bulk` (SPEC-0511).
  Slurm job 496 (episode 8) sat PENDING in `nw-bulk` for over 2 h, episode 12 stayed open
  100+ minutes, and on 2026-11-18 a cadence run gave up after 6 h. The conductor had to move
  jobs to `campaign` by hand.
- **Restart.** A merge of nightwright code re-execs the runner (SPEC-0194). The draining loop
  execs as soon as `StepPool.try_detach_all` succeeds, which looks at `pool.flights` only, not
  at `pool.sentinel`. The run in flight is abandoned. SPEC-0359 intends the drain to wait for
  it (`_drain` does); this path skips that. On 2026-11-16 the forced `cadence:integration` run
  that episode 17 waited on was reconciled as `crashed` 32 s after a re-exec, which also
  dropped its `forced` flag.
- **Lost follow-up.** `redmain.on_red` from the sentinel always clears `due_reason`. A fix
  that merges while a run of an older sha is in flight sets `due_reason`, and that run's red
  result then erases it, so the fix is not verified until another trigger fires.

This spec covers IDEA-1216 and IDEA-1337.

## Goals / Non-goals

**Goals**
- A run that a red episode waits on, the fix-verification run included, is Slurm class
  `campaign`.
- A merge does not restart a run in progress; what it makes due becomes one follow-up run.
- A merge-driven runner re-exec does not kill a run a red episode waits on.

**Non-goals**
- Keeping a job alive **across** a re-exec or a disconnect (submit and re-attach, SPEC-0341,
  for `run_detached`). That is IDEA-1573. This spec only postpones the exec.
- Re-classing a job that is already submitted, and any change to Slurm partitions, QOS or
  `agentic.slurm.classes`.
- Gate-slot priority, or when the runner chooses to start a sentinel.
- Runs cut by `nw queue stop`, a signal, `--once`, `--until-idle` or a crash.

## Decision

1. A run of source S (`sentinel`, or `cadence:<job>`) of project P is **red-waited** when
   red-main is enabled, P's episode is open and `source_of(record) == S`. A red-waited run is
   submitted as class `campaign`. Every other sentinel and cadence run stays `bulk`. This
   amends SPEC-0511's classing for red-waited runs only.
2. A merge never stops a run in progress. Its triggers accumulate and yield at most one
   follow-up run. A sentinel red result keeps `due_reason` when a merged fix is not in the sha
   it tested.
3. A code-change re-exec waits for the run in flight. For a red-waited run the wait has no
   bound beyond the run's own job timeout. For a routine run it is bounded at 30 minutes from
   the start of the drain; then the runner interrupts the run cleanly, leaving it due, and
   execs.

The 30 minute bound exists because a draining runner plans no new gate or close (SPEC-0229),
and a `bulk` job can stay pending for hours. It is a module constant, not a config key.

## Design

**Red-waited rule** (`agentic/redmain.py`). Add `waits_on(cfg, project, source) -> bool`,
implementing decision 1. An unreadable record (`OSError`, `ValueError`) gives False.

**Class.** `sentinel._run_locked` (source `sentinel`) and `cadence._run_locked` (source
`cadence:<job>`) call `waits_on` after the gate slot is acquired, just before
`RG.run_detached`, and set `state["job_class"] = "campaign"` when True. `job_class` already
honours an explicit `job_class`; its docstring is updated. The CLI runs
(`nw queue sentinel run`, and a forced cadence job) use the same functions. Local (non-worker)
runs have no class.

**Follow-up after a fix** (`redmain.on_red`, same-source branch). Move `_clear_due(rec)` after
the loop over `rec["fixes"]`, and skip it when any fix has `outcome == "merged"` with
`_is_ancestor(root, merged_sha, sha) is False`. `SN.backoff` already allows the run because
the base moved. Cadence sources need no change: `CAD.force` during a run survives `finish`.

**Re-exec hold** (`agentic/queue.py`).

- `_sentinel_step` and `_cadence_scan` give each run its own `threading.Event`
  (`pool.sentinel_cut`) and pass a stop that is set when either `ctx.stop` or that event is
  set. It must offer `is_set()` and `wait(timeout)`, because `gate_slots.acquire` calls
  `stop.wait`; `remote_gates._Either` has only `is_set()`. They also pass the event itself as
  `cut=` to `SN.run` / `CAD.run`, which hand it to `run_gate_with_retries` for local gates.
- A helper `_exec_held(cfg, pool, drain_started) -> bool` decides in the draining loop of
  `run()`:
  `got = None if exec_blocked or _exec_held(...) else pool.try_detach_all()`.
  - no run in flight (`_sentinel_busy` False): False.
  - `waits_on(cfg, project, source)`: True. The source comes from `pool.sentinel`
    (the 3-tuple form is `cadence:<job>`).
  - routine, drain younger than `REEXEC_ROUTINE_WAIT_S = 1800`: True.
  - routine, older: set `pool.sentinel_cut` and return True until the future is done. The run
    returns `interrupted`: `run_detached` cancels the remote job, the sentinel settles
    nothing, and cadence calls `abort`, which restores `forced` and leaves the counters.
- Local runs (`agentic/gates.py`): `run_gate_with_retries` passes a per-run cut event to
  `run_gate`, which polls it while it waits for the gate process. When the event is set,
  `run_gate` kills that gate's process group (as the timeout kill does) and returns
  `interrupted=True`. No further attempt or gate starts. `terminate_all` is not used, so other
  gates are unaffected. Worktree setup commands are not interrupted; the cut takes effect after
  them. The event is the optional `cut` argument of both functions; without it they behave as
  today.
- Before the exec, a finished run still on `pool.sentinel` is harvested, so `sentinel_done` or
  `cadence_done` is journalled. Factor the harvest out of `_sentinel_step` for this, since the
  sentinel step does not run while draining.
- Journal `reexec_held` (`project`, `job`, `red_waits`) once per held run, and `sentinel_cut`
  (`project`, `job`) when the bound interrupts one. `_waiting_on` already lists the run in the
  lease's `draining.waiting_on`.

A signal during the hold behaves as today (SPEC-0229): `ctx.stop` ends the gates.

**Cost, accepted.** While the exec is held for a red-waited run, no new gate or close starts,
in any project. This is the existing drain behaviour for an in-process gate, and the
`campaign` class keeps the wait short. IDEA-1573 removes the need to wait for remote runs.

## Alternatives considered

- **Reserve a gate or Slurm slot for sentinels.** Idles capacity while main is green.
- **Class every sentinel and cadence run `campaign`.** Routine heavy tiers would then compete
  with campaign gates.
- **Re-attach the job after the exec.** Needs a job record and the async path: IDEA-1573.
- **Wait for routine runs without a bound.** A pending `bulk` job could stall every gate and
  close for hours.

## Acceptance criteria

- [x] With an open episode of source `sentinel`, the job header of a remote sentinel run has
      `payload.job_class == "campaign"`, including the run made due by a merged fix.
- [x] With an open episode of source `cadence:<job>`, the header of that job's run is
      `campaign`; runs of other cadence jobs and of the full sentinel are `bulk`.
- [x] With no open episode, or red-main disabled, sentinel and cadence headers are `bulk`.
- [x] Merges recorded while a run is in flight neither stop it nor start a second one; after it
      finishes, at most one follow-up run of that source starts.
- [x] A fix that merges during a sentinel run that ends red on a sha without the fix leaves
      `due_reason` set, and one follow-up run starts. A red result on a sha containing every
      merged fix clears it.
- [x] A code change while a red-waited run is in flight does not exec until the run finishes,
      however long the drain has lasted; then the runner execs.
- [x] A code change while a routine run is in flight does not exec before the run finishes or
      1800 s of drain have passed.
- [x] After 1800 s a routine run is interrupted and the runner execs; a cadence job keeps its
      `forced` flag and counters, and the sentinel state is unchanged.
- [x] The cut applies to local runs too: a running local gate's process group is killed, the
      run returns `interrupted`, no further attempt or gate starts, and other running gates are
      unaffected. A cut during worktree setup takes effect when setup ends.
- [x] A run that finished during a drain is journalled `sentinel_done` or `cadence_done`
      before the exec; a held exec is journalled `reexec_held`, a cut run `sentinel_cut`.
- [x] A signal during a held exec stops the run and the runner without an exec.

## Test plan

- **Automated tests** (extend existing modules, which keep their one tier marker; no new test
  module):
  - `tests/test_redmain.py`: `waits_on` truth table (closed, open same source, open other
    source, disabled, unreadable); `on_red` keeps or clears `due_reason` by fix ancestry.
  - `tests/test_agentic_sentinel.py`: captured header class for sentinel runs with and without
    an open episode; merges during a run give one follow-up.
  - `tests/test_agentic_cadence_run.py`: header class per cadence source; an interrupted run
    keeps `forced` and counters; `force` during a run yields exactly one follow-up.
  - `tests/test_agentic_cadence_run.py` and `tests/test_agentic_sentinel.py`, with real gate
    processes and no fake future: a local cadence run and a local sentinel run with a real
    sleeping gate are cut and return `interrupted` within a few seconds; an unrelated running
    gate survives. The gate has `retries` set and the sentinel a second gate, to show that
    neither starts; a cut set during worktree setup starts no gate.
  - `tests/test_agentic_reexec.py`: with `_EXEC` replaced and a sentinel future controlled by
    the test: held for red-waited past the bound; held then released for routine; cut after
    the bound (bound patched to a small value); journal entries; signal during the hold. Wait
    with `tests/waits.py`.
- **Tiers:** `python3 tools/test_tiers.py --check` exits 0 when that tool exists.
- **Manual verification** (on the Slurm box, noted here when done): at the next red episode,
  `squeue` shows the sentinel job in the campaign partition.
- **Regression guard:** `python3 tools/affected_tests.py --run uv run pytest -q` passes, and
  `tests/test_slurm_job_classes.py` passes unchanged.

### Test record (2026-12-22)

- `tests/test_redmain.py`, `tests/test_agentic_sentinel.py`,
  `tests/test_agentic_cadence_run.py`: 122 passed. `tests/test_agentic_reexec.py`,
  `tests/test_agentic_gates.py`, `tests/test_slurm_job_classes.py` (unchanged): 129 passed.
- `python3 tools/test_tiers.py --check` exits 0.
- `python3 tools/affected_tests.py --run uv run pytest -q -n 8` (223 of 412 files):
  7691 passed, 8 skipped, 5 failed, 2 errors. The failing modules were rerun without `-n`:
  279 passed, 1 failed. The one left, `test_tui_queue_model.py::test_queue_action_matches_cli`
  (a `park` case), is intermittent: it compares two `at` timestamps taken separately, and it
  passed 7 of 7 on another run. It does not touch the changed code. The full suite is left to
  gating.
- Manual verification (`squeue` partition at a red episode): **pending** the next red episode.

### Test record (2026-12-22, after review)

- Added wiring tests: a held exec against a real open episode (matching and non-matching
  `sentinel` and `cadence:<job>` sources), a cut reaching a remote cadence run started by
  `_sentinel_step`, the 1800 s value, and a red result that contains only some merged fixes.
- `tests/test_agentic_reexec.py`, `tests/test_agentic_cadence_run.py`, `tests/test_redmain.py`,
  `tests/test_agentic_sentinel.py`: 142 passed.
- Mutation check, reverted afterwards: the scan passing `ctx.stop`, and `_exec_held` always
  passing `sentinel`, each make the new tests fail.

## Rollout / migration

No data or config migration. It takes effect when the runner loads the new code. The re-exec
onto this change is made by the old code, so a run in flight at that moment can still be lost
once.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual step performed or noted as pending a red
      episode.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

### As shipped (2026-12-22)

- `agentic/queue.py`: `_RunStop` is the combined stop, `_sentinel_harvest` the factored
  harvest (also used by `_sentinel_step`), `pool.sentinel_held` keeps `reexec_held` to once
  per run.
- `agentic/gates.py`: `_timeout_kill` became `_bounded_kill(proc, why)`, shared by the timeout
  and the cut. A cut that lands between two retry attempts leaves the existing sidecar text
  "interrupted: the runner is stopping".
- The bound is checked only while the exec is otherwise allowed: with the user config invalid
  (SPEC-0226) nothing is cut, since no exec is pending.

## Open questions

None.
