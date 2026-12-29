---
id: SPEC-0867
title: "nw keeps a record of every usage limit"
short_title: "Record of usage limits"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2151
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [queue, observability]
---

## Context

Measured 2026-12-28 from `agentic/waits.py`: 53.5 h held up, of which 19.6 h were "other". 11.8 h of that
had detail `rate_limited`, and 7.7 h of "no free campaign slot" fell inside the two usage-limit periods
(10:37-11:20, 14:07-16:21). Naming the limit as a cause first needs to know when each limit held.

- `usage-pause.json` (`persona_gate.usage_path`, SPEC-0468, SPEC-0756) is overwritten, so no history of
  limits remains.
- A limit of one model starts no pause and leaves only a failed run behind.
- Run records do not say which backend ran.

This is the first of two parts of IDEA-2151. The second (see *Split remainders*) reads this record to
classify and show waiting time.

## Goals / Non-goals

**Goals**
- A kept record and events for every limit: when, which backend and kind, the reset time, runs cut, when
  work resumed, and the recovery.
- Past periods filled in once from what is already recorded.

**Non-goals**
- Changing what the usage pause or the backoff holds, or how long.
- Changing any waiting cause, total or display (the second part of IDEA-2151).
- The system timeline (IDEA-2152), resource measuring (IDEA-2153) and slot recommendations (IDEA-2154).
- Changing any setting.

## Decision

Limit periods are kept in a new append-only file, one per backend, kind and period, written where the queue
already notes a usage wall and after each persona run. Each live period appends a start and an end event.
Past periods are built once from failed runs. A short rate-limit backoff (SPEC-0345) makes no period.

```nw-picture
part: Queue
pictures:
  - type: stored data
    title: nw keeps each usage limit as a period with the runs it cut
    records:
      - {name: Queue item, where: campaign folder}
      - {name: Agent run, where: "in the item's folder", fields: [which backend ran it], mark: changed}
      - {name: Usage limit, where: usage limits file, fields: [backend and kind, start and end, reset time, when work resumed], mark: new}
    links:
      - [Queue item, Agent run, has many]
      - [Usage limit, Agent run, cut]
```

## Design

### Limit periods (`agentic/usage_limits.py`, new)

`<agentic>/usage-limits.jsonl`, written under the existing rate lock. Each line is a whole record; the last
line per `id` wins. `read_periods(cfg)` returns the records. Fields:

| field | meaning |
|---|---|
| `id` | backend, kind (and model) and start |
| `backend` | `claude`, `cursor` or `pi` |
| `kind` | `five_hour` ("5-hour", "session limit"), `weekly`, `model` (with `model`), `credits` ("out of usage", "credit", `feature_unavailable`), else `unknown` |
| `start` | end time of the first run it cut |
| `reset_at` | the time the message gave, without `MAX_RESET_WAIT_S`'s cap or `RESET_MARGIN_S`; else null |
| `until` | latest end of the pause taken for it; for `model`, `reset_at`, else the last cut plus `USAGE_PAUSE_S` |
| `end` | when it stopped holding: `until`, or `resumed_at` when earlier; null while open |
| `resumed_at` | start of the first successful run on that backend after the last cut; else null |
| `cut_runs` | `[{campaign, run}]`, each once (`campaign` null for a run of no campaign) |
| `recovery` | `[{ts, by, what, campaign}]`, `by` in `runner`, `conductor`, `human` |
| `source` | `live` or `backfill` |

- **Cut.** `persona_gate.note_usage` (every caller) reports the run to `note_cut`. The run is identified by
  its run folder (the parent of `raw_path`). A limit of one model, which starts no pause (SPEC-0756), is
  reported from the queue's post-run note with `kind: model`.
- **Same period or new.** A cut extends the open period of the same backend, kind and model when it comes at
  most 30 minutes after its `until` (so polling a long limit stays one period); else that period is closed and
  a new one opens.
- **Resume.** A successful persona run of that backend (and model, for `model`) that started after the last
  cut sets `resumed_at` and `end`. This is checked for every persona, the spec reviewer included.
- **Without a run.** The tick closes a period 30 minutes past `until` with `end = until`. A later success
  still fills `resumed_at`.
- **Recovery.** Collected when the period is closed, and again when `resumed_at` is filled later, from
  `start` to `resumed_at` (else to now): a `resumed` queue event of a cut campaign (`by` from the event's
  author, `what: resumed`), a runner start after a stop or crash (`runner`, `what: restarted`), and the first
  successful run (`runner`, `what: work_resumed`).
- **Events.** `usage_limit_started` (`backend`, `kind`, `model`, `reset_at`, `until`) once per period and
  `usage_limit_ended` (those, plus `start`, `end`, `resumed_at`, `runs_cut` = the number of `cut_runs`,
  `recovery`) once, when it is closed. Both are declared in `events.py` and classified in `quiet.py` like
  `rate_limited`.
- Recording never fails a step or a tick; a failure is journalled. The pause file and what it holds are
  unchanged.
- New run records carry `backend`, from `backend_preflight.spawn_backend` at launch.

### Backfill (once)

When `usage-limits.jsonl` does not exist, it is built by the first tick, or by `note_cut` before it writes its
own line, whichever comes first. Sources: `run_failed` events whose `error` matches the account or model limit
wording, and ledger `wait` events with detail `rate_limited`. Runs are grouped by the rules above.
`reset_at` is parsed relative to the event's time. `until` is that time, else the end of the last
`rate_limited` wait overlapping the group, else the last cut plus `USAGE_PAUSE_S`. `rate_limited` waits with
no limit failure make no period (they are short backoffs). The backend of an old run is read from the
message wording (claude wording, else cursor); old pi limits cannot be told apart. `source` is `backfill`.
No events are appended for past periods, so no follower is woken. The file is written atomically, also when
empty, so this runs once.

### Map changes

- `_records.yaml`: a new record `Usage limit` (where: usage limits file; fields: backend and kind, start and
  end, reset time, runs cut and when work resumed) with the link `[Usage limit, Agent run, cut]`; `Agent run`
  also holds which backend ran it.
- `queue.yaml`: `owns` gains `src/nightwright/agentic/usage_limits.py`.

## Alternatives considered

- **Keep periods only in `events.jsonl`** — backfilled past events would wake followers, and a period changes
  while open.
- **Derive periods from failed runs every time** — loses the reset time, the resume and the recovery, and
  reads all events on each dashboard build.
- **Make the pause per backend** — a change of queue behavior that this idea does not ask for.

## Acceptance criteria

- [x] A run cut by an account limit opens one period with backend, kind, `reset_at` and the run; a cut within
  30 minutes of `until` extends it, a later one opens a new period, and a run noted twice counts once.
- [x] The kinds `five_hour`, `weekly`, `model` and `credits` are told from their messages; a model's limit is
  recorded and starts no pause.
- [x] The first successful run afterwards, a spec review included, sets `resumed_at`; a period with no such
  run is closed with `end = until`.
- [x] `usage_limit_started` and `usage_limit_ended` are appended once per live period, the latter with
  `runs_cut` and `recovery`.
- [x] A conductor's resume of a cut campaign, a runner restart and the runner's first successful run are
  listed in `recovery`.
- [x] A failure while recording a period leaves the step, the tick and the usage pause as they are without it.
- [x] A new run record names its backend.
- [x] Backfill from `run_failed` events and `rate_limited` waits yields the expected periods, ignores short
  backoffs, appends no events and runs once, also when a live cut comes before the first tick.
- [x] `_records.yaml` and `queue.yaml` hold the map changes.

## Test plan

- **Automated tests:**
  - `tests/test_usage_limits.py` (new, `pytestmark = pytest.mark.fast`): kinds and backends, a model's limit
    without a pause, extend or new, dedupe, resume (spec review too), close without a run, events, recovery,
    write failure with the pause unchanged, run record backend, backfill and its order against a live cut.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.
- **Regression guard:** the project's gates pass; `python3 tools/system_map.py` and
  `python3 tools/spec_lint.py` exit 0.

### Test record (2026-12-28)

- `uv run pytest -q -p no:cacheprovider tests/test_usage_limits.py`: 63 passed.
- `tests/test_system_map.py` (all) and `tests/test_dashboard_roadmap.py::test_a_spec_file_edit_shows_after_max_stale`
  (failed once on the gate, not touched by this change): passed.
- `python3 tools/test_tiers.py --check`, `python3 tools/system_map.py` and `python3 tools/spec_lint.py`: exit 0.
- The affected tests and the suites were left to the queue's gates.

`tests/test_system_map.py::test_the_repositorys_own_list_of_records` pins the list of records and now
holds the map changes. All other tests are in `tests/test_usage_limits.py`:

- AC1: `::test_an_account_cut_opens_one_period`, `::test_a_cut_extends_within_30_minutes_and_opens_a_new_period_later`, `::test_a_run_noted_twice_counts_once`
- AC2: `::test_kinds_and_backends`, `::test_a_models_limit_is_recorded_and_starts_no_pause`
- AC3: `::test_the_first_successful_run_afterwards_sets_resumed_at`, `::test_a_spec_review_resumes`, `::test_a_spec_review_by_hand_resumes`, `::test_a_period_no_run_closes_ends_at_until_and_a_later_success_fills_resumed_at`, `::test_a_successful_post_merge_check_resumes`, `::test_a_suggestion_check_names_its_backend_and_resumes`, `::test_an_order_scout_call_names_its_backend_and_resumes`
- AC4: `::test_events_once_per_period_with_runs_cut_and_recovery`, `::test_a_closed_periods_event_is_appended_when_a_later_write_fails`
- AC5: `::test_events_once_per_period_with_runs_cut_and_recovery`
- AC6: `::test_a_failure_while_recording_changes_nothing_else`, `::test_a_failing_recovery_or_event_still_closes_the_period`, `::test_a_failed_backfill_leaves_no_file_and_the_next_tick_tries_again`, `::test_a_record_is_not_glued_to_a_torn_last_line`
- AC7: `::test_a_new_run_record_names_its_backend`, `::test_the_backend_survives_adoption_and_a_remote_job`, `::test_a_built_request_carries_the_spawn_backend`, `::test_a_post_merge_check_request_names_its_backend`, `::test_a_suggestion_check_names_its_backend_and_resumes`, `::test_an_order_scout_call_names_its_backend_and_resumes`
- AC8: `::test_backfill_builds_the_past_periods_once_without_events`, `::test_a_live_cut_before_the_first_tick_backfills_first`, `::test_a_backfilled_period_still_open_resumes_and_a_timeout_is_no_limit`, `::test_the_first_queue_tick_writes_the_file_even_when_empty`, `::test_backfill_splits_limits_more_than_30_minutes_past_until`, `::test_backfill_reads_the_waits_of_finished_campaigns`, `::test_a_closed_backfilled_period_lists_the_recovery_a_tick_would_have_seen`
- AC9: `::test_the_map_holds_the_new_record`, `tests/test_system_map.py::test_the_repositorys_own_list_of_records`

### As shipped (2026-12-28)

- **Recovery** reads the cut campaigns' ledger `resume` entries, not the queue's `resumed` events:
  those are projected from the ledger only later, so a period could close before they exist. The
  author is the same. A runner start after a `code_changed` stop (a self-reload) is not listed.
- **`last_cut`** is stored in each period beside the listed fields. It is what "started after the last
  cut" and a model's `until` are read from.
- **Backend of a new run** is set on the request where it is built (the same resolution as
  `spawn_backend`, with `NW_AGENTIC_RUNNER` winning) and kept through `request.json` and a remote job.
  A request that names none records its model set's runner, else `pi` with a Pi provider, else `claude`.
- **Backfilled periods** have no `resumed_at`: successful runs from before this change name no
  backend. One that is closed stays so; one still open resumes like a live one, and like every
  backfilled period appends no event when it closes. A closed one lists the
  recovery up to 30 minutes past `until`, when a tick would have closed it, not up to the backfill.
- `persona_gate.named_reset` is `reset_at`'s clock and epoch reading, without the margin and the cap.
- The conductor skill lists the two new events as always held.
- **Runs outside a queue step** (post-merge check, suggestion check, order scout) name their backend
  and resume periods like any persona run. A suggestion or scout run that hits an account limit is no
  cut: the queue notes no usage wall there.

## Rollout / migration

The first tick after the update backfills `usage-limits.jsonl`. Ledgers and events are not rewritten.

## Split remainders

- IDEA-2177 — Held-up time names a usage limit as its own cause — (needs: this) The rest of IDEA-2151, built on this
  record. Causes: `usage_limit` (per backend, apart from the short backoff, which stays `other` /
  `rate_limited`), and `between_steps` and `not_recorded` as causes of their own, for old events too. Tick and
  derived reading use one rule: inside a backend's period, an item whose next step is an agent run on it (or
  that the usage pause holds) has `campaign_slot`, `between_steps`, `not_recorded`, `other`/`rate_limited` and
  `other`/`persona_cap` replaced by `usage_limit`, also when paused items hold the slots. `runner_restart`,
  `dependency`, `temp_pressure`, `merge_pile`, `parked`, `merge_held`, `gate_slot` and `backend_unavailable`
  are kept; in the tick, `usage_limit` is matched only when none of these matched. A model's limit changes no
  cause. Show `usage limit (claude), until 4:20 pm` (no "until" without a known reset) in the dashboard's held
  up hover, the run page, `nw campaign waits` and `nw queue list`. `order_late` reports `usage_limit`, checked
  after the person, dependency, merge and runner reasons and after `no_slot` for a gate slot, and before
  `no_slot` for a campaign slot, `past_forecast` and `stalled`; an item waiting for a gate slot stays
  `no_slot` (gate), with a test; no ordering suggestion comes from a limit. Forecasts leave limit time out of
  stage times and start no agent step of a limited backend before the reset. A fixture day with a limit has
  `other` under 5 percent of held-up time.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
