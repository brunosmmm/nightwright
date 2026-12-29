---
id: SPEC-0893
title: "Show how close Claude's usage limits are and when they will be reached"
short_title: "Usage limit level"
status: accepted
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2182
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [queue, observability, dashboard]
depends_on: [SPEC-0880, SPEC-0870, SPEC-0875]
---

## Context

nw learns of a Claude usage limit only when a run fails on it. It then records the period (SPEC-0867) and pauses
(SPEC-0756).

Claude's stream already says how close the limit is. A `rate_limit_event` line carries
`rate_limit_info.unifiedWindows.five_hour` and `.seven_day`, each with `utilization` (0 to 1), `resetsAt` (epoch
seconds) and `status`, and at the top `status` (`allowed`, `allowed_warning`, `rejected`), `isUsingOverage`,
`overageStatus` and `written_at`. nw keeps these lines in each run's `stream.jsonl` and reads none of them.

This is the first of two parts of IDEA-2182: see the limit coming. The second, planning the work around it,
builds on the levels kept here and is listed under Split remainders.

## Goals / Non-goals

**Goals**
- The latest level of each Claude limit is kept, with no model call or request made for it.
- A person sees the level, the reset time and when the limit will be reached at the present pace.
- nw says when more slots would not get more done, because the limit is reached before it resets.

**Non-goals**
- Holding, delaying, stopping or changing any run. This spec only reads and shows.
- Holding runs that are not a campaign step (the ordering scout, work suggestions, post-merge check agents, a
  spec review started by hand). The idea plans runs by queue order, which these do not have.
- Recommending slot counts with an action to apply (IDEA-2154).
- Moving work to another provider (IDEA-2183).
- Holding conductor alerts or running conductor steps without a model (IDEA-2188, IDEA-2190).
- A System page for the timeline (IDEA-2226).

## Decision

nw reads the level lines from the Claude run streams it already has and keeps the latest level per backend and
window. It shows the level, the pace and, where it applies, that the limit will be reached before it resets, in
`nw queue list` and in the dashboard's status strip, and writes the level to the system timeline. No run is held.

```nw-picture
part: Queue
pictures:
  - type: design change
    title: nw shows how close Claude's usage limit is and when it resets
    inside: system
    parts:
      - {name: Launcher, mark: changed, says: Hands over the levels of a finished run, file: runner.py}
      - {name: Remote runs, mark: changed, says: Hands over levels when a server run ends, file: remote_personas.py}
      - {name: Usage levels, mark: new, says: Keeps the levels Claude runs report, file: usage_levels.py}
      - {name: Queue, mark: changed, says: Follows live runs and lists the level, file: queue.py}
      - {name: System timeline, mark: changed, says: Shows the levels over time}
      - {name: Dashboard, mark: changed, says: Shows the level in the status strip}
      - {name: Command line and terminal app, mark: changed, says: Lists the level with the queue}
    links:
      - [Launcher, Usage levels, hands reports]
      - [Remote runs, Usage levels, hands reports]
      - [Queue, Usage levels, follows and reads]
      - [System timeline, Usage levels, reads]
      - [Dashboard, Usage levels, reads]
      - [Command line and terminal app, Queue, asks]
```

## Design

### Levels (`agentic/usage_levels.py`, new)

`<agentic>/usage-levels.json` (`nw.usage.v1`), written under `usage-levels.lock`. Per `backend:window`
(`five_hour`, `seven_day`) it holds `percent` (`utilization` × 100), `reset_at`, `status`, `reported_at`,
`overage`, the `(time, percent)` points of the last 24 hours and the time of the window's first report. It also
holds the read offset of each followed stream.

Rules for a report:

- Only `rate_limit_event` lines are read. `unifiedWindows` is used; without it, the top-level `utilization` and
  `rateLimitType`. A `rejected` window counts as 100.
- `overage` is true for `isUsingOverage: true` or an `overageStatus` starting with `allowed`.
- The report with the newest `written_at` (else the file's mtime) wins, so a stream read late or twice never
  replaces a newer level. A new `reset_at` starts a new window with new points. A window whose `reset_at` has
  passed is not shown.
- A bad or unknown line is skipped. Reading never fails a run or a tick; a failure is journalled.
- All runs of a backend are taken to use one account, as the credentials nw sends to workers do.

Feeding, by where the run is:

- **Local run, finished:** `runner.collect` calls `note_run(cfg, run_dir)` when it turns the run's files into its
  result. This covers campaign steps, the ordering scout and suggestion runs alike. On a worker the same call
  writes only the worker's own data folder, which the server does not read.
- **Local persona run, live:** the tick calls `follow(cfg, run_dirs)` with the live persona runs. It reads only
  the bytes after the stored offset, and only complete lines.
- **Remote run:** its `stream.jsonl` reaches the server only when the run ends. `remote_personas` calls
  `note_run` on the server after it has the run files, in `_finish` (after writing them) and in `_applied`.
  Until then a live remote run reports no level.

A claude call that nw makes outside these paths (the meeting import) is not read.

### Showing it

`usage_levels.view(cfg, now)` builds the data and the words once, in the configured time zone:

- level: `Claude 35 percent of the 5-hour limit, resets 2:20 am`; `Claude 40 percent of the weekly limit, resets
  Jan 3, 9:00 pm`. A report older than 60 minutes adds `, as of 1:05 am`.
- pace: the rise per time over the points of one window in the last 30 minutes (5-hour, spanning at least 10
  minutes) or the last 24 hours (weekly, at least 2 hours). The limit is reached at the newest point's time plus
  the remaining percent at that rise. `At this pace reached at 1:10 am`, or `At this pace not reached before the
  reset`. With too few points or no rise, no pace line; at 100 percent, `Limit reached`.
- advice, when the reach time is at least 10 minutes before the reset and `overage` is false: `More slots would
  not get more done: at this pace the 5-hour limit is reached before it resets.` (`weekly limit` for the other
  window.)

`nw queue list` (and `status`) prints these lines under the table. Its `nw.queue.v1` payload gets `usage`: a
list, 5-hour before weekly, of `{backend, window, percent, reset_at, reported_at, reached_at, text, pace,
advice}` (null where unknown). A backend with no report has no entry and no line.

The dashboard snapshot gets a top-level section `usage` (in `TOP_KEYS`, failing alone) with the same entries.
`snapshot.watermark()` includes `usage_levels.signature(cfg)`, which changes when the file changes, a report
becomes 60 minutes old or a reset passes. `static/home.js` adds one fact to the existing status strip,
`Claude 35% of 5-hour, resets 2:20 am · week 40%`, with one part per window that has a level and `as of 1:05 am`
for an old report. It opens the strip's usual panel with the full lines. Without a level there is no fact. No
area is added or moved.

### Timeline (`agentic/system_timeline.py`)

`sync` also reads `usage-levels.json`. Records get one new field, `level` (whole percent, else null), and the
source `usage_levels`. A record of `kind: usage`, `what: level`, stands for one backend, window and reset time;
`why` is `5-hour limit` or `weekly limit`. It is written again when the whole percent changes and ends at the
reset. It explains no wait. `nw system timeline` prints it.

### Other backends

A level is shown only for a backend that reported one. Today nw reads a level from Claude's stream only; the
Cursor and Pi wrappers read none, so no level is shown for them.

### Map changes

- `Usage levels` (new, `in: Queue`): Keeps how much of each usage limit is used. Owns
  `src/nightwright/agentic/usage_levels.py`.
- `Launcher` uses `Usage levels`: hands reports. `Remote runs` uses it: hands reports. `Queue` uses it: follows
  and reads. `System timeline` uses it: reads. `Dashboard` uses it: reads.
- `_records.yaml`: new record `Usage level` (where: usage levels file; fields: backend and limit, percent used
  and reset time), with the link `[Usage level, System period, is shown as]`.

## Alternatives considered

- **Ask the account for the level** — a call of its own, which the idea rules out.
- **Keep the level only in the system timeline** — the pace needs the recent points and the followed streams need
  offsets, which the timeline's records do not hold.
- **Call `note_run` in `runner.py` only** — a remote run's collect on the server never passes there.

## Acceptance criteria

- [ ] From a stream with recorded `rate_limit_event` lines, nw keeps the latest percent and reset time of both
      windows; an older report does not replace a newer one, a bad line is skipped, and no subprocess or request
      is made.
- [ ] A live local persona run's level is kept at the next tick, and a finished local run's when it is collected;
      a second follow takes only the new bytes.
- [ ] A finished run on a remote worker records its level on the server, both when the `done` frame is taken and
      when an already applied run is collected from its files.
- [ ] `nw queue list` prints the level lines and `--json` carries `usage`; a report older than 60 minutes says
      `as of`; a backend without a report, and a window past its reset, show nothing.
- [ ] The dashboard's status strip shows the fact from the `usage` section, and none without a level; the
      snapshot changes when the levels file changes, a report grows old or a reset passes.
- [ ] A pace line gives the time the limit is reached, or says it is not reached before the reset, and is absent
      with too few points.
- [ ] The advice line appears when the limit will be reached at least 10 minutes before the reset, and not
      otherwise or with overage allowed.
- [ ] The timeline shows one `usage` record per backend, window and reset time with its latest percent.
- [ ] (post-merge) The running queue carries a Claude level once a run has reported one.
      Check: command `nw queue list --json` expects value `usage.0.backend` equals `claude`.

## Test plan

- **Automated tests:**
  - `tests/test_usage_levels.py` (new, `pytestmark = pytest.mark.fast`): a fixture of real event lines with
    session and uuid removed; parsing, newest-wins, offsets, new window and expiry; `subprocess` patched to
    fail; the `runner.collect` and tick feeding; a remote finish, calling `remote_personas._finish` with a
    hand-built `done` frame and `_applied` on a written run folder, both of which record the level (the module
    imports none of `remote_loopback`, `remote_support` or `remote_workers_golden`); view texts, pace and advice;
    the `nw queue list` lines and JSON.
  - `tests/test_system_timeline.py`: the `usage` records and the `level` field; they explain no wait.
  - `tests/test_dashboard_home_data.py`: the `usage` snapshot section, its absence, its failing alone and the
    watermark.
  - `tests/test_dashboard_assets.py`: the status strip in `home.js` builds the usage fact from that section.
- `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** read one real `stream.jsonl` of this install with the parser and compare the two
  percents and reset times with the file's last event; note it under `### Test record`. `python3
  tools/system_map.py` exits 0.
- **Regression guard:** `tests/test_usage_limits.py` and `tests/test_usage_limit_waits.py` pass unchanged. The
  project's gates pass.

## Rollout / migration

No data moves. Levels start with the first run the new code reads; until then nothing is shown.

## Split remainders

- Hold campaign runs that are not expected to fit under the limit — Before a campaign step starts (its persona
  runs and its spec review, in `Gate.admit` and `Gate.usage_holds` of `persona_gate.py`, which is Launcher on the
  map), add the expected use of the live runs, of the runs admitted in the same tick and of the new one to the
  level, and start it only when each window stays at or under 99 percent; use after a near reset does not count.
  Ask in queue order; a later, smaller step that fits may start; trim a review fan-out. Estimate each persona by
  the 80th percentile of its recorded cost and duration times the points of a window per dollar, from a new
  `usage-runs.jsonl` (remote runs' lines written on the server too), with defaults under 10 runs. The hold is
  `held_by: usage_forecast`, its wait `usage_limit`, with `held` periods in the timeline and the advice that more
  slots would not start the held steps sooner. No hold with overage allowed or `agentic.usage_hold: false` (on by
  default). When only the weekly window holds, nothing is live and the report is over 60 minutes old, start one
  step. Not held: the ordering scout, work suggestions, post-merge check agents, a spec review started by hand,
  tests, gates and backends without a level. Measured 2026-12-21 to 12-29 on 4,775 runs: one dollar went with
  0.85 to 1.23 points of the 5-hour limit; 80th percentile cost $1.42 implementer, $0.69 spec writer and conflict
  resolver, at most $0.64 others; an in-sample backtest of this rule held 31 of the 33 runs that hit the limit
  and 48 others. (needs: this)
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
