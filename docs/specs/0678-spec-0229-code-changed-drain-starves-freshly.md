---
id: SPEC-0678
title: "While a running close already blocks a code-change restart, the runner still starts gates, spec writers and spec reviews, and says why other steps wait"
short_title: "Gates and spec writers run during drain"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling, gates]
depends_on: [SPEC-0229, SPEC-0655]
source_idea: IDEA-1132
parent: SPEC-0651
---

## Context

After a merge that changes nightwright's own code, the runner drains and then re-execs.
[SPEC-0229](./0229-runner-exit-paths-and-draining-ticks-with-detached-runs.md) makes a draining
tick start no `gate`, `close`, `resolve`, `write_spec` or `finalize_split` step, and no
non-detachable persona run, for any project (`_tick` in `src/nightwright/agentic/queue.py`).
Those steps run in the runner's process, so an exec would kill them, and leaving them out keeps
them from postponing the restart. It also holds them back while the restart cannot happen anyway,
because an older in-process step is still running. A freshly admitted campaign then sits in
`SPEC_WRITING` with no run, and nothing shows why.

`spec_review` also runs in the runner's process (`_submit` gives it no hooks), but the SPEC-0229
list leaves it out, so under a detachable runner any draining tick can start one, and it then
holds the exec until it ends.

[SPEC-0655](./0655-a-runner-restart-after-a-merge-does-not-wait-for.md) removes the most common
blocker (14 of the 18 long drains from 2026-12-22 to 2026-12-25 ended on a cadence test job).
What remains is a running close, which ended the other 4, after 192, 318, 480 and 1281 s. On
2026-12-25 from 12:39:38 to 13:00:59, IDEA-1627 had no run, and a gate of another project, whose
gates run locally only, waited 21 minutes for a close it had nothing to do with.

## Goals / Non-goals

**Goals**
- While a step that already blocked the exec when the drain began is still running, `gate`,
  `write_spec` and `spec_review` steps start for any project.
- Steps started during a drain cannot postpone the restart without end.
- A campaign that waits for the restart shows why, in `nw queue list` and in the
  `runner_draining` event.

**Non-goals**
- Starting `close`, `resolve`, `finalize_split` or other non-detachable persona runs (any but
  `write_spec` and `spec_review`) during a drain.
- Letting a close survive a restart, or making closes shorter (IDEA-1640).
- Making `write_spec` detachable.
- Cutting or rerunning a step that is already running.
- Any change to what a stop signal, `max_ticks` or `until_idle` does.

## Decision

This amends the *Draining ticks* rule of
[SPEC-0229](./0229-runner-exit-paths-and-draining-ticks-with-detached-runs.md).

1. When a drain begins, the runner records the in-process steps that already block the exec: the
   **restart set**.
2. While at least one step of that set still blocks the exec, a draining tick may start `gate`,
   `write_spec` and `spec_review` steps for any project, under the normal slot limits. A gate
   starts only when a gate slot is free for it at once.
3. When no step of the set blocks the exec any more, no `gate`, `write_spec` or `spec_review`
   step starts. Detachable persona runs start as SPEC-0229 describes. The runner waits for the
   in-process steps it started, then execs. For `spec_review` this is new: today it starts in any
   draining tick.
4. The set only shrinks. Steps started during the drain never join it, and a later merge during
   the same drain does not record a new one.
5. `close`, `resolve`, `finalize_split` and, under a non-detachable runner, every persona run
   other than `write_spec` and `spec_review` stay deferred.
6. A campaign deferred by the drain shows what blocks the restart, for example
   `waiting for the runner restart, blocked by the close of X`.

## Design

All names are in `src/nightwright/agentic/queue.py` unless said otherwise.

### Blocking steps and the restart set

- A flight task **blocks the exec** when it is hook-less (in-process), its future is not done,
  and it is not a `gate` step attached to a remote job (`remote_gates.attached(campaign)`). That
  covers `close`, `resolve`, local or not-yet-attached `gate`, `write_spec`, `spec_review` and
  `finalize_split`. `write_spec`, `spec_review` and `finalize_split` are included beside the
  idea's closes, resolves and local gates because they block the exec in the same way.
- Persona tasks with hooks never belong to the set: in `spawning` / `collect` they block for
  seconds only. `spec_review` runs a persona without hooks, so it is not one of them.
  A sentinel or cadence run is not a flight, so it never belongs to it.
- `StepPool` gains `restart_set: list` of `(campaign_id, future)`, empty by default.
  `pool.mark_restart_set()` fills it with every blocking task. `run()` calls it once, where it
  sets `draining = True`. A later merge in the same drain updates `restart` as today and does not
  call it again.
- `pool.restart_window_open() -> bool` drops every entry that no longer blocks the exec (done,
  harvested, or a gate that has attached to its remote job) and returns whether any is left. A
  dropped entry never comes back, so a gate that was still submitting at drain start, attaches,
  and later falls back to local does not reopen the window. Entries are matched by future, so a
  later flight of the same campaign is not a member.

### Draining tick

`_tick` asks `restart_window_open()` once, after its harvest and before planning. The SPEC-0229
skip becomes: in a draining tick, a `gate`, `close`, `resolve`, `write_spec`, `spec_review` or
`finalize_split` step, or any step under a non-detachable runner, is deferred **unless** the
window is open and the step is `gate`, `write_spec` or `spec_review`. A step that passes goes
through every normal check that applies to its kind (gate ordering and exclusive re-gates of
SPEC-0311 / SPEC-0507, the dispatch gate of SPEC-0345, rate limit, persona cap, backend holds).
With the window shut a deferred `spec_review` also skips `_spec_review_precheck`; the new
process runs both.

A campaign whose `write_spec` finishes while the window is open may start its `spec_review` in a
later tick. One that finishes after the window has shut starts its review after the restart.

**Free gate slot.** Gate slots are host-wide (SPEC-0309), and a gate that finds none waits inside
its thread, which would block the exec behind the close and serialize the started gates. So in a
draining tick a `gate` step that `_gate_starts` allows is started only when a slot of its
predicted side (`_side_of`) is free:

- capacity: local is `gate_slots.occupancy(cfg)["slots"]`; remote is the sum of the slots of the
  non-local pools in `workers.gate_pools(cfg)`;
- users: the union of the campaigns holding a slot of that side (the `held` rows of
  `occupancy`), the gate and close flights of that side (`_gate_flights`), and the gates this
  tick already chose;
- free means `len(users) < capacity` and `occupancy` lists no waiter.

A gate refused here is deferred by the drain like any other. With one local slot held by a
running local close re-gate, no local gate starts, and spec writers still do.

This is a prediction. A standalone gate job that takes the slot in between, or a remote gate
that falls back to local, can still make a started gate wait. It is then an ordinary started
step: waited for, and bounded by its own timeouts.

**Cost.** Steps started in the window run side by side (a campaign has one at a time) and none of
these three kinds starts after it shuts, so the added delay of the exec is at most about the
longest of them (local gates since 2026-12-22: median 101 s, max 532 s; spec-writer runs since
2026-12-10: median 127 s, max 543 s; spec-review runs are not measured and are bounded by their
run timeout). An attached remote gate adds nothing, because it
detaches at the exec. The started steps run the old in-memory code after main has moved, as
persona runs and the running close already do. A stop signal behaves as today.

### Showing the reason

- `_tick` lists every campaign it deferred because of the drain in a new
  `TickReport.restart_deferred`. These are the campaigns that already record the
  `runner_restart` wait (SPEC-0664).
- The blockers are `{campaign, kind}` rows, computed from the pool: the restart set entries that
  still block the exec; when there are none, every task that blocks the exec; when there are none
  of those, a running sentinel or cadence run that is not attached to a remote job.
- One function, `restart_wait_text(blockers)`, renders them:
  `waiting for the runner restart, blocked by the close of <campaign>`. Several blockers are
  joined with `, ` (`…, blocked by the close of A, the gate of B`). The kind words are `close`,
  `conflict resolve`, `gate`, `spec writer`, `spec review`, `split finalize`, `sentinel run` (of
  the project) and `cadence run` (of the project and job). With no blocker the text is
  `waiting for the runner restart`.
- The lease `draining` object gains `blockers` and `deferred`, next to `reason`, `since` and
  `waiting_on`. `run()` publishes it after every draining tick and, as today, when a flight ends.
  A campaign therefore shows the reason from the first draining tick after the detecting one, at
  most one poll interval later.
- `queue_payload` adds `restart_wait` (the sentence) to each item listed in `deferred`, only
  while the lease is held and `draining.reason` is `code_changed`. `nw.queue.v1` stays
  compatible: the field is additive. The text table of `nw queue list` shows it in the
  `blocked by` cell after a `⧗`.
- The `runner_draining` event (`src/nightwright/agentic/events.py`) gains `restart_wait` (the
  sentence) and `deferred` (campaign ids), added to its `EVENT_TYPES` entry. `waiting_on` keeps
  its meaning, so it also lists the steps started during the drain and the conductor's hold rule
  (`quiet.py`) needs no change.
- The runner journal's `draining` record gains `restart_set` (`{campaign, kind}` rows).

### As shipped (2026-12-26)

Built to the Design. Points the Design leaves open:

- `StepPool.blocking_tasks()` is the one definition of "blocks the exec"; the restart set, the
  window and the blocker rows read it. The free-slot check is `_DrainSlots`.
- A cadence run is named `the cadence run of <project> (<job>)`.
- AC2's test also covers a running `write_spec` and `finalize_split`, which open the window too.
- `restart_wait` and `deferred` are required keys of `runner_draining`, as the other keys in
  `EVENT_TYPES` are. The tests that append this event by hand now pass them. An event relayed from
  a federation host that still runs older code lacks them and is stored as `host_event`.
- A drain that is not for a code change (a stop) publishes no blockers, so a long one's
  `runner_draining` event carries the plain `waiting for the runner restart`. `nw queue list`
  adds `restart_wait` for `code_changed` only.

## Alternatives considered

- **Always let remote-eligible gates start** — one can fall back to local in the middle of a
  drain and block the exec, and it does nothing for projects with local gates only.
- **Stop the steps started during the drain after five minutes and rerun them** — needs a cut
  signal passed through `gates.run_all` and `_run_all_held`, and wastes work to save a few
  minutes at most.
- **Make closes survive a restart** — much larger; IDEA-1640 makes them shorter instead.
- **Make `write_spec` detachable** — its validate and commit phase runs in the runner after the
  writer ends.
- **Start gates without checking for a free slot** — with the default of two local slots and one
  held by the close, several started gates would queue and run one after another, and the added
  delay would be their sum.

## Acceptance criteria

- [x] AC1. A drain that begins while a close is running records that close in the restart set,
      and a draining tick made while it runs starts a ready `gate` step, a ready `write_spec`
      step and a ready `spec_review` step, including for another project.
- [x] AC2. A running `resolve` step, a running local `gate` step and a running `spec_review` step
      each open the window the same way.
- [x] AC3. Once no step of the restart set blocks the exec, a draining tick starts no `gate`, no
      `write_spec` and no `spec_review` step, even while steps started in the window are still
      running. This includes the review of a spec writer started in the window that finishes
      after it shut.
- [x] AC4. The runner does not exec while a step started in the window is running, and execs once
      all of them have finished and nothing else holds it.
- [x] AC5. A step started during the drain is never added to the restart set, and a second code
      change during the drain does not add any.
- [x] AC6. When the only thing holding the exec is a sentinel or cadence run, or a detachable or
      attached step, a draining tick starts no `gate`, no `write_spec` and no `spec_review` step,
      also under a detachable runner.
- [x] AC7. In a draining tick with an open window, `close`, `resolve`, `finalize_split` and,
      under a non-detachable runner, every persona step other than `write_spec` and `spec_review`
      stay deferred.
- [x] AC8. With the window open, a `gate` step is deferred when no slot of its side is free (held,
      used by a flight, chosen earlier in the tick, or waited for), and started when one is.
- [x] AC9. A stop signal during a drain with an open window ends the started gates as SPEC-0229
      describes, and no exec follows.
- [x] AC10. A campaign deferred by the drain has `restart_wait` in `nw queue list --json` naming
      the blocking close, the text table shows the same sentence, and a campaign that is not
      deferred, or a queue with no drain, has no such field.
- [x] AC11. The `runner_draining` event carries `restart_wait` and `deferred`.

## Test plan

- **Automated tests:** extend `tests/test_agentic_reexec.py`, which already has its one module
  marker `pytestmark = pytest.mark.fast`; add no second tier. The tests use a real `StepPool`
  with stubbed step workers held on `threading.Event`s, wait with `tests/waits.py`, and never
  sleep a fixed time before a positive assertion.
  - `test_drain_window_starts_gate_write_spec_and_spec_review_while_close_runs` (AC1), with the
    gate in a second project.
  - `test_drain_window_opens_for_resolve_local_gate_and_spec_review`, parametrized (AC2).
  - `test_drain_window_closes_when_restart_set_ends` (AC3, AC5): a started gate is still running
    and does not let another gate, spec writer or spec review start.
  - `test_drain_no_spec_review_after_window_shuts` (AC3): a spec writer started in the window
    finishes after the original close ended, while a started gate still runs; the next draining
    tick starts no `spec_review`.
  - `test_drain_waits_for_window_steps_then_execs`, through `Q.run` with `_EXEC` replaced (AC4),
    with a second code commit during the drain (AC5).
  - `test_drain_window_stays_shut_for_cadence_run_and_attached_gate` (AC6), with a detachable
    runner and a ready `spec_review`.
  - `test_drain_window_keeps_close_resolve_finalize_split_deferred` (AC7).
  - `test_drain_window_gate_needs_free_slot`, parametrized over a free slot, a full local pool,
    a second gate in the same tick and a live waiter (AC8).
  - `test_drain_window_stop_signal_no_exec` (AC9).
  - `test_restart_wait_in_queue_list`, on `queue_payload` and the rendered `_queue_table`, with
    and without a drain (AC10).
  - `test_runner_draining_event_carries_restart_wait`, through `events.watchdog_checks` with a
    lease drain older than `drain_grace_s` (AC11).
- **Manual verification:** none. A live drain during a close cannot be produced on demand, and
  the tests above drive the same code paths.
- **Regression guard:** the existing tests of `tests/test_agentic_reexec.py` and
  `tests/test_agentic_drain_signal.py` pass; one that asserted that no gate starts while an
  original in-process step runs, or that a `spec_review` starts in a draining tick with the
  window shut, is updated to the new rule, not removed.
  `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists, and
  `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-26)

- `uv run pytest -q tests/test_agentic_reexec.py tests/test_agentic_drain_signal.py
  tests/test_agentic_quiet.py tests/test_waits_tick_integration.py`: 201 passed.
- With `queue.py` put back to the base version, 22 tests of `tests/test_agentic_reexec.py` failed,
  all of them new ones.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- The affected tests were left to the queue's gates.

### Test record (2026-12-26, loop 1)

- Added tests for the remote side of the free-slot check (AC8), a re-gating close holding the only
  local slot, the blockers a real drain publishes (AC10), no spec-review precheck once the window
  has shut (AC3), and an attached sentinel or cadence run giving no blocker.
- `uv run pytest -q tests/test_agentic_reexec.py`: 51 passed.
- Each of these changes to `queue.py` made at least one test fail, and was then undone: the local
  capacity used for the remote side, worker-held rows ignored, the local pool counted as remote,
  every blocking task listed as a blocker, an attached run listed as a blocker.

## Rollout / migration

No data migration and no configuration. The new behavior applies from the first drain after the
runner has restarted onto this code. The new lease, journal, event and JSON fields are additive.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass, and the queue's gates pass the affected tests.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
