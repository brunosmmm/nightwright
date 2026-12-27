---
id: SPEC-0777
title: "Draw the forecast on the dashboard: landing times on cards, queue rows, hovers and the roadmap"
short_title: "Forecast on the dashboard"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
source_idea: IDEA-1795
parent: SPEC-0651
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling, dashboard]
depends_on: [SPEC-0740]
---

## Context

[SPEC-0740](./0740-record-forecasts-explain-changes-check-accuracy.md) records forecasts and
serves them in the web API. In `/api/snapshot` and `/api/roadmap`, a campaign row carries
`forecast`: `{low, high, no_time, main_red, samples, changed}` or null. A top-level `forecast`
carries `{generated_at, stale, accuracy}`. No page draws any of it, so the human reads landing
times only with `nw queue forecast`.

The human approved a mockup on 2026-12-27: `docs/design/time-and-order` (`README.md`, `build.py`,
`mock.js`) on the branch `time-order-mockup`. It has the words and places. The live layout stays:
only what the mockup adds is added. Its built page and captured data hold real idea text and are
never committed.

## Goals / Non-goals

**Goals**
- The home page and the roadmap page say when a campaign is expected to land.
- A hover says why there is no time.
- Words and places are those of the approved mockup.

**Non-goals**
- Where the time goes: `held up N%`, `of it waiting`, `Time so far` (IDEA-1799).
- Queue order suggestions (IDEA-1792), reordering by hand (IDEA-1868) and automatic reordering
  (IDEA-1793), although the same mockup draws some of them.
- A landing time on the run page, on delivered rows, on `S` cards, in the whole-queue list, in the
  list of items folded out of the grid, or on the roadmap's bars and panel: the mockup draws none
  there.
- Giving a time to more campaigns, or changing how a time is computed or recorded.

## Decision

The pages draw the `forecast` their rows already carry. A time reads `lands HH:MM to HH:MM` on
cards, queue rows and roadmap blocks. The card hover and the queued row hover get a section
`Expected to land` with the range, or `No time yet: <why>`. The only server change is one additive
flag, so that the page can say the mockup's words `something ahead of it is parked` only when that
is true.

Change reasons and the past error are not in the approved mockup. They are a split remainder.

## Design

### 1. Words (`dashboard/static/worknames.js`)

Two pure functions, shared by `home.js` and `app.js`:

- `landsText(forecast)`: `HH:MM to HH:MM` from `low` and `high`, in the viewer's local time (not a
  slice of the UTC text, as the mockup's script does). Null when `forecast` is null or `low` or
  `high` is missing or unreadable. No date is shown, also for a time on another day.
- `noTimeText(forecast)`: null when `forecast` or `no_time` is null. Else by `no_time.reason`:

| reason | words |
|---|---|
| `parked` | it is parked |
| `held` | it is held |
| `blocker_no_time`, `no_time.parked` true | something ahead of it is parked |
| `blocker_no_time` | something ahead of it has no time yet |
| `blocker_not_scheduled` | it waits for work that is not queued |
| `no_slot` | no campaign slot frees up for it |
| `too_little_history` | too few past campaigns to judge by |
| `main_red_beyond_history` | main has been red longer than usual |
| `runner_not_running` | no runner is running |
| any other | `no_time.text` |

A null `forecast` (no record yet, or a latest file that is `stale` or missing, which serves no
campaigns) draws nothing anywhere.

### 2. The flag (`agentic/forecast.py`)

In `forecast.build`, a `no_time` with reason `blocker_no_time` gains `parked: true` or `false`:
true when a campaign with reason `parked` is reachable from this one through the jobs' `after`
sets, directly or through other blockers. `reason` and `text` do not change, so
`forecast_log` sees no change and records no new event. The CLI's text does not change.

### 3. Home page (`dashboard/static/home.js`, `app.css`)

`cardModel` and `queueWaits` carry the row's `forecast` into the card and the queue row.
`gridLayout` gives cards one of three densities, `L`, `M` or `S`, passed to `card` as `d`. The time
on a card depends on `d` only, not on whether the page is on a phone.

- **Card `d === "L"` (full size):** the third line becomes a row: the text there now (`third`, or
  the hold tag), and `lands …` muted at its right.
- **Card `d === "M"` (the medium desktop card and every phone card):** the same, `lands …` at the
  right of the third line.
- **Card `d === "S"`:** it has no third line and shows no time; its hover has `Expected to land`.
  The mockup draws none on it either.
- **Queued row, two lines:** `lands …` at the right of the second line, on rows with `identity`.
- **Queued row, one line:** `lands …` muted after the wait words.
- **Card hover:** `Expected to land` before `Cost`: the range in bold without the word `lands`, or
  `No time yet: <why>` muted. With neither, no heading.
- **Queued row hover:** the same section between `Waits for` and `Place in the queue`.

Without a time, cards and rows add no element. Parked items under "needs you" keep their hovers.
The CSS adds only what keeps the time at the right (the mockup's `.tom-land` rule, named
`.land`).

### 4. Roadmap page (`dashboard/static/app.js`, `paintBlock`)

A block whose row has a time and has state words appends `, lands HH:MM to HH:MM` to its
`road-state`. A block without words or without a time is unchanged.

## Alternatives considered

- **Draw change reasons and the past error now, in the hovers** — the approved mockup has
  neither, and the human asked for only what it adds.
- **Show `no_time.text` as it is** — it names campaign ids and reads as CLI output.
- **Always say "something ahead of it is parked" for `blocker_no_time`** — false when the blocker
  has no time for another reason.
- **Find the parked blocker in the page** — the page lacks the blocker graph, and reading ids out
  of `no_time.text` breaks with its wording.

## Acceptance criteria

- [x] `landsText` returns local `HH:MM to HH:MM` for a forecast with `low` and `high`, and null
      for null, a missing bound or an unreadable bound.
- [x] `noTimeText` returns the words of the table for every listed reason, `no_time.text` for an
      unlisted one, and null without `no_time`.
- [x] A campaign blocked directly or through a chain by a parked one gets `no_time.parked: true`;
      one blocked only by campaigns without a time for other reasons gets `false`; `reason` and
      `text` are as before.
- [x] A card of density `L` and of density `M` (desktop and phone) shows `lands …` at the right of
      the third line; a card of density `S` adds no element.
- [x] A queued row shows `lands …` in the two-line and in the one-line form.
- [x] The card hover and the queued row hover show `Expected to land` with the range or
      `No time yet: <why>`, at the places of section 3.
- [x] A roadmap block with state words and a time reads `<words>, lands HH:MM to HH:MM`.
- [x] With `forecast` null on every row, or absent (an older server), the home page and the
      roadmap page draw the same elements as before this change.
- [x] With forecasts on all rows, the home page layout tests pass at their existing sizes: no
      sideways scrolling, and the home page still fits where it fit before.
- [ ] (post-merge) The live home page and roadmap page show the recorded times.
      Check: with the runner and dashboard on the merged code, compare a running card of density `L` or `M`, a queued
      row and a roadmap block with `<data_dir>/forecast/latest.json`, in local time.

## Test plan

- **Automated tests** (all extend existing modules, so no new speed-tier marker):
  - `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`), on the fake DOM:
    the two word functions, including every row of the table; cards (`L`, `M` on desktop and phone, and `S`), queued rows
    (both forms), both hovers and a roadmap block with a time, without one and with
    `forecast` null or absent. Times are expected through the same local-time formatting, so the
    test does not depend on the time zone.
  - `tests/test_forecast.py`: the `parked` flag for a direct blocker, a chain, and a blocker with
    another reason.
  - `tests/test_dashboard_layout.py`: the existing home page sizes with a forecast on every
    campaign and queued row.
- **Manual verification:** open the built mockup beside the worktree's pages and compare the
  words and places of sections 3 and 4. The post-merge check covers live data.
- **Regression guard:** the existing dashboard page, asset, snapshot and forecast tests pass
  unchanged; `python3 tools/spec_lint.py` exits 0; `python3 tools/test_tiers.py --check` exits 0.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_dashboard_page_logic.py`: one run found a wrong case in the new
  roadmap test; after the fix, `-k under_node` passed (the node page logic tests).
- `uv run pytest -q tests/test_forecast.py tests/test_forecast_log.py`: 74 passed.
- `uv run pytest -q tests/test_dashboard_layout.py`: 81 passed, the home page sizes with and
  without forecasts.
- `uv run pytest -q tests/test_dashboard_assets.py tests/test_dashboard_server_assets.py
  tests/test_dashboard_snapshot.py`: 98 passed.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0.
- Manual: compared the words and places with `mock.js`, `build.py` and `README.md` on
  `time-order-mockup`; looked at headless screenshots of the home page, both hovers and the
  roadmap with a fixture forecast.
- The affected tests were left to gating.

### As shipped (2026-12-27)

As designed, with one addition in `home.js` and `app.css`. A landing time can wrap a two-line
queued row to another line, and the fixed row tracks did not grow for it, so rows overlapped.
When a queued row has a time, the two-line rows (not on a phone) now take their content's height,
never less than before. Rows that no longer fit are counted in `more`, so a full queue panel can
show fewer rows than without times. A queue without times is laid out as before.

## Rollout / migration

No data moves and both schema names stay. The flag appears once the runner runs the new code and
has computed once; until then `blocker_no_time` reads `something ahead of it has no time yet`.

## Split remainders

- IDEA-1879 — Show why a landing time moved and how past forecasts did — on the home page and the roadmap page, a campaign's last change reasons (`forecast.changed`) and the past error (`forecast.accuracy`), which the web API already carries; the approved mockup of 2026-12-27 draws neither, so it starts with a mockup the human approves (needs: this) (project: Meta-Tools)

## Post-merge checks

- AC10 — pending — IDEA-1795-20261227-d9b5 — with the runner and dashboard on the merged code, compare a running card of density `L` or `M`, a queued row and a roadmap block with `<data_dir>/forecast/latest.json`, in local time.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
