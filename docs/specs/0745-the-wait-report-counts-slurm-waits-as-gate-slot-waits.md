---
id: SPEC-0745
title: "The wait report counts Slurm waits as gate slot waits"
short_title: "Slurm waits in the wait report"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
parent: SPEC-0651
source_idea: IDEA-1800
milestone: "M9: agentic workflow"
tags: [queue, metrics]
depends_on: [SPEC-0664]
---

## Context

The wait report ([SPEC-0664](./0664-see-where-campaign-time-goes-working-against.md)) reads the time
without a free gate slot from `gate_waiting` events. Only the queue's own slot wait writes them. A gate
that Slurm keeps pending on the worker writes none, so from 2026-12-25 to 12-27 "no free gate slot" read
0 while the gate records of those days held 59 minutes of waiting. The time was shown as other, runner
restart or merge held.

## Goals / Non-goals

**Goals**
- Time a gate waited for a slot or for Slurm is counted as "no free gate slot", for past campaigns too.
- Working time and the causes still add up to each campaign's lifetime.

**Non-goals**
- A new event. The gate record already holds the time (`slot_wait_s`).
- A gate that is pending now: it counts as work until its record is written, as before.

## Decision

The `slot_wait_s` seconds before a recorded gate started are a gate slot wait. This comes before a
recorded wait, a red base and a runner drain, because the gate had already been sent. Only parked time
comes before it. This amends the order of rules in SPEC-0664, Design 3, which stays `done`.

## Design

`waits._slot_waits` yields one interval per gate record, from `started_at - slot_wait_s` to `started_at`,
but no earlier than the campaign's last transition or agent run start. `segments` cuts at these intervals
like at the others, so no time is counted twice, and a recorded `wait` ends where one begins. The kept
evidence gains `slot_wait_s`, so its version goes to 2 and it is read again once.

## Acceptance criteria

- [x] A gate record with `slot_wait_s` and no `gate_waiting` event gives a `gate_slot` wait of that
      length, also during a drain or a red base.
- [x] The wait does not reach back over an earlier step or gate, and is counted once when a
      `gate_waiting` event covers it too.
- [x] For every live campaign the segments have no gap, and work plus causes equal the lifetime.

## Test plan

- `tests/test_waits.py`: one test for the first criterion and one for the second.
- **Manual verification:** all 568 campaigns, read only, at 2026-12-27 03:25. The third criterion holds for
  each. Minutes from 2026-12-25 to 12-27, over all projects:

  | cause | before | after |
  |---|---|---|
  | no free gate slot | 0.0 | 59.0 |
  | runner restart | 841.7 | 824.5 |
  | merge held | 324.0 | 315.6 |
  | other | 4221.5 | 4188.0 |
  | dependency, campaign slot, parked, work | 18181.7 | 18181.7 |

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions (the close gate runs every suite).
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated.

## Open questions

None.
