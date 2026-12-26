---
id: SPEC-0673
title: "Main page leftovers: plain theme picker, visible rest of the delivered list, card text only for steps that ran, no old data shown as live"
short_title: "Main page leftovers"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
kind: feature
tags: [dashboard]
depends_on: [SPEC-0672]
source_idea: IDEA-1662
parent: none
---

## Context

Four differences remain on the dashboard main page after
[SPEC-0661](./0661-main-dashboard-page-one-screen-grid-of-running.md), seen live against
`docs/design/home-page-mockup.html`. [SPEC-0672](./0672-run-page-redesign-final-step-parity-with-the.md)
fixes the campaign page only. All paths below are under `src/nightwright/agentic/dashboard/`.

1. **Theme picker.** The base `#theme` rule (`static/app.css:95`) gives the header select a border, a
   background and a 44 px minimum height, so on the main page and the roadmap it is a tall box that
   touches the bar's edges. SPEC-0672 overrides this for `body.is-run` only. The mockup shows small
   plain muted text with a caret.
2. **Delivered list.** "N more" opens a preview that puts every delivered item in a `.ls` box capped at
   `max-height: 46vh` (`static/app.css:899`). The snapshot is not cut (`snapshot.py` passes
   `recent=None`), so at 900 px about 13 of 23 rows fit and the rest are only reachable by scrolling,
   with nothing on screen saying so.
3. **"The tests passed".** `cardModel` (`static/home.js:145-157`) falls through to that text whenever
   `progress.at` is none of spec, build, tests or review. A campaign parked before any step ran
   (IDEA-1641, $0.00) has `at: null` and gets it. It also appears at the close step of kinds that run no
   separate test step.
4. **Old data shown as live.** `SnapshotCache.peek()` (`snapshot.py`,
   [SPEC-0659](./0659-dashboard-requests-never-wait-for-a-refresh.md)) returns the previous document
   when a refresh takes longer than its short wait. The cache does no work while nobody asks, so after
   hours without a viewer the first answer is hours old, and the page counts the 200 as a fresh check.
   A tab that was hidden for hours also shows its old content without a mark, because
   `isStale()` (`static/app.js`) restarts its 60 s grace when the tab becomes visible.

## Goals / Non-goals

**Goals**
- The theme picker is plain header text with a caret on every page.
- Every delivered item is reachable in the list, and the list says when rows are out of view.
- A card never names a step that did not run or did not pass.
- A document or screen that is old is never presented as current.

**Non-goals**
- Changing which themes exist or how the choice is stored
  ([SPEC-0646](./0646-dashboard-theme-picker-in-the-header-auto-light.md)).
- Changing what counts as delivered, or the 24 hour window.
- Changing the card's step track, state words or park text.
- A background builder that keeps the snapshot warm with no viewer.

## Decision

Use SPEC-0672's picker style on all pages. Keep the delivered list complete and scrolling, and add a
count in its title and a "N more below" line. Give the snapshot's `progress` the evidence of what ran
and passed, and write card text only from that evidence. The server answers "loading" instead of
serving a document that is too old, and a page whose last successful check is too old shows the age.

## Design

### 1. Theme picker (`static/app.css`)

The base `#theme` rule becomes `border: 0; background: none; color: var(--muted)`, with the font still
inherited from the header. The `body.is-run .top select#theme` border and colour override then repeats
the base rule and is removed; the campaign page's 14 px size stays. The native caret stays (no
`appearance: none`). The 44 px minimum height stays as an invisible touch target (SPEC-0646); the focus
outline moves inside it (`outline-offset: -2px`) so it does not touch or cross the bar's edges. This
covers the main page, the roadmap and the campaign page with one rule.

### 2. Preview lists (`static/home.js`, `static/app.css`)

- The delivered preview's title is `<N> delivered in the last 24 hours`, where `N` is
  `view.delivered.length`, the number of rows in the list.
- Every preview list (`.ls`: queue, delivered, needs you, running) gets a sibling line below it,
  `.ls-more`, reading `<K> more below, scroll to see them` (`1 more below, scroll to see it`). `K` is the
  number of rows whose bottom edge is below the list's visible bottom. The line is hidden when `K` is 0.
  It is updated after the preview is placed, on the list's scroll and on each re-render (which already
  keeps the scroll position).
- `K` comes from a pure function over the row bottoms, the scroll position and the visible height, so it
  is testable without a layout engine.

The implementer first counts the buttons in the live preview's `.ls`. If there are fewer than the
header's number, the cause is in the data path, not the height cap: fix that too and record it under
*As shipped*.

### 3. Card text (`attempts.py`, `static/home.js`)

`progress()` adds two keys:

- `ran`: the stages, in `STAGES` order, that a ledger transition or the current state shows the campaign
  entered (the `visited` set it already computes, without `None`).
- `tests_passed`: walk the transitions in `seq` order, keeping the previous `to` state and ignoring
  `WAITING`. It becomes true on a transition to `REVIEWING` or `CLOSING` whose previous state is
  `GATING`, and false again on a transition to `IMPLEMENTING`, `GATING` or `TRIAGING` (new code, a new
  test run, or a failed gate, including the close step's). A park between the gate and the next step
  therefore does not count as a pass.

`cardModel`'s `why` for a card that is neither waiting nor held on a red main:

| `at` | `why` | Shown only if |
|---|---|---|
| none | No step has run yet | `progress` is available and `ran` is empty |
| spec | unchanged | always |
| build, no ended attempt | The spec was accepted | `ran` has `spec` |
| build, after a send-back | unchanged | always |
| tests | The build is ready | `ran` has `build` |
| review | The tests passed | `tests_passed` |
| close | Review passed with `<score>` | `ran` has `review`, and the last attempt has `end: null` and a score |
| close, otherwise | The tests passed | `tests_passed` |

When the condition is not met, including when `progress` carries an error, `why` is the empty string:
the card says nothing rather than guess.

### 4. Old documents and old screens (`snapshot.py`, `static/app.js`)

**Server.** `SnapshotCache.peek()` gets a hold limit: `max(60, 2 * max_stale_s)` seconds since the
document was built. It still starts the refresh and waits `wait_s` for it. If the document is then
still older than the limit, it raises `Loading` instead of returning it. If the previous refresh ended
in an error and the document is over the limit, it raises that error, so a broken builder does not read
as "loading" for ever. The existing `Loading` paths (503 with `loading: true` for `/api/snapshot` and
the stream, retried by the page, [SPEC-0663](./0663-dashboard-rebuild-in-the-background-show-loading.md))
carry it; no new response form. A watched dashboard rebuilds every `max_stale_s`, so it stays under the
limit. `get()` is unchanged.

**Page.**
- `isStale()` measures from the last successful check whenever there has been one. The `visibleSince`
  grace applies only before the first successful check.
- A page that holds a document and whose last successful check is over `STALE_S` old reads `stale` also
  while the server answers "loading": greyed content, plus the data's time. On the main page `#banner`
  is hidden (`body.home #banner` in `static/app.css`), so the alarm bar (`alarm()` in `static/home.js`)
  reads `‖ No new data for <age>. What you see is old: data as of <time>.`; `app.js` passes the
  server-clock time of the last successful check (`asOfMs()`, formatted as in the banner) to
  `home.update`. Every other page keeps the `#banner` text `No update for <N> s: data as of <time>.`
  Before the first successful check there is no data time, and the alarm bar leaves that part out.
- Becoming visible redraws the connection state at once, before the poll answers. The next successful
  check (200, 304 or stream data) clears it.

A newly opened page has no document and shows the existing loading state until the refresh is done.

## Alternatives considered

- **List without a height cap** — 23 or more rows do not fit the 680 px screen; the preview would
  scroll as a whole and hide its title.
- **Cut the list and say how many are left out** — the idea allows it, but there is nowhere else on the
  main page to see the rest.
- **Guess the card text from `at` with one more fallback** — fixes IDEA-1641 but still claims test
  passes that never happened.
- **Show the old document with its age while refreshing** — on a first open the reader takes the
  cards as current; waiting a few seconds is clearer. A tab that already shows the content keeps it,
  marked with its age.
- **Build the snapshot on a timer** — constant load for a page nobody is watching.

## Acceptance criteria

- [x] On the main page, the roadmap and the campaign page the theme select has no border and no
  background, muted text and a visible caret; its touch target is still at least 44 px high, and its
  focus outline stays inside the header bar.
- [x] With 23 delivered items, the delivered preview's title says 23, its list holds 23 rows, and all 23
  can be reached by scrolling inside the panel.
- [x] While rows are below the visible part of any preview list, a line says how many; it updates on
  scroll and is absent at the bottom and when all rows fit.
- [x] A card for a campaign parked before any step ran says "No step has run yet", not "The tests
  passed".
- [x] "The tests passed" appears only when the ledger shows a gate run followed by review or close with
  no later build, gate run or failed gate; "Review passed with N", "The build is ready" and "The spec was accepted" appear only
  under the conditions of the Design table.
- [x] A card whose `progress` is unavailable shows no claim about steps.
- [x] After more than the hold limit without a request and a refresh slower than the peek wait,
  `/api/snapshot` and the stream answer 503 `loading: true`, never the old document; once the refresh
  finishes they answer the new one.
- [x] A refresh that keeps failing on an over-limit document answers with the error, not "loading".
- [x] A tab shown again more than 60 s after its last successful check is greyed with the data's time
  (on the main page visible in the alarm bar, elsewhere in the banner) before any answer arrives, stays so while the server says "loading", and clears on the next
  successful check.
- [x] Screenshots of the live page and the mockup were compared at 1440x900, 1280x680 and 390x844,
  light and dark, and no difference in these four points remains.

## Test plan

- **Automated tests** (existing modules only, so no new speed-tier marker;
  `python3 tools/test_tiers.py --check` exits 0):
  - `tests/test_dashboard_theme.py`: the `#theme` rule has no border or background, keeps the 44 px
    minimum height and has the inset focus outline; no page-specific rule puts a box back.
  - `tests/test_dashboard_page_logic.py`: the delivered preview's title and row count with 23 items; the
    hidden-row count function (all fit, rows below, scrolled to the bottom, singular text); the card
    text table, including `at: null` with empty `ran`, a `progress` error, `close` without
    `tests_passed`, and a passed review; stale state on return to a visible tab with an old `lastOk`,
    through a 503 "loading" answer, cleared by a 200 and by a 304; on the main page the alarm bar's text,
    including the data time.
  - `tests/test_dashboard_attempts.py`: `ran` and `tests_passed` for a park before any step, a normal
    run, a failed gate, a park at the gate then resumed, a gate pass followed by a wait, a new build
    after a pass, and a failed close gate after a pass, parked with `resume_to: CLOSING`, which gives
    `tests_passed` false.
  - `tests/test_dashboard_snapshot.py`: `peek()` with an injected clock and a blocked builder, under and
    over the hold limit, after the builder finishes, and with a failing builder; `get()` unchanged.
  - Existing assertions that expect the old picker box, the visible-again grace or the exact `progress`
    keys are updated.
- **Manual verification:**
  1. Serve the dashboard from the worktree (`uv run nw serve`) on real queue data.
  2. Screenshot the main page and the mockup at 1440x900, 1280x680 and 390x844, light and dark, and
     compare the header picker, the open delivered preview and the cards. Look at the roadmap header at
     the same sizes.
  3. Open the delivered preview, count the `.ls` buttons against the header, scroll to the bottom.
  4. Leave a tab hidden for more than a minute, stop the server, show the tab: it must be greyed, and on
     the main page the data's time must be visible in the alarm bar. Start the server again: it clears.
- **Regression guard:** the affected tests pass at the queue's close gate; `python3 tools/spec_lint.py`
  exits 0.

### Test record (2026-12-26)

- Passed: `uv run pytest -q` on `tests/test_dashboard_theme.py`, `test_dashboard_assets.py`,
  `test_dashboard_page_logic.py` (runs `tests/js/page_logic.test.js`), `test_dashboard_attempts.py`,
  `test_dashboard_snapshot.py`, `test_dashboard_cache.py`, `test_dashboard_layout.py`,
  `test_dashboard_page.py`, `test_dashboard_stream.py`, `test_dashboard_server.py`,
  `test_dashboard_roadmap.py`, `test_dashboard_readonly.py` and `test_dashboard_flow_cards.py`;
  `python3 tools/test_tiers.py --check`. The affected tests were left to gating.
- Manual (the worktree's dashboard on a loopback port over the real queue data, headless
  Chromium; `make_server` rather than `nw serve`, so the running service's `server.json` was not
  touched):
  - Live page and mockup compared at 1440x900, 1280x680 and 390x844, light and dark; roadmap
    header at the same sizes. Picker on the main and campaign pages: no border, transparent, muted,
    native caret, 44 px high, focus outline at -2 px.
  - Delivered preview: title 32, 32 rows (the finished total was 32 too, so no data was cut), "19
    more below" at 900 px and "23" at 680 px, nothing at the bottom, panel inside the viewport. The
    phone layout lists the delivered items on the page and had no "more" button.
  - Tab marked hidden (by overriding `visibilityState`), server stopped for 65 s, tab shown: greyed,
    alarm bar with the data's time; server started again: cleared.

After the review (same day): tests added for the 60 s floor of the hold limit, an error older
than a later build, a build that exits, the list line on a re-render and in the other three
lists, its hiding rules, clearing through the stream and the page before its first answer.
Passed: `test_dashboard_snapshot.py`, `test_dashboard_assets.py`, `test_dashboard_page_logic.py`,
`test_dashboard_live.py`, `test_dashboard_page.py`, `test_dashboard_cache.py`,
`test_dashboard_attempts.py`. `test_one_failing_builder_is_one_error_section` (a `build()` test
this change does not touch) failed once beside other modules and passed in six runs of its file.

### As shipped (2026-12-26)

- The roadmap cache is a `SnapshotCache`, so the hold limit applies to `/api/roadmap` too; the
  page already handles its `loading` answer.
- `peek()` also rebuilds a document that only the wall clock calls too old (after a suspend
  nothing is due by the monotonic clock, and `get()` would not rebuild it).
- `.ls-more` has a `min-height`: with no text at the bottom the line had no height and the preview
  shrank by it.
- The SPEC-0663 page test of a held snapshot under "loading" now expects `stale` after 60 s.
- A refresh error older than the last successful build (by the stream or the warm-up) is not
  raised again; a build that ends in `SystemExit` is raised as an error.
- The theme list's option colours moved from the campaign page's rule to `#theme option`, so the
  open list looks the same on every page.

## Clock Log

## Rollout / migration

No data moves. The new `progress` keys are additive. Restart `nw serve` after the merge.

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
