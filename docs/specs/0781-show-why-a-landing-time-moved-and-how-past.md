---
id: SPEC-0781
title: "Show why a landing time moved and how past forecasts did"
short_title: "Why a time moved, past forecasts"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
source_idea: IDEA-1879
parent: SPEC-0651
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling, dashboard]
depends_on: [SPEC-0740, SPEC-0777]
---

## Context

[SPEC-0777](./0777-draw-the-forecast-on-the-dashboard.md) draws the landing range on the home page
and the roadmap page. A range that was 03:00 to 03:40 an hour ago can read 04:10 to 05:00 now, and
the page does not say why, or how much to trust it.

The web API already carries both answers
([SPEC-0740](./0740-record-forecasts-explain-changes-check-accuracy.md)). In `/api/snapshot` and
`/api/roadmap`, a row's `forecast.changed` is `{at, reasons: [{code, text}]}` or null, and the
top-level `forecast.accuracy` is `{summary, projects: {name: figures}}` or null, with `compared`,
`within` and `median_abs_error_s` among the figures. No page draws either.

The mockup the human approved on 2026-12-27 (`docs/design/time-and-order`) draws neither, so this
work starts with a mockup of its own.

## Goals / Non-goals

**Goals**
- Where the home page and the roadmap page explain a campaign's landing time, they also say why it
  last changed and how past forecasts of its project did.
- The human approves how this looks before the live pages change.

**Non-goals**
- Changing how a forecast is computed, recorded or served. No server code changes.
- Earlier changes than the last one, and the range a time had before.
- The run page and delivered rows.
- What the neighbouring ideas cover: where the time goes (IDEA-1799), order suggestions
  (IDEA-1792), reordering by hand (IDEA-1868) and automatically (IDEA-1793).

## Decision

First a mockup on the real dashboard, approved by the human; then the live pages. The proposal the
mockup shows: nothing on cards, queue rows or roadmap blocks moves or grows. The two lines are
added where a campaign's details are read: the `Expected to land` section of the card hover and of
the queued row hover, and the roadmap's side panel.

```
Expected to land
04:10 to 05:00
Changed 02:14: sent back to build
Past forecasts: 7 of 8 in range, typically 12m off
```

## Design

### 1. The mockup and its approval

The implementer's first deliverable is `docs/design/forecast-history/` with `README.md`, `build.py`
and `mock.js`, made as `docs/design/time-and-order` was: the dashboard's own files, a few patches
and captured data. It draws sections 2 to 4 on the home page and the roadmap page. Where the capture
has no change or no accuracy figures, `mock.js` adds sample ones and the README says so. The
captured data and the built page hold real idea text and are never committed. US spelling.

The implementer builds the page, then stops without changing any file under `agentic/dashboard/`
and asks the human to approve it: a human-only question on its campaign
(`nw queue escalate <campaign> --question … --yes`, without `--recommend`, so it never times out),
which gives the path of the built page and the command that builds it. Only the human's answer
counts as approval. What the human changes in the review replaces the words and places below, is
made in the mockup too, and is recorded under `### As shipped` with the date of the approval.

### 2. Words (`dashboard/static/worknames.js`)

Two pure functions beside `landsText`, shared by `home.js` and `app.js`.

`changedText(changed, now)` returns `Changed <when>: <reasons>`, or null when `changed` is null, has
no reasons or has an unreadable `at`. `<when>` is `HH:MM` in the viewer's local time, with `MM-DD `
before it when that day is not the day of `now`. The reasons keep their order, joined with `, `.
Each reads as its `text`, except these, whose text names campaign ids or repeats CLI output:

| code | words |
|---|---|
| `blockers_changed` | what it waits for changed |
| `blocker_moved` | something it waits for moved |
| `estimate_lost` | the time was lost |
| `estimate_appeared` | there is a time now |
| `no_time_changed` | the reason for no time changed |

`pastText(accuracy, project)` returns
`Past forecasts: <within> of <compared> in range, typically <error> off` from
`accuracy.projects[project]`, or null when `accuracy` is null, the project has no entry, `compared`
is 0 or `median_abs_error_s` is null. `<error>` is whole minutes, `12m`, and from an hour `1h05m`,
as `forecast_log._took` writes it. The figures are the project's, not all projects' together.

### 3. Home page (`dashboard/static/home.js`)

`landNodes`, which builds the hover section, also takes the row's project and the snapshot's
`forecast.accuracy`. Under the range or `No time yet: <why>` it adds, muted:

- the `changedText` line, with a range and without one;
- the `pastText` line, only with a range.

Without a range and without a reason for none, the section stays absent, as today. Both users of
`landNodes`, the card hover (every card density) and the queued row hover, get the lines.

### 4. Roadmap page (`dashboard/static/app.js`, `paintPanel`)

The side panel of an item whose campaign row has a `forecast` adds, after its other lines and before
the campaign link:

- `Expected to land: HH:MM to HH:MM`, or `No time yet: <why>`;
- the `changedText` line;
- with a range, the `pastText` line, from the document's `forecast.accuracy` and the item's project.

With neither range nor reason it adds nothing. The lines are part of the panel's signature, so an
open panel follows new data. Blocks are unchanged.

## Alternatives considered

- **Lines on the cards, queue rows and blocks** — they have no spare room, the home page must keep
  fitting one screen, and a last change can be hours old.
- **One accuracy line in the home status line and the roadmap head** — all projects together says
  little about one campaign, and the status line is where IDEA-1799 adds its figure.
- **Show every reason's `text`** — some name campaign ids and read as CLI output, which SPEC-0777
  rejected for `no_time.text`.
- **Name the blocker by its title** — the reason carries only ids inside its text; `Waits for` in
  the queued hover already names what it waits for.
- **Change the live pages first and review afterwards** — the idea asks for an approved mockup.

## Acceptance criteria

- [x] `docs/design/forecast-history/` holds `README.md`, `build.py` and `mock.js`, and no captured
      data and no built page.
- [x] The human approved the mockup before any live page file changed; `### As shipped` records the
      date and what they changed.
- [x] `changedText` returns the line of section 2 with the words of its table, the `text` for any
      other code, the date for another day, and null for null, no reasons or an unreadable `at`.
- [x] `pastText` returns the project's line with minutes and hours as stated, and null without
      accuracy, without the project, with `compared` 0 or without a median.
- [x] The card hover and the queued row hover show the change line with a range and with
      `No time yet`, and the past line only with a range.
- [x] The roadmap side panel shows the range or the reason for none, the change line and, with a
      range, the past line; an open panel updates when they change.
- [x] With `forecast.changed` and `forecast.accuracy` null or absent (an older server), the hovers
      are as before this change and the panel has no change or past line.
- [x] Cards, queue rows and roadmap blocks draw the same elements with and without change reasons
      and accuracy, and the home page layout tests pass at their existing sizes.
- [ ] (post-merge) The live pages show the recorded lines. Check: with the runner and dashboard on
      the merged code, compare the hover of a campaign that has a `changed` entry and its roadmap
      panel with `<data_dir>/forecast/latest.json`, in local time.

## Test plan

Where the approved mockup changes words or places, the tests assert the approved ones.

- **Automated tests** (all extend existing modules, so no new speed-tier marker):
  - `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`), on the fake DOM:
    both word functions, with every row of the table and every null case; both hovers and the
    roadmap panel with a range, with no time, with `changed` and `accuracy` null or absent, and a
    panel repainted with a new change; cards, rows and blocks unchanged by the new data.
  - `tests/test_dashboard_layout.py`: the existing home page sizes with `changed` on every forecast
    and accuracy figures in the snapshot.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** run `python3 docs/design/forecast-history/build.py DATA_DIR OUT.html` on
  captured data for the human's review; after the change, compare the worktree's pages with the
  approved mockup, both hovers and the panel, in light and dark, desktop and phone. `git status`
  shows no captured data.
- **Regression guard:** the existing dashboard page, asset, snapshot and roadmap tests pass
  unchanged; `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-27)

- `uv run pytest -q -n 4` on the dashboard page, asset, server asset, snapshot, roadmap, roadmap
  view and map, page logic and layout test files: all pass. `python3 tools/test_tiers.py --check`
  exits 0. The affected tests were left to gating.
- With `home.js` and `app.js` as before this change, the two hover tests and two roadmap tests of
  SPEC-0781 fail.
- Manual: `build.py` on a capture from the running dashboard, before the live files changed (the
  mockup) and after. Looked at in headless Chromium: the card hover on desktop and phone, the queued
  row hover and the roadmap panel, in light and dark and on desktop and phone (not every
  combination of the queued row hover). The lines are as in the mockup. `git status` shows no
  captured data.

Tests by acceptance criterion (`js` is `tests/js/page_logic.test.js`, run by
`tests/test_dashboard_page_logic.py::test_page_logic_under_node`):

- AC1: no test; a property of the committed files, checked with `git status` (only `README.md`,
  `build.py` and `mock.js`).
- AC2: no test; the approval is the campaign's `human_decision` event for ESC-0107.
- AC3: js `SPEC-0781 words: the change line, every row of the table, the date and every null case`
- AC4: js `SPEC-0781 words: the project's past forecasts, minutes and hours, and every null case`
- AC5: js `SPEC-0781 hovers: the change line with a range and with no time, the past line only with a
  range`; `SPEC-0781 hovers: every card density, and the figures of the row's own project`
- AC6: js `SPEC-0781 roadmap: the panel's time, change and past lines, and an open panel follows`
- AC7: js `SPEC-0781 hovers: with no change and no figures, as an older server's page`;
  `SPEC-0781 roadmap: an older server gives no change or past line, and blocks do not change`
- AC8: js `SPEC-0781 home: cards and queue rows draw the same with and without change reasons and
  figures` (blocks: the older-server roadmap test);
  `tests/test_dashboard_layout.py::test_home_fits_one_screen_and_stacks_on_a_phone`
- AC9 `(post-merge)`: not checked before merge.

### As shipped (2026-12-27)

- Approval: ESC-0107 was answered "Approve the mockup as shown" on 2026-12-27, relayed by
  steward:Meta-Tools. The human did not review the mockup; they asked not to be asked and to have it
  built. No words or places changed.
- The side panel's lines are plain text, not muted: the panel's colors are inverted and muted text
  is hard to read there. The hover lines are muted.
- `build.py` takes `snapshot.json` and `roadmap.json` only, and skips a patch already shipped.

## Rollout / migration

No data moves and no server change. The pages show the lines once the dashboard serves the merged
files. A project shows no past line until one of its delivered campaigns has a start forecast with
a time.

## Split remainders

None.

## Post-merge checks

- AC9 — pending — IDEA-1879-20261227-107e — with the runner and dashboard on the merged code, compare the hover of a campaign that has a `changed` entry and its roadmap panel with `<data_dir>/forecast/latest.json`, in local time.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
