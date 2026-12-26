---
id: SPEC-0680
title: "A sentinel or cadence run that a red episode waits on is not starved: it starts despite waiting campaigns, ranks first for a gate slot and is retried soon after a failure"
short_title: "Red-waited runs are not starved"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
kind: feature
source_idea: IDEA-1337
depends_on: [SPEC-0493, SPEC-0633, SPEC-0655, SPEC-0666, SPEC-0679]
tags: [agentic, gates, sentinel, cadence, redmain, queue]
parent: SPEC-0651
---

## Context

IDEA-1337: while campaigns merged every few minutes, sentinel stages were submitted as `bulk`
behind campaign jobs and restarted by every `code_changed` merge, so a red episode whose fix had
merged stayed open for more than 100 minutes. A later note: a forced `cadence:integration` run
that an episode waited on crashed 32 s after a runner re-exec, and the episode stayed open until
another run completed.

Most of this has shipped since:

- [SPEC-0633](./0633-a-red-episode-sentinel-run-is-submitted-as-slurm.md): a run that an open
  red episode waits on (an **awaited run**, `redmain.waits_on`) is Slurm class `campaign`, a
  merge does not restart a run in progress, and its triggers coalesce into one follow-up run.
- [SPEC-0655](./0655-a-runner-restart-after-a-merge-does-not-wait-for.md): a runner re-exec
  detaches from a remote sentinel or cadence job and the new runner re-attaches to it.
- [SPEC-0679](./0679-a-green-manual-sentinel-run-nw-queue-sentinel-run.md): a manual sentinel
  run also runs the cadence job that opened the episode.

SPEC-0633 left out "gate-slot priority, or when the runner chooses to start a sentinel". Those
still starve an awaited run:

1. `_sentinel_step` (`src/nightwright/agentic/queue.py`) starts no run while a `GATING`
   campaign has no gate step in flight, or while any waiter is on a gate slot. Under steady
   campaign traffic that can be true on almost every tick.
2. Once started, the run waits for its slot at the default priority
   (`gate_slots.gate_priority` finds no campaign state for `sentinel-<project>`), behind every
   earlier waiter of that rank and every better one.
3. The runner has one `pool.sentinel` slot. A routine run, `bulk` and possibly pending in Slurm
   for hours, keeps it, so the awaited run of another source or project cannot start.
4. An awaited run that crashes or fails to run loses its trigger. `cadence.begin` clears
   `forced`, and a crash-left `inflight` is consumed as a failed run, so the job then waits for
   `RETRY_S` (3600 s) at an unmoved base, or for its own schedule after the base moves. Merges
   are held meanwhile, so merge-count schedules do not advance. A failed awaited sentinel run
   waits `RETRY_S` too.

## Goals / Non-goals

**Goals**
- An awaited run starts on the next tick on which it is due, whatever campaigns are waiting.
- It is granted a gate slot ahead of default-priority waiters.
- A routine run does not keep it from starting.
- An awaited run that did not finish is retried after minutes, not an hour.

**Non-goals**
- The class of routine runs. They stay `bulk` (SPEC-0511, SPEC-0633).
- Restart on merge and coalescing: shipped (SPEC-0633, SPEC-0655) and unchanged.
- A second sentinel slot, Slurm partition or QOS changes, re-classing a submitted job.
- Cutting an adopted run (SPEC-0655); an awaited run waits for it to finish.
- Starting runs while the runner drains for a re-exec.
- A flaky red at an unmoved base (IDEA-1637). A finished red run keeps `RETRY_S`.

## Decision

While an open red episode waits on a run of source S (`sentinel` or `cadence:<job>`) of
project P:

1. The runner starts that run when it is due, before any routine run and without regard to
   campaigns waiting for a gate slot.
2. The run waits for its gate slot at priority 1.
3. If a routine run holds the runner's sentinel slot, the runner cuts it. It stays due and runs
   later. This amends SPEC-0633 decision 2 in one case: an awaited run, which a merge may have
   made due, cuts a routine run.
4. An awaited run that did not finish is retried after 300 s instead of an hour. A fix merge
   (a moved base for the sentinel, `forced` for a cadence job) retries at once, and a
   sentinel run lost to a runner death is not held back.

Nothing changes while no episode is open, or with `agentic.red_main.enabled` false.

## Design

### Start order (`agentic/queue.py`)

A helper `_awaited_start(ctx, pool)` returns the first awaited run that could start now, or
None, without starting it. It looks in this order:

- sentinel: the projects of `SN.projects(cfg)` with `RM.waits_on(cfg, p, RM.SENTINEL)` that
  pass today's checks of the routine loop (`check_due` / `time_due` and the cadence rule, base
  sha resolvable, `SN.backoff(..., awaited=True)` None);
- cadence: the registered projects whose open episode's source is `cadence:<job>`
  (`RM.cadence_job`), where that job is due (below).

A project whose run lock is held is skipped, except the project of the runner's own flight in
the preemption case. For a cadence job the check is `CAD.pick(..., only=job)`, which
reconciles a crash-left `inflight`; only for the project of a flight in progress is it
`CAD.awaited_due` (see *Preemption*). Errors are journalled once per reason, as in the routine
paths.

`_sentinel_step` then works as follows:

1. Harvest. If `pool.sentinel` is busy, apply preemption (below) and return.
2. Stop check and `standalone` adoption, as today.
3. Start the awaited run, if any, with the same `_RunStop`, `cut`, `durable=True` and 2- or
   3-tuple as a routine run.
4. Otherwise the existing `GATING` and waiter returns, routine loop and `_cadence_scan`,
   unchanged.

`sentinel_started` and `cadence_started` gain `awaited: true` for these runs (additive; absent
otherwise).

The draining and single-shot rules stay: `_sentinel_step` is not called then.

### Preemption

With `pool.sentinel` busy, the runner sets `pool.sentinel_cut` when all of these hold:

- the flight's own source is not awaited (`waits_on` False for its project and source);
- it has a cut event that is not yet set (an adopted run has none);
- `_awaited_start` returns a run.

It journals `sentinel_cut` with `project`, `job`, `for_project` and `for_job`. The cut run ends
as under SPEC-0633: a remote job is cancelled or local gates are killed, a sentinel settles
nothing, and cadence calls `abort`, which restores `forced`. A later tick harvests it and
starts the awaited run.

While a flight of the same project is in progress, the cadence check must not call `CAD.pick`,
whose `reconcile` would consume the flight's `inflight` as a crash. It uses a read-only
`CAD.awaited_due(cfg, project, job, *, project_cfg, base_sha, now=None) -> str | None`, which
reads the job's row (or `initial_row`), returns None if the row has `inflight`, and writes
nothing.

### Gate-slot priority

`gate_slots.acquire` takes a new keyword `priority: int | None = None`; None keeps
`gate_priority(cfg, campaign_id, holder)`. `sentinel._run_locked` and `cadence.run_held` pass
`priority=1` when `RM.waits_on` is True for their source before the wait. SPEC-0666's ranking
is otherwise unchanged: among priority 1 waiters the earlier one wins, and no held slot is
taken away. Manual runs use the same functions and get the same rank. The job class is still
read after the slot is acquired, as today. An episode that opens during a wait does not re-rank
it.

### Retry of an awaited run that did not finish

`sentinel.AWAITED_RETRY_S = 300`, a module constant.

**Sentinel.** `SN.backoff` takes `awaited: bool = False`. With it, only a last record with `ok`
None (the run raised, or ended with no verdict) is held for `AWAITED_RETRY_S` instead of
`RETRY_S`, and only at an unmoved or unrecorded base. A moved base runs at once. Green, cleared
and red results are unchanged. A runner death writes no record, so the run restarts on the next
tick on which it is due, unless an earlier record holds it.

**Cadence.** For an awaited job whose row has `last_run_at` set and `last_ok` None:

- with `forced` set (a fix merge), it is due at once;
- otherwise it is not due before `last_run_at` + `AWAITED_RETRY_S`, whatever the schedule or
  base says, and is due with reason `retry` from then on.

Every other awaited row follows `due(...)` unchanged. A crash-left `inflight` gets its
`last_run_at` when `reconcile` records it, so its 300 s start there. `CAD.pick` takes
`only: str | None = None`, which restricts it to that job and applies this rule after
`reconcile`. `awaited_due` applies the same rule. The routine `_cadence_scan` cannot start the
awaited job early: when `pick` without `only` considers that job, the same rule applies to it.

**Cadence failure before `begin`.** `cadence.run_held` prepares the worktree before `begin`, so
a failure there (`worktrees.setup` or a git error) records nothing today and leaves `forced`
set. When the run is awaited (`RM.waits_on`) and its `stop` is not set (a stop or a cut is an
interruption, not a failure), `run_held` records it in the job's row before re-raising:
`last_run_at` now, `last_ok` None, `last_error` the exception, `forced` False. `merges_since`,
`paths_hit`, `last_run_sha` and the green fields are not touched. Both scan paths then hold the
job for `AWAITED_RETRY_S`. Runs that are not awaited behave as today.

A run that keeps failing is then retried every 5 minutes, each failure journalled. That is
accepted: every non-fix merge of the project is held until it succeeds.

### Documentation

`docs/product/loop/close-reuse-and-sentinel.md`: the "When it is due and no campaign waits for
a gate slot" sentence gains the awaited-run exception (start, priority, preemption, retry).

## Alternatives considered

- **Run every sentinel stage as `campaign`** (the idea's first suggestion). Routine full runs
  would compete with the campaigns they check. SPEC-0633 decided against it; awaited runs
  already get the class.
- **A reserved gate slot.** It stays idle whenever no episode is open. Priority 1 gives the
  awaited run the next free slot.
- **A second runner slot for awaited runs.** It changes detach, adoption and the re-exec hold,
  which all assume one `pool.sentinel`. Cutting a routine run needs none of that.
- **Cut a routine run only while it waits for a gate slot.** A `bulk` job pending in Slurm has
  a slot and would still block the awaited run for hours.
- **Restore `forced` on a crash-left `inflight`.** A run that takes the runner down would be
  restarted at once, without bound, and a run that fails without crashing would not be covered.

## Acceptance criteria

- [x] With an open `sentinel` episode and a due sentinel, the runner starts the run while a
      gate-slot waiter exists and while a `GATING` campaign has no gate step in flight; with no
      open episode it starts none then.
- [x] The same holds for the due job of an open `cadence:<job>` episode, even when an earlier
      job in the list is also due or forced.
- [x] The awaited run starts before a due routine run, and its `*_started` event has
      `awaited: true`.
- [x] An awaited run's waiter has priority 1 and takes a freed slot ahead of an earlier
      default-priority waiter; a routine run keeps the default priority.
- [x] A routine flight (sentinel or cadence, same or another project) is cut when an awaited run
      could start, `sentinel_cut` names both, a cut cadence job keeps `forced`, and the awaited
      run starts after the harvest.
- [x] No flight is cut when it is itself awaited or adopted, or when no awaited run could start
      (not due, backed off, run lock held by another process).
- [x] The preemption check leaves the cadence state file of the flight's project unchanged, the
      flight's `inflight` included.
- [x] An awaited sentinel run that raised is not restarted before 300 s at an unmoved or
      unrecorded base and is restarted after it; at a moved base it restarts at once; a runner
      death adds no hold.
- [x] An awaited cadence job whose last run failed or crashed (crash: from the time `reconcile`
      records it) is not restarted before 300 s, at an unmoved or moved base and with a schedule
      trigger due, and is restarted with reason `retry` after it; with `forced` set it restarts
      at once.
- [x] An awaited cadence run that raises during worktree preparation records `last_run_at`,
      `last_ok` None and `last_error` and clears `forced`; it is not restarted, and cuts no
      routine flight, before 300 s. With its stop set, nothing is recorded.
- [x] A red result at an unmoved base still waits `RETRY_S`, and a non-awaited run keeps
      today's timing.
- [x] With `agentic.red_main.enabled` false, start order, priority, preemption and retry are as
      before this spec.
- [x] The product page describes the awaited-run exception.

## Test plan

- **Automated tests:** extend existing modules, each already marked
  `pytestmark = pytest.mark.fast` (no new module, no second marker), using their fixtures and
  injected `now` values, with `tests/waits.py` for waits.
  - `tests/test_agentic_sentinel.py`: awaited sentinel start with a waiter marker and with an
    unstarted `GATING` campaign, and no start without an episode; order against a routine run
    and the `awaited` field; preemption of a routine flight, and no cut of an awaited, adopted
    or lock-blocked case; `backoff(awaited=True)` before and after 300 s for a raised run at
    unmoved, unrecorded and moved base, for red and green last runs, and with no record;
    red-main disabled.
  - `tests/test_agentic_cadence_run.py`: awaited cadence start past waiters and past an earlier
    forced job (`pick(only=...)`); preemption of a routine job of the same project, with
    `forced` restored and the state file unchanged by `awaited_due`; failed and crash-left
    rows not due before 300 s at the same and at a moved base with a schedule trigger due,
    `retry` after it, `forced` at once; a forced awaited job whose worktree preparation raises
    is not restarted, and cuts no routine flight, before 300 s, and records nothing when its
    stop is set.
  - `tests/test_gate_slots.py`: `acquire(priority=1)` outranks an earlier default waiter;
    `priority=None` is unchanged. In the sentinel and cadence modules, assert the priority each
    run passes to `acquire`.
- **Regression guard:** the existing tests of those modules, `tests/test_redmain.py`,
  `tests/test_agentic_reexec.py`, `tests/test_agentic_waiting.py` and
  `tests/test_remote_standalone_adopt.py` pass unchanged. `python3 tools/test_tiers.py --check`
  exits 0.
- **Manual verification:** none required. On the next natural red episode, `nw queue events`
  should show `awaited: true` on the run's start.

### Test record (2026-12-26)

- `uv run pytest -q` over `tests/test_agentic_sentinel.py`, `tests/test_agentic_cadence_run.py`,
  `tests/test_gate_slots.py`, `tests/test_redmain.py`, `tests/test_agentic_reexec.py`,
  `tests/test_agentic_waiting.py` and `tests/test_remote_standalone_adopt.py`: 310 passed.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0.
- The affected tests beyond these files were left to gating. No manual verification (none
  required).

After review, runner-level tests were added for the 300 s sentinel retry, the cut of a flight
holding the awaited sentinel's run lock, an uncut awaited cadence flight, a red awaited cadence
row and an unwritable state after a preparation failure. `tests/test_agentic_sentinel.py`,
`tests/test_agentic_cadence_run.py` and `tests/test_test_waits.py`: 160 passed.

### As shipped (2026-12-26)

As designed. The routine loop and the awaited start share one per-project check
(`queue._sentinel_due`), so both journal the same `sentinel_deferred` reason for an awaited
source. The record of a failure before `begin` is `cadence.fail_unstarted`; if writing it fails,
that is journaled as `cadence_unreadable` and the preparation error is still the one raised.

## Rollout / migration

No data migration and no config key. The behavior applies once the runner re-execs on the merged
code, episodes already open included.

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
