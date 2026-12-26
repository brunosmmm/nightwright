---
id: SPEC-0671
title: "Forecast when each queued and running campaign will land, and check it against what happened"
short_title: "Landing forecast"
status: proposed
owner: user
created: 2026-12-25
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling]
depends_on: [SPEC-0664]
source_idea: IDEA-1636
---

## Context

This is the forecast work of the scheduling epic [SPEC-0651](./0651-nw-scheduling.md). It comes
last because it needs the measurement,
[SPEC-0664](./0664-see-where-campaign-time-goes-working-against.md).

Today nothing says when a queued or running campaign will reach main. What exists:

- `waits.segments` (`agentic/waits.py`) cuts a campaign's lifetime into work and wait segments, each
  wait with one of the causes of `waits.CAUSES`. `waits.load_evidence` also reads the red-base
  episodes of each project.
- `history.phase_visits` gives each campaign's state visits, and `history.count_loops` the number of
  times it was sent back.
- `queue.slot_order` is the order in which the tick hands free slots out, `queue.slots_for` the
  number of slots, and `queue.backlog_readiness` what a queued campaign waits for.
- The dashboard serves `nw.dashboard.v1` and the roadmap (`roadmap_view.build`, `/api/roadmap`,
  `nw queue roadmap`). Neither carries a time in the future.

## Goals / Non-goals

**Goals**
- An expected landing time, as a range, for every queued and running campaign, from the measured
  time per stage of past campaigns of its project, the dependencies, the free slots and the current
  wait causes.
- No time, with the reason, when there is too little to base one on.
- The forecast in the CLI and in the web API of the home page and the roadmap.
- The forecast of each campaign recorded when it starts, compared with the real landing time, and
  the error shown.
- A forecast that changed says why.

**Non-goals**
- Drawing the forecast in the dashboard pages (see Split remainders).
- Changing what the runner starts, holds or orders.
- Predicting parks, send-backs or a red main that has not happened.
- Simulating the gate slot pools: gate slot waits are part of the measured stage times.
- Configuration of the quantiles and sample counts. They are constants, tuned later from the
  recorded error.

## Decision

A new module `agentic/forecast.py` estimates each campaign's remaining time from the stage times of
past delivered campaigns, then plays the queue forward with the real slot order, dependencies and
slot count, once with low and once with high durations. The two runs give the range. The tick records
a `forecast` ledger event when a campaign is first queued, when it starts and when the facts behind
its forecast change. Accuracy compares the record made at start with the landing time. The CLI, the
dashboard snapshot and the roadmap read one computation.

## Design

### 1. Stage times of past campaigns

Stages group the campaign states: `spec` (`OPENING`, `SPEC_WRITING`, `SPEC_REVIEW`), `build`
(`IMPLEMENTING`, `TRIAGING`), `tests` (`GATING`), `review` (`REVIEWING`, `DIVERGENCE_TRIAGE`) and
`close` (`CLOSING`).

A campaign's **stage time** is the length of its visits in that stage's states, minus the overlap
with wait segments of cause `parked`, `dependency` or `campaign_slot`. The first is not predicted
and the other two come from the simulation. Visits come from `history.phase_visits`, the excluded
time from `waits.segments`. The `state` of a merged wait segment is not used.

A **sample** is one `MERGED` or `HANDED_OFF` campaign of kind `spec` or `idea`:
`{project, finished_at, had_spec, stages: {<stage>: {s, visits}}}`. `had_spec` means it had a
`SPEC_WRITING` visit. A campaign that will write its spec (`queue.has_no_spec`, or it has a
`SPEC_WRITING` visit) uses the samples with `had_spec`. Any other campaign uses all samples with the
`spec` stage dropped. The newest `WINDOW = 30` matching samples of the campaign's project are used.
Fewer than `MIN_SAMPLES = 5` means no time (`too_little_history`, with the count).

A closed campaign never changes, so samples are cached in `<data_dir>/forecast/samples.json`
(`nw.forecast.samples.v1`, keyed by campaign id, written atomically). A missing or unreadable cache
is rebuilt. A campaign whose ledger cannot be read is skipped.

### 2. Remaining time

For a campaign in stage `k` (the stage of `waiting.resume_to` when `WAITING`), with `v` the counted
time of its current visit, each sample gives one remaining time:

- **current stage:** on the first visit of `k`, `s_k - v`, using only samples with `s_k > v`. On a
  later visit (sent back, or a repeat), `s_k / visits_k - v`, using only samples where that is
  positive;
- **later stages:** `s_j`, or `s_j / visits_j` for a stage the campaign already visited and must
  repeat;
- **queued:** the sum of all stage times.

Fewer than `MIN_CONDITIONAL = 3` usable samples means no time (`beyond_history`: it has run longer
than past campaigns). The low and high remaining times are the 0.2 and 0.8 quantiles of the sample
values, linearly interpolated.

A campaign with no time of its own still holds or takes a slot in the simulation. Its **occupancy**
is the same calculation over the newest `WINDOW` samples of all projects, and when the conditional
set is too small there, the median time of the stages after the current one. With fewer than
`MIN_SAMPLES` samples in total it has no end.

### 3. The simulation

`forecast.simulate` is pure and runs once with low and once with high values:

- `slots_for(cfg)` slots, over the campaigns of all projects. A campaign in `SLOT_STATES` holds a
  slot until its end. A `GATING` campaign ends without holding one.
- `WAITING` and `QUEUED` campaigns take free slots in `queue.slot_order`. A `QUEUED` one is eligible
  once every campaign it waits for has ended in the same run. A slot freed or a blocker ended is the
  only event that advances the simulated clock.
- A blocker is resolved from `queue.waiting_on_ids` of the `backlog_readiness` strings to a
  non-terminal campaign of the same project by campaign id, spec id or idea id. A blocker string
  with no id, or an id with no such campaign, means no time (`blocker_not_scheduled`, naming it), and
  the campaign takes no slot. A blocker without a time of its own gives its dependents none
  (`blocker_no_time`).
- A campaign that needs a slot that never frees gets no time (`no_slot`).
- **Red main:** while a project's red-base episode is open, none of its campaigns lands before
  `now + (D - elapsed)`, where `D` is the 0.2 (low run) or 0.8 (high run) quantile of the closed
  episodes longer than `elapsed`. The project's episodes are used, or all projects' when it has fewer
  than `MIN_CONDITIONAL` such ones; with fewer than that in total, no time
  (`main_red_beyond_history`).
- **No time at all:** `PARKED` (`parked`), a held or park-requested queued item (`held`), and every
  campaign when no live runner holds the lease (`runner_not_running`).

`low` is the smaller and `high` the larger of the two ends. They are rounded outward to 5 minutes
(`low` down, `high` up), so a snapshot changes only when a rounded time moves.

A campaign's forecast is:

```
{"low", "high",                         # ISO timestamps, both null without a time
 "no_time": {"reason", "text"} | null,
 "samples": int,
 "facts": {"blocked_by": [...], "main_red": bool, "sent_back": int, "priority": int,
           "ahead": int, "parked": bool, "held": bool},
 "change": {"since", "low", "high", "why": [{"kind", "cause", "text"}]} | null}
```

`ahead` is the number of campaigns before it in slot order, 0 once it holds a slot.

### 4. Records and reasons for change

`schemas.EVENT_KEYS["forecast"] = ("at", "low", "high", "no_time", "facts")`. `at` is `queued`,
`start` or `change`. At the end of each tick, after the `wait` records, `forecast.record` appends:

- `start` for each campaign this tick moved from `QUEUED` to `OPENING`;
- `queued` for a queued campaign with no `forecast` event;
- `change` for a campaign that has one, when `facts` differ from the last recorded `facts`.

Campaigns already running when this ships get no `start` record, so they never enter the accuracy
figures. A tick that is being stopped records nothing. `record` never raises into the tick; a failure
is journaled as `forecast_record_failed`. A `forecast` entry is not activity: it produces no queue
event, and the `campaign_silent` and `state_stuck` watchdogs ignore it.

The **baseline** is the `start` record, else the first `queued` one. `change` is non-null when the
current `low` or `high` differs from the baseline's, or one of the two has a time and the other has
none. `since` is the baseline's `ts`. `why` compares the facts:

| fact change | `kind` / `cause` | example text |
|---|---|---|
| `main_red` became true / false | `main_red` / `merge_held` | main branch red; main branch green again |
| `sent_back` rose | `sent_back` / null | sent back once; sent back 2 times |
| `blocked_by` changed | `dependency` / `dependency` | now waits for SPEC-0664 |
| `ahead` changed | `queue` / `campaign_slot` | 2 more campaigns ahead |
| `priority` changed | `priority` / null | priority changed from 3 to 1 |
| `parked` or `held` changed | `parked` / `parked` | parked; resumed |
| none of these | `stage_time` / null | the work took longer (or less time) than forecast |

`cause` is an id of `waits.CAUSES` or null. `kind` names what changed; it is not a second list of
wait causes. A current wait of cause `gate_slot`, `runner_restart` or `other` changes no number by
itself (its time is in the stage samples). The CLI prints it from `waits` next to the range.

### 5. Accuracy

`forecast.accuracy(cfg, project=None, since=None)` takes the delivered campaigns that landed in the
period (default 30 days) and have a `start` record. The landing time is the close of
`history.visit_bounds`. `ABANDONED` campaigns are left out. Each row has `low`, `high`, `landed_at`,
`miss_s` (0 inside the range, positive when later than `high`, negative when earlier than `low`),
`mid_error_s` (landing minus the middle of the range), `parked_s` and the `why` between the start
record and the last record. The summary is `{n, inside, inside_fraction, median_abs_mid_error_s,
median_miss_s, no_time}`. `no_time` counts start records without a time, which are excluded from the
other figures. With `n = 0` the figures are null.

### 6. CLI

- `nw queue forecast [--project P] [--json]`: one line per queued and running campaign, ordered by
  `low`, with the range or the no-time reason, the current wait cause and the change reasons. Below
  it, the accuracy summary in one line.
- `nw queue forecast --accuracy [--project P] [--since T] [--json]`: the summary and one row per
  checked campaign. `T` is parsed by `waits.parse_when`. `--since` without `--accuracy` is an error.
- `nw queue roadmap` adds the range, or `no estimate (<reason>)`, to each row with a live campaign.

JSON schemas: `nw.forecast.v1` (`{project, generated_at, campaigns: [{campaign, project, spec_id,
state, forecast}], accuracy}`) and `nw.forecast.accuracy.v1` (`{project, since, summary, campaigns}`).
Text goes through Rich (SPEC-0185 guard).

### 7. Web API

All additions; no existing key changes.

- `nw.dashboard.v1`: `forecast` on each campaign row of `active`, `needs_you`,
  `conductor_handling`, `waiting`, `backlog.top` and `backlog.rows` (the home page's queued list),
  and a top-level `forecast_accuracy` with `overall` and `projects.<name>` summaries.
- `nw.dashboard.roadmap.v1`: `forecast` on every row, nested rows included (null without a live
  campaign), and `forecast_accuracy` in the same shape.

The forecast is computed once per build, for all campaigns together. A failure gives null values and
leaves the rest of the document intact.

## Alternatives considered

- **Sum the quantiles of each stage** — overstates the spread and loses that a large campaign is slow
  in every stage. Per-sample remaining times keep that.
- **Random simulation (Monte Carlo)** — two identical builds would differ, which changes the snapshot
  revision and makes tests and change reasons unstable.
- **Total lifetime of past campaigns only** — cannot use how far a running campaign is, and counts
  past queueing that the current queue replaces.
- **Keep forecasts in a separate file** — the epic takes evidence from the ledger.

## Acceptance criteria

- [ ] With enough history, every queued and running campaign that is not parked, held or blocked by
      unscheduled work has a `low` and a `high` with `low <= high`.
- [ ] Stage times exclude `parked`, `dependency` and `campaign_slot` time, and samples follow the
      project, `had_spec` and `WINDOW` rules of section 1.
- [ ] With fewer than 5 matching samples the forecast has null times and reason
      `too_little_history`, and no surface prints a time for it.
- [ ] Each no-time reason of sections 1 to 3 is produced by its condition, with null times.
- [ ] Remaining time follows section 2: it uses the time already spent in the current visit, and a
      sent-back campaign gets repeat time for the stages it must redo.
- [ ] With all slots taken, a queued campaign's range starts after a running one ends; a higher
      priority campaign gets the slot first; a dependent lands after its blocker in both runs.
- [ ] While a project's main is red, none of its forecasts ends before the estimated green time.
- [ ] A campaign gets one `queued`, one `start` and one `change` record per fact change; repeated
      ticks with unchanged facts add none.
- [ ] A forecast that differs from its baseline has a non-empty `why`; a red main reads "main branch
      red" and one send-back reads "sent back once".
- [ ] Accuracy computes `miss_s`, `mid_error_s` and the summary of section 5 from `start` records
      and landing times.
- [ ] A failing `forecast` write does not stop the tick; `forecast` entries produce no queue event
      and do not change when `campaign_silent` or `state_stuck` fire.
- [ ] `nw queue forecast` (with and without `--accuracy`) and `nw queue roadmap` print what section 6
      says, in text and JSON.
- [ ] The snapshot and the roadmap document carry the keys of section 7, keep every existing key and
      still build when the forecast fails.
- [ ] A deleted or corrupt samples cache is rebuilt, and a second computation reads no closed
      campaign's ledger.

## Test plan

- **Automated tests:**
  - `tests/test_forecast.py`, with the one module-level marker `pytestmark = pytest.mark.fast`:
    - stage times with excluded causes, repeat visits and merged wait segments; on the two campaigns
      of `tests/fixtures/waits_20261225/`, stage times plus excluded time equal the time in the
      staged states;
    - sample selection, the window, `too_little_history`, the cache (rebuild, no second read);
    - quantiles and remaining time for first visit, later visit, redo stages and `beyond_history`;
    - `simulate`: slot order, full slots, `GATING`, dependency chains, unscheduled and timeless
      blockers, a holder with no end, red main and its fallbacks, rounding;
    - every no-time reason, each `why` row, and accuracy (inside, late, early, no time, empty);
    - the CLI commands through click's `CliRunner`, text and JSON, including the `--since` error;
    - the snapshot and roadmap keys on each row section, the unchanged existing keys, two equal
      builds at one `now`, and a forced forecast failure.
  - `tests/test_forecast_tick_integration.py`, with the one module-level marker
    `pytestmark = pytest.mark.integration`: drive real ticks with a fake runner over seeded history
    with four chained campaigns and a full queue; assert the `queued`, `start` and `change` records,
    no duplicates, a red main and a send-back producing their reasons, delivery producing an accuracy
    row, a surviving tick when the write fails, and unchanged watchdog and queue events.
  - Existing waits, queue, ledger-schema, roadmap and dashboard snapshot tests stay green.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** on the real data directory, run `uv run nw queue forecast --project
  Meta-Tools`, `uv run nw queue forecast --accuracy` and `uv run nw queue roadmap`. Check that the
  ranges are plausible against the running campaigns, note the time the first (uncached) run takes,
  and record the output under "As shipped".
- **Regression guard:** the affected tests at the queue's close gate, and `spec_lint`.

## Rollout / migration

No data migration. Forecasts are computed from existing ledgers, so they appear as soon as the code
runs. `forecast` records, and therefore accuracy, start with the first runner that runs this code.
Older readers ignore the new ledger type and keys. The samples cache may be deleted at any time.

## Split remainders

- Draw the forecast on the dashboard — show each campaign's expected landing range or why there is none, its change reasons and the past error on the home page and the roadmap page (project: Meta-Tools)

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
