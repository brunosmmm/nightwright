---
id: SPEC-0740
title: "Record forecasts, explain changes, check accuracy and serve both in the web API"
short_title: "Forecast records and accuracy"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling, dashboard]
depends_on: [SPEC-0671]
source_idea: IDEA-1794
parent: SPEC-0651
---

## Context

This is the second part of the forecast work of the scheduling epic
[SPEC-0651](./0651-nw-scheduling.md), which asks that past forecasts can be compared with what
happened. [SPEC-0671](./0671-forecast-when-each-queued-and-running-campaign.md) computes a landing
range when `nw queue forecast` or `nw queue roadmap` asks for it (`forecast.build`,
`agentic/forecast.py`). Nothing keeps it, so nobody can see that a forecast moved, why it moved, or
how far off it was. The dashboard documents have no forecast.

A computation on the real data takes about 7 s with a warm samples cache, so neither the tick's main
thread nor a dashboard build can run it inline.

## Goals / Non-goals

**Goals**
- The runner records each campaign's forecast in its ledger when it is first queued, when it starts
  and each time it changes.
- A recorded change says why. Normal progress is not a change.
- `nw queue forecast --accuracy` says how the start forecasts compare with the real landing times.
- The dashboard snapshot and the roadmap document carry forecast and accuracy.

**Non-goals**
- Drawing the forecast on the dashboard pages (IDEA-1795).
- Changing how a forecast is computed (SPEC-0671, sections 1 to 3).
- Changing what the runner starts, holds or orders, and raising events or alerts on a forecast.
- Recording from a one-shot tick or from any CLI command.
- Forecasts for campaigns that closed before this spec, and configuration of the constants.

## Decision

The runner computes the forecast on a background thread. A new module `agentic/forecast_log.py`
writes a `forecast` ledger event when a campaign is first queued, when it starts and when its
forecast differs from the last recorded one by more than a tolerance, with named reasons. It also
writes the latest result to a small file that the dashboard documents read. Accuracy compares each
delivered campaign's start record with its landing time, from rows kept in the samples cache.

## Design

### 1. When the runner computes

`queue._tick` calls the recorder next to `_record_waits`, only for the runner loop
(`pool.runner_since` is set) and not when stopping. The recorder lives on the `StepPool`.

- It first writes the result of a finished computation (sections 2 to 4).
- It then starts a new one on its own daemon thread, not a step pool worker, when none is in flight
  and either `INTERVAL_S = 300` seconds passed since the last start, or the set of
  `(campaign, state)` of the non-terminal campaigns differs from that of the last start and
  `MIN_GAP_S = 60` seconds passed. A new runner computes on its first tick.
- The thread is not part of `pool.ids()` or `wait_all`, so it delays no tick, restart or shutdown.
  A result that is lost that way is computed again.
- An exception in the thread or in the writing is journaled `forecast_record_failed` and never
  reaches the tick.

`forecast.build(cfg, now, facts=True)` adds to each campaign's forecast the `facts` it rested on:
`{state, stage, visits: {stage: n}, waits_for: {campaign: high or null}, ahead: [campaign], slots,
main_red, history}`. `ahead` lists the `WAITING` and `QUEUED` campaigns before this one in
`queue.slot_order` (empty for a running campaign); `history` is the newest `finished_at` of its
samples.

### 2. The ledger event

`schemas.EVENT_KEYS` gains `"forecast": ("moment", "low", "high", "no_time", "reasons", "facts")`,
with `by: "tick"`. `moment` is:

- `queued`: the first record of a campaign that is `QUEUED`;
- `start`: the first record of a campaign that has no `start` record, whose state is neither
  `QUEUED` nor `PARKED`, and which left the queue at most `STALE_S` (900 s) before the computation.
  It left the queue at the `ts` of its first `transition` from `QUEUED` or `PARKED` to a state other
  than these two, when its ledger has a `transition` from `QUEUED`; else at the `ts` of its first
  ledger event. A `start` record is written whatever the tolerance says;
- `seen`: the first record of a campaign that gets neither `queued` nor `start`, such as one already
  under way at rollout. Accuracy never uses it;
- `change`: any later forecast that differs (section 3).

A campaign gets at most one `queued`, one `start` and one `seen` record. The reference for every comparison is
the last `forecast` entry in the ledger, so a restarted runner writes no duplicate. An entry is
appended under the campaign's item lock, and only when the campaign's state still is `facts.state`
and is not terminal. A forecast with reason `runner_not_running` is never recorded.

**Not activity.** A `forecast` entry does not move the watchdog's newest activity (`events._fold`
skips it as it skips `wait`), projects to no queue event (`events._project_ledger_event` returns
None), and does not take one of the `recent_events` of the queue status payload. `forecast` joins
`journey.QUIET_EVENT_TYPES`, so it takes none of a row's `recent_lines`. It does not write
`state.json`, so `updated_at` stays. `nw campaign story` shows it as a quiet line with its reasons.

### 3. What is a change, and why

A new forecast differs from the recorded one when:

- one has a time and the other has none; or
- both have none and `no_time.reason` differs; or
- both have a time and the midpoint of `low` and `high` moved by more than
  `max(TOL_S = 900, (recorded high - recorded low) / 4)` seconds.

A range that only narrows or widens around the same midpoint, and a move to the next stage on time,
are therefore no change. `reasons` is a list of `{code, text}`, empty for `queued`, `start` and
`seen`.

- A time disappears: `estimate_lost`, the text naming the new no-time reason.
- A time appears: `estimate_appeared`, the text naming the reason that ended.
- No time, other reason: `no_time_changed`, the text naming both.
- A time moved: every code that applies, in this order, comparing the recorded `facts` with the new:
  - `sent_back` (a stage visited before has a higher visit count; the text names the stage),
  - `waiting` (now `WAITING`) or `resumed` (was `WAITING` or `PARKED`, now neither),
  - `main_red` or `main_green` (the flag flipped),
  - `blockers_changed` (other campaigns in `waits_for`),
  - `blocker_moved` (the same blockers, one's `high` moved by more than `TOL_S`; the text names it),
  - `queue_order` (`ahead` differs),
  - `slots_changed`,
- and when none of those applies: `ran_longer` or `ran_faster` by the direction of the midpoint,
  followed by `new_history` when `history` differs.

### 4. The latest file

After writing the events, the recorder writes `<data_dir>/forecast/latest.json`
(`nw.forecast.latest.v1`, atomically): `{generated_at, campaigns: {campaign: {low, high, no_time,
main_red, samples, changed: {at, reasons} or null}}, accuracy: {summary, projects}}`. `changed` is
the last `change` record. `accuracy` is section 5 without the rows.

`forecast_log.latest(cfg, now)` reads it for the web documents. It returns `stale: true` and no
campaigns when the file is older than `STALE_S = 900` seconds. A missing or unreadable file gives
`generated_at: null`, `stale: true`, no campaigns and `accuracy: null`.

### 5. Accuracy

The samples cache becomes `nw.forecast.samples.v2` (an older one is rebuilt once) and gains
`accuracy: {campaign: row or null}`, filled by `load_samples` in the same ledger read and kept under
the same rules. A row exists for a `MERGED` or `HANDED_OFF` campaign whose `kind` is in
`forecast.SPEC_KINDS` (absent, `implement`, `spec`, `idea`) or `redmain.RED_KINDS` (`fixforward`,
`revert`) and that has a `start` record:
`{project, finished_at, recorded_at, low, high, no_time}`, where `finished_at` is the landing time
and `no_time` the reason code. `load_samples` also reads the ledger of a `RED_KINDS` campaign for
its accuracy row; its sample stays null.

The summary covers the newest `WINDOW = 30` rows of each project, and `summary` all of those
together: `{compared, within, early, late, median_error_s, median_abs_error_s, no_estimate}`. A row
without a time counts only in `no_estimate`. `within` is `low <= finished_at <= high`, `early` landed
before `low`, `late` after `high`; the error is `finished_at - midpoint`, positive when it landed
later. The medians are null when `compared` is 0. Parked campaigns are counted like any other.

`nw queue forecast --accuracy [--project P] [--json]` computes this from the cache, filling it for
closed campaigns it lacks, without a simulation and without writing a ledger. The text is one line
for all projects, one per project, then one per compared campaign, newest first (campaign, recorded
range, landing time, `within`, `early` or `late`). With no rows it says
`no delivered campaign has a start forecast yet`. The JSON is `nw.forecast.accuracy.v1`:
`{project, generated_at, summary, projects: {name: summary}, campaigns: [row + campaign]}`. An
unknown project exits non-zero, as without `--accuracy`.

### 6. CLI and web documents

- `nw queue forecast` (computed on demand, as before) adds the last `change` record to a line,
  `changed HH:MM: <reason texts>`, and to each JSON row as `changed: {at, reasons}` or null.
- `/api/snapshot` (`dashboard/snapshot.py`): every campaign row of `active`, `needs_you`,
  `conductor_handling`, `waiting`, `backlog` and `delivered` gains `forecast`, the campaign's entry
  of `latest` or null. A top-level `forecast: {generated_at, stale, accuracy}` is added.
- The roadmap document (`roadmap_view.build`, so `/api/roadmap` and `nw queue roadmap --json`): each
  row with a live campaign, nested rows included, gains `forecast` (the entry or null), and the
  document gains the same top-level `forecast`. The roadmap's text output is unchanged.
- Both documents only read `latest.json`; a build computes no forecast and writes nothing. The
  file's stat joins `snapshot.watermark`, so both caches rebuild when it changes. The changes are
  additive; both schema names stay.

## Alternatives considered

- **Compute in the tick's main thread** — adds seconds to ticks that start and finish work.
- **Compute in each dashboard build** — slow, and the page could show another range than the record.
- **A change when either end moves at all** — every computation of a running campaign would record.
- **A separate forecast history file** — the epic requires evidence from the ledger.
- **Accuracy against the first `queued` record** — it mostly measures queueing that priorities and
  new work change later; the idea asks for the start record.

## Acceptance criteria

- [x] The runner loop records `queued` for a queued campaign and `start` once it has left the queue,
      each at most once, also across a runner restart; a one-shot tick records nothing.
- [x] A campaign first seen more than 900 s after it left the queue gets `seen`, never `start`, and
      has no accuracy row; one parked while queued gets `start` only when it later starts.
- [x] A computation starts on the conditions of section 1 only, one at a time, and a slow or raising
      computation neither delays nor fails a tick.
- [x] A `forecast` entry changes no watchdog silence age, produces no queue event, is not among the
      status payload's `recent_events`, is not among `recent_lines` and leaves `state.json`
      unchanged.
- [x] A midpoint move within the tolerance records nothing, also across a stage change; a larger one
      records `change` with the reason codes of section 3.
- [x] A time that disappears or appears, and a changed no-time reason, record `change` with
      `estimate_lost`, `estimate_appeared` or `no_time_changed`.
- [x] Nothing is recorded for a campaign whose state moved since the computation, for a closed one,
      or for `runner_not_running`.
- [x] `nw queue forecast --accuracy` prints the figures of section 5 in text and JSON, says so when
      there is nothing to compare, and writes no ledger event.
- [x] The accuracy rows come from the samples cache: a second run reads no closed campaign's ledger,
      and a `v1` cache is rebuilt.
- [x] `nw queue forecast` shows the last change and its reasons.
- [x] `/api/snapshot` and the roadmap document carry the keys of section 6 from `latest.json`, with
      `stale` and null forecasts when it is old, missing or unreadable, and their builds compute no
      forecast and write no forecast file.
- [x] (post-merge) The live runner records forecasts. Check: after the runner restarted on the merged
      code, `ledger.jsonl` of a live campaign has a `forecast` entry, `<data_dir>/forecast/latest.json`
      is younger than 15 minutes, and after one delivery `uv run nw queue forecast --accuracy` lists it.

## Test plan

- **Automated tests:**
  - `tests/test_forecast_log.py`, new, with the one module-level marker
    `pytestmark = pytest.mark.fast`:
    - moments: `queued`, `start`, a campaign never seen queued, a campaign first seen long after it
      started gets `seen` and no accuracy row, one parked while queued gets `start` only when it
      later starts (resumed from `PARKED` or through `QUEUED`), no second record after a new
      recorder, the skips (state moved, closed, `runner_not_running`);
    - tolerance: both sides of the floor and of the quarter width, narrowing, a stage change;
    - one case for each reason code of section 3, and their order when several apply;
    - a `forecast` entry against `events` (activity fold and projection), the status payload's
      `recent_events` and `recent_lines` (`journey.recent_lines`), the timeline and `state.json`;
    - `latest`: fresh, stale, missing, corrupt;
    - accuracy: within, early, late, no estimate, window, medians, per project, the `v1` rebuild, no
      second ledger read, and a row for an `implement` campaign, one without `kind`, and a
      `fixforward`;
    - both CLI forms through click's `CliRunner`, text and JSON, the empty case, the unknown project;
    - snapshot and roadmap documents with and without `latest.json`, with `forecast.build` patched
      to raise, and the watermark moving with the file.
  - `tests/test_forecast_log_integration.py`, new, with the one module-level marker
    `pytestmark = pytest.mark.integration`: drive a runner-loop pool over a simulated queue: queue,
    start, send back and park a campaign and check the records; a computation held open by an event
    does not block ticks or start a second one; a raising one is journaled; a one-shot tick records
    nothing. Waits use `tests/waits.py`.
  - `tests/test_forecast.py`, the roadmap, snapshot, events and queue status tests stay green;
    assertions that list the roadmap, snapshot or forecast keys are extended.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** on the real data directory, from the worktree, run
  `uv run nw queue forecast`, `uv run nw queue forecast --accuracy` and
  `uv run nw queue roadmap --json`. They write no ledger. Note the output and the time of the first
  run, which rebuilds the cache, under "As shipped".
- **Regression guard:** the queue's close gate (fast, tui and integration suites) and `spec_lint`.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_forecast_log.py tests/test_forecast_log_integration.py`: all pass
  (29 fast, 3 integration).
- Also passing, with the changed and neighbouring files: `test_forecast.py`, `test_roadmap_view.py`,
  `test_roadmap_map.py`, `test_dashboard_roadmap*.py`, `test_dashboard_snapshot.py`,
  `test_dashboard_server.py`, `test_agentic_events.py`, `test_events_incremental.py`,
  `test_campaign_timeline.py`, `test_agentic_dashboard_journey.py`, `test_waits*.py`,
  `test_agentic_logs.py`, `test_agentic_queue*.py` (`queue`, `cli`, `visibility`),
  `test_docs_product_reference.py`, the guard tests.
- `python3 tools/test_tiers.py --check` exits 0.
- The affected-test selection and the full suites were left to gating.
- Manual, on the real data directory: `nw queue forecast` took 8.0 s on its first run (cache rebuilt
  as `v2`) and printed 27 lines; `nw queue forecast --accuracy` took 0.9 s and printed
  `no delivered campaign has a start forecast yet`; `nw queue roadmap --json` took 4.4 s, had
  `forecast` on 15 live rows and top-level `{generated_at: null, stale: true, accuracy: null}`
  (no runner on this code has written `latest.json` yet).

### Test record (2026-12-27, after the first gate)

- The gate failed on `test_dashboard_home_data.py`: the new top-level `forecast` key was missing from
  `snapshot.TOP_KEYS`. It is added.
- `uv run pytest -q tests/test_dashboard_*.py tests/test_agentic_dashboard*.py tests/test_forecast*.py`:
  1233 passed, 3 skipped.
- The other test files that use the changed code (48, without `perf` and `remote`): 1668 passed,
  2 failed. `test_runner_selfheal.py` counted every ledger entry of a parked campaign across a later
  runner, which may now record a forecast; it counts the other entries. The re-exec drain test of
  `test_agentic_nonblocking.py` failed once at `-n 16` and passed six times after that.
- `python3 tools/test_tiers.py --check` exits 0. The affected-test selection was left to gating.

### As shipped (2026-12-27)

- The `start` rule, the `seen` moment, `recent_lines`, `latest.json`'s keys and the accuracy kinds
  are as in Design.
- `forecast.load_accuracy` returns the rows beside `load_samples`; both go through one cache fill.
  The `start` record is read with a second, type-filtered ledger read of each uncached closed
  campaign, because the kept evidence of `waits._read` drops the forecast fields.
- The summary and the JSON `campaigns` list of `--accuracy` cover the same rows, the newest 30 of
  each project.
- `resumed` follows the text of section 3; from `PARKED` it cannot occur, since leaving `PARKED`
  records `estimate_appeared`. `waiting` is named whenever a moved campaign is `WAITING`.
- The roadmap's rev is a hash of the body, so `dashboard/roadmap.py` hashes it without
  `forecast.generated_at`.
- Two existing assertions gained the new keys (`test_dashboard_snapshot.py` watermark,
  `test_waits.py` delivered row), and `test_forecast.py` the `changed` row key.

## Rollout / migration

No data migration. Records start when the runner restarts on the merged code. The samples cache is
rebuilt once. Campaigns already under way for more than 900 s get `seen`, so accuracy has no row
for them. `latest.json` and the cache may be deleted at any time.

## Split remainders

None.

## Post-merge checks

- AC12 — passed 2026-12-27 — IDEA-1794-20261227-9821 — after the runner restarted on the merged code, `ledger.jsonl` of a live campaign has a `forecast` entry, `<data_dir>/forecast/latest.json` is younger than 15 minutes, and after one delivery `uv run nw queue forecast --accuracy` lists it. — evidence: 2026-12-27 04:36: IDEA-1809-20261227-709d has forecast events, forecast/latest.json is written, and --accuracy lists it: forecast 04:30 to 04:55, landed 04:35, within

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
