---
id: SPEC-0739
title: "Late orders raise order_late"
short_title: "Late orders raise order_late"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
parent: SPEC-0651
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling, conductor]
source_idea: IDEA-1796
depends_on: [SPEC-0664, SPEC-0671, SPEC-0701]
---

## Context

[SPEC-0701](./0701-someone-owns-a-person-s-order-until-it-is-live.md) records what a person ordered,
its parts and whether each is live (`agentic/orders.py`). It raises no event. On 2026-12-26 agreed
work was not live and nothing said so: finished work was held by red episode 33, two unreliable
tests failed campaign after campaign, three independent steps were queued one behind the other, a
split remainder (the roadmap page, IDEA-1699) was never filed, and a park waiting for the human was
not reported for an hour.

## Goals / Non-goals

**Goals**
- A part of an order that stops moving, or passes its first forecast, raises one event that says
  why and for which order.
- An order that becomes live raises one event.
- Parts that are progressing raise nothing.

**Non-goals**
- The conductor's actions on these events, the skill rows and the lines sent to the human
  (IDEA-1797).
- Filing repeated test failures and doubled stage times as bugs (IDEA-1798).
- Removing unneeded waits or suggesting a queue order (IDEA-1790, IDEA-1791).
- Recording forecast history (IDEA-1794) and showing orders on the dashboard.
- Detecting waste that delays no part, such as the weeks of gates using 3 of 112 cpus.

## Decision

A new module `agentic/order_late.py` judges every part of every open order and appends
`order_late` and `order_live` events. It runs from the runner tick and from `events.sync`, so a
stopped runner is noticed too. It reads the queue and writes only the order register and the event
log.

## Design

### 1. When it runs

`orders.raise_due(cfg, now)` refreshes the register, evaluates it, appends the events and returns
them. It does nothing when `agentic.orders.enabled` is false, or when the register's
`evaluated_at` is less than 60 s old. `orders.tick` (runner) calls it after its refresh.
`events.sync` calls it **before** taking `events.lock` and adds the events to its return value.
The lock order is always orders lock, then events lock. Any failure is logged and breaks neither
the tick nor a follower; a failure on one order does not stop the others. An event is appended
before the register is saved, so a crash between the two can repeat an event but not lose it.

Per-part state (`idle_since`, blocker release time, first forecast, fired keys) is kept outside
`parts`, which `refresh` rebuilds. It is kept per order under a **part key**: the part's idea id
(its own, or its spec's `source_idea`), else spec id, else node. It is carried over when a part's
idea gets a spec and when its order is folded into an epic order. Parts of one order that share an
idea are keyed by spec id, else node, and the one with the lowest spec id takes over the state
stored under the idea.

### 2. Progress

Each part has an `idle_since`. It is **late** when `now - idle_since >= 900 s`, or when `now` is
past its first forecast. It **progresses** while `now - idle_since < 900 s`.

- While a persona run or a gate of its campaign is in flight and not overdue, `idle_since` is
  `now`. A run is overdue after `timeout_s + overdue_grace_s`, a gate after `gate_budget_s`
  (both from `events.settings`). A gate waiting for a slot is not in flight.
- Otherwise `idle_since` is the newest milestone: campaign creation, a ledger `transition`,
  `run.start`, `run.end`, `gate` or `backlog` that turns ready, or the merge. `wait` events are not
  milestones. A part with no campaign counts from when it became eligible (section 4) or was first
  seen.
  `idle_since` is never earlier than the time the part's last blocker was released (the blocker
  merged or left the close train, or the `after` entry was removed); for a part that had a blocker,
  the 900 s start there. The register stores this time when an evaluation first sees the part
  unblocked, unless the ledger gives it. A part had a blocker when the register or the ledger's
  last `backlog` event says so.
- **Repeated test.** When the campaign's last two failed gates share a failing test id, the part
  does not progress even while something runs, and `idle_since` is the second failure. "Failed
  gates" are `gate` ledger events with `ok: false` since the last passing one, without
  interrupted or host-failed results. Test ids come from each gate's `summary.failing` and
  `attempts[].failing`; a gate that reports no ids cannot match.

A merged part that is not live (`merged`) is judged too; a `live` part is not.

**First forecast.** The register stores the first `forecast.build` result with a time for a part's
campaign, once per part, and never overwrites it, also when the part gets a new campaign. The part
is past it when `now` is after its `high` and the part is not merged. `forecast.build` is called
only when some open part with a campaign has no stored forecast.

### 3. Blockers

A part that waits on a blocker (unmet `after` or `depends_on`, or a close queued behind another
campaign) takes the blocker's verdict when the blocker is **needed**: progress, or lateness with
the same reason, subject and cause. A blocker is needed when any of these holds:
- the part's spec `depends_on` names it;
- it is the head of the close train;
- the `after` entry is `provenance.locked` (set by a person, on a person's behalf, from an idea's
  `:AFTER:`, or without a record) or was set by `queue`.

An `after` an agent set without a declared dependency is **unneeded** and gives `unneeded_wait`.
When the needed blocker is a part of the same order, the waiting part raises nothing of its own:
the blocker's event stands. A blocker outside the order is judged like a part, and the event names
the waiting part. Chains are followed; a cycle gives `stalled`.

### 4. Parts with no campaign

Such a part (`unfiled`, `not_queued`, or abandoned) is judged only when every entry of its spec's
`depends_on` is merged (a part without a spec has none), and only one per order at a time: the
lowest spec id first, then parts without a spec in Breakdown order.

### 5. Reasons

The first row that matches a late part wins. A part that progresses (by its own clock or a needed
blocker's verdict) and is past its first forecast matches only `past_forecast`; every other row
applies only to a part that does not progress (`idle_since` 900 s old or more, or a repeated
test).

| `reason` | Matches | `cause` | `subject` |
|---|---|---|---|
| `waiting_human` | the park is the human's (`park_view` owner or the conductor brief's `who` is `human`), an escalation is open, a human holds it, or a person abandoned its campaigns (`abandoned_by: human`) | `parked` if parked, else `other` | park or escalation id, else part key |
| `unfiled_remainder` | part is `unfiled` | `other` | part title |
| `not_queued` | part is `not_queued` | `other` | part key |
| `red_main` | the part's campaign has finished its work and is waiting to close (closing, or in the close train), and `redmain.holding` returns a reason for it | `merge_held` | episode number |
| `not_served` | part is `merged`: the dashboard server is stopped or does not serve the commit | `other` | merged sha (spec id when unknown) |
| `merge_held` | closing, with a `merge_held` wait other than the red base | `merge_held` | wait detail, else `close` |
| `repeat_test` | the repeated test of section 2 | `other` | the test id, one event per shared id |
| `runner_restart` | the runner is draining, or no runner holds a fresh lease | `runner_restart` | `draining` or `stopped` |
| `unneeded_wait` | section 3 | `dependency` | blocker id |
| `no_slot` | waiting for a campaign or gate slot, or queued and ready with all slots busy | `campaign_slot` or `gate_slot` | `campaign` or `gate` |
| `parked` | any other park | `parked` | park reason |
| `past_forecast` | past its first forecast | cause of the wait in force, else `other` | part key |
| `stalled` | anything else | cause of the wait in force, else `other` | campaign id, else part key |

Every `cause` is a key of `waits.CAUSES`.

### 6. Events

- `order_late`: data `order`, `part`, `reason`, `subject`, `cause`, `idle_s`; `campaign`,
  `spec_id` and `project` on the envelope when known. `not_served` also carries `action`: "check
  `nw dashboard status`, restart the server, ask the human if that fails or the checkout is not on
  the commit".
- `order_live`: data `order`. One each time an order gets a `live_at`. Orders already closed at the
  first evaluation raise none.

Both are in `EVENT_TYPES` and have the rule `wake` in `quiet.RULES`: they are never held in a
digest.

**Once.** The register keeps the fired keys per order: (part key of section 1, reason, subject). A
key does not fire again while the lateness lasts. When the part progresses, its keys are cleared, so a new stall
fires again. `past_forecast` keys ignore the subject and are never cleared.

### 7. Epic orders that predate this

At the first evaluation, every open epic order is marked `unconfirmed`, and one
`orders_unconfirmed` event (data `orders`: their refs; rule `wake`) reports them. Their parts raise
no `not_queued` or `unfiled_remainder` until `nw order add <ref>` confirms the order. Epic orders
opened later are confirmed.

### 8. Status

`nw order status` shows, per part, `late` (`reason`, `subject`, `cause`, `since`, or null) and
`first_forecast` (`low`, `high`, or null), and per order `unconfirmed`. The keys are additive to
`nw.order.status.v1` and `nw.orders.v1`.

## Alternatives considered

- **Raise from the runner tick only** — a stopped or draining runner would raise nothing.
- **Count any `wait` event as a milestone** — a part that only waits would never be late.
- **Call every agent-set `after` needed** — the three chained steps would never be reported.
- **One event per order** — two different stalls of one order would hide each other.

## Acceptance criteria

- [x] A part with a run or gate in flight and not overdue, or a milestone under 15 minutes old,
      raises nothing unless past its first forecast or failing a repeated test; 15 minutes without
      progress raises `order_late`.
- [x] A part whose last two failed gates share a test raises `repeat_test` 15 minutes after the
      second failure, also while a run is in flight.
- [x] A part behind a needed blocker is silent while the blocker progresses, and otherwise takes
      its verdict; a blocker in the same order gives one event, not two. An agent-set `after`
      without a declared dependency gives `unneeded_wait`. A part whose blocker has just merged
      raises nothing for 15 minutes unless past its first forecast.
- [x] A part with no campaign is late only when its `depends_on` is merged, one per order at a
      time in the order of section 4.
- [x] Each reason of section 5 is raised with its cause and subject, the first match wins, and
      `not_served` carries the action text.
- [x] The first forecast is stored once; passing it raises `past_forecast` at most once per part.
- [x] A key fires once while the lateness lasts and fires again after progress and a new stall; a
      part past its forecast that keeps progressing raises only `past_forecast`, once, over any
      number of evaluations. A part whose idea gets a spec, or whose order is folded into an epic
      order, keeps its stored forecast and fired keys.
- [x] A live order raises exactly one `order_live`; neither event is held in a digest.
- [x] Epic orders open at the first evaluation are reported once and raise no `not_queued` or
      `unfiled_remainder` until `nw order add` confirms them.
- [x] Both the runner tick and `events.sync` raise the events, also with no runner; concurrent
      callers raise no duplicate; a failing evaluation breaks neither; with tracking off nothing is
      raised; no gate, merge hold, cost cap, wait or priority changes.
- [x] A replay of 2026-12-26 raises exactly `red_main` (episode 33), `repeat_test` (each of the two
      unreliable tests), `unneeded_wait` (the three queued steps; a running step raises nothing),
      `unfiled_remainder` (the roadmap page, IDEA-1699) and `waiting_human` (the unreported park),
      each naming its order ref, and nothing for progressing parts.
- [x] `nw order status` shows each part's lateness and first forecast, in text and JSON.

## Test plan

- **Automated tests:** new `tests/test_order_late.py`, with the one module-level marker
  `pytestmark = pytest.mark.fast`, a temporary data dir and an injected `now`:
  - progress: run and gate in flight and overdue, each milestone, `wait` events, the 900 s edge;
  - repeated test: shared and distinct ids, a passing gate in between, gates without ids;
  - blockers: needed and unneeded, same order and outside it, a chain, a cycle; a blocker that
    has just merged, evaluated before the runner admits the waiting part (nothing for 900 s);
  - a part past its forecast that keeps progressing, while also matching the `runner_restart`,
    `no_slot` or `merge_held` row, over repeated evaluations: only one `past_forecast`;
  - with an open episode, a queued, a building and a parked campaign do not report `red_main`;
  - part key: an idea part with a stored forecast and a fired key gets a spec, and then is folded
    into an epic order; neither is stored or fired again;
  - no-campaign parts: unmet `depends_on`, one at a time, both orderings;
  - a table test with each reason, its cause, subject and precedence;
  - first forecast stored once; once-only, clearing and re-firing; `past_forecast` once;
  - `order_live`, `quiet.classify` wakes, unconfirmed epics and `nw order add`;
  - `events.sync` with no runner, two callers, the 60 s throttle, the disabled setting, a raising
    evaluation inside the tick and `sync`; status text and JSON;
  - the replay of 2026-12-26: a fixture hand-built from the facts in Context (the ledgers are not
    needed), evaluated at successive times, asserting the exact set of (order, reason, subject).

  `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** against a temporary data dir, `nw order add` an idea that has no
  campaign, run `nw queue events` again after 15 minutes, and check one `order_late` with reason
  `not_queued`, and the same lateness in `nw order status`. Run it once more: no second event.
- **Regression guard:** `tests/test_orders.py` and `tests/test_agentic_events.py`; the affected
  tests at the queue's close gate; `python3 tools/spec_lint.py`.

### Test record (2026-12-27)

- `uv run pytest tests/test_order_late.py`: 50 passed.
- `uv run pytest tests/test_orders.py tests/test_agentic_events.py`: 94 passed.
- `python3 tools/test_tiers.py --check`: exit 0.
- Manual, temporary config and data dirs: the idea was written into the temporary ideas file by
  hand (a campaign agent may not capture through `nw`). `nw order add IDEA-001 --why test`, then
  `nw queue events`: no event. Run again 15 minutes later: one `order_late`, reason `not_queued`,
  `idle_s` 943, and the same lateness in `nw order status`. A third run: still one event.
- The affected tests were left to gating.
- After the gate hung (see *As shipped*): `uv run pytest tests/test_events_incremental.py
  tests/test_order_late.py tests/test_orders.py tests/test_agentic_events.py`: 186 passed.
  `python3 tools/test_tiers.py --check`: exit 0.
- After review: the two tests of a waiter behind a same-order part that is not judged failed
  first (no event), then passed with the fix. The same four files: 198 passed.
  `python3 tools/test_tiers.py --check`: exit 0.
- After the second review: the held-merge lease test now logs the transition to CLOSING. It fails
  with the `merge_held` exclusion removed and passes with it. `tests/test_order_late.py`: 63
  passed.

### As shipped (2026-12-27)

- `agentic/order_late.py` judges; `orders.raise_due`, `orders.part_keys` and the fold carry-over are
  in `agentic/orders.py`. Per-part state is the register's `late_state` per order, with
  `live_reported`, `unconfirmed` and `confirmed` beside it; blockers outside an order are kept
  under `ext:` keys.
- A park has no id of its own, so the `waiting_human` subject of a parked part is its campaign id.
- A blocker's release is recorded only for a campaign that is not parked: a park releases nothing.
- A part whose verdict is reported by a needed blocker in the same order raises nothing, but
  `nw order status` still shows the inherited lateness. A same-order blocker reports only when
  the order judges it: it has a campaign, is merged and not live, or is the one part without a
  campaign picked by Design section 4. Behind any other same-order part (unmet `depends_on`, or
  eligible but not picked) the waiting part raises the chain's verdict itself.
- The clock of a part without a campaign runs on while another part waits on it, picked or not,
  so it can already be late when it is picked. It starts over only for a part that is neither
  picked nor waited on.
- "Host-failed" gate results are those with `infra_error` or `infra`.
- `late.since` is the time the lateness began: 900 s after `idle_since`, or the first forecast's
  `high` for a part that is only past it.
- `nw order status` also shows `unconfirmed` beside the order in text.
- A held events lock. `events.sync` calls `raise_due` before it takes `events.lock`, and
  `E.append` waits for that lock without a limit, so `sync` hung instead of raising
  `EventsLocked`. `raise_due` now collects its events and appends them with `events.append_all`,
  under one bounded lock, before it saves the evaluation. When the lock stays held, no event is
  appended, the evaluation (fired keys and `evaluated_at`) is not saved, and the next look raises
  them; the register refresh is already saved. `sync` passes `EventsLocked` to its caller instead
  of logging it: followers retry, as for `sync`'s own lock. The runner tick logs it.

## Rollout / migration

1. Land the module, the event types and the status keys. The register gains keys only.
2. Restart the runner. The first evaluation reports the existing epic orders once.
3. Until IDEA-1797 ships, the events wake the conductor, which has no table row for them.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass (`uv run pytest`); manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
