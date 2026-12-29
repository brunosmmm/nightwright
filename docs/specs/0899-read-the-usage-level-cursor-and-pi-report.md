---
id: SPEC-0899
title: "Read the usage level Cursor and Pi report"
short_title: "Cursor and Pi usage levels"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2251
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [queue, observability, dashboard]
depends_on: [SPEC-0893]
---

## Context

[SPEC-0893](./0893-see-a-usage-limit-coming-and-plan-the-work-around.md) keeps, shows and records how close
Claude's usage limits are. It reads only Claude's `rate_limit_event` lines, so Cursor and Pi runs have no level.

What Cursor and Pi can report, looked up on 2026-12-29:

- **Cursor** (SDK 1.5.2). The saved streams of this install (16 Cursor runs that have one) carry no level or
  reset time, and `agent.get_usage()` gives tokens and cost only. The SDK attaches rate-limit data to **errors**
  only: a limit, a remaining count and a reset time in the error's details, and `retry_after` on the error.
- **Pi** (1.12.0). Its API sends the usage level with the answers, and nw drops it. Pi offers two extension
  events for it: `after_provider_response` (the HTTP status and headers) and `provider_stream_event` (the raw
  stream events, also over a websocket, where no headers are seen).
- This install has **no Pi run**, so no Pi report has been observed. The header and event names under Design are
  those of the two providers' own clients and are confirmed or corrected by a real call in the Test plan.

## Goals / Non-goals

**Goals**
- A level or reset time that a Cursor or Pi run reports is kept, shown and written to the timeline as Claude's is.
- Nothing is estimated where a provider reports nothing, and no call or request is made to ask for a level.

**Non-goals**
- Holding, delaying or changing a run (IDEA-2250), and moving work to another provider (IDEA-2183).
- Changing the usage limit periods or the pause (SPEC-0867, SPEC-0756), which read limit messages, not levels.
- Per-minute request and token limits of an API key: they are not usage limits of a plan.
- Changing Pi's transport or any other setting to make a provider report more.

## Decision

The Cursor and Pi wrappers copy what their SDK tells them about limits into the run's stream, as a
`provider_limits` line. `usage_levels.py` reads that line beside Claude's, and everything SPEC-0893 built on the
levels (queue list, status strip, timeline, pace and advice) then covers them. A field that was not reported
stays empty, and a backend that reported nothing shows nothing.

```nw-picture
part: Queue
picture: none
```

## Design

### The stream line

`{"type": "provider_limits", "backend": "cursor"|"pi", "written_at": …}` plus one of:

- `headers`: only the response headers whose lower-case name starts with `anthropic-ratelimit-`, `x-codex-`,
  `x-ratelimit-` or is `retry-after`. No other header is ever written.
- `event`: a `codex.rate_limits` stream event, its `rate_limits` object only.
- `error`: Cursor's `limit`, `remaining`, `reset` and `retry_after`, only those present.

The wrapper's secret scrubbing applies to the line. Writing it never fails a run: any error is swallowed.

### Pi (`pi_exec.mjs`)

An inline extension (`extensionFactories` on the resource loader; `noExtensions` stays) subscribes to the two
events. It writes a line when the picked headers or the event differ from the last one written. The chat
question guard and the run's result are unchanged.

### Cursor (`cursor_exec.py`)

Where an SDK error is caught, the rate-limit object of its details and its `retry_after` are written before the
failing `result` line. An error with neither writes nothing. The implementer takes the field names from the
installed SDK.

### Reading (`usage_levels.py`)

`parse_line` also takes `provider_limits` lines. The level's backend comes from what was reported, not from the
provider's configured name:

| Reported | Backend | Words | Window |
|---|---|---|---|
| `anthropic-ratelimit-unified-{5h,7d}-{utilization,reset,status}`, `anthropic-ratelimit-unified-overage-status` | `pi/claude` | `Pi (Claude)` | `five_hour`, `seven_day` |
| `x-codex-{primary,secondary}-{used-percent,window-minutes,reset-at,reset-after-seconds}`, or the same fields under `event.primary` / `.secondary` | `pi/chatgpt` | `Pi (ChatGPT)` | from the minutes |
| Cursor `error` | `cursor` | `Cursor` | `rate_limit` |

- Window from minutes: 300 is `five_hour`, 10080 is `seven_day`, else `<N>m`. Without minutes: `primary` and
  `secondary`.
- The limit's name (`<limit>` below): `5-hour limit`, `weekly limit`, for `<N>m` `N-hour limit` (whole hours)
  or `N-minute limit`, else `primary limit`, `secondary limit`, `rate limit` (for `rate_limit`).
- A window up to a day takes the 5-hour pace settings and shows a reset as a time; a longer one takes the
  weekly settings and shows date and time. The length of `primary`, `secondary` and `rate_limit` is unknown:
  they show date and time and have no pace settings.
- For `pi/claude`, as for Claude: a window `status` of `rejected` counts as 100 percent, and an
  `anthropic-ratelimit-unified-overage-status` header starting with `allowed` sets `overage`, so there is no
  advice.
- A Pi level is never merged with the `claude` level, even if it is the same account.
- Claude's utilization is 0 to 1 and Codex's `used_percent` 0 to 100. Cursor's percent is
  `(limit - remaining) / limit × 100`, only when both are there.
- Reset: the reported time; else `written_at` plus `reset-after-seconds` or a `retry_after` given in seconds. A
  computed reset within 120 seconds of the stored one is the same window.
- A report with only a reset time or only a percent is kept. One with neither is ignored.
- `x-ratelimit-*` headers and Pi's `retry-after` stay in the stream line and give no level.

`follow` and `note_run` read these lines unchanged, so live local runs and finished remote runs are covered. A
remote worker needs code with this spec to write them.

### Words and pace

| Entry | `text` | `short` (the strip puts the label before it) |
|---|---|---|
| percent and reset | `<label> 40 percent of the <limit>, resets 2:20 am` | `40% of 5-hour, resets 2:20 am` for `five_hour`, `week 40%` for `seven_day`, `40% of <limit>` for any other window |
| no reset time | `<label> 40 percent of the <limit>` | `40% of 5-hour`, `week 40%`, `40% of <limit>` |
| no percent | `<label> <limit> resets 2:20 am` | `<limit> resets 2:20 am` |

A window that shows date and time writes `resets Jan 3, 9:00 pm`, as in `Cursor rate limit resets Dec 29,
2:20 am`. `text` keeps SPEC-0893's `, as of …` for an old report.

- A level with a percent of 100 or more says `Limit reached`, as Claude's does.
- The sentences `At this pace …` and the advice need a percent, a reset time and a window of known length.
- Claude's advice keeps its words. A Pi level's advice names it: `More Pi (ChatGPT) runs would not get more
  done: at this pace its 5-hour limit is reached before it resets.` (with the level's label and limit).
  Cursor's level gets no advice.

### Showing

`view` orders `claude`, `cursor`, `pi/chatgpt`, `pi/claude`; within each, shorter windows first and those of
unknown length last. Entries get `label` (the Words column of the Reading table, `Claude` for Claude);
`percent` and `reset_at` may be null. `nw queue list`, the dashboard's `usage` section and the timeline's
`usage` records take them as they take Claude's.

In the status strip `static/home.js` names a backend with `label` when the entry has one, inside the same
fact. `as of` stands after the last part of the backend whose report is old, not at the end of the whole fact;
with Claude alone the words are unchanged.

In the timeline, `why` is the limit's name, and a record of a level without a percent has `level: null`. A
record of a level with a reset time keeps SPEC-0893's id and end.

A level with no reset time is left out of `view` and `records` from 24 hours after its latest report. It stays
in `usage-levels.json`; a later report starts it again with a new `first_at`. Its timeline record has the id
`usage:<backend>:<window>:first-<first_at>` (whole epoch seconds). It has no end while the level is shown, and
ends 24 hours after its latest report (read from the file), or when another window of the same limit takes its
place. `system_timeline` must not read such an id's last part as a reset time.

## Alternatives considered

- **Ask Cursor's or ChatGPT's account pages for the level** — a request of its own, which the parent work rules
  out.
- **Force Pi's codex provider to SSE to see headers** — changes how runs talk to the provider.
- **Work out a Cursor level from recorded cost** — an estimate, not what Cursor reports.

## Acceptance criteria

- [x] A Pi run writes a `provider_limits` line for the matching response headers and for a `codex.rate_limits`
      event; no other header and no secret is written, an unchanged report is not repeated, and a failing write
      leaves the run's result as it was.
- [x] A Cursor run that fails with rate-limit data writes it as a `provider_limits` line before its result; a
      failure without such data, and a successful run, write none.
- [x] From such lines nw keeps the Pi (Claude), Pi (ChatGPT) and Cursor levels apart from Claude's own, with the
      reported percent and reset time, and no subprocess or request is made.
- [x] A report with only a reset time or only a percent shows just that; one with neither, and a per-minute
      `x-ratelimit-*` header, give no level.
- [x] `nw queue list` and its `usage` payload, the dashboard's status strip and the timeline show these levels,
      with Claude's entries first and unchanged in their words.
- [x] `text` and `short` follow the table under Words and pace for every window, with and without a percent or a
      reset time.
- [x] An `At this pace …` sentence appears for a Pi window of known length with enough points by SPEC-0893's
      rules, and never for Cursor's rate limit, `primary`, `secondary` or a level without a percent or a reset
      time.
- [x] A Pi level's advice names its backend and makes no claim about other slots; a Pi (Claude) window that is
      `rejected` counts as 100 percent, and one with overage allowed gets no advice.
- [x] In the status strip, `as of` follows the last part of the backend whose report is old; with Claude alone
      the words are unchanged.
- [x] A level without a reset time is shown for 24 hours after its latest report, and its timeline record has the
      id, end and why given under Showing.

## Test plan

- **Automated tests:**
  - `tests/test_usage_levels.py` (extended, keeps its one `fast` marker): each row of the table from a
    hand-built line, the partial reports, ignored headers, the reset jitter, order, `text` and `short` for each
    window and missing field, no pace or advice where ruled out, the Pi advice words, a `rejected` Pi (Claude)
    window and allowed overage, the 24-hour end of a level without a reset time, `nw queue list` text and JSON,
    and a follow of a live Pi run.
  - `tests/test_pi_exec_js.py`: the extension with fake events: the header allowlist, the event, no repeat, a
    failing write, no line without events.
  - `tests/test_cursor_sdk_exec.py`: a fake rate-limit error with and without the data, and a successful run.
  - `tests/test_system_timeline.py`: a `usage` record for a non-Claude level, also with `level: null`; a level
    without a reset time, with its id and why, open while shown, ended 24 hours after its latest report and when
    another window of the same limit takes its place.
  - `tests/test_dashboard_assets.py`: `home.js` uses `label`.
  - `tests/js/page_logic.test.js`, run by `tests/test_dashboard_page_logic.py`: the strip with a fresh Claude
    level and an old Cursor level, and with Claude alone.
- `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** with the installed binaries, make one small real Pi run through `pi_exec.mjs` for
  each provider signed in (Claude, ChatGPT) and one Cursor run through `cursor_exec.py`. Compare the header,
  event and field names seen with the table (the overage header's name included), correct the parser to what was
  seen, and note names and values (no secrets) under `### Test record`. A provider that cannot be called, or a
  name that was not seen, is noted there as not confirmed.
  `python3 tools/system_map.py` exits 0.
- **Regression guard:** the SPEC-0893 tests in `tests/test_usage_levels.py` pass with no assertion removed. The
  project's gates pass.

### Test record (2026-12-29)

Ran and passing: `tests/test_usage_levels.py`, `tests/test_system_timeline.py`, `tests/test_cursor_sdk_exec.py`,
`tests/test_pi_exec_js.py`, `tests/test_dashboard_assets.py`, `tests/test_dashboard_page_logic.py`;
`node --test tests/js/pi_exec.test.js`; `python3 tools/test_tiers.py --check`; `python3 tools/system_map.py`;
`python3 tools/spec_lint.py`. The affected tests were left to gating.

- AC1: `tests/js/pi_exec.test.js` (`limits: …`, run by `tests/test_pi_exec_js.py::test_pi_exec_under_node`)
- AC2: `tests/test_cursor_sdk_exec.py::test_a_rate_limit_error_writes_its_data_before_the_result`,
  `::test_a_failure_without_limit_data_writes_no_line`, `::test_a_successful_run_writes_no_limits_line`
- AC3: `tests/test_usage_levels.py::test_pi_claude_headers_are_kept_apart_from_claude`,
  `::test_codex_headers_and_event_give_pi_chatgpt_levels`, `::test_cursor_error_data_keeps_what_it_has`
- AC4: `tests/test_usage_levels.py::test_cursor_error_data_keeps_what_it_has`, `::test_reports_that_give_no_level`
- AC5: `tests/test_usage_levels.py::test_queue_list_prints_a_pi_level_after_claudes`, `::test_order_and_labels`;
  `tests/test_system_timeline.py::test_usage_record_of_another_backend_also_without_a_percent`; the strip test in
  `tests/js/page_logic.test.js`
- AC6: `tests/test_usage_levels.py::test_words_for_every_window_and_missing_field`
- AC7: `tests/test_usage_levels.py::test_a_pi_window_of_known_length_has_pace_and_advice_naming_it`,
  `::test_the_pace_settings_follow_the_windows_length`, `::test_no_pace_or_advice_without_percent_reset_or_length`
- AC8: `tests/test_usage_levels.py::test_a_pi_window_of_known_length_has_pace_and_advice_naming_it`,
  `::test_a_rejected_pi_claude_window_counts_as_full`, `::test_pi_claude_overage_allowed_gets_no_advice`
- AC9: `tests/js/page_logic.test.js` (`home usage fact: …`)
- AC10: `tests/test_usage_levels.py::test_a_level_without_a_reset_is_shown_for_a_day_and_starts_again`;
  `tests/test_system_timeline.py::test_usage_record_without_a_reset_time_ends_a_day_after_the_latest_report`,
  `::test_usage_record_without_a_reset_time_ends_when_another_window_takes_its_place`;
  `tests/test_usage_levels.py::test_an_older_report_read_later_leaves_the_first_report_of_a_level_without_a_reset`

Manual verification (Pi 1.12.0, installed Cursor SDK):

- **Pi (ChatGPT)**, one `pi_exec.mjs` run on `openai` / `gpt-6-luna`: succeeded. Response headers seen (names):
  `access-control-expose-headers alt-svc cf-cache-status cf-ray connection date server set-cookie
  strict-transport-security transfer-encoding x-codex-turn-state x-content-type-options x-models-etag
  x-oai-request-id x-openai-proxy-wasm`. Stream event types: `response.*` only. **Not confirmed:** every
  `x-codex-{primary,secondary}-*` header and the `codex.rate_limits` event; neither was sent. This install shows
  no ChatGPT level until the provider sends one.
- **Pi (Claude)**: **not confirmed.** The Pi Anthropic login could not be refreshed (`invalid_grant`), so no call
  was answered. The `anthropic-ratelimit-unified-*` names, the overage header included, are unverified.
- **Cursor**, one `cursor_exec.py` run (`composer-2.5`): succeeded and wrote no `provider_limits` line. No limit was
  provoked. Error field names are from the installed SDK: `SdkErrorDetails.rateLimit` with `limit`, `remaining`,
  `resetEpochSeconds` (`sdk_errors_pb.d.ts`), found in an error detail, its `debug` or its `value`
  (`errors.py`, `_detail_candidates`), and `CursorAgentError.retry_after`, a duration text such as `3600s`.

### As shipped

- A Cursor report whose reset is less than 5 minutes after `written_at` is taken as a per-minute limit and gives
  no level (the SDK does not name the period).
- `x-codex-turn-state` is not written although it starts with `x-codex-`: it is an opaque session token, not a
  limit, and it was the only `x-codex-` header the real ChatGPT run returned.
- A level without a reset time keeps its `first_at` once set, so its timeline id does not move when an older
  run's stream is read later.

## Rollout / migration

No data moves; an existing `usage-levels.json` is read as it is. Levels start with the first run of the new code.
Remote workers report them after `nw workers update`.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
