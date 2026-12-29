---
id: SPEC-0893
title: "See a usage limit coming and plan the work around it"
short_title: "Usage limit forecast"
status: proposed
owner: user
created: 2026-12-29
source_idea: IDEA-2182
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [queue, observability, dashboard]
depends_on: [SPEC-0880, SPEC-0870, SPEC-0875]
---

## Context

nw learns of a Claude usage limit only when a run fails on it. It then records the period (SPEC-0867) and pauses
(SPEC-0756). The run that hit the limit is cut half way.

Claude's stream already says how close the limit is. A `rate_limit_event` line carries
`rate_limit_info.unifiedWindows.five_hour` and `.seven_day`, each with `utilization` (0 to 1), `resetsAt` (epoch
seconds) and `status`, and at the top `status` (`allowed`, `allowed_warning`, `rejected`), `isUsingOverage`,
`overageStatus` and `written_at`. nw keeps these lines in each run's `stream.jsonl` and reads none of them.

Measured on the run folders of this install (2026-12-21 to 12-29, 4,775 runs with such lines):

- One dollar of recorded run cost went with 0.85 to 1.23 points (percent) of the 5-hour limit, over the last 16
  windows. Other work in the same account is counted in.
- Cost at the 80th percentile: implementer $1.42, spec writer and conflict resolver $0.69, spec reviewer $0.61,
  diff reviewers up to $0.64, triagers up to $0.21. Duration at the 80th percentile: implementer 16 minutes,
  conflict resolver 14, all others 3 or less.
- 33 runs saw `rejected`. All of them started at a level of 90 percent or more.

## Goals / Non-goals

**Goals**
- The latest level of each limit is kept, with no model call or request made for it.
- A person sees the level, the reset time and when the limit will be reached at the present pace.
- Near a limit, only runs expected to end under it are started.
- nw says when more slots would not get more done.

**Non-goals**
- Stopping or changing a run that is already started.
- Recommending slot counts with an action to apply (IDEA-2154).
- Moving work to another provider (IDEA-2183).
- Holding conductor alerts or running conductor steps without a model (IDEA-2188, IDEA-2190).
- A System page for the timeline (IDEA-2226).
- Holding tests or gates. They use no model and go on.

## Decision

nw reads the level lines from the run streams it already has and keeps the latest level per backend and window.
It shows the level in `nw queue list` and in the dashboard's status strip, and writes it to the system timeline.
It estimates each kind of run from its own past runs. Before a Claude run starts, the queue adds the expected
use of the running runs and of the new one to the level. The run starts only when the sum stays at or under 99
percent of each window. Held runs start after the reset. The hold is on by default.

```nw-picture
part: Queue
pictures:
  - type: design change
    title: nw holds Claude runs that are not expected to fit under the limit
    inside: system
    parts:
      - {name: Agent runs, mark: changed, says: Hand over each level a run reports, file: runner.py}
      - {name: Usage levels, mark: new, says: Keeps levels and estimates what fits, file: usage_levels.py}
      - {name: Queue, mark: changed, says: Holds Claude runs that would not fit, file: persona_gate.py}
      - {name: System timeline, mark: changed, says: Shows levels and held periods}
      - {name: Dashboard, mark: changed, says: Shows the level in the status strip}
      - {name: Command line and terminal app, mark: changed, says: Lists the level with the queue}
    links:
      - [Agent runs, Usage levels, hands reports]
      - [Queue, Usage levels, asks what fits]
      - [System timeline, Usage levels, reads]
      - [Dashboard, Usage levels, reads]
      - [Command line and terminal app, Queue, asks]
  - type: order of events
    title: A Claude run that would pass the limit waits for the reset
    actors: [Agent run, Queue, Usage levels]
    steps:
      - {from: Agent run, to: Usage levels, says: reports the level and reset time, mark: new}
      - {from: Queue, to: Usage levels, says: asks whether the next run fits, mark: new}
      - {at: Queue, says: "if it would pass 99 percent, holds the run", mark: new}
      - {at: Queue, says: tests on the server go on}
      - {at: Queue, says: "after the reset, starts the held run", mark: new}
```

## Design

### Levels (`agentic/usage_levels.py`, new)

Two files in `<agentic>/`, written under `usage-levels.lock`:

- `usage-levels.json` (`nw.usage.v1`): per `backend:window` (`five_hour`, `seven_day`) the `percent`
  (`utilization` × 100), `reset_at`, `status`, `reported_at`, `overage`, the `(time, percent)` points of the
  last 24 hours and the window's first report time; the read offset of each followed stream; the last 200
  periods in which the hold below held something.
- `usage-runs.jsonl`: one line per finished persona run whose stream carried a level: run folder, persona,
  backend, `cost_usd`, `duration_s`, finish time, both windows' reset times and last percents, and whether it
  was cut or interrupted. Lines older than 14 days are dropped.

Rules for a report:

- Only `rate_limit_event` lines are read. `unifiedWindows` is used; without it, the top-level `utilization` and
  `rateLimitType`. A `rejected` window counts as 100.
- The report with the newest `written_at` (else the file's mtime) wins, so a stream read late never replaces a
  newer level. A window whose `reset_at` has passed is not shown and holds nothing.
- A bad or unknown line is skipped. Reading never fails a run or a tick; a failure is journalled.
- All runs of a backend are taken to use one account, as the credentials nw sends to workers do.

Feeding:

- `note_run(cfg, run_dir, persona)` is called where `runner.py` turns a finished stream run into its result. So
  every run nw starts and reads is covered, the ordering scout's and suggestion runs included (their level
  counts; only persona runs add a line to `usage-runs.jsonl`).
- `follow(cfg, run_dirs)` is called by the tick before the dispatch gate, with the live persona runs. It reads
  only the bytes after the stored offset, and only complete lines. A remote run is read from the `stream.jsonl`
  in its local run folder.

### What a kind of run uses

The kind is the persona. From the last 14 days of `usage-runs.jsonl`, without cut and interrupted runs:
`cost80` and `dur80`, the 80th percentiles of cost and duration. With fewer than 10 runs of a persona:
`implementer` and `conflict_resolver` $1.40 and 16 minutes, every other persona $0.70 and 3 minutes.

`rate` is points of a window per dollar. For each of the last 5 five-hour windows that reached 20 percent:
5-hour, the highest percent ÷ the cost of the runs that finished in it; weekly, the rise of the weekly percent
in it ÷ the same cost. `rate` is the median, kept within 0.5 to 3.0 (5-hour) and 0.03 to 0.3 (weekly). Without
such a window: 1.0 and 0.09.

### Does a run fit

For each window of the run's backend, for a run `r`:

- `left(r)` = 1 for a new run, else `max(0.25, 1 - elapsed / dur80)`;
- `before_reset(r)` = `min(1, (reset_at - now) / max(60 s, dur80 × left))`;
- `part(r)` = `cost80 × rate × left × before_reset`.

The new run fits when `percent + Σ part(live runs) + part(new run) <= 99` in every window with a level. Use after
the reset belongs to the next window, so a run near a reset can start.

The numbers come from a backtest on the runs in Context (rate 1.05 for all, percentiles over the whole sample,
no 0.25 floor, so it is in-sample and approximate):

| estimate | ceiling | cut runs held, of 33 | other runs held |
|---|---|---|---|
| median | 98 | 29 | 43 |
| 80th percentile | 97 | 31 | 107 |
| 80th percentile | 98 | 31 | 77 |
| 80th percentile | 99 | 31 | 48 |

### The hold (`agentic/persona_gate.py`, `queue.py`)

- `Gate.admit` and `Gate.usage_holds` (the spec review) ask after their present checks, for a step whose backend
  (`backend_preflight.spawn_backend`) has a level. Each step admitted in a tick adds its `part` to the next
  question.
- Campaigns are asked in queue order. One that does not fit is held; a later, smaller one that fits still
  starts. A review fan-out is trimmed to the members that fit, the rest in `step.held`.
- The hold is `held_by: usage_forecast`. Its wait is `usage_limit` with the backend as detail, and the item's
  label reads `held: near the 5-hour limit, resets 2:20 am` (or `weekly limit`).
- No hold while the newest report says `isUsingOverage: true` or an `overageStatus` starting with `allowed`.
- Weekly only: a weekly reset can be days away. When only the weekly window holds, no persona run is live and
  its report is older than 60 minutes, the first held step of the tick starts and brings a new level.
- The setting `agentic.usage_hold` (default `true`, in `config.DEFAULTS`) turns the hold off; levels are still
  kept and shown.
- A limit that is reached all the same is handled as today (SPEC-0756, SPEC-0867).

### Showing it

`usage_levels.view(cfg, now, held)` builds the data and the words once, in the configured time zone:

- level: `Claude 35 percent of the 5-hour limit, resets 2:20 am`; `Claude 40 percent of the weekly limit, resets
  Jan 3, 9:00 pm`. A report older than 60 minutes adds `, as of 1:05 am`.
- pace: the rise over the last 30 minutes (5-hour, points spanning at least 10 minutes) or the last 24 hours
  (weekly, at least 2 hours), of one window only. `At this pace reached at 1:10 am` or `At this pace not reached
  before the reset`. With too few points or no rise, no pace line.
- advice, when the reach time is at least 10 minutes before the reset: `More slots would not get more done: at
  this pace the 5-hour limit is reached before it resets.` While the hold holds steps: `N steps wait for the
  reset at 2:20 am; more slots would not start them sooner.`

`nw queue list` (and `status`) prints these lines under the table. Its `nw.queue.v1` payload gets `usage`: a
list, 5-hour before weekly, of `{backend, window, percent, reset_at, reported_at, reached_at, text, pace,
advice}` (null where unknown). A backend with no report has no entry and no line.

The dashboard snapshot gets a top-level section `usage` (in `TOP_KEYS`, failing alone) with the same entries.
`static/home.js` adds one fact to the existing status strip, `Claude 35% of 5-hour, resets 2:20 am · week 40%`,
which opens the strip's usual panel with the full lines. Without a level there is no fact. No area is added or
moved.

### Timeline (`agentic/system_timeline.py`)

`sync` also reads `usage-levels.json`. Records get one new field, `level` (whole percent, else null), and the
source `usage_levels`:

| `kind` | `what` | record |
|---|---|---|
| `usage` | `level` | one per backend, window and reset time; `why` is `5-hour limit` or `weekly limit`; written again when the whole percent changes; ends at the reset. It explains no wait. |
| `backend` | `held` | the time the hold held at least one step; `why` is `near the 5-hour limit` or `near the weekly limit`. It explains `usage_limit` waits of that backend, as a `limited` period does. |

`nw system timeline` prints both.

### Other backends

A level is shown only for a backend that reported one. Today nw reads a level from Claude's stream only; the
Cursor and Pi wrappers read none, so their runs are never held by this rule and no level is shown for them.

### Map changes

- `Usage levels` (new, `in: Queue`): Keeps how much of each usage limit is used. Owns
  `src/nightwright/agentic/usage_levels.py`.
- `Queue` uses `Usage levels`: asks what fits. `Agent runs` uses it: hands reports. `System timeline` and
  `Dashboard` use it: reads.
- `_records.yaml`: new record `Usage level` (where: usage levels files; fields: backend and limit, percent used
  and reset time, what each run cost and took), with the link `[Usage level, System period, is shown as]`.

## Alternatives considered

- **Ask the account for the level** — a call of its own, which the idea rules out.
- **A fixed percent above which nothing starts** — holds short runs that would fit and lets several long runs
  start together just under it.
- **Estimate a run from the rise of the level during it** — with several runs live, each rise includes the
  others, so the sum counts them several times. Cost is per run.
- **Hold everything behind the first run that does not fit** — keeps strict order but wastes room that short
  runs can use before a reset at most 5 hours away.

## Acceptance criteria

- [ ] From a stream with recorded `rate_limit_event` lines, nw keeps the latest percent and reset time of both
      windows; an older report does not replace a newer one, a bad line is skipped, and no subprocess or request
      is made.
- [ ] A live run's level is kept at the next tick, and a finished run's when its result is read; a second read
      takes only the new bytes.
- [ ] `nw queue list` prints the level lines and `--json` carries `usage`; a report older than 60 minutes says
      `as of`; a backend without a report, and a window past its reset, show nothing.
- [ ] The dashboard's status strip shows the fact from the `usage` section, and none without a level.
- [ ] The estimate per persona uses its recorded runs, and the stated defaults under 10 runs; the rate follows
      the stated rule and bounds.
- [ ] A pace line gives the time the limit is reached, or says it is not reached before the reset, and is absent
      with too few points.
- [ ] A Claude step that would pass 99 percent in either window is held with `held_by: usage_forecast`, counting
      live runs and steps admitted in the same tick; a smaller later step that fits starts; a fan-out is trimmed.
- [ ] The held step starts after the reset. A run expected to use little before a near reset starts.
- [ ] Gates and tests, and Cursor and Pi steps, are not held by this rule. With overage allowed or
      `agentic.usage_hold: false` nothing is held.
- [ ] With only the weekly window holding, no live run and a report older than 60 minutes, exactly one step
      starts.
- [ ] A held step's wait counts as `usage_limit`, and the timeline shows the levels and the held period.
- [ ] The advice line appears when the limit will be reached before the reset, or steps are held, and not
      otherwise.
- [ ] (post-merge) The running queue carries a Claude level once a run has reported one.
      Check: command `nw queue list --json` expects value `usage.0.backend` equals `claude`.

## Test plan

- **Automated tests:**
  - `tests/test_usage_levels.py` (new, `pytestmark = pytest.mark.fast`): a fixture of real event lines with
    session and uuid removed; parsing, newest-wins, offsets, expiry; `subprocess` patched to fail; estimates,
    defaults and rate bounds; fit arithmetic near a reset; `Gate` holds, order, fan-out trim, overage, setting,
    backend and weekly probe; the hold lifting after the reset; view texts, pace and advice; the
    `nw queue list` lines and JSON; a tick that records a `usage_limit` wait for a held step; the `runner.py`
    and tick feeding.
  - `tests/test_system_timeline.py`: the `usage` and `held` records, the `level` field, waits explained by
    `held` and not by `usage`.
  - `tests/test_dashboard_home_data.py`: the `usage` snapshot section, its absence and its failing alone.
  - `tests/test_dashboard_assets.py`: the status strip in `home.js` builds the usage fact from that section.
- `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** read one real `stream.jsonl` of this install with the parser and compare the two
  percents and reset times with the file's last event; note it under `### Test record`. `python3
  tools/system_map.py` exits 0.
- **Regression guard:** `tests/test_usage_limits.py` and `tests/test_usage_limit_waits.py` pass unchanged; with
  no level recorded the gate admits as before. The project's gates pass.

## Rollout / migration

No data moves. Levels start with the first run the new code reads; until then nothing is shown or held.
Estimates use the defaults until a persona has 10 recorded runs. `agentic.usage_hold: false` returns the
dispatch behavior to today's.

## Split remainders

- Read the usage level Cursor and Pi report — Find out whether Cursor and Pi runs carry a level or reset time of
  their limits and, where they do, record, show and use it as for Claude; only what they report.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
