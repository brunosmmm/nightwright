---
id: SPEC-0651
title: "nw scheduling: what runs when, why work waits, and a better order"
short_title: "nw scheduling"
status: accepted
owner: user
created: 2026-12-25
updated: 2026-12-27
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
- [x] existing IDEA-1217 — A green run of the base ends the hold on merges
- [x] existing IDEA-1337 — Main-branch test runs survive quick merges
- [x] existing IDEA-961 — Scope cut from a spec is filed and queued, and dependents wait for all of it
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
- [x] While main is red only fixes merge (SPEC-0708), and the hold ends as soon as a green run or the
      fix's own gate proves main green. (Until 2026-12-27: "A merge is not held by a failing test that
      its change cannot affect"; see the second check.)
- [x] No scope of an idea is dropped by a split without a filed and queued follow-up, and campaigns
      that depend on the idea wait for the follow-up too.
- [x] The queue of 2026-12-25 (four chained run page campaigns), replayed as a fixture, yields a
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

### Test record (2026-12-27)

All 14 children are `done`, but the epic is not: no acceptance criterion holds in full, and 13 split
remainders of the children are open. Checked against the live ledgers, runner journal and dashboard,
2026-12-25 00:00 to 2026-12-27 03:00. Times are summed over the campaigns of all projects.

**Acceptance criteria**

1. *Working against waiting, by cause: false.* `nw campaign waits` works for all 557 campaigns, and
   for each the segments have no hole and the causes add up to the waiting time. But "no free gate
   slot" is always 0: 348 gate records of these days carry 59 minutes of slot wait (45.7 of them on
   12-27), and the report counts those as "other", "runner restart" or "merge held". The dashboard
   serves the numbers (`wait_now`, `wait_totals`) and no page shows them.
2. *No ready campaign without a run while a long test job finishes: false as worded, the original
   cause is gone.* Since SPEC-0655 and SPEC-0678 were live (12-26 13:12) a test run of the base alone
   held a restart for at most 10 seconds (12 minutes on 12-25 at 15:30), and new runners adopted such
   runs 16 times. A restart still waits for a running close, tests included, and for a conflict
   resolver, and every other close waits with it: 24 minutes on 12-26 from 17:03, 9 minutes on 12-27
   from 02:08. Waiting for restarts was 527 minutes on 12-25, 189 on 12-26 after 13:12 and 78 on
   12-27 up to 03:00; that is 23%, 12% and 13% of the working time.
3. *No merge held by a test its change cannot affect: false, and by decision.* SPEC-0708 holds every
   merge that is not a fix while main is red. In episode 36 (12-27 00:13 to 00:35, eight tests of
   `tests/test_fileindex.py`) three merges waited 21, 18 and 13 minutes. For the first (three remote
   test files) and the third (roadmap page) `tools/affected_tests.py` does not select that file.
   Either this criterion or SPEC-0708 has to change.
4. *No scope dropped by a split, dependents wait for the rest: false.* Filing and queuing work since
   SPEC-0702 (12-26 17:39): all 9 parts declared since then were filed and queued. Lines merged before
   that were never filed, 12 of them in this epic. And dependents do not wait: `queue.after_met` is
   true as soon as the idea's campaign is `MERGED`. It returns true today for IDEA-1631 and IDEA-1636,
   whose remaining parts are not built.
5. *Suggestion for the queue of 2026-12-25: false.* Not built. SPEC-0669 shipped only who set each
   wait and priority. `tests/fixtures/waits_20261225` feeds the measurement and the forecast.
6. *Automatic reordering: false.* Not built. With no setting nothing moves, which is half of it.
7. *Expected landing time and comparison: false.* `nw queue forecast` gave a time to 1 of 19 live
   campaigns and to none of the 13 queued ones: 12 wait behind a parked campaign, and one is a merge
   request, which is never forecast. No forecast is recorded, so none can be compared, and the dashboard has none.
   Recomputed for the 60 campaigns merged since 12-25, from their admission and earlier history only:
   31 landed inside the range, 16 before it and 13 after it (since 12-26 12:12: 18, 15 and 2).

**Breakdown**

- IDEA-1630: open, by criteria 2 and 3.
- IDEA-1217: true. Episodes 30 to 36 each ended on a green run of the base or the fix's own green
  gate; after episode 36 the first held merge landed 105 seconds later. The manual
  `nw queue sentinel run` path is covered by tests and was not used live.
- IDEA-1337: true. Since SPEC-0680 (12-26 13:55) every base run ended with a result, through 38
  restarts, except two that were cut on purpose for a run a red main waited on.
- IDEA-961: open, by criterion 4.
- IDEA-761: cannot tell for test slots. Free campaign slots followed priority (90 admissions while
  another campaign waited, no inversion). But every gate wait over 30 seconds was in Slurm's queue,
  which is not given the campaign's priority; in the five overlaps the better priority had been
  submitted first or started at the same time.
- IDEA-1173: open. 29 of 32 recorded waits started from a base holding the prerequisite. One was
  replaced that day, one is a merge request (its wait was ignored), and IDEA-1695 is the declared
  remainder of SPEC-0668: resumed from a park into `IMPLEMENTING` on 12-26 15:04, it kept the base
  without IDEA-1669, which it had waited for.
- See the waste: open, by criterion 1. IDEA-1631: open, by 5 and 6. Honest forecast: open, by 7.

**Tests**

- 22 named test files of the children (waits, forecast, provenance, remainders, gate slots, restart
  and adoption, red main, sentinel, cadence, split, idea ordering, orders, roadmap): 929 passed.
- The integration plan is not complete: no replay through an ordering check exists.
- Manual: waiting by cause before and after IDEA-1630 is under criterion 2. There are no suggestions
  to read.

**Filed on 2026-12-27.** The lines that were never filed are now IDEA-1788 to IDEA-1798, each named on its
line. In the queue: IDEA-1790 and IDEA-1791 (order suggestions, model pass), IDEA-1794 (recorded forecasts and
accuracy), IDEA-1796 and IDEA-1797 (late orders), IDEA-1798 and IDEA-1789. Not queued: the parts that change
approved pages wait for a mockup (IDEA-1792, IDEA-1795, IDEA-1799), automatic reordering (IDEA-1793) waits
for the first of them, and IDEA-1788 waits for an answer of the human. New faults: IDEA-1800 (Slurm waits),
IDEA-1801 (dependents of split-off parts), IDEA-1802 (`after` on a merge request).

### Second check (2026-12-27, 07:20)

What changed since the record above, by criterion:

1. Slurm waits count as "no free gate slot" (IDEA-1800 / SPEC-0745). Open: no page shows the numbers
   (IDEA-1799, waits for a mockup review).
2. A conflict resolver survives a runner restart (IDEA-1817 / SPEC-0750). Open: a running close is still
   waited for. Not measured again yet.
3. **Reworded.** The criterion asked for what SPEC-0708 decided against a day later, from evidence: with
   merges let through, episode 34 collected six more merges on a red main and new failures. The later
   decision stands. Its cost was 13 to 21 minutes for three merges in episode 36, which a faster fix
   shortens and a looser hold does not. Holds end on a green run (IDEA-1217, checked above).
4. **Met.** A wait on an idea now includes its split-off parts (IDEA-1801 / SPEC-0744) and `after` on a
   merge request holds (IDEA-1802 / SPEC-0743); a spec writer declares what it splits off (IDEA-1789 /
   SPEC-0746). Seen live: SPEC-0757 was split by its review, and IDEA-1830 was filed, queued and built.
5. **Met.** `nw queue order` (SPEC-0741, 0749, 0751, 0757, 0759); `tests/fixtures/order_20261225.json`
   replays that queue and ends in two pairs.
6. Suggestions can be applied and dismissed by hand (SPEC-0751). Open: the automatic mode (IDEA-1793),
   after the suggestions are on the dashboard (IDEA-1792, waits for a mockup review).
7. Forecasts are recorded and compared (IDEA-1794 / SPEC-0740): of the first 8 landings 7 were in
   range, median absolute error 12 minutes. Open: a campaign behind a parked one gets no time, and the
   dashboard shows none (IDEA-1795, waits for a mockup review).

Late orders are detected and acted on (IDEA-1796 / SPEC-0739, IDEA-1797 / SPEC-0760). The first live hour
gave false alarms, fixed in SPEC-0761, 0762 and 0763. A usage limit of the account now pauses the queue
until its reset (SPEC-0756), and a hung test fails after 5 minutes (SPEC-0758).

Breakdown: IDEA-961 is done with criterion 4. IDEA-761 (Slurm does not get the campaign's priority) and
IDEA-1173 are as in the first record.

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
