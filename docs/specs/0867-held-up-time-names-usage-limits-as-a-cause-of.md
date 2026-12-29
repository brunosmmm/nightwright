---
id: SPEC-0867
title: "Held-up time names usage limits as a cause of their own"
short_title: "Usage limits as a waiting cause"
status: proposed
owner: user
created: 2026-12-28
source_idea: IDEA-2151
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [queue, observability, dashboard]
---

## Context

Measured 2026-12-28 from `agentic/waits.py`: 53.5 h held up, of which 19.6 h were "other". 11.8 h of that
had detail `rate_limited`, and 7.7 h of "no free campaign slot" fell inside the two usage-limit periods
(10:37-11:20, 14:07-16:21).

- The tick records both the account usage pause (SPEC-0468, SPEC-0756) and the short rate-limit backoff
  (SPEC-0345) as `other` / `rate_limited` (`queue._HOLD_WAITS`).
- An item that needs a slot is recorded as `campaign_slot` even while a limit holds.
- `usage-pause.json` (`persona_gate.usage_path`) is overwritten, so no history of limits remains.
- Run records do not say which backend ran.

## Goals / Non-goals

**Goals**
- A wait cause `usage_limit`, per backend, separate from the short rate-limit backoff.
- A kept record and events for every limit: when, which backend and kind, the reset time, runs cut, when
  work resumed, and the recovery.
- Past periods filled in once from what is already recorded.
- Every place that names held-up time names the limit, and `between_steps` and `not_recorded`.

**Non-goals**
- Changing what the usage pause or the backoff holds, or how long.
- The system timeline (IDEA-2152), resource measuring (IDEA-2153) and slot recommendations (IDEA-2154).
- Changing any setting.

## Decision

`usage_limit` joins `waits.CAUSES`, and so do `between_steps` and `not_recorded`, which stop being details
of `other`. Limit periods are kept in a new append-only file, one per backend and period, written where the
queue already notes a usage wall. `waits` reads them and counts waiting inside a period as `usage_limit`
when the item would otherwise wait for a slot, a backoff, a persona cap or nothing recorded and its next
step is an agent run on the limited backend. Waiting for a dependency, a check or a person keeps its cause.

```nw-picture
part: Queue
pictures:
  - type: stored data
    title: nw keeps each usage limit as a period with the runs it cut
    records:
      - {name: Queue item, where: campaign folder}
      - {name: Agent run, where: campaign folder, fields: [which backend ran it], mark: changed}
      - {name: Usage limit, where: usage-limits.jsonl, fields: [backend and kind, start and end, reset time, when work resumed], mark: new}
    links:
      - [Queue item, Agent run, has many]
      - [Usage limit, Agent run, cut]
```

## Design

### Limit periods (`agentic/usage_limits.py`, new)

`<agentic>/usage-limits.jsonl`, written under the existing rate lock. Each line is a whole record; the last
line per `id` wins. Fields:

| field | meaning |
|---|---|
| `id` | backend, kind (and model) and start |
| `backend` | `claude`, `cursor` or `pi` |
| `kind` | `five_hour` ("5-hour", "session limit"), `weekly`, `model` (with `model`), `credits` ("out of usage", "credit", `feature_unavailable`), else `unknown` |
| `start` | end time of the first run it cut |
| `reset_at` | the time the message gave, without `MAX_RESET_WAIT_S`'s cap; else null |
| `until` | latest end of the pause taken for it |
| `end` | when it stopped holding: `until`, or `resumed_at` when earlier; null while open |
| `resumed_at` | start of the first successful run on that backend after the last cut; else null |
| `cut_runs` | `[{campaign, run}]`, each once |
| `recovery` | `[{ts, by, what, campaign}]`, `by` in `runner`, `conductor`, `human` |
| `source` | `live` or `backfill` |

- **Cut.** `persona_gate.note_usage` (every caller) reports the run to `note_cut`. A limit of one model,
  which starts no pause (SPEC-0756), is reported from the queue's post-run note with `kind: model`.
- **Same period or new.** A cut extends the period of the same backend, kind and model when it comes at most
  30 minutes after its `until` (so polling a long limit stays one period); else it opens a new one.
- **Resume.** A successful persona run of that backend (and model, for `model`) that started after the last
  cut sets `resumed_at` and `end`.
- **Without a run.** The tick closes a period 30 minutes past `until` with `end = until`. A later success
  still fills `resumed_at`.
- **Recovery.** While a period is open, and up to `resumed_at`, these are appended: a `resumed` queue event
  of a cut campaign (`by` from the event's author), a runner start after a stop or crash (`runner`), and the
  runner's first successful run (`runner`, `what: work_resumed`).
- **Events.** `usage_limit_started` (`backend`, `kind`, `model`, `reset_at`, `until`) once per period and
  `usage_limit_ended` (those, plus `start`, `end`, `resumed_at`, `runs_cut`, `recovery`) once, when it is
  closed. Both are declared in `events.py` and classified in `quiet.py` like `rate_limited`.
- Recording never fails a step or a tick; a failure is journalled.
- New run records carry `backend`, from `backend_preflight.spawn_backend` at launch.

### Backfill (once)

When `usage-limits.jsonl` does not exist, the first tick builds it, and `nw campaign waits` reads the same
result in memory until then. Sources: `run_failed` events whose `error` matches the account or model limit
wording, and ledger `wait` events with detail `rate_limited`. Runs are grouped by the rules above.
`reset_at` is parsed relative to the event's time. `until` is that time, else the end of the last
`rate_limited` wait overlapping the group, else the last cut plus `USAGE_PAUSE_S`. `rate_limited` waits with
no limit failure make no period (they are short backoffs). The backend of an old run is read from the
message wording (claude wording, else cursor); old pi limits cannot be told apart. `source` is `backfill`.
No events are appended for past periods, so no follower is woken. The file is written atomically, also when
empty, so this runs once.

### Causes (`waits.py`, `queue.py`)

- `CAUSES` gains `usage_limit` ("usage limit"), `between_steps` and `not_recorded`. `other` keeps
  `temp_pressure`, `merge_pile`, `rate_limited` (short backoff), `persona_cap`, `backend_unavailable` and
  `runner_not_running`. Old `other` / `between_steps` and `other` / `not_recorded` events are read as the new
  causes. The detail of `usage_limit` is the backend.
- **Tick.** A step held by `usage_pause` is recorded as `usage_limit` with the backend of the step when that
  one is limited, else of the open period with the latest `until` (today the pause holds it whichever it is).
  `rate_limit` stays `other` / `rate_limited`. A ready or `WAITING` item with no slot, whose next agent
  backend has an open period, is recorded as `usage_limit`, also when every slot is held by items the limit
  stopped. `_WAIT_ORDER` puts `usage_limit` right after `dependency`. `_record_waits` writes the
  `between_steps` cause.
- **Derived.** `Evidence` gains the periods, and `segments` cuts at their start and end. Inside a period
  (`start` to `end`, else to the earlier of `until` and now) a result of `campaign_slot`, `between_steps`,
  `not_recorded`, `other`/`rate_limited` or `other`/`persona_cap` becomes `usage_limit` when the next step is
  an agent run on that backend. The backend is that of the item's first run starting at or after the time,
  else its last run before it; with neither, `claude`. The state must be an agent state, unblocked `QUEUED`,
  or `WAITING` that resumes into an agent state. `parked`, `dependency`, `merge_held`, `gate_slot` and
  `runner_restart` are never changed.
- `model` periods hold nothing, so they change no cause.
- `totals` adds `limits: {backend: seconds}`, the `usage_limit` time per backend; `today` carries it too.
- `waits._EVIDENCE_VERSION` is bumped, and the closed-campaign row cache also depends on the periods.

### Where it is shown

One helper, `waits.limit_label(backend, reset_at, now)`, gives `usage limit (claude), until 4:20 pm`
(local time, with the date when not today). Without a known future `reset_at` it gives
`usage limit (claude)`.

- Dashboard held-up hover and the per-campaign rows: `WAIT_WORDS` (`worknames.js`) gains the three causes;
  `usage_limit` is one line per backend from `limits`, with the label above. The snapshot sends the open
  periods' labels.
- Run page and identity hover: the same lines.
- `nw campaign waits` (text and JSON): the label for the current wait and per backend in the ranked list.
- `nw queue list`: an item whose current wait is `usage_limit` shows `[usage limit (…)…]` instead of
  `[held: usage_pause]`.

These are lines and words inside existing areas; no layout changes.

### Lateness, forecasts, suggestions

- `order_late.reasons` gains `("usage_limit", backend, "usage_limit")` for an item whose next agent backend
  is limited. It is checked after the person, dependency, check, merge and runner reasons and before both
  `no_slot` reasons, `past_forecast` and `stalled`. Its action is "wait for the reset; change no order, slot
  count or cap". No ordering suggestion is made from it.
- `forecast`: `usage_limit` segments are left out of stage times (`_excluded`). While a period is open, the
  simulation starts no agent step of that backend before its `reset_at` (else `until`), and the forecast's
  reason names the limit, not `no_slot`.

### Map changes

- `_records.yaml`: a new record `Usage limit` (where: `usage-limits.jsonl`; fields: backend and kind, start
  and end, reset time, runs cut and when work resumed) with the link `[Usage limit, Agent run, cut]`; `Agent
  run` also holds which backend ran it.
- `queue.yaml`: `owns` gains `src/nightwright/agentic/usage_limits.py`.

## Alternatives considered

- **Only rename `rate_limited` in the display** — keeps the 7.7 h counted as missing slots and keeps no
  history.
- **Keep periods only in `events.jsonl`** — backfilled past events would wake followers, and a period changes
  while open.
- **Detail breakdown of `other` for `between_steps` and `not_recorded`** — every total and display is keyed by
  cause; two causes need no second mechanism.
- **Make the pause per backend** — a change of queue behavior that this idea does not ask for.

## Acceptance criteria

- [ ] A run cut by an account limit opens one period with backend, kind, `reset_at` and the run; further cuts
  within the window extend it, and a run noted twice counts once.
- [ ] The kinds `five_hour`, `weekly`, `model` and `credits` are told from their messages, per backend.
- [ ] The first successful run afterwards sets `resumed_at`; `usage_limit_started` and `usage_limit_ended`
  are appended once each, the latter with `runs_cut` and `recovery`.
- [ ] A period with no later run is closed at `until`.
- [ ] Recovery by the runner and by a conductor's resume is listed in the period.
- [ ] A failure while recording a period leaves the step and the tick unaffected.
- [ ] A new run record names its backend.
- [ ] Backfill from `run_failed` events and `rate_limited` waits yields the expected periods, ignores short
  backoffs, appends no events and runs once.
- [ ] While a period holds, a held item and a slot-less item needing that backend are `usage_limit`, also when
  all slots are held by paused items; old `rate_limited` and `campaign_slot` time inside it is counted so.
- [ ] Items waiting for a dependency, a gate slot, a merge hold, a person or a runner restart keep their
  cause; so does an item whose next step needs another backend and is not held by the pause.
- [ ] A short rate-limit backoff with no period stays `other` / `rate_limited`.
- [ ] `between_steps` and `not_recorded` are causes of their own, for old events too.
- [ ] The dashboard snapshot and words, the run page, `nw campaign waits` and `nw queue list` show
  `usage limit (claude), until <time>`, without "until" when no reset is known.
- [ ] `order_late` reports `usage_limit` instead of `no_slot`, `past_forecast` or `stalled` for such an item.
- [ ] Forecasts exclude limit time from stage times, start no agent step of a limited backend before the reset
  and name the limit.
- [ ] `_records.yaml` and `queue.yaml` hold the map changes.

## Test plan

- **Automated tests:**
  - `tests/test_usage_limits.py` (new, `pytestmark = pytest.mark.fast`): kinds and backends, extend or new,
    dedupe, resume, close without a run, events, recovery, write failure, run record backend, backfill.
  - `tests/test_usage_limit_display.py` (new, `pytestmark = pytest.mark.fast`): the label with and without a
    reset and on another day, `limits` in totals, `nw campaign waits`, `nw queue list`, the snapshot fields
    and the `WAIT_WORDS` entries.
  - `tests/test_waits.py`: reclassification, the causes that are kept, the new causes from old events, and a
    fixture day with a limit in which `other` is under 5 percent of held-up time.
  - `tests/test_waits_tick_integration.py`: the tick's causes under a usage pause and a backoff, with paused
    items holding the slots.
  - `tests/test_order_late.py` and `tests/test_forecast.py`: the new reason, stage times and the start floor.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.
- **Regression guard:** the existing cases in those modules pass; `python3 tools/system_map.py` and
  `python3 tools/spec_lint.py` exit 0; the project's gates pass.

## Rollout / migration

The first tick after the update backfills `usage-limits.jsonl`. Ledgers and events are not rewritten.
Totals of past days change, because time moves from `campaign_slot` and `other` to the new causes.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
