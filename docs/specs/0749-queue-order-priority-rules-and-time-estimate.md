---
id: SPEC-0749
title: "Queue order priority rules and time estimate"
short_title: "Priority rules and time estimate"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling]
depends_on: [SPEC-0741, SPEC-0669, SPEC-0666, SPEC-0671, SPEC-0701]
source_idea: IDEA-1809
parent: SPEC-0651
---

## Context

[SPEC-0741](./0741-queue-order-suggestions-from-known-facts-in-the.md) added `nw queue order list`,
which suggests added waits from known facts. It does not suggest priority changes and does not say
what a suggestion does to landing times. So a campaign at priority 3 can hold up a prerequisite that
a person wants first, a long chain can sit behind a short unrelated item, and work a person ordered
can wait behind work nobody ordered.

What exists: the pure rules in `agentic/ordering.py` and their facts in `agentic/ordering_facts.py`,
the slot order (`queue.slot_order`), the person's-value rule (`provenance.priority_locked`), the
`ordered` record of a relayed order ([SPEC-0701](./0701-someone-owns-a-person-s-order-until-it-is-live.md)),
and the list schedule `forecast.simulate`, whose input is built inside `forecast.build`.

## Goals / Non-goals

**Goals**
- Suggest priority changes for `QUEUED` campaigns from three rules.
- Give every suggestion a time estimate, or say that there is none.
- Mark a suggestion that would change what a person set.

**Non-goals**
- Apply, dismiss, stats, the stored record, the tick recompute and events (IDEA-1810).
- A model estimate of files and needs, and removing waits (IDEA-1791).
- The dashboard (IDEA-1792).
- Mode `auto` and undo (IDEA-1793).
- Changing how slots are granted, or what `nw queue forecast` reports.

## Decision

`ordering.py` gains three priority rules that suggest `prioritize` edits, listed by the existing
`nw queue order list`. Every suggestion carries an estimate from the forecast's list schedule, with
the job construction moved out of `forecast.build` so both use it. `ordering.py` stays pure: the
schedule is passed in. Nothing about the queue is written.

## Design

### 1. Terms

- **Chain** of X: X and every live (not `MERGED` or `ABANDONED`) campaign that waits for X, directly
  or indirectly, through the `after` and `depends_on` graph `ordering.py` already builds.
- **Duration** of a campaign: the midpoint of its forecast job's `took` `(low, high)`, unknown when
  `took` is None (parked, held, too little history). A chain's total is the sum over its members,
  unknown when one is unknown.
- **Slot item**: a campaign that competes for a slot now: its job's `take` is `waiting` or `queued`,
  it has no unmet wait, and it is not a `WAITING` campaign resuming to `GATING`. **Free slots** are
  the slots minus the running jobs that hold one, at least 0.
- **Unrelated**: neither campaign is in the other's chain.
- **for_human campaign**: its state has `ordered`, or its `priority_set` or one of its `after`
  entries has `for_human` (records from before SPEC-0701). This is `provenance.for_human(state)`.
  A **for_human chain** has at least one such member.

### 2. Rules

A target is `QUEUED` and its project's mode is `suggest`. A rule compares across projects, because
slots and priorities are shared. Every edit is `{"prioritize": {"campaign": id, "priority": n}}`.

**Passed.** For a `QUEUED` target T (a slot item or not) and a new priority p, `passed(p)` are the
slot items that sort before T's slot key now and after it with p.

**(a) `inherit_priority`.** A campaign in P's chain, other than P, has `priority_locked` and
priority 1 or 2 that is better (lower) than P's: suggest P takes the best such priority. P need not
be a slot item. `other` is the first such dependent in slot order.

**Moving B ahead** (rules b and c). The target B is a `QUEUED` slot item. The new priorities p are
tried from B's number minus 1 down to 1. A rule that finds no p suggests nothing. `other` is the
first campaign of `passed(p)` in slot order.

**(b) `chain_first`.** All must hold:
- slot items outnumber free slots;
- B's chain total is at least 2700 s (45 minutes);
- `passed(p)` is not empty, and every campaign in it is unrelated to B, heads a chain whose total is
  known and at most half of B's, and that chain is not a for_human chain;
- the end of B's chain in the schedule with p is at least 600 s (10 minutes) earlier than now.

The first p that satisfies all four is suggested. The search stops at the first p whose `passed(p)`
holds a campaign that does not qualify, since a larger raise passes it too.

**(c) `for_human_first`.** B's chain is a for_human chain and an unrelated slot item whose chain is
not one is ahead of B. Among the p whose non-empty `passed(p)` holds no for_human chain, suggest the
one that passes the most, and of equals the smallest raise. When there is no such p, make a notice
(`edit: null`) that names the item ahead. Rule (c) has no threshold.

A target gets at most one priority suggestion (or the (c) notice), the first of (a), (c), (b). Each
is computed against the current facts, not against other suggestions.

**Locked.** Every suggestion gets `locked: bool`. It is true for a priority suggestion, of rules
(a), (b) and (c) alike, when the target, or a campaign in `passed(p)` for the suggested p, has
`priority_locked`: the change would alter a value or an order a person set. It is false for waits (a
wait a person removed is not suggested at all). IDEA-1793 must never apply a locked suggestion by
itself.

**Id.** `ordering.result_id` as before; the deciding facts are the new priority and, for (a), the
sorted dependents that carry it, for (b) and (c), the sorted `passed(p)`. Durations are left out, so
an id does not change as time passes.

### 3. Job construction and schedule

`forecast.build` is split: `forecast.jobs(cfg, now, keep_samples=True)` returns the simulation jobs
of all live campaigns (samples, per-campaign job, blockers, red-main floor). `build` calls it and
keeps the prune, the lease check, the simulation and the rounding; its output does not change.
`jobs` does not prune. With `keep_samples=False` it reads the sample cache and does not write it.
`ordering_facts` calls `forecast.jobs(cfg, now, keep_samples=False)`: the sample cache is
`<data_dir>/forecast/samples.json`, which `list` must not write.

`queue.slot_key(state, backlog)` is taken out of `slot_order`, which uses it.

`ordering_facts` adds to each live entry `duration`, `slot_item`, `slot` (the slot key without the
priority), `priority_locked` and `for_human`, and to the facts `free_slots`. It builds
`schedule(priorities, waits)`: copy the jobs, set the given priorities on copies of their states,
add the given campaigns to their `after`, take the duration midpoint as both `took` values (and the
floor midpoint likewise), and run `forecast.simulate`. It returns `{campaign: seconds until it
ends}`, or None when a job that takes a slot has no duration. The lease is ignored, so estimates
work with no runner. A project that is red for longer than past episodes has no floor.

### 4. Estimate

`ordering.compute(facts, schedule=None)` sets `estimate` on every suggestion, not on notices:
`{"before_s": n, "after_s": n}`, the seconds from now until the last campaign of the target's chain
ends, now and with the edit. For an added wait the edit is the wait on the campaign its ref resolves
to (none added when that campaign is merged).

`estimate` is null when a needed duration is unknown: there is no schedule, the added ref has no
campaign, or a campaign of the target's chain never ends in either run. Rule (b) makes no suggestion
without an estimate; rules (a), (c) and the wait rules still do.

### 5. CLI

`nw queue order list` prints the estimate under each suggestion (`estimate: 1h50m -> 55m`, or
`estimate: none`), marks locked ones `(locked)`, and prints `nw queue prioritize <target> <n>` for a
priority edit. Both that command and the `after` one are dry runs without `--yes`. The JSON stays
`nw.queue.order.v1`, with `estimate`, `locked` and the new edit kind added. If
`nw queue order apply` (IDEA-1810) exists when this is built, it applies a `prioritize` edit through
`queue.apply_prioritize`.

`list` changes no campaign, idea, spec, ledger or data-dir file. The evidence caches under the
cache directory may be filled; the forecast sample cache, which is in the data dir, is read and not
written.

## Alternatives considered

- **Suggest lowering the priority of the item ahead** — changes a campaign that is not at fault, and
  often one a person set.
- **Require the (b) thresholds for (c)** — ordered work goes first however short it is.
- **Simulate the low and the high run separately** — two answers to one threshold; a midpoint gives
  one decision.

## Acceptance criteria

- [x] `inherit_priority` suggests a person's priority 1 or 2 for a `QUEUED` prerequisite of a direct
      and of an indirect dependent, and nothing for priority 3, an unlocked priority, or a
      prerequisite already as good.
- [x] `chain_first` suggests at, and not below, each of: slot items at free slots plus 1, a chain of
      2700 s, a saving of 600 s; and at, and not above, a passed chain of half B's total.
- [x] `chain_first` passes no for_human chain and no related campaign, and suggests nothing when a
      needed duration is unknown.
- [x] `for_human_first` moves a ready for_human campaign, and a ready campaign whose dependent is
      for_human, ahead of unrelated work without it, and makes a notice when no priority can.
- [x] A target gets at most one priority suggestion, and only when `QUEUED` with mode `suggest`.
- [x] A priority suggestion that changes a person's priority, or passes a campaign that has one, is
      marked `locked`.
- [x] Every suggestion has `estimate`, with numbers when all needed durations are known and null
      otherwise.
- [x] `forecast.build` returns what it did before the job construction was extracted.
- [x] `ordering.py` still does no file, git, config or clock access, and `list` writes nothing
      outside the cache directory.
- [x] `nw queue order list` shows the estimate, the locked mark and the `prioritize` command, and
      `--json` carries `estimate`, `locked` and the edit.

## Test plan

- **Automated tests:**
  - `tests/test_order_priority.py` (new, `pytestmark = pytest.mark.fast`): the three rules on
    hand-built facts with a hand-built `schedule`. An at and a below (or above) case for priority
    2/3, free slots, 2700 s, half, and 600 s. Also: indirect dependent; unlocked dependent; passed
    for_human chain; unknown chain total; (c) through a dependent, its notice, and the choice of p;
    precedence; mode `off`; a non-`QUEUED` target; `locked` from the target and from a passed
    campaign; `locked` for an `inherit_priority` suggestion whose target is unlocked and passes a
    locked campaign, both for a target that is a slot item and for one that still waits; ids
    unchanged when only durations change.
  - `tests/test_order_suggestions.py`: an estimate and `locked: false` on wait suggestions, null
    with no schedule and with a ref that has no campaign; the no-I/O scan still passes.
  - `tests/test_order_suggestions_integration.py`: a temporary data dir with past campaigns. Facts
    and estimates from real states, including `ordered`, a parked chain member and too little
    history; `list` and `list --json` show a priority suggestion, its command and estimate, and it is
    gone after `nw queue prioritize --yes`; the data dir and repo are unchanged by `list`. That last
    check runs with at least one closed campaign that has no cached sample, so that a `list` which
    writes the sample cache fails it.
  - `tests/test_forecast.py`: passes unchanged, plus a case that `jobs(keep_samples=False)` writes
    no sample cache. A `slot_order` case covering `slot_key` for `WAITING` and `QUEUED`.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** run `uv run nw queue order list` and `--json` on the live queue (read
  only) and check each priority suggestion's chain, passed campaigns and estimate against
  `nw queue list` and `nw queue forecast`.
- **Regression guard:** the existing forecast, slot order and order suggestion tests pass with no
  changed expectation other than the new result fields.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_order_priority.py tests/test_forecast.py
  tests/test_order_suggestions.py tests/test_order_suggestions_integration.py
  tests/test_order_provenance.py`: 206 passed.
- `python3 tools/test_tiers.py --check` exits 0; `spec_lint` passes.
- The other affected tests and the suites are left to the queue's gates.
- Manual, live queue, read only: `nw queue order list` and `--json` showed one wait suggestion and
  no priority suggestion, so there was no priority suggestion to compare. The facts agree with
  that: every queued campaign has priority 3 and none is for_human; the one slot item has nothing
  ahead of it. The wait's `estimate: none` matches `nw queue forecast`: its chain root is parked.
  The sample cache's modification time did not change.

### Test record (2026-12-27, after review)

- Added three integration cases on real states: slot items and free slots, the slot order of
  `WAITING` campaigns in `passed(p)`, and a wait estimate from the real schedule.
  `uv run pytest -q tests/test_order_suggestions_integration.py`: 21 passed.
- Each of these faults in `ordering_facts.py`, put in one at a time, failed one test: no unmet
  wait check, no `GATING` exclusion, free slots not reduced or not floored at 0, the wrong
  `backlog` flag, no `slot`, and added waits dropped from the schedule.

### As shipped (2026-12-27)

- `ordering_facts.gather(cfg)` returns `(facts, schedule)`; `collect` still returns the facts.
- `forecast.jobs` also takes `states`, so `build` reads the campaigns once, for its prune and the
  jobs.
- `ordering.py` reads the facts' `for_human` through `provenance.any_for_human`, because the
  SPEC-0669 guard test lets only `provenance.py` read that key.
- `nw queue order apply` did not exist when this was built, so nothing applies a `prioritize` edit.
- The estimate takes a job's `took` as it is, so a campaign that has run longer than past ones
  (no time in `nw queue forecast`) still has a duration, from its slot occupancy.

## Rollout / migration

No migration and no new stored data. The rules follow `agentic.ordering.mode` and only report.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual step performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated.

## Open questions

None.
