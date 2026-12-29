---
id: SPEC-0872
title: "Held-up time names a usage limit as its own cause"
short_title: "Usage limit as a waiting cause"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2177
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [queue, observability, dashboard]
depends_on: [SPEC-0867]
---

## Context

[SPEC-0867](./0867-held-up-time-names-usage-limits-as-a-cause-of.md) keeps each usage limit as a period
(`usage_limits.read_periods`: backend, kind, start, `until`, `end`, `reset_at`, cut runs). Nothing reads
it for waiting time yet:

- `waits.CAUSES` has no cause for a limit. The tick records a usage pause as `other` / `rate_limited`
  (`queue._HOLD_WAITS`), the same as a short backoff (SPEC-0345).
- An item that waits for a slot while paused items hold the slots counts as `campaign_slot`.
- `between_steps` and `not_recorded` are details of `other`, so "other" says little.
- Stage times of the forecast include limit time, and late orders name a slot or a stall instead.

Measured 2026-12-28: of 53.5 h held up, 11.8 h of "other" were a usage limit and 7.7 h of "no free
campaign slot" fell inside a limit.

## Goals / Non-goals

**Goals**
- A limit is its own waiting cause, per backend, in the tick and in the reading of old events.
- Every place that says why an item is held up names it, with the reset time when known.
- Forecasts and late orders take a limit into account.

**Non-goals**
- Keeping the record of limits: SPEC-0867, the first part (part of the split of SPEC-0867).
- Changing what the usage pause or the backoff holds, or for how long; changing any setting.
- A limit of one model: it changes no cause.
- The system timeline (IDEA-2152), resource measuring (IDEA-2153) and slot recommendations (IDEA-2154).

## Decision

`waits` gets the causes `usage_limit`, `between_steps` and `not_recorded`. One pure rule, used by the tick
and by the derived reading, replaces the causes a limit explains with `usage_limit` while the limit of the
item's next agent step holds. The detail is the backend. The dashboard, the CLI, late orders and the
forecast read this cause.

```nw-picture
part: History
picture: none
```

## Design

### Causes (`agentic/waits.py`)

- `CAUSES` gains `usage_limit` ("usage limit"), `between_steps` ("between steps") and `not_recorded`
  ("not recorded").
- Reading a ledger or derived value `other` / `between_steps` or `other` / `not_recorded` yields the new
  cause with no detail, so old events count the same way. `other` / `runner_not_running` stays.
- The tick records `between_steps` as its own cause.

### The rule

**Limit periods** are those of `usage_limits.read_periods` whose `kind` is not `model`. A period holds from
`start` to `end`, or to `until` while `end` is null.

**Next step is an agent run** on backend B:

- The item's state (for `WAITING`: the state it resumes to; for `QUEUED`: `OPENING`) passes
  `queue.needs_claude`. `GATING` and a `CLOSING` with nothing to resolve do not.
- One pure function, `waits.step_personas(state, profile)`, gives the personas of that state. The tick, the
  forecast and the fallback of the derived reading use it:

  | State | Personas |
  |---|---|
  | `SPEC_WRITING` | `spec_writer` |
  | `SPEC_REVIEW` | `spec_reviewer` |
  | `IMPLEMENTING` | `implementer` |
  | `TRIAGING` (a gate's triage) | `gate_triager` |
  | `REVIEWING` | the profile's reviewers (`profiles.reviewers_of`), also while the collator, the review triager or the marshal is the pending step |
  | `DIVERGENCE_TRIAGE` | `divergence_triager` |
  | `CLOSING` with a conflict to resolve | `conflict_resolver` |
  | `OPENING`, and so `QUEUED` | `spec_writer` when `queue.has_no_spec`, else `implementer` |

- In the tick, B is what `backend_preflight.spawn_backend` gives for each of these personas. With several
  personas the step is limited when **any** of their backends has a holding period; of those, the period
  that ends last names the backend. A persona for which `spawn_backend` raises counts as not limited.
- In the derived reading, the backends are those of the runs that started at or after the moment in the same
  state visit (for a `WAITING` or `QUEUED` visit: in the next visit that has runs), with the same any rule.
  With no such run, as for a wait still open, or with run records that name no backend (older than
  SPEC-0867), it uses the tick's way: `step_personas` and `spawn_backend` as configured now. For a past
  `WAITING` visit the resumed state is that of the next visit; a past `CLOSING` visit counts only if a run
  started later in it.

**Replacement.** When a period of B holds, these become `usage_limit` with detail B: `campaign_slot`,
`between_steps`, `not_recorded`, `other` / `rate_limited` and `other` / `persona_cap`. This applies also
when paused items hold the slots. Every other cause is kept: `runner_restart`, `dependency`,
`other` / `temp_pressure`, `other` / `merge_pile`, `other` / `runner_not_running`, `parked`, `merge_held`,
`gate_slot` and `other` / `backend_unavailable`. With several such periods, the one that ends last names
the backend.

**The usage pause.** An item the pause holds (`held_by: usage_pause`, spec reviews included) is
`usage_limit` whatever its own backend is, with the backend of the holding period that ends last. With no
holding period (the record failed) it stays `other` / `rate_limited`. A short backoff outside every period
stays `other` / `rate_limited`.

**Tick (`queue._record_waits`).** `usage_limit` ranks in `_WAIT_ORDER` after all kept rows and before the
replaced ones, so it is matched only when no kept row matched. An unflying, unparked item whose next step
runs on a limited backend records it also when no row matched.

**Derived reading (`waits.segments`).** `Evidence` carries the periods and the backend fallback, so
`segments` stays pure. The periods are read again only when the file changes, and are part of the key of the
closed-campaign cache. Period starts and ends are cut points, so a wait is split where a limit begins or
ends. `history.campaign_run_rows` and `_RUN_KEYS` carry the run's `backend`. A recorded `usage_limit` wait
is kept as recorded.

### Words

`waits.limit_label(backend, periods, now)` is the one wording: `usage limit (claude), until 4:20 pm` while a
period of that backend holds and its `reset_at` is known and ahead (local time, with the weekday when it is
another day), else `usage limit (claude)`.

- `totals` and `_sum` gain `limits: {backend: seconds}`, the split of `causes.usage_limit`.
- **`nw campaign waits`** (`cli_campaign.print_waits`): one ranked line per limited backend with the label;
  the current wait uses it too. The JSON documents carry `limits`.
- **`nw queue list`**: an item whose wait in force is `usage_limit` and whose period still holds gets
  `limit_label` in the item JSON. The text form shows it after the state or waiting-on text of its row, in
  place of `[held: usage_pause]`.
- **Dashboard held up hover** (`dashboard/static/home.js`): `waits_today` project rows carry `limits`, and
  the section carries `limit_labels` (`{backend: label}`). The row "Time so far" counts an open limit wait
  under its backend; `wait_now.label` is the label.
- **Run page**: the `waits` section of `dashboard/campaign.py` carries `limits` and `limit_labels`;
  `runpage.js` passes them on.
- `worknames.js` `waitCauses`: one entry per limited backend with its label; `between_steps` reads "between
  steps", `not_recorded` "with no record of why" and `other` "for another reason".
- The forecast's "waiting: …" text uses the label.

No area is added, moved or resized: these are words and lines inside areas that exist.

### Late orders (`agentic/order_late.py`)

`reasons` gives `("usage_limit", backend, "usage_limit")` when the item's wait in force is `usage_limit` and
the period still holds. It is checked after the person, dependency, merge and runner reasons and after
`no_slot` for a gate slot, and before `no_slot` for a campaign slot, `past_forecast` and `stalled`. An item
waiting for a gate slot stays `no_slot` (gate).

The same holds in `part()`, which does not call `reasons` for a part that counts as progressing: when such a
part is past its forecast and its wait in force is `usage_limit` with a holding period, the row is
`("usage_limit", backend, "usage_limit")` in place of `past_forecast`.

`ACTIONS` and the reason table of
`skills/nw-conduct/SKILL.md` gain: wait for the reset; never switch backends or raise a cap, a slot count or
a priority. A limit produces no ordering suggestion.

### Forecast (`agentic/forecast.py`)

- `_excluded` includes `usage_limit`, so stage times and a campaign's spent time leave limit time out. The
  samples cache schema goes up, so old samples are computed again.
- `jobs(..., limits=False)`; only `build` asks for them. A job whose next step is an agent run on a limited
  backend starts its remaining time no earlier than the reset (`reset_at`, else `until`); it still takes a
  slot as before. A job in a step that is no agent run, with agent stages ahead, ends no earlier than the
  reset plus the sample time of those agent stages.
- `ordering_facts` keeps the default, so a limit changes no ordering suggestion through the simulation.

## Alternatives considered

- **One cause per backend** (`usage_limit_claude`) — every consumer of `CAUSES` would grow with each
  backend; the detail already says it.
- **Rewrite old `wait` events** — history is not rewritten; the reading applies the rule.
- **Count a limit from the holds alone** — misses items behind paused slot holders, which was 7.7 h.

## Acceptance criteria

- [x] AC1: `CAUSES` has `usage_limit`, `between_steps` and `not_recorded`; old `other` / `between_steps` and
  `other` / `not_recorded` events count under the new causes.
- [x] AC2: Inside a holding period, an item whose next step is an agent run on that backend has each of the
  five replaced causes as `usage_limit` with that backend, also when paused items hold the slots.
- [x] AC3: Each kept cause stays inside a period; outside a period, on another backend, on a step that is no
  agent run, and for a model's limit no cause changes, except for an item the usage pause holds.
- [x] AC4: The tick and the derived reading give the same cause for the same situation; the tick records
  `usage_limit` for a usage pause hold and `other` / `rate_limited` for a short backoff outside a period. Both
  take the personas from `step_personas`, and a step with several is limited when any of their backends is.
- [x] AC5: A wait that spans a period's start or end is split there, and a closed campaign's cached segments
  are computed again when the periods change.
- [x] AC6: The held up hover, the run page, `nw campaign waits` and `nw queue list` show
  `usage limit (claude), until 4:20 pm` for a holding limit with a known reset, and no "until" without one.
- [x] AC7: `order_late` reports `usage_limit` in the stated place, also in place of `past_forecast` for a
  limited part that still counts as progressing; an item waiting for a gate slot stays `no_slot` (gate); a
  limit yields no ordering suggestion.
- [x] AC8: Stage times contain no limit time; `build` lets no agent step of a limited backend start before
  the reset; ordering facts are the same with and without that hold.
- [x] AC9: On a fixture day with a usage limit, `other` is under 5 percent of held-up time.
- [x] AC10: The conductor skill names what to do about a `usage_limit` lateness.

## Test plan

- **Automated tests:**
  - `tests/test_usage_limit_waits.py` (new, `pytestmark = pytest.mark.fast`): the rule for every replaced and
    kept cause, backends, a model's limit, a pause hold on another backend, old events and old runs without
    a backend, splitting at period bounds, the cache, labels with and without a reset, `print_waits`, and
    the fixture day with `other` under 5 percent. Also `step_personas` for every state of the table, several
    personas with one limited backend, and a `spawn_backend` that raises.
  - `tests/test_waits.py`: updated for the new causes.
  - `tests/test_waits_tick_integration.py`: pause hold, short backoff, slot held by paused items, kept rows
    win, and tick and derived reading agree.
  - `tests/test_order_late.py`: the reason's place, the gate slot case, no suggestion, and a limited item
    past its forecast that is not yet stalled.
  - `tests/test_forecast.py`: stage times, the reset hold, ordering facts unchanged.
  - `tests/test_dashboard_home_data.py` and `tests/test_dashboard_page_logic.py`: `limits`, labels and the
    words of `waitCauses`.
  - `tests/test_agentic_queue_visibility.py`: `limit_label` in `nw queue list`.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.
- **Regression guard:** the project's gates pass; `python3 tools/system_map.py` and
  `python3 tools/spec_lint.py` exit 0.

### Test record (2026-12-28)

Run here and passing: `tests/test_usage_limit_waits.py` (new), `tests/test_waits.py`,
`tests/test_waits_tick_integration.py`, `tests/test_order_late.py`, `tests/test_forecast.py`,
`tests/test_forecast_log.py`, `tests/test_dashboard_home_data.py`, `tests/test_dashboard_campaign.py`,
`tests/test_dashboard_page_logic.py` (with `tests/js/page_logic.test.js`),
`tests/test_agentic_queue_visibility.py` and `tests/test_skills.py`. `python3 tools/test_tiers.py
--check`, `python3 tools/system_map.py` and `python3 tools/spec_lint.py` exit 0. The affected tests
were left to gating.

The first gate run failed on one stale expectation in `tests/test_dashboard_snapshot.py` (the keys of
`waits_today`, which now has `limit_labels`); it is updated and the whole file passes.

- AC1: `tests/test_usage_limit_waits.py::test_causes_and_old_details`
- AC2: `tests/test_usage_limit_waits.py::test_each_replaced_cause_is_the_limit_inside_the_period`,
  `tests/test_waits_tick_integration.py::test_a_slot_held_by_paused_items_is_the_limit`
- AC3: `tests/test_usage_limit_waits.py::test_each_kept_cause_stays`, `::test_no_change_outside_the_limit`,
  `::test_a_step_that_is_no_agent_run_is_not_limited`,
  `tests/test_waits_tick_integration.py::test_kept_rows_beat_the_limit`,
  `::test_a_kept_row_beats_a_usage_pause_hold_on_the_same_item` (the hold is put on the gate, since a
  drain defers a step before the gate and no real tick holds an item both ways)
- AC4: `tests/test_waits_tick_integration.py::test_an_idle_limited_item_records_the_limit_and_the_reading_agrees`,
  `::test_a_usage_pause_hold_is_the_limit_whatever_the_backend`,
  `::test_a_short_backoff_is_the_limit_only_inside_a_period_of_its_backend`,
  `tests/test_usage_limit_waits.py::test_step_personas`, `::test_any_of_several_backends_and_a_spawn_that_raises`
- AC5: `tests/test_usage_limit_waits.py::test_a_wait_is_split_at_the_period_bounds`,
  `::test_a_closed_campaigns_cached_segments_follow_the_periods`
- AC6: `tests/test_usage_limit_waits.py::test_limit_label_with_and_without_a_reset`,
  `::test_report_rows_and_forecast_name_the_limit`, `::test_print_waits_ranks_one_line_per_limited_backend`,
  `tests/test_agentic_queue_visibility.py::test_queue_list_names_the_usage_limit_in_place_of_the_pause`,
  `tests/js/page_logic.test.js` (the `SPEC-0872` tests)
- AC7: `tests/test_order_late.py` (the tests under "usage limits (SPEC-0872)"),
  `tests/test_forecast.py::test_ordering_facts_and_their_schedule_ignore_the_hold`
- AC8: `tests/test_forecast.py::test_stage_times_leave_limit_time_out`,
  `::test_no_agent_step_of_a_limited_backend_starts_before_the_reset`,
  `::test_a_step_that_is_no_agent_run_ends_after_the_reset_and_the_stages_ahead`,
  `::test_only_build_holds_jobs_for_a_limit`, `::test_a_limit_with_no_known_reset_holds_until_its_end`,
  `::test_ordering_facts_and_their_schedule_ignore_the_hold`,
  `::test_a_later_stage_of_a_limited_backend_starts_after_the_reset`
- AC9: `tests/test_usage_limit_waits.py::test_other_is_under_five_percent_of_held_up_time_on_a_day_with_a_limit`
  (recorded `rate_limited`, `between_steps`, `not_recorded` and `persona_cap` waits inside a limit;
  held-up time is all waiting except `parked` and `dependency`)
- AC10: `tests/test_skills.py::test_conduct_skill_has_a_usage_limit_lateness_row_spec_0872`

### As shipped (2026-12-28)

- The tick keeps every row that matched a campaign (`queue._match_wait`) and picks the winner at the end
  of the tick, after turning the replaced rows of a limited campaign into `usage_limit`.
  `("usage_limit", None)` is last in `_WAIT_ORDER`.
- The forecast's hold also applies behind a next step whose backend is not limited: a build or review stage
  ahead on a limited backend ends no earlier than the reset plus the sample time of the agent stages from
  it on (past `tests` or `close` only the review can lie ahead). Stage times do not split a stage, so a spec
  review, a gate triage, a divergence triage or a conflict resolution that would follow an unlimited step
  is not held.
- A progressing part's `usage_limit` lateness is raised once while the limit of that backend holds, as
  `past_forecast` is.
- `nw campaign waits` puts the reset time only on the current wait's own line, and not with `--until`.
- `limit_labels` (`{backend: label}`) is in the `nw.waits.v1` and project documents too, and the current
  wait of the campaign document has a `label`; `print_waits` and the forecast text read them.
- `nw queue list` shows the label in brackets after the state.
- The kept campaign evidence has a new version, so old run rows are read again with their backend.

## Rollout / migration

No data moves. Ledgers are read with the new rule, so past days change their split between causes. Forecast
samples are computed again once.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
