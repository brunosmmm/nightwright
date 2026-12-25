---
id: SPEC-0651
title: "nw scheduling: what runs when, why work waits, and a better order"
short_title: "nw scheduling"
status: accepted
owner: user
created: 2026-12-25
kind: epic
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling]
source_idea: IDEA-1632
---

## Context

The human asked for this epic on 2026-12-25, after waiting for the run page redesign. That day:

- four campaigns were chained one after another although two pairs could run side by side;
- a new campaign had no run for 14 minutes because the runner was draining before a restart;
- a finished change could not merge for about 20 minutes because an unrelated, timing-dependent test
  had turned the main branch red;
- a spec shipped a third of its idea's scope, the rest was filed nowhere, and a campaign that needed
  the rest was released.

Nothing in nw reported any of this. A campaign without stalls took about 45 to 50 minutes.

## Goals / Non-goals

**Goals**
- Work the human is waiting for reaches main as fast as the machine allows.
- When something waits, nw says why, for how long, and what would fix it.
- Bad ordering is found and a better order suggested, or applied where the human enabled it.

**Non-goals**
- Slurm placement and job classes ([SPEC-0501](./0501-worker-execution-on-slurm.md), done).
- Cost caps.
- Making one campaign shorter or cheaper ([SPEC-0552](./0552-leaner-agentic-campaign-loop.md)).

## Decision

Measure first, remove the stalls nw causes itself, stop losing scope on a split, and only then
reorder. A forecast comes last, because it needs the measurements. Reordering suggests by default;
automatic reordering is a per-project setting the human turns on.

## Architecture / cross-cutting design

- **One set of wait causes**, shared by every child, the CLI and the dashboard: dependency, no free
  campaign slot, no free gate slot, runner restart, merge held, parked, and other. The measurement
  child defines it; the others use it and add no second list.
- **Evidence from the ledger.** Times come from recorded events. A child that needs a time nobody
  records adds the event.
- **Running work is never stopped** to improve an order. Only queued campaigns move.
- **An order a person set** is never changed automatically. `after` and priority record who set them.
- **Every automatic change** is in the decision log with its reason, visible on the dashboard, and
  can be undone.
- **No cycles, no flapping**: a change is applied only if the dependency graph stays acyclic, and the
  same pair is not swapped back unless the facts changed.

## Breakdown / sub-specs

- [ ] existing IDEA-1630 — No needless stalls: runner restarts do not wait on long test jobs or
      starve new campaigns (covers IDEA-1132), and an unrelated flaky test does not hold a merge
- [ ] existing IDEA-1217 — A green run of the base ends the hold on merges
- [ ] existing IDEA-1337 — Main-branch test runs survive quick merges
- [ ] existing IDEA-961 — Scope cut from a spec is filed and queued, and dependents wait for all of it
- [ ] existing IDEA-761 — Test slots follow campaign priority
- [ ] existing IDEA-1173 — A campaign that waited for another starts from the current base
- [ ] See the waste — time working against time waiting per campaign and project, split by cause, in
      the CLI and on the dashboard; defines the shared list of causes
- [ ] existing IDEA-1631 — Detect bad ordering, suggest a better one, reorder automatically if
      enabled (after the measurement and IDEA-961)
- [ ] Honest forecast — when each queued item will land, on the home page and the roadmap, checked
      against what happened (after the measurement)

IDEA-761 and IDEA-1173 are from early November: the spec writer first checks that the fault still
exists, and closes the idea if it does not.

Sequencing: IDEA-1630 first, since it shortens everything after it. IDEA-1217 and IDEA-1337 touch the
same code and follow it. The measurement, IDEA-961, IDEA-761 and IDEA-1173 need no other child.
IDEA-1631 needs the measurement and IDEA-961. The forecast needs the measurement.

## Acceptance criteria

- [ ] For any campaign and project, nw shows working time against waiting time, split by cause.
- [ ] A merge that changes nw's own code no longer leaves a ready campaign without a run while a
      long test job finishes.
- [ ] A merge is not held by a failing test that its change cannot affect.
- [ ] No scope of an idea is dropped by a split without a filed and queued follow-up, and campaigns
      that depend on the idea wait for the follow-up too.
- [ ] The queue of 2026-12-25 (four chained run page campaigns), replayed as a fixture, yields a
      suggestion that runs them in two pairs.
- [ ] With automatic reordering on for a project, the suggestion is applied, logged and undoable;
      with it off, nothing moves.
- [ ] Every queued campaign shows an expected landing time, and past forecasts can be compared with
      what happened.

## Test plan

- **Integration tests:** replay recorded ledgers, including 2026-12-25, through the measurement, the
  ordering check and the forecast. Drive a simulated queue through a runner restart, a red base with
  an unrelated failure, and a split.
- **Manual verification:** on the live queue, compare one day's waiting time by cause before and
  after IDEA-1630, and read the suggestions for a week before recommending the automatic mode.

## Rollout / sequencing

Each child lands alone and is useful alone. Suggestions ship before the automatic mode, which is off
by default.

## Definition of done

- [ ] All child specs `done`, `superseded` or `rejected`, not all rejected (the linter gates this).
- [ ] Integration test plan executed.
- [ ] Acceptance criteria met; epic body reflects what shipped.
- [ ] `docs/LEDGER.md` regenerated.

## Open questions

None.
