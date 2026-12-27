---
id: SPEC-0664
title: "See where campaign time goes: working against waiting, split by cause, per campaign and project"
short_title: "Where campaign time goes"
status: done
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling]
source_idea: IDEA-1635
parent: SPEC-0651
---

## Context

The scheduling epic [SPEC-0651](./0651-nw-scheduling.md) decides to measure first, and this spec is
that measurement. The epic's rules apply here: one set of wait causes, and times taken from recorded
events.

On 2026-12-25 campaigns stalled and nothing in nw reported it. The records of that day show:

- `IDEA-1627-20261225-1875` entered `SPEC_WRITING` at 12:47:03 and its first `run.start` is at
  13:01:18. The runner journal has `draining` at 12:39:38 and the `stop`/`start` of the restart at
  13:00:59. No record on the campaign says why it did not start.
- `IDEA-1605-20261225-74b2` entered `CLOSING` at 12:12:15. A note at 12:12:18 queues it behind a
  red-base fix, its `close_held` entry is only at 12:27:13, and the episode (29, open since
  11:28:11) cleared at 12:33:03. It was held by the red base for 20 minutes 48 seconds, of which
  `close_held` alone would show 6.

What exists today:

- `flow._timing` (`agentic/flow.py`, SPEC-0609) splits one campaign into `work_s` and `wait_s` per
  flow node, with no cause.
- `journey.waiting_for` (`agentic/journey.py`) names what a campaign waits on now
  (`dependency`, `campaign_slot`, `gate_slot`, `close_train`), with no history and nothing for a
  drain or a red base.
- The ledger records state transitions, agent runs, gates, `gate_waiting` and `close_held`. The
  runner journal records `draining`, `stop`, `start` and `admission_blocked`. `events.jsonl`
  records `red_main` and `red_main_cleared`. Why a backlog item or an idle open campaign was not
  started is mostly not recorded per campaign.

## Goals / Non-goals

**Goals**
- For every campaign and project: working time against waiting time, with waiting split by cause.
- One list of causes, in code, used by the CLI, the dashboard and the other scheduling work of
  SPEC-0651.
- A CLI command per campaign and per project over a period, with JSON.
- Additive Web API fields: the current cause and its duration, and the totals per campaign.
- A new record where a cause is not recorded today.
- Correct numbers for the two stalls of 2026-12-25, from the records that already exist.

**Non-goals**
- Drawing any of this on the home page or elsewhere in the dashboard (separate idea).
- Changing what the runner starts, holds or orders. This spec only observes.
- Forecasts and reordering (later work under SPEC-0651).
- Changing the `time` numbers of the SPEC-0609 flow overlay or what `journey.waiting_for` returns.
- Money or token figures.

## Decision

A new pure module `agentic/waits.py` defines the causes and cuts a campaign's lifetime into
non-overlapping **work** and **wait** segments, each wait with one cause. The tick records a new
ledger event `wait` when the reason a campaign is not running changes. For time that has no `wait`
event (all history before this ships, and causes already recorded elsewhere), the cause is derived
from the existing ledger, runner journal and queue events. The CLI and the dashboard snapshot both
read this one computation.

## Design

### 1. The causes

`waits.CAUSES` is an ordered mapping of id to label. It is the only list.

| id | label | meaning | `detail` values |
|---|---|---|---|
| `dependency` | dependency | `depends_on` / `after` is not satisfied | the blocking ids, sorted, comma-joined |
| `campaign_slot` | no free campaign slot | ready, but every campaign slot is taken | null |
| `gate_slot` | no free gate slot | waiting to run gates | null, `exclusive` |
| `runner_restart` | runner restart | a step is held by a drain, or the runner is between the old and new process | `draining`, `restarting` |
| `merge_held` | merge held | the finished change may not merge yet | `red_base`, `close_train` |
| `parked` | parked | `PARKED`, or a backlog item held by a person or the conductor | the park reason id |
| `other` | other | none of the above | a short stable id: `rate_limited`, `persona_cap`, `temp_pressure`, `backend_unavailable`, `between_steps`, `runner_not_running`, `not_recorded` |

`waits.KIND_CAUSE` maps each `journey.waiting_for` kind to a cause (`dependency`, `campaign_slot`,
`gate_slot` to the same id; `close_train` to `merge_held`). `detail` never holds a count, age or
other value that changes while the reason stays the same.

### 2. The `wait` ledger event

`schemas.EVENT_KEYS["wait"] = ("cause", "detail")`. `ledger_problems` rejects a `cause` that is not
in `waits.CAUSES`.

`waits.record(cfg, cid, cause, detail, runner_since=None)` appends the event only when
`(cause, detail)` differs from the last `wait` entry written after the campaign's latest
`transition`, `run.start`, `gate` and `gate_waiting` entry. The tick passes as `runner_since` the
time of the running runner's `start` journal record, and a `wait` entry older than that does not
count either (a one-shot tick passes none). `record` never raises into the tick: a failure is
journaled as `wait_record_failed`.

A recorded `wait` holds until the first of:

- the next `wait` or `transition`;
- the next start of work: a `run.start`, a gate's `started_at`, or the `since` of a live gate hold;
- the start of a `gate_waiting` cover (section 3, rule 5);
- the start of a drain's `restarting` part or of a stop interval.

At the end of each tick, every open campaign that is not `PARKED`, has no run, gate or other step
in flight, has a `wait` in force and matched no row of the table this tick records `other` /
`between_steps`. So a cause that stopped applying is replaced on the next tick, by the row that now
matches or else by `other`.

A row matches on every tick its condition holds, including a tick where the existing code at that
point writes nothing (an unchanged `queued_behind`, a repeated close hold). When several rows match
one campaign in a tick, only the first in table order is recorded.

The tick (`agentic/queue.py`) records at these points:

| where | cause / detail |
|---|---|
| a draining tick skips a step (SPEC-0229 branch) | `runner_restart` / `draining` |
| a `QUEUED` item with unmet dependencies | `dependency` / ids |
| a ready `QUEUED` item not admitted because admission is paused for temp pressure (SPEC-0253) | `other` / `temp_pressure` |
| a ready `QUEUED` item not admitted for lack of a slot | `campaign_slot` |
| a `QUEUED` item under a hold (SPEC-0631) or with a park requested | `parked` |
| `_apply_close_held` | `merge_held` / `red_base` |
| a close-train member queued behind another close | `merge_held` / `red_base` while the hold applies to it, else `close_train` |
| a re-gate deferred for an exclusive re-gate | `gate_slot` / `exclusive` |
| a rate-limit back-off or persona cap that leaves the campaign with no run | `other` / `rate_limited`, `persona_cap` |
| a step held because its backend is unavailable (the `backend_unavailable` dispatch hold) | `other` / `backend_unavailable` |

`PARKED`, `WAITING` and a plain gate-slot wait are already recorded (`transition`, `gate_waiting`)
and get no `wait` event. A `wait` entry is not activity: it produces no queue event, and the
`campaign_silent` and `state_stuck` watchdogs ignore it.

### 3. Segments

`waits.segments(state, ledger, runs, evidence, now)` is pure and returns
`[{start, end, kind: "work"|"wait", cause, detail, state}]`, contiguous from the campaign's
creation to its close (`history.visit_bounds`), else to `now`.

- **Work** is the union of agent runs and gate runs. `flow._work_spans`'s span rule moves to
  `waits.work_spans` and `flow` calls it, so `work_s` has one definition. A gate that is running now
  has no ledger entry: when `gate_slots.holding` returns a hold for the campaign
  (`evidence.holding`), the span from its `since` to `now` is work, and that `since` is the gate
  start for rule 5 and for ending a recorded `wait`.
- **Wait** is everything else. It is cut at state visits, `wait` entries and evidence intervals, and
  each piece takes the first rule that matches:
  1. the state visit is `PARKED`: `parked` (detail from the park's reason);
  2. a `wait` entry is in force;
  3. the state is `WAITING`: `campaign_slot`;
  4. the state is `CLOSING`, a red-base episode of the project is open, and the ledger has a
     `close_held` for that episode: `merge_held` / `red_base`. This covers the whole overlap of the
     visit and the episode, including time before the `close_held` entry;
  5. a `gate_waiting` entry covers it (from `ts - waited_s` to the next gate start, `run.start` or
     `transition`, else `now`; a gate start is a `gate` entry's `started_at` or a live hold's
     `since`): `gate_slot`;
  6. the state is in `ACTIVE_STATES` and it overlaps a drain interval: `runner_restart`;
  7. the state is `QUEUED`: `dependency` when the stored backlog still lists blockers, else
     `campaign_slot` for the time after an `admission_blocked` record that lists it as ready, else
     `other` / `not_recorded`;
  8. `other`, with detail `runner_not_running` inside a stop interval, else `between_steps`.

`waits.load_evidence(cfg)` reads, once per command or snapshot build:

- drain intervals from the runner journal, in two parts: `draining` to the next `stop` or `start`
  (`draining`), and a `stop` with reason `code_changed` or a restart to the next `start`
  (`restarting`). Any other `stop` to the next `start` is a stop interval. An unclosed drain or stop
  ends at `now`;
- red-base episodes per project from `events.jsonl`: `red_main` to `red_main_cleared` with the same
  `episode`;
- each open campaign's live gate hold (`gate_slots.holding`), only when computing up to now.

Missing or unreadable sources, and unparseable lines, never raise. The affected time falls through
to later rules, and the result lists the source in `gaps`.

### 4. Totals

`waits.totals(segments, since=None, until=None)` clips to the period and returns
`{work_s, wait_s, parked_s, causes: {<every cause id>: s}}`. `wait_s` is the sum of `causes`,
`parked_s` equals `causes.parked`, and `work_s + wait_s` is the clipped lifetime. Unlike the
SPEC-0609 overlay, whose `wait_s` leaves parked time out, parked is one of the causes here.

A project total is the sum over its campaigns, open and closed, that have time in the period. It is
campaign-seconds: two campaigns waiting at once count twice.

### 5. CLI

- `nw campaign waits <CAMPAIGN> [--since T] [--until T] [--json]`
- `nw projects waits <PROJECT> [--since T] [--until T] [--json]`

`T` is an ISO date or timestamp, or an age such as `24h` or `7d`. The campaign command covers the
whole lifetime by default; the project command covers the last 7 days.

Text output: a line with working and waiting time, one line per cause with time (largest first),
then for a campaign the wait segments with start, end, cause and detail, and for a project one row
per campaign with its largest cause.

JSON: `{"schema": "nw.waits.v1", "campaign", "project", "since", "until", "totals", "current",
"segments", "gaps"}` and `{"schema": "nw.waits.project.v1", "project", "since", "until", "totals",
"campaigns": [{"campaign", "spec_id", "state", "totals", "current"}], "gaps"}`. `current` is the
open last segment `{kind, cause, detail, since}`, or null for a closed campaign. An unknown campaign
or project exits non-zero with a message.

### 6. Web API

The `nw.dashboard.v1` snapshot (`agentic/dashboard/snapshot.py`) gains two keys on each campaign row
of `active`, `needs_you`, `conductor_handling`, `waiting`, `backlog.top` and `delivered`. Parked
campaigns are rows of `needs_you` or `conductor_handling`. No existing key changes.

- `wait_now`: `{cause, label, detail, since, waited_s}` while the campaign waits, else null.
- `wait_totals`: the shape of section 4, covering time **up to the start of the open segment**, so
  it changes only when a segment ends. A client adds `waited_s` to the current cause. For a
  delivered campaign it covers the whole lifetime.

`waited_s` is already in `NOW_RELATIVE_KEYS`, so the passing of time alone does not push a new
snapshot on `/api/stream`. Evidence is loaded once per build. The runner journal and `events.jsonl`
parses are cached by file size and mtime. A failure leaves both keys null and the rest of the row
intact.

## Alternatives considered

- **Only new events, no derivation** — cannot report 2026-12-25 or any earlier day, and duplicates
  what `transition`, `gate_waiting` and the journal already say.
- **Only derivation** — per-campaign reasons for a skipped step or an unadmitted item are not
  recorded, so they would be guesses.
- **Add causes to the flow overlay's `time`** — it is per flow node and excludes parked time by
  SPEC-0628; changing it would break its consumers.
- **Keep the current cause in `state.json`** — moves `updated_at` on open campaigns and gives no
  history.

## Acceptance criteria

- [x] `waits.CAUSES` holds exactly the seven ids of section 1, every `journey.waiting_for` kind maps
      into it, and no other module defines a list of causes.
- [x] For any campaign, segments are contiguous and non-overlapping, and
      `work_s + wait_s` equals its lifetime (to 1 s of rounding), with `wait_s` the sum of `causes`.
- [x] `work_s` equals the SPEC-0609 overlay's `work_s` for the same closed campaign, and the
      overlay's `time` values are unchanged.
- [x] On the 2026-12-25 fixture, `IDEA-1627-20261225-1875` shows `runner_restart` of at least 836 s
      and at most 843 s.
- [x] On the same fixture, `IDEA-1605-20261225-74b2` shows `merge_held` / `red_base` of 1247 to
      1249 s.
- [x] Each row of the section 2 table writes its `wait` event with that cause and detail; unchanged
      ticks write no further event.
- [x] A recorded `wait` overrides derivation, except inside a `PARKED` visit, and ends at each of
      the points listed in section 2.
- [x] When a recorded cause stops applying and nothing starts, the next tick records the new cause.
- [x] The same cause recorded again after a `gate` entry, or by a new runner process, writes a
      second `wait` event.
- [x] For a live gate after a slot wait, the segments show `gate_slot` up to the hold's `since`,
      then work.
- [x] A failing `wait` write does not stop the tick, and `wait` entries produce no queue event and
      do not change when `campaign_silent` or `state_stuck` fire.
- [x] `nw campaign waits` and `nw projects waits` print the text and JSON of section 5, honor
      `--since`/`--until`, and fail on an unknown id.
- [x] A project total equals the sum of its listed campaigns' totals and includes closed campaigns
      that have time in the period.
- [x] The snapshot carries `wait_now` and `wait_totals` as in section 6 on every campaign row of
      those six places, keeps every existing key, and two builds that differ only in `now` differ in no key outside `NOW_RELATIVE_KEYS`.
- [x] A missing runner journal or `events.jsonl` yields a result with `gaps`, not an error.

## Test plan

- **Automated tests:**
  - `tests/test_waits.py`, with the one module-level marker `pytestmark = pytest.mark.fast`:
    - the cause list and the `KIND_CAUSE` mapping;
    - one case per derivation rule, plus precedence (recorded over derived, parked over both);
    - `gate_waiting` followed by a live hold: `gate_slot` up to the hold's `since`, then work;
    - `record` with a wait, a gate, then the same wait again (two events), and the same with a
      newer `runner_since`;
    - a recorded wait followed by a restart and by a stop interval ends where they start;
    - contiguity and sum invariants, period clipping, project sums;
    - `work_s` parity with `flow.overlay` on a closed campaign;
    - the replay of 2026-12-25 from `tests/fixtures/waits_20261225/` (trimmed ledgers, state files,
      runs, runner journal and events of the two campaigns, with the recorded timestamps), asserting
      the two numbers above;
    - both CLI commands through click's `CliRunner`, text and JSON, including the errors;
    - the snapshot keys on a row of each of the six places (parked rows in `needs_you` and
      `conductor_handling` included), the unchanged existing keys, the stable-over-time rule and the
      missing sources.
  - `tests/test_waits_tick_integration.py`, with the one module-level marker
    `pytestmark = pytest.mark.integration`: drive real ticks with a fake runner through a drain that
    holds a spec write, a blocked dependency, a full queue, a held backlog item, a red base with a
    close train, an exclusive re-gate, a rate limit, temp pressure and an unavailable backend;
    assert the `wait` entries, no duplicates on repeated ticks, a surviving tick when the write
    fails, and unchanged watchdog and queue events. Also: a drain, a restart, and the step still
    held (the new runner records the held cause again); and a cause that clears with nothing
    starting (the next tick records `other` / `between_steps`).
  - Existing flow, journey, ledger-schema and dashboard snapshot tests stay green.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** on the real data directory, run
  `uv run nw campaign waits IDEA-1627-20261225-1875` (about 14 minutes of runner restart),
  `uv run nw campaign waits IDEA-1605-20261225-74b2` (about 20 minutes of merge held) and
  `uv run nw projects waits Meta-Tools --since 2026-12-25 --until 2026-12-26`. Note the output under
  "As shipped".
- **Regression guard:** the affected tests at the queue's close gate, and `spec_lint`.

### Test record (2026-12-25)

- `tests/test_waits.py` and `tests/test_waits_tick_integration.py`: pass.
- Existing suites: `test_flow*.py`, `test_agentic_dashboard_journey.py`,
  `test_agentic_ledger_provenance.py`, `test_dashboard_snapshot.py`,
  `test_dashboard_flow_cards.py`; 257 passed together with the two new files. Once, under `-n 4`,
  `test_one_failing_builder_is_one_error_section` failed on park ages that differ between its two
  builds; it passed in 5 of 5 runs alone and in the final run.
- `python3 tools/test_tiers.py --check` and `spec_lint`: exit 0.
- The affected tests were left to gating.
- Manual, on the real data directory with this branch's code:
  - `IDEA-1627-20261225-1875`: runner restart 14m 03s (draining, 12:46:56 to 13:00:59).
  - `IDEA-1605-20261225-74b2`: merge held (red_base) 20m 48s (12:12:15 to 12:33:03), runner
    restart 5m 05s.
  - `projects waits Meta-Tools` for 2026-12-25 (7.5 s): working 17h 46m, waiting 83h 52m; no free
    campaign slot 30h 10m, dependency 29h 14m, other 19h 52m, runner restart 2h 31m, parked
    1h 42m, merge held 20m 48s. `gaps` lists the runs still in flight as having no run record.

- After the first gate: the `waits` commands print their text through Rich (SPEC-0185 guard).
  `tests/test_rich_output_guard.py` and `tests/test_waits.py`: 24 passed.
- After review: a restart's downtime (`nw queue restart`, silent restart) now counts as
  `restarting`, with tests for each journal shape, and tests were added for the behaviors the
  review found unguarded. No other product change. The two new test files, the Test plan's
  existing suites and the raw-output guard pass; the replay numbers are unchanged.

### As shipped

Additions and choices beyond the Design:

- **Close train (derivation, after rule 4).** In the open `CLOSING` visit with
  `closing.queued_behind` set, the cause is `merge_held` / `close_train`. Close-train time in a
  closed visit without a `wait` event is `other`.
- **Runner downtime.** A drain ends at the next `start`, `stop` or `crash`. The time to the next
  `start` is `restarting` after a `stop` with reason `code_changed`, after the stop of an
  `nw queue restart` (its `restart` record with `phase=done` names that runner's pid as
  `old_pid`), and for a silent restart (`start` with no `stop` before it). Any other `stop` and a
  `crash` are stop intervals. `history.runner_downs` parses the journal for both readers.
- Adjacent segments with the same `kind`, `cause` and `detail` are merged; `state` is the last
  piece's.
- `campaign_slot` derived from `admission_blocked` runs from the first such record that lists the
  campaign to the end of the `QUEUED` visit. The stored blockers classify only a campaign that is
  `QUEUED` now.
- A usage-limit pause of the dispatch gate is recorded as `other` / `rate_limited`.
- A tick that is being stopped records no `wait` events, so it does not replace causes with
  `between_steps`.
- A project report skips a closed campaign whose `updated_at` is before the period, without
  reading its ledger.

## Rollout / migration

No data migration: history is derived from existing records, and `wait` entries start with the
first runner that runs this code. Older readers ignore the new ledger type and snapshot keys.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
