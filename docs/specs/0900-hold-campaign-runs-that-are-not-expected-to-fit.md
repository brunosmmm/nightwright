---
id: SPEC-0900
title: "Hold campaign runs that are not expected to fit under the limit"
short_title: "Hold runs that will not fit"
status: accepted
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2250
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [queue, observability]
depends_on: [SPEC-0893]
---

## Context

[SPEC-0893](./0893-see-a-usage-limit-coming-and-plan-the-work-around.md) keeps the latest level of each
usage limit (`agentic/usage_levels.py`, `usage-levels.json`) and holds nothing. The dispatch gate
(`persona_gate.Gate.admit` and `Gate.usage_holds`, Launcher on the map) holds a step only after a limit
was hit. So nw starts runs that are cut by the limit.

Measured 2026-12-21 to 12-29:

- On 4,775 runs, one dollar went with 0.85 to 1.23 points of the 5-hour limit, and the 80th percentile cost
  was $1.42 for the implementer, $0.69 for the spec writer and the conflict resolver and at most $0.64 for
  the others.
- An in-sample backtest of the rule below held 31 of the 33 runs that hit the limit, and 48 others.
- Read again while writing this spec: one dollar went with 0.080 to 0.088 points of the weekly limit. The 80th
  percentile duration was 956 s for the implementer, 815 s for the conflict resolver and under 180 s for the
  others.

## Goals / Non-goals

**Goals**
- A campaign step starts only when its expected use fits under every limit of its backend.
- A person sees that steps are held, on which limit, and that more slots would not start them sooner.

**Non-goals**
- Holding the ordering scout, work suggestions, post-merge check agents, a spec review started by hand, tests,
  gates, or a backend without a level.
- Stopping or changing a run that has started.
- Reading a level from Cursor or Pi (IDEA-2251).
- Recommending slot counts (IDEA-2154) or moving work to another provider (IDEA-2183).

## Decision

Before a campaign step starts, the gate adds the expected use of the live runs, of the runs admitted in the
same tick and of the new run to each window's level. It starts the run only when every window stays at or
under 99 percent. Use after a near reset does not count. Steps are asked in queue order, a later and smaller
step that fits may start, and a review fan-out is trimmed. Expected use comes from nw's own recorded runs.
A held step is `held_by: usage_forecast`, waits as `usage_limit` and shows in the timeline. The hold is on by
default (`agentic.usage_hold`) and never applies with overage allowed.

```nw-picture
part: Queue
pictures:
  - type: design change
    title: nw holds a campaign step not expected to fit under the usage limit
    inside: system
    parts:
      - {name: Queue, mark: changed, says: "Asks in queue order and records why a step waits", file: queue.py}
      - {name: Launcher, mark: changed, says: "Holds a step that would not fit, unless turned off", file: persona_gate.py}
      - {name: Usage levels, mark: changed, says: Foretells whether a run fits, file: usage_forecast.py}
      - {name: Remote runs, mark: changed, says: Records what a server run cost, file: remote_personas.py}
      - {name: System timeline, mark: changed, says: Shows when steps were held}
    links:
      - [Queue, Launcher, asks to start]
      - [Launcher, Usage levels, asks and records]
      - [Remote runs, Usage levels, records cost]
      - [System timeline, Usage levels, reads held times]
```

## Design

### Recorded runs (`<agentic>/usage-runs.jsonl`)

One line per finished run: `{at, campaign, run_id, persona, backend, cost_usd, duration_s}`. A new
`agentic/usage_forecast.py` writes it, under `usage-levels.lock`, after the run record is written: in
`runner.collect`, and on the server in `remote_personas._finish` and `_applied`, so a remote run's line is
there too.

- Not written: a run with no or zero cost, an interrupted run, a run that failed on a usage limit
  (`persona_gate.is_usage_exhausted`), and a `(campaign, run_id)` already in the file.
- `duration_s` of 0 (`_applied` does not know it) is stored as null.
- Past 4,000 lines the file is rewritten with the newest 200 lines per backend and persona.
- A failure is journalled and never fails a run.

### Estimates

For a backend and persona, the cost and the duration are each the 80th percentile (nearest rank) of the
newest 200 lines. With fewer than 10 values the default is used:

| persona | cost | duration |
|---|---|---|
| `implementer` | $1.45 | 960 s |
| `spec_writer` | $0.70 | 180 s |
| `conflict_resolver` | $0.70 | 820 s |
| any other | $0.65 | 180 s |

**Points of a window per dollar.** When `usage_levels._apply` replaces a window with a newer one, it keeps one
observation of the old one: its rise (`percent` minus the new field `first_percent`, the percent of its
earliest report) divided by the recorded cost of the backend's runs that ended between its first and latest
report. It is kept only when the rise is at least 20 points (5-hour) or 10 (weekly) and the cost at least $10.
The newest 20 observations per backend and window stand in `usage-levels.json` under `rates`. The rate is
their 80th percentile once there are 5 (5-hour) or 1 (weekly), else the default: 1.2 points per dollar for the
5-hour limit, 0.09 for the weekly. A learned rate is kept between half and twice the default, so use outside
nw cannot distort it without bound.

A run's expected points of a window are its cost times the rate.

### The fit

For each window the backend has a record of:

- **level** is the record's `percent`, or 0 when its `reset_at` has passed.
- **share** of a run is `min(1, (reset_at − now) / remaining duration)`, where the remaining duration is the
  estimated duration (for a live run: minus the time it has run, at least 60 s). A window whose reset has
  passed gives a share of 1.
- The run fits when `level + Σ live + Σ admitted this tick + new ≤ 99`, each term being expected points times
  share. A live run counts its full estimated points, also the part the level may already include.

A step starts only when it fits every window. Live runs are the open runs of the campaigns the gate is given
and the live remote persona records, spec reviews included. `persona_gate.live_persona_runs` is split into a
listing of `(campaign, run_id, persona, started)` that both the cap and the forecast read. A run's backend is
read from its run folder, a new step's from `backend_preflight.spawn_backend`.

Not held:

- a backend with no level record,
- a backend with `overage` true on any window record,
- every backend when `agentic.usage_hold` is `false`. `validate_runner_cfg` rejects a value that is not a
  boolean, and the gate reads an invalid value as `true`.

**Probe.** A step that does not fit the weekly window alone starts when no run of the backend is live, none was
admitted this tick and the weekly report is over 60 minutes old. That one step brings a new level.

A failure of the forecast is journalled and the step is not held by it.

### In the gate (`persona_gate.py`)

- `Gate.admit` asks after the usage pause, the rate-limit backoff, the backend preflight and the persona cap.
- The tick's planning loop (`queue.py`) today takes the active campaigns newest first. It now plans them in
  `admission_key` order (highest priority first, oldest first among equals), so the spec review, the persona
  cap and the forecast give room to earlier steps first. Only the loop's order changes. A held step reserves
  nothing, and a later step that fits starts. The park judges are asked after these steps, in the same order
  among themselves.
- A review fan-out is asked reviewer by reviewer in profile order. Those that fit start, the others go to
  `step.held`. `Step` gets `held_why` (`persona_cap` by default, `usage_forecast` when the forecast held any
  of them), and the queue's note says they wait for room under the usage limit.
- `queue._adopted_held` also applies while the usage hold is on, so a reviewer held by the forecast is not
  charged a retry after a restart.
- `Gate.usage_holds` (the spec review) asks the same fit for `spec_reviewer`.
- `release_admit_charge` also gives back the points of a step that will not run.
- A held step is `held_by: usage_forecast` in the holds file, with its backend and window (the one with the
  least room). `held_by()` returns it, so `nw queue list` shows it and the stuck detectors stay quiet, as for
  the other holds.
- The park judge goes through `admit` and is held like any persona run.

### Waits, timeline and words

- A held campaign with no run records the wait `usage_limit` with the backend as detail.
- `Gate.flush` keeps `holds` in `usage-levels.json` (`load` keeps the new keys `holds` and `rates`): one period
  per backend and window, `{id, backend, window, start, seen_at, end, campaigns}`. A period opens at the first
  tick that holds a step on it and ends at the first tick that holds none, also a tick with no hold at all.
  Every tick that holds sets `seen_at`. The newest 200 are kept.
- A period is current only while it has no `end` and `seen_at` is at most `HOLDS_FRESH_S` old. `view` and
  `order_late` use current periods only. `flush` ends a stale open period at its `seen_at` and opens a new one
  if the step is still held.
- `order_late._limit` treats a current period of the backend of a `usage_limit` wait as that wait being in
  force, although no limit period holds.
- `system_timeline.sync` writes each as `kind: usage`, `what: held`, `why` `5-hour limit` or `weekly limit`,
  with its campaigns as refs. An open period not seen for `HOLDS_FRESH_S` ends at `seen_at`. It explains the
  `usage_limit` waits of its backend (`_explains`). The sync of the `level` records skips these.
  `nw system timeline` prints them.
- While a period is current, `usage_levels.view` puts this in the `advice` of the window's entry, in place of
  SPEC-0893's advice: `2 steps held: not expected to fit under the 5-hour limit, which resets 2:20 am. More
  slots would not start the held steps sooner.` `nw queue list`, `--json` and the lines in the status strip's
  panel already show `advice`, so nothing is added or moved on the page.

### Map changes

- `Usage levels`: Keeps each usage limit's level and foretells whether a run fits. It also owns
  `src/nightwright/agentic/usage_forecast.py`.
- `Launcher` uses `Usage levels`: asks and records.
- `_records.yaml`: new record `Run cost` (where: usage runs file; fields: persona and backend, cost and
  duration), with the link `[Agent run, Run cost, leaves]`. `Usage level` gets the fields `past points per
  dollar` and `when steps were held`.

## Alternatives considered

- **Hold at a fixed percent** — it holds small steps that fit and lets a large one start that does not.
- **Fixed points per dollar** — the plan of the account may differ or change; the constants serve as defaults.
- **Keep the order strictly** — a large held step would leave room unused until the reset.
- **Count only the rest of a live run's cost** — nw has no cost of a live run, and counting it in full errs
  toward holding.

## Acceptance criteria

- [ ] A finished local run and a finished remote run (both collect paths) each add one line to the server's
      `usage-runs.jsonl`; a second collect adds none, and a run without cost, interrupted or cut by a usage
      limit adds none.
- [ ] A persona's estimate is the 80th percentile of its lines from 10 values on, and the default under 10.
- [ ] The rate is the default until enough windows have ended, then their 80th percentile, kept between half
      and twice the default.
- [ ] A step starts when level plus live, admitted and new expected use is at most 99 in both windows, and is
      held otherwise; the part of a run's expected use after a window's reset does not count.
- [ ] In one tick an earlier step is asked first (earlier means higher priority, or older at the same
      priority), a later smaller step that fits starts when an earlier one is held, and the admitted ones count
      against the later ones.
- [ ] A review fan-out is trimmed to the reviewers that fit; the held ones run later without a retry charged,
      also after a restart, and the note names the usage limit.
- [ ] The spec review of the tick is held by the same rule, and so is the park judge.
- [ ] Nothing is held by the forecast with overage allowed, with `agentic.usage_hold: false`, or for a backend
      without a level; the key defaults to on and a non-boolean value is rejected.
- [ ] With only the weekly window holding, nothing live and a report over 60 minutes old, exactly one step
      starts.
- [ ] A held campaign shows `held_by: usage_forecast`, records a `usage_limit` wait of its backend and is not
      reported as stuck.
- [ ] The timeline has one `usage` / `held` period per stretch of holding on a backend and window, and it
      carries the cost of the `usage_limit` waits inside it.
- [ ] `nw queue list`, its JSON and the status strip's lines say how many steps are held and that more slots
      would not start them sooner; without a held step they say nothing of it, also after a runner stopped
      while holding (`HOLDS_FRESH_S` after its last tick).

## Test plan

- **Automated tests:**
  - `tests/test_usage_forecast.py` (new, `pytestmark = pytest.mark.fast`): the run lines and their exclusions
    from `runner.collect`, `remote_personas._finish` with a hand-built `done` frame and `_applied` on a written
    run folder (the module imports none of `remote_loopback`, `remote_support` or `remote_workers_golden`);
    estimates and defaults; rate observations; the fit with near resets and expired windows; `Gate` order, the
    later smaller step, the fan-out trim, the spec review, the judge step; the off cases and the config check;
    the probe; `held_by`, the wait record and the held periods; the view and `nw queue list` text; one tick
    with a fake runner for the held note and the adopted fan-out; one tick with two active campaigns and room
    for one step: the higher-priority one starts, and at equal priority the older one; a stale open period: the
    advice goes away after a stopped runner, and the next `flush` ends it at `seen_at` and opens a new one.
  - `tests/test_usage_levels.py`: `first_percent`, and `holds` and `rates` surviving a new report.
  - `tests/test_system_timeline.py`: the `held` records, their end after a stopped runner and their cost.
  - `tests/test_order_late.py`: a current held period counts as a `usage_limit` wait in force, a stale one not.
  - `tests/test_system_map.py`: the new record in the map's lists.
- `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** with a script, run the estimate over this install's `run.json` files of the last
  week and compare the 80th percentile costs with those in Context; note it under `### Test record`.
  `python3 tools/system_map.py` exits 0.
- **Regression guard:** `tests/test_usage_limits.py`, `tests/test_usage_limit_waits.py` and
  `tests/test_campaign_limit.py` pass. An existing test that starts runs has no level record, so nothing in it
  is held. The project's gates pass.

## Rollout / migration

No data moves. The hold starts working once a Claude run has reported a level; estimates use the defaults
until 10 runs of a persona are recorded. `agentic.usage_hold: false` turns it off.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
