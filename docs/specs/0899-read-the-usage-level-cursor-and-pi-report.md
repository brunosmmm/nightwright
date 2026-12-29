---
id: SPEC-0899
title: "Read the usage level Cursor and Pi report"
short_title: "Cursor and Pi usage levels"
status: proposed
owner: user
created: 2026-12-29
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
| `anthropic-ratelimit-unified-{5h,7d}-{utilization,reset,status}` | `pi/claude` | `Pi (Claude)` | `five_hour`, `seven_day` |
| `x-codex-{primary,secondary}-{used-percent,window-minutes,reset-at,reset-after-seconds}`, or the same fields under `event.primary` / `.secondary` | `pi/chatgpt` | `Pi (ChatGPT)` | from the minutes |
| Cursor `error` | `cursor` | `Cursor` | `rate_limit` |

- Window from minutes: 300 is `five_hour`, 10080 is `seven_day`, else `<N>m`, named `N-hour limit` (whole
  hours) or `N-minute limit`. Without minutes: `primary` and `secondary`, named so. A window up to a day takes
  the 5-hour pace settings and time format, a longer one the weekly ones.
- A Pi level is never merged with the `claude` level, even if it is the same account.
- Claude's utilization is 0 to 1 and Codex's `used_percent` 0 to 100. Cursor's percent is
  `(limit - remaining) / limit × 100`, only when both are there.
- Reset: the reported time; else `written_at` plus `reset-after-seconds` or a `retry_after` given in seconds. A
  computed reset within 120 seconds of the stored one is the same window.
- A report with a reset time and no percent is kept and shown as `Cursor rate limit resets 2:20 am`. One with a
  percent and no reset time is shown without reset words and dropped 24 hours after it was reported. One with
  neither is ignored. No percent means no pace and no advice.
- `x-ratelimit-*` headers and Pi's `retry-after` stay in the stream line and give no level.
- The `rate_limit` window has no pace line and no advice.

`follow` and `note_run` read these lines unchanged, so live local runs and finished remote runs are covered. A
remote worker needs code with this spec to write them.

### Showing

`view` orders `claude`, `cursor`, `pi/chatgpt`, `pi/claude`, shorter windows first within each. Entries get
`label` (the words above); `percent` and `reset_at` may be null. `nw queue list`, the dashboard's `usage`
section and the timeline's `usage` records take them as they take Claude's; a record without a percent has
`level: null`. `static/home.js` names a backend with `label` when the entry has one, inside the same status
strip fact.

## Alternatives considered

- **Ask Cursor's or ChatGPT's account pages for the level** — a request of its own, which the parent work rules
  out.
- **Force Pi's codex provider to SSE to see headers** — changes how runs talk to the provider.
- **Work out a Cursor level from recorded cost** — an estimate, not what Cursor reports.

## Acceptance criteria

- [ ] A Pi run writes a `provider_limits` line for the matching response headers and for a `codex.rate_limits`
      event; no other header and no secret is written, an unchanged report is not repeated, and a failing write
      leaves the run's result as it was.
- [ ] A Cursor run that fails with rate-limit data writes it as a `provider_limits` line before its result; a
      failure without such data, and a successful run, write none.
- [ ] From such lines nw keeps the Pi (Claude), Pi (ChatGPT) and Cursor levels apart from Claude's own, with the
      reported percent and reset time, and no subprocess or request is made.
- [ ] A report with only a reset time or only a percent shows just that; one with neither, and a per-minute
      `x-ratelimit-*` header, give no level.
- [ ] `nw queue list` and its `usage` payload, the dashboard's status strip and the timeline show these levels,
      with Claude's entries first and unchanged in their words.
- [ ] Pace and advice appear for a Pi window with enough points by SPEC-0893's rules, and never for Cursor's
      rate limit or a level without a percent.

## Test plan

- **Automated tests:**
  - `tests/test_usage_levels.py` (extended, keeps its one `fast` marker): each row of the table from a
    hand-built line, the partial reports, ignored headers, the reset jitter, order and words, no pace or advice
    where ruled out, `nw queue list` text and JSON, and a follow of a live Pi run.
  - `tests/test_pi_exec_js.py`: the extension with fake events: the header allowlist, the event, no repeat, a
    failing write, no line without events.
  - `tests/test_cursor_sdk_exec.py`: a fake rate-limit error with and without the data, and a successful run.
  - `tests/test_system_timeline.py`: a `usage` record for a non-Claude level, also with `level: null`.
  - `tests/test_dashboard_assets.py`: `home.js` uses `label`.
- `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** with the installed binaries, make one small real Pi run through `pi_exec.mjs` for
  each provider signed in (Claude, ChatGPT) and one Cursor run through `cursor_exec.py`. Compare the header,
  event and field names seen with the table, correct the parser to what was seen, and note names and values (no
  secrets) under `### Test record`. A provider that cannot be called is noted there as not confirmed.
  `python3 tools/system_map.py` exits 0.
- **Regression guard:** the SPEC-0893 tests in `tests/test_usage_levels.py` pass with no assertion removed. The
  project's gates pass.

## Rollout / migration

No data moves; an existing `usage-levels.json` is read as it is. Levels start with the first run of the new code.
Remote workers report them after `nw workers update`.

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
