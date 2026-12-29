---
id: SPEC-0865
title: "nw watches its own system"
short_title: "System monitor"
status: accepted
owner: user
created: 2026-12-28
source_idea: IDEA-2150
parent: none
kind: epic
milestone: "M9: agentic workflow"
tags: [queue, observability, dashboard]
---

## Context

nw records well what happens to each work item, and since SPEC-0664 why it waited. It does not keep what happened to the
system around the items. On 2026-12-28 items were held up for 53.5 hours in all (summed over items). 19.6 of those hours were
"other", and 11.8 of these were the claude usage limit under an unclear name. Another 7.7 hours counted as "no free slot"
although a limit was in force. So about a third of the held-up time had a cause nobody could see. What the agents use of the
machine is limited and killed (SPEC-0721), but not kept.

The human asked for resource monitoring that does not slow the machine and leads to recommendations, for usage limits as a
labeled cause of waiting, and for a separate timeline of the system state.

## Goals / Non-goals

**Goals**
- Every hour of waiting has a named cause, and usage limits are one of them, per backend.
- One timeline answers what state the system was in at any time, and what an outage or a limit cost.
- Slot counts and other limits are recommended from measured use, with the evidence.

**Non-goals**
- Changing a setting without the human.
- A general monitoring product, alerting, or data leaving the machine.
- Moving work item history into the timeline.

## Decision

Keep two streams joined by time: the work items' ledgers as they are, and a new system timeline of periods and changes. The
timeline is built from the journals that already record a fact; new recording is added only for what is lost today (usage
limit periods, resource use).

## Architecture / cross-cutting design

- **One list of causes** stays `waits.CAUSES`. `usage_limit` joins it. An item waits for the limit when its next step needs the
  limited backend, whatever the slots look like.
- **Timeline entries** have start, end, what, why and the machine or backend. They name work items by id and copy nothing.
- **Measuring is nearly free:** kernel counters of the scopes nw already creates, about one machine sample per 30 seconds, no
  process scans and no subprocess per sample. The budget is under 0.1 percent of one cpu, and it is tested.
- **Server runs** use the numbers Slurm already gives (SPEC-0514).
- **Recommendations** follow the ordering suggestions (SPEC-0669): evidence, expected gain, one action to apply, undo, and a
  later check of the promise.
- **Stored data is bounded** and read only from where the last reader stopped (SPEC-0695).

## Breakdown / sub-specs

- [ ] existing IDEA-2151 — Held-up time names usage limits as a cause of their own (project: Meta-Tools)
- [ ] existing IDEA-2152 — A timeline of the system's state (after IDEA-2151) (project: Meta-Tools)
- [ ] existing IDEA-2153 — Measure what agents and tests use (after IDEA-2152) (project: Meta-Tools)
- [ ] existing IDEA-2154 — Recommend slot counts and other settings (after IDEA-2153) (project: Meta-Tools)

A dashboard page for the timeline is not in this list yet: it needs a mockup the human has seen.

## Acceptance criteria

- [ ] For a day with a usage limit, the waiting inside it counts as `usage_limit`, and "other" is under 5 percent of held-up
      time.
- [ ] The timeline shows every limit, runner stop and machine outage of a day with start, end and cost in waiting time.
- [ ] A live measurement shows the monitor within its budget while four agents run.
- [ ] A slot recommendation names its evidence, and on a day held up mainly by limits it does not advise more slots.

## Test plan

- Each part has its own tests.
- At the end, take one real day, compare the timeline with `runner.jsonl` and the events, and check the totals by hand.

## Definition of done

- [ ] All child specs `done`, `superseded` or `rejected`, not all rejected (the linter gates this).
- [ ] Integration test plan executed.
- [ ] Acceptance criteria met; epic body reflects what shipped.
- [ ] `docs/LEDGER.md` regenerated.

## Open questions

None.
