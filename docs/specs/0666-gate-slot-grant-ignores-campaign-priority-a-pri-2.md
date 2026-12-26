---
id: SPEC-0666
title: "Gate slots and campaign slots are granted by priority, then wait time"
short_title: "Grant slots by priority"
status: done
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
source_idea: IDEA-761
tags: [agentic, queue, gates, priority]
parent: SPEC-0651
---

## Context

On 2026-11-02 `nw queue gate-slots` showed a priority-2 campaign (IDEA-716) granted a gate slot
after 3 minutes while a priority-1 campaign (IDEA-701) had already waited 10m29s.

Gate slots ([SPEC-0309](./0309-faster-gates-parallel-pytest-affected-tests-only.md),
[SPEC-0337](./0337-worker-registry-and-multi-pool-gate-slots.md)) have no order.
`gate_slots.acquire` (`src/nightwright/agentic/gate_slots.py`) tries to take a slot at once and
then polls every second, so whoever tries first after a release wins. A newcomer can also take a
free slot while others wait. The waiter marker `waiting-<owner>.json` records neither the
priority nor the pools the waiter can use.

Campaign slots have a related gap. The queue tick (`src/nightwright/agentic/queue.py`) hands free
slots to every `WAITING` campaign first
([SPEC-0200](./0200-waiting-state-started-campaigns-wait-for-a-slot.md)) and only then to the
backlog, so a started priority-2 campaign takes a slot ahead of a ready priority-1 one.

## Goals / Non-goals

**Goals**
- A free gate slot goes to the eligible waiter with the best priority; among equals, to the one
  that has waited longest. A newcomer does not overtake a better-ranked waiter.
- A free campaign slot handed out by the tick goes by priority across `WAITING` and ready
  `QUEUED` campaigns; among equal priority, `WAITING` campaigns go first, longest waiting first;
  `QUEUED` campaigns go oldest first.
- `nw queue gate-slots` shows each waiter's priority, in grant order.
- No slot stays idle because of a dead or hung waiter, or one that cannot use that pool. This
  does not apply to standalone gate jobs, which keep deferring to live campaign and sentinel
  waiters (see Grant).

**Non-goals**
- Preemption: a running gate or an active campaign keeps its slot.
- Aging or starvation protection: a low priority may wait as long as better ones keep arriving.
- Slot ordering on a worker box (the `remote:` host slot of `executors.py`): the coordinator
  already orders the worker's pool, and the box has no campaign state.
- Slurm placement (Slurm orders its own jobs) and the standalone gate jobs' token line.
- Resumes outside the tick's hand-out (`_auto_resume_step`, a human resume through
  `_enter_slot_or_wait`): they keep taking a free slot as today.
- A new priority setting: the campaign's existing `priority` (1..5, 1 highest) is used.

## Decision

1. Gate slots are granted in rank order `(priority, start of wait, owner, pid)`. Every attempt,
   including the first, runs under one host-wide grant lock and leaves for each better-ranked
   live waiter the slot that waiter would take.
2. The tick fills free campaign slots from one list of `WAITING` and ready `QUEUED` campaigns,
   ordered by priority; at equal priority `WAITING` goes first, longest waiting first. This amends SPEC-0200's
   "all `WAITING` before any backlog item" to apply within one priority.

## Design

### Gate-slot rank (`gate_slots.py`)

`gate_priority(cfg, owner) -> int`, read once when `acquire` starts (`nw queue prioritize` only
changes `QUEUED` or `PARKED` campaigns, which wait for no gate slot):

| owner | priority |
|---|---|
| a campaign with readable state | its `priority`; missing or invalid: the default (3) |
| `redmain-<project>` | 1 (a red main blocks landing) |
| a standalone gate job (`holder` has `job`) | 6, after every campaign priority |
| anything else (sentinel, cadence job, `remote:<campaign>`, unreadable state) | the default (3) |

A failure to read state never aborts or delays the gate.

### Waiter marker

`waiting-<owner>.json` keeps `campaign`, `pid`, `since` and the `HOLDER_KEYS`, and adds:

- `priority`;
- `queued_at`: epoch seconds (float) when the wait started;
- `pools`: the pool names this waiter can take from now, in its order (`null` is local), after
  `repool` and with the pools `skip` passes over left out;
- `slots`: the slot count of each of those pools;
- `seen`: epoch seconds, rewritten on every poll;
- `fresh_s`: `max(10, 5 * poll_s)`.

A marker **ranks** only if its pid is alive, `now - seen <= fresh_s` and it has all the fields
above. A marker from an older process has no `seen` and does not rank.

### Grant

`gate-slots/grant.lock` is taken with a blocking `flock` around each attempt (probe and take,
milliseconds; never across a sleep or `on_wait`). Releasing a slot does not need it. Under the
lock:

1. Read the ranking markers that rank ahead of this waiter. The waiter's own marker path is
   never its competitor.
2. In rank order, reserve for each the first free, not yet reserved slot of its `pools`, using
   its own `slots` counts.
3. Take the first free, unreserved slot of this waiter's pools, or none.

So two free slots serve the two best waiters, and a waiter that cannot use a pool reserves
nothing there. The first attempt of `acquire` goes through the same steps with
`queued_at = now`. When it gets nothing, the marker is written as today and the loop polls,
rewriting the marker before each attempt. `_try_take` keeps its hold-file format and
`SlotHold` is unchanged.

`skip` for standalone jobs (`gate_jobs.campaign_waiting`) stays unchanged: a job defers to any
live campaign or sentinel waiter, whatever its pools or `seen`, until its own wait deadline. The
idle-slot Goal and the pool criterion do not apply to standalone jobs.

### Display

`occupancy()["waiting"]` is sorted by rank and each entry carries `priority` (`null` for a marker
without one, listed last). `nw queue gate-slots` (`cli_gate_slots.py`) adds a `pri` column, filled
for waiters and `—` for holders. The `nw.queue.gate_slots.v1` change is additive.

### Campaign slots (`queue.py`)

A pure helper `slot_order(waiting, queued) -> list` sorts both sets by
`(priority, 0 if WAITING else 1, waiting.since if WAITING else created_at, id)`. `waiting.since` is
the time `_enter_slot_or_wait` records; a `WAITING` item without it falls back to `created_at`.
In the tick, steps "0b" and "1" become one:

- `resolve_dependency_conflicts`, readiness and `_record_backlog` run before the hand-out.
- `free = slots - n_busy()`; walk `slot_order`, and stop when `free` reaches 0, the tick is
  stopping or admissions are off. Each grant uses one, even if the open then fails (as
  `pick_admissions` does today).
- A `WAITING` item is continued as today (same skips, lock and `slot_free` transition). A
  `QUEUED` item is admitted as today, only when ready, not park-requested and not in flight.
- Temp pressure still pauses `QUEUED` admissions only and sets `admission_paused`; `WAITING`
  campaigns still continue.

`admission_key`, `pick_admissions` and the backlog view's positions are unchanged.

## Alternatives considered

- **One ticket queue with a single dispatcher process** — slots are taken by independent
  processes (runner, gate jobs, sentinel); a dispatcher would be a new daemon and failure point.
- **Longer back-off for lower priorities** — only makes the right order likely.
- **Only the best waiter may take a slot** — leaves other free slots and other pools idle.
- **Aging** — the idea asks for priority then wait time; add it later if waits show starvation.
- **Backlog strictly by priority, ignoring `WAITING`** — would lose SPEC-0200's protection
  against stale branches within a priority.

## Acceptance criteria

- [x] With one slot held, a priority-2 waiter that started first and a priority-1 waiter that
      started later: on release the priority-1 waiter gets the slot.
- [x] Two waiters of equal priority are served in the order their waits started.
- [x] A first attempt does not take a free slot a better-ranked live waiter would take; a
      better-priority newcomer does take it ahead of a worse-ranked waiter.
- [x] With two free slots, the two best-ranked waiters each get one.
- [x] A better-ranked waiter that cannot use a pool (not listed, or passed over by `skip`) does
      not stop another from taking that pool's slot. Standalone gate jobs are excepted: they
      still defer to any live campaign or sentinel waiter.
- [x] A marker with a dead pid, a stale `seen` or no `seen` reserves no slot.
- [x] `gate_priority` returns the values of the Design table, and a failing state read gives 3.
- [x] `nw queue gate-slots` lists waiters in rank order with their priority, in text and JSON.
- [x] With one free campaign slot, a ready `QUEUED` priority-1 campaign is admitted ahead of a
      `WAITING` priority-2 one; at equal priority the `WAITING` one continues first.
- [x] Of two `WAITING` campaigns of equal priority, the one whose `waiting.since` is earlier
      continues first, even if it was created later.
- [x] A ready campaign that is blocked, park-requested or paused by temp pressure does not keep
      a `WAITING` campaign from a free slot.
- [x] One tick grants no more campaign slots than were free, also when an open fails.

## Test plan

- **Automated tests** (existing modules, which keep their speed-tier markers; no new module):
  - `tests/test_gate_slots.py`: priority over wait time; FIFO among equals; newcomer behind and
    ahead of a waiter; two slots and two waiters; pool not usable and `skip`; dead, stale and
    old-format markers; the `gate_priority` table, including a standalone job holder and a
    failing read. Order tests publish markers directly or wait with `tests/waits.py`, never with
    a fixed sleep before a positive assertion.
  - `tests/test_cli_gate_slots.py`: `pri` column and JSON `priority`, sorted by rank.
  - `tests/test_backlog.py`: `slot_order` (including two equal-priority `WAITING` items where
    the later-created one has the earlier `waiting.since`, and the `created_at` fallback), and
    tick cases for priority across `WAITING` and
    `QUEUED`, the equal-priority tie, blocked / parked / temp-pressure items, and a failed open.
- **Manual verification:** with `agentic.gates.slots: 1` in a scratch data dir, hold the slot,
  start a priority-2 then a priority-1 waiter, run `nw queue gate-slots` (priority 1 listed
  first), release, and check that priority 1 holds the slot.
- **Regression guard:** the existing tests of the three modules, `tests/test_gate_jobs.py` and
  `tests/test_no_local_gate_overflow.py` pass; `python3 tools/test_tiers.py --check` exits 0
  when `tools/test_tiers.py` exists; `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-25)

- `uv run pytest -q -n 4 tests/test_gate_slots.py tests/test_cli_gate_slots.py
  tests/test_agentic_waiting.py tests/test_backlog.py tests/test_gate_jobs.py
  tests/test_no_local_gate_overflow.py tests/test_campaign_hold.py
  tests/test_workers_set_slots.py`: 343 passed. The affected tests were left to gating.
- Manual: scratch data dir, `agentic.gates.slots: 1`, slot held, a priority-2 then a priority-1
  waiter started. `nw queue gate-slots` listed priority 1 first; after the release priority 1
  held the slot and priority 2 still waited.
- `python3 tools/test_tiers.py --check` (no new test module) and `python3 tools/spec_lint.py`
  exit 0.
- After review, `tests/test_gate_slots.py` also covers: an attempt waiting for `grant.lock`,
  `acquire` ranking a job holder, and the two marker-rewrite cases (another pid's marker is left
  alone; a failed rewrite does not end the wait). `uv run pytest -q -n 4
  tests/test_gate_slots.py`: passed. No production code changed.

### As shipped (2026-12-25)

- A `WAITING` campaign that continues into `GATING` uses up no free slot, because `GATING` holds
  none (SPEC-0394): a backlog item can still be admitted in the same tick. It still needs a free
  slot to be continued, as before.
- The tick and `slot_order` cases are in `tests/test_agentic_waiting.py`, the SPEC-0200 tick
  module. `tests/test_backlog.py` covers the public `nw-backlog` branch (SPEC-0473).
- The waiter marker is written (failed attempt) or removed (successful one) before `grant.lock`
  is released. A rewrite leaves alone a marker that another process's wait of the same owner
  wrote over, as removal already did. A failed rewrite does not end the wait; the marker goes
  stale.
- `gate_priority(cfg, owner, holder=None)`: `acquire` passes its `holder`, which is how a
  standalone job is recognised.
- `occupancy()["waiting"]` lists ranking markers first, in rank order, then the live markers that
  do not rank (stale or without the new fields), by `since`.
- Wait time is counted per `acquire` call: a fallback or retry that calls it again starts a new
  wait.
- `nw queue prioritize` also accepts `WAITING` campaigns. Reading the priority once stays safe:
  none of the states it changes is waiting for a gate slot.

## Rollout / migration

No data migration. Ordering applies between processes running the new code, so restart the
runner after landing. Until then an old process can still overtake, as today.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass at the close gate; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated (status + date).
