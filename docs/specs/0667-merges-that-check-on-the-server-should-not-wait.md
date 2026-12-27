---
id: SPEC-0667
title: Merges that check on the server should not wait for a solo test run on the laptop
short_title: "Server checks skip the laptop's wait"
status: done
owner: user
kind: feature
created: 2026-12-25
updated: 2026-12-25
source_idea: IDEA-1654
tags: [agentic]
depends_on: [SPEC-0507]
parent: none
---

## Context

A gate that timed out under load re-gates **exclusively**
([SPEC-0311](./0311-gate-timeouts-under-machine-load-are-triaged-as.md)): it starts once no gate
step is in flight, and while it is pending no other gate starts.
[SPEC-0507](./0507-exclusive-timeout-regate-cannot-starve.md) also holds back every close that
re-gates while an exclusive gate is pending or running. Both rules count every gate step, wherever
it runs.

Since [SPEC-0660](./0660-merge-gates-run-on-a-worker.md) a merge gates on a worker, in about
2.5 minutes for Meta-Tools, but it still waits for an exclusive re-gate on the coordinator (the
laptop). On 2026-12-25 IDEA-1606 waited from 18:31 to 19:05, and IDEA-1645 from 19:02, for
BOARDWRIGHT-0001. That project sets `remote_gates: false`, and its test gate timed out at 900 s
anyway.

The exclusive rule exists so that the timed-out gate gets the machine to itself. A run on a worker
does not load the laptop.

## Goals / Non-goals

**Goals**
- A gate or close that will run on a worker does not wait for a local exclusive re-gate.
- A gate or close running on a worker does not delay the start of a local exclusive re-gate.
- A remote run that falls back to the laptop does not run beside a local exclusive re-gate.

**Non-goals**
- Changing when a gate is marked exclusive, `exclusive_wait_max_s`, or `_gate_hold_s`.
- Changing the close train, gate slots, worker placement or the eligibility rules.
- An exclusive rule per worker: the worker a gate will get is not known before it takes a slot.
- A configuration switch.

## Decision

The exclusive rule applies **per side**. Each gate or close re-gate is on the `local` side or the
`remote` side. The rules of SPEC-0311, SPEC-0507 and SPEC-0523 (start alone, hold back others,
hold back re-gating closes, expire, lapse) are applied to each side separately, counting only
that side's candidates and flights.

- An exclusive re-gate that runs on a worker stays exclusive **among remote gates**, as today. It
  holds back nothing local and waits for nothing local.
- A step is `local` when it cannot go to a worker: the project or a gate is not eligible for
  remote gates, or every worker is cooled down, draining or off. The rule is then as today.
- A run admitted as `remote` that would fall back to the laptop does so at once only if a local
  step of its kind could start now. Otherwise it runs nothing and goes back to the scheduler as a
  local step, which waits under the local rule. An exclusive re-gate that falls back always goes
  back, so it starts alone on the laptop.

## Design

### Which side a step is on

A new `queue._gate_side(ctx, state, step_kind, pcfg) -> "local" | "remote"` predicts it. The
first match wins:

1. loop gate with a live remote job record (`RJ.live_gate`, to be adopted): `remote`;
2. loop gate with a `lost` newest record (its next attempt is local, SPEC-0520), or with
   `state.gate_local`: `local`;
3. close with `closing.gate_local` (below), or a `merge`-policy close with
   `agentic.workers.close_on_worker: false`: `local`;
4. no worker in `workers.gate_pools(cfg)` that also reports `async` (`RJ.has_async`): `local`;
5. `remote_gates.ineligible(cfg_of_the_tier, worktree)` is not None, where the config holds the
   gates of the step's tier (`loop` or `close`): `local`;
6. otherwise `remote`.

The prediction has no side effects (no `finding`, no event). It is computed at most once per
campaign per tick. A prediction that turns out wrong towards `remote` is covered by the fall-back
rule below.

### Scheduler (`queue.py`)

- `_Flight` gets `side`, set when a `gate` or `close` task is submitted (the single-shot
  `pending_close` loop included).
- `_gate_flights` also returns each flight's side.
- `_gate_starts` splits candidates and flights by side and runs the existing logic once per side:
  "an exclusive one is running", `expired_exclusives` / `_expire_exclusive`, and the unchanged
  pure `select_gate_starts`. The result is the union.
- `_exclusive_held` returns the held ids per side. A `close` step that re-gates is deferred only
  by the ids of its own side.
- `_note_gate_deferred`, `_note_close_deferred` and `_expire_exclusive` name only the gate steps
  and exclusive re-gates of the same side.
- Each tick publishes on the `StepPool` what blocks a local start: for a gate step, a local
  exclusive re-gate pending or running and not lapsed; for a close, any id in the local
  `_exclusive_held`.

### Fall-back (`gates.run_all`)

`run_all` gets `may_run_local: Callable[[], bool] | None = None`. The queue passes it only for a
step it admitted as `remote`. A step admitted as `local` gets None and behaves as today: it was
counted as in flight from its start, so making it wait for a pending exclusive re-gate (which
waits for it) would deadlock.

`run_all` calls it on every path from a remote admission to a local run: `_fallback` (transport,
rejected, tree, bind, build, failed adoption, lost job) and the `hold.pool is None` branch
(ineligible at run time, or every worker left the pool while the step waited). In `_fallback` it
is called before taking the local slot and again once the slot is held.

The queue's callable, under `pool.lock`:
- returns False if the campaign has an exclusive marker, or a local start of this kind is blocked
  (the published value above);
- otherwise sets the flight's `side` to `local` and returns True, so a later exclusive re-gate
  counts this run as in flight.

When the callable flips a flight to `local`, it also records `_Flight.local_since = now`.
`_gate_flights` measures the `_gate_hold_s` bound (SPEC-0522) of such a flight from
`local_since`, not from `started_at`; the bound itself is unchanged. Without this, the wait for a
worker slot and the remote run would count towards the bound, and a run that had just fallen back
could already be past it and not be counted. A later call on a flight that is already `local`
does not move `local_since`.

On False, `run_all` releases any slot it holds, runs no gate, leaves no live job record for the
campaign, and returns `GateRun(seq, ok=False, results=(), interrupted=True, yielded=placement)`.
`yielded` is a new optional field holding the local `placement` the run would have had (reason,
detail, worker, stage).

### Applying a yielded run

A yielded run is not a gate result: no `gate` event, no change to counters, `last_gate` or
`last_green_loop`, no triage, no close attempt spent, no park.

- **Loop gate:** the campaign stays `GATING`; `state.gate_local = yielded` (the SPEC-0515 field),
  so the next run is local and keeps the fall-back reason in its `placement`. If it had an
  exclusive marker, the marker is replaced by `{"entered_at": now}`, so the wait bound counts
  from the fall-back and not from before the remote run.
- **Close:** `prepare_close` returns a decided outcome with reason `gate_yielded` that keeps the
  campaign `CLOSING`; `closing.gate_local = yielded`. The next close passes `local=True`,
  `local_reason` and `local_detail` from it. It is cleared when a close gate run completes, and
  on a new entry into `CLOSING`.

Each yield appends one campaign `note` ("remote gate fell back (<reason>); the local run waits for
exclusive re-gate(s) <ids>", or "... re-gates alone" for an exclusive one) and journals
`gate_fallback_yielded`.

### Accepted limit

A tick may admit a local exclusive re-gate in the instant a fall-back flips to `local`. The
window is small and exclusivity is advisory (SPEC-0523), so no further locking is added.

## Alternatives considered

- **Let remote steps ignore all exclusive markers** — a remote exclusive re-gate on a worker
  without Slurm would lose the protection it has today and could time out again.
- **Make the fall-back sleep in its thread until the exclusive re-gate ends** — it deadlocks the
  single-shot tick (the pending exclusive re-gate cannot start until the tick ends) and blocks
  detaching for a runner restart.
- **Rely on the local gate slot** — `agentic.gates.slots` may be above 1, and exclusivity is not
  a property of a slot.
- **Never mark a remote timeout exclusive** — changes what SPEC-0311 does on workers, which the
  idea does not ask for.

## Acceptance criteria

- [x] With a local exclusive re-gate pending, and again with one running, a `remote` loop gate and
  a `remote` re-gating close start in the same tick.
- [x] A local exclusive re-gate starts while remote gates or closes are in flight and no local
  one is.
- [x] With a remote exclusive re-gate pending or running, local gates and closes start as if it
  were not there, and remote ones are held as today.
- [x] A step whose project sets `remote_gates: false`, or with a gate that sets `remote: false`,
  or with an untracked file in its worktree, or with every worker cooled down, draining or off,
  is held and counted as today.
- [x] A remote loop gate that falls back while a local exclusive re-gate is pending or running
  runs no local gate then, stays `GATING` with `gate_local` set, spends no counter and writes no
  `gate` event; it runs locally after the exclusive one, with the fall-back reason in `placement`.
- [x] The same holds for a remote close: it stays `CLOSING`, spends no close attempt, and its
  next close gates locally.
- [x] With nothing exclusive on the local side, a fall-back runs locally at once, and a local
  exclusive re-gate that becomes pending afterwards waits for it. This holds also when the flight
  was already older than `_gate_hold_s` at the fall-back: the bound then counts from the
  fall-back.
- [x] A remote exclusive re-gate that falls back starts on the laptop only once no local gate step
  is in flight, and its marker's `entered_at` is renewed.
- [x] Every path from a remote admission to a local run consults `may_run_local`; a step admitted
  as `local` never yields.
- [x] A yielded run leaves no live job record and no held gate slot.

## Test plan

- **Automated tests:** extend `tests/test_queue_exclusive_regate.py` (it keeps its one tier
  marker; `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists). A
  fake worker is registered and `remote_gates.run` / `adopt` are stubbed, with no import of the
  remote loopback helpers.
  - tick level, the 2026-12-25 case: a `remote_gates: false` exclusive re-gate running, a second
    one pending; a remote merge close and a remote loop gate start in that tick;
  - local exclusive re-gate starts beside a remote gate and a remote close in flight;
  - remote exclusive re-gate: local steps start, remote ones are held, notes name only
    remote-side ids;
  - `_gate_side` table: each of the six rules, including cooled down, draining, off, not
    `async`, `remote: false` on a close-tier gate only, and an untracked file;
  - `run_all` with `may_run_local` returning False, parametrised over transport failure, lost
    job, failed adoption and emptied pool: no gate command runs, no slot stays held, no live job
    record, `yielded` carries the reason;
  - loop gate and close each yield, then run locally after the exclusive re-gate, with unchanged
    counters and close attempts;
  - fall-back with nothing exclusive runs at once, and a later local exclusive re-gate waits;
  - a flight older than `_gate_hold_s` (its `started_at` set in the past) falls back with nothing
    exclusive; a local exclusive re-gate that then becomes pending still waits for it, and stops
    waiting once `local_since` is older than the bound;
  - exclusive remote re-gate falls back: renewed marker, starts alone;
  - a single-shot tick (no `pool`) with a yielding fall-back and a pending exclusive re-gate
    returns, and later ticks run both.
- **Regression guard:** the existing tests of that module, which have no worker and so put every
  step on the local side, pass unchanged; the affected tests pass at the close gate.
- **Manual verification:** none required. After merge, the next time a local exclusive re-gate is
  pending while a Meta-Tools campaign closes, its ledger shows the close `gate` event from the
  worker with no "close re-gate waits for exclusive re-gate(s)" note.

### Test record (2026-12-25)

- `uv run pytest -q -n 0 tests/test_queue_exclusive_regate.py`: 32 passed (the existing tests of
  the module unchanged, plus the SPEC-0667 cases listed above).
- `python3 tools/test_tiers.py --check`: exit 0.
- `python3 tools/spec_lint.py`: exit 0.
- Review follow-up: the two yield-then-run tests now count the runs sent to the worker, so the
  run after a yield is proven local. Checked by reverting `local=bool(fallen) or ...` in
  `close.py` (the close test fails) and forcing `local=False` in `_do_gate` (the loop test
  fails); both restored.
- Second review follow-up: 38 passed, with cases for a one-off tick's closes (each fails when
  the placement, the fresh prediction or the fresh blocker list is removed), a lapsed pending
  marker, remote-side expiry, `close_on_worker: false` under a PR policy, the real failed
  adoption path and both slot pools.
- The affected tests were left to gating. No manual verification is required.

### As shipped (2026-12-25)

- `_exclusive_held` takes a `side` argument (default `local`) and returns that side's ids; the
  tick calls it once per side.
- `_gate_side` reads the project config only for the rules that need it, so the worker check
  (rule 4) is made before the `close_on_worker` part of rule 3. The result is the same.
- A campaign with a gate or close step in flight takes that flight's side; the prediction is
  used only for campaigns with none.
- A limit on the first goal: a remote close queued after a local close of the same repository
  still waits for it, behind the close train.
- The run after a yield keeps only the fall-back reason and detail in its `placement`; `worker`
  and `stage` are not carried.
- A yielded result that lands while the runner is stopping is discarded like any other gate or
  close result.
- `gate_fallback_yielded` is registered in `schemas.RUNNER_KINDS`.
- A tick without a pool runs its closes after its own gate steps, so before each such close it
  predicts the sides again and publishes what blocks a local start from the states on disk.

## Rollout / migration

No data migration: `gate_local`, `closing.gate_local` and `GateRun.yielded` are optional, and
markers already on disk are classified by the prediction on the next tick. The runner takes the
change on its normal restart.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
