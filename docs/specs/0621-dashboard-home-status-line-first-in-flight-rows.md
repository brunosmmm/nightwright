---
id: SPEC-0621
title: "Dashboard home: status line first, in-flight rows, collapsed delivered strip, deduplicated recent events"
status: done
owner: user
created: 2026-12-22
updated: 2026-12-22
kind: feature
source_idea: IDEA-1546
depends_on: [SPEC-0620]
tags: [dashboard]
parent: none
---

## Context

The dashboard home (`src/nightwright/agentic/dashboard/static/index.html`, `app.js`) stacks six
equal cards: Flows, Needs you, Counts, Active, Health, Recent events.

- The Flows grid ([SPEC-0610](./0610-flow-v2-run-cards-on-the-dashboard.md)) gives every delivered
  campaign a card as large as a parked one, so one parked campaign is lost among them.
- An active campaign appears twice, in Flows and in Active.
- The Counts line is a list of numbers that includes zeros.
- `renderEvents` prints `type label` and then `summary`, which begins with the same text.
- `queue.dashboard_payload` cuts `delivered` to 5 rows and then reports `totals.delivered` as the
  length of that cut list. That list also holds abandoned campaigns. The page therefore cannot
  say how many campaigns were delivered.

[SPEC-0620](./0620-dashboard-colour-tokens-one-meaning-per-hue-time.md) gave the page its colour
tokens. This spec changes the layout and uses those tokens as they are.

## Goals / Non-goals

**Goals**
- The first thing on the home page says, in words, how much is running, waiting, parked and
  delivered.
- Each campaign in flight is one row holding everything the home page says about it.
- Finished campaigns take one line until the reader opens them.
- Each recent event is printed once.
- Health and recent events read as a footer.

**Non-goals**
- No change to the drilldown, roadmap or aggregate views, or to the header (dot, reason, live
  chip, banner).
- No change to the Needs you inbox or to how answers are sent.
- No new colour, token or legend entry.
- No change to the CLI or TUI output, to park classification or to health derivation.
- No change to the 5-row limit on `delivered`, and no longer time window.

## Decision

The home page is, from top to bottom: **status line** and spend, **Needs you**, **In flight**,
**Delivered strip**, **footer** (Health, Recent events).

- The status line is built from the rows the page shows, so the two cannot disagree.
- In flight merges the Flows and Active cards: one full-width row per campaign that is not
  finished and not queued. The Counts and Active cards are removed.
- The Delivered strip is a `<details>` element, closed by default, with compact entries and no
  flow graphs. This replaces the delivered cards of SPEC-0610.
- A recent event is one line: its time and its `summary`.
- The snapshot gains one additive key, `totals.finished_by_state`, so the delivered count is true
  above 5.

## Design

### Page structure (`static/index.html`)

Inside `<main id="main">`, so the whole home still greys when stale, in this order:

1. `<p id="statusline" class="statusline">`, then `<div id="spend">`.
2. The **Needs you** card (`#needs`), unchanged.
3. A card headed **In flight** with the existing `#agg-link` and `<div id="flow">`.
4. `<details id="done-card" class="card">` with `<summary id="done-summary">` and
   `<div id="done">`. No `open` attribute.
5. `<footer id="foot">` with the headings **Health** (`#health`) and **Recent events**
   (`#events`).

`#counts`, `#active` and their cards are deleted. The legend and the other views stay as they are.

### Home model (`static/app.js`)

A pure function `homeModel(snap)`, exported with the other helpers, returns
`{ inflight, done, failed, line, doneSummary }`.

A campaign belongs to the first list that holds it, in the existing `FLOW_LISTS` order
(`needs_you`, `active`, `conductor_handling`, `waiting`, `delivered`). So a campaign whose park is
only requested stays **running** until it is `PARKED`.

| First list | Bucket |
|---|---|
| `active` | running |
| `waiting` | waiting |
| `needs_you`, `conductor_handling` | parked |
| `delivered` | done (strip, not a row) |

`inflight` holds the non-delivered rows in `FLOW_LISTS` order. `done` holds the delivered rows in
snapshot order (newest first). `failed` holds the lists that are `{error}`.

**Status line.** Parts joined by ` · `, in this order:

| Part | Shown |
|---|---|
| `N running` | N > 0 |
| `N waiting` | N > 0 |
| `N parked`, plus ` (M need you)` (`(1 needs you)`) for M > 0 parked rows from `needs_you` | N > 0 |
| `nothing in flight` | the three above are all zero and no in-flight list failed |
| `N queued` | `totals.ready` > 0 |
| `N blocked` | `totals.blocked` > 0 |
| `D delivered in the last 24 h`, or `none delivered in the last 24 h` | always |

- `D` is `MERGED` + `HANDED_OFF` from `totals.finished_by_state`.
- If `active` or `waiting` failed, its part reads `running unknown` or `waiting unknown`; if
  `needs_you` or `conductor_handling` failed, `parked unknown`.
- If `totals` failed, the queued and blocked parts are left out and the last part reads
  `delivered unknown`.
- The first letter of the line is upper-cased.

`#spend` keeps its current `spend today $x` text, and shows the `totals` error line when `totals`
failed.

### In-flight rows

`#flow` holds one `div.flight-row` per `inflight` entry, with two children:

- the existing flow card (`flowCard`): title link, mini flow graph, badge, loop text, caption;
- `div.flight-facts`:
  - for a row from `active`: the state, `activityNode`, `costNode`, `age …`;
  - for a parked row: `costNode`, `parked …` from `park_age_s`;
  - for a waiting row: `costNode`, `waiting …` from `waiting_s`.

`flowSig` keeps guarding the row and card nodes, so focus survives ticks. The facts blocks are
refilled on every render, because `render()` resets `st.ages`; they hold nothing focusable. The
row builders pass `activity`, `cost_usd`, `cap_usd`, `age_s`, `park_age_s` and `waiting_s` to the
facts and keep them out of `flowSig`.

With no in-flight row and no failed list, `#flow` says `Nothing in flight.`. A failed in-flight
list is one muted `name: error` line in `#flow`.

CSS: `#flow` becomes one column. A `.flight-row` puts card and facts side by side from 40rem up
and stacks them below that. `.flight-row .flow-graph` has `max-width: 28rem`, so a full-width row
does not enlarge the graph. `renderActive` and `renderCounts` are removed (the spend part of the
latter stays).

### Delivered strip

- `#done-summary` reads `Delivered in the last 24 h: D`, followed by ` · A abandoned` when A > 0
  and ` · latest K shown` when the three state counts add up to more than the K entries. If
  `totals` failed it reads `Delivered: latest K shown`. If `delivered` failed it reads
  `Delivered: unavailable`, and `#done` holds the muted error line.
- `#done` holds one entry per `done` row: a link with the title (label and spec id, as on cards),
  the word from `DONE_WORDS`, and the cost. No flow graph. Entries wrap horizontally. With no
  rows it says `Nothing finished.`.
- Only the summary text and the children of `#done` are replaced on a render, so a strip the
  reader opened stays open.

### Recent events

`renderEvents` adds two nodes per event: `span.when` (as now) and `span.what` holding
`e.summary`, or `type label` when `summary` is empty. The muted second paragraph is removed. The
20-event limit and newest-first order are unchanged.

### Footer

`#foot` has no card background or border. Its text is `--muted` at `0.85rem`, with a top rule in
`--line`. Error lines and the words `down`, `stale lease` and `not running` stay in the text as
now.

### Snapshot (`agentic/queue.py`, `dashboard_payload`)

Before `delivered` is cut to `recent`, count its rows by state into
`totals.finished_by_state`: `{"MERGED": n, "HANDED_OFF": n, "ABANDONED": n}`, all three keys
always present. `totals.delivered` and `by_project` keep their current meaning. `snapshot.build`
already copies `totals`, so `nw.dashboard.v1` carries the key with no schema version change.

## Alternatives considered

- **Count the `delivered` rows in the page** — never says more than 5, and counts abandoned
  campaigns as delivered.
- **Raise the 5-row limit** — changes `nw queue watch` and grows every snapshot, when only a
  number is needed.
- **Keep flow graphs in the strip** — the graphs are what made finished work outweigh a park.
- **Keep the Active card beside the rows** — the same campaign stays listed twice.
- **Drop `summary` from the event line instead** — `summary` carries the park reason or state,
  which `type label` does not.
- **Hide Health in a collapsed section** — a runner that is down should be readable without a
  click.

## Acceptance criteria

- [x] The first element of `main` is the status line, and the home sections follow in the order
  given under Page structure; there is no Counts or Active card.
- [x] The status line matches the part table for: a mix of running, waiting and parked
  campaigns; one and several parks needing the human; nothing in flight; queued and blocked work;
  and a failed list or failed `totals`.
- [x] A campaign listed in both `active` and `conductor_handling` counts once, as running, and
  has one row.
- [x] Every unfinished, unqueued campaign in the snapshot has exactly one row in `#flow` with its
  card and the facts listed for its list; no delivered campaign has a row there.
- [x] A row's ages keep ticking after renders that do not rebuild its card, and a focused card
  keeps focus across them.
- [x] The Delivered strip is closed on load, stays open after a new snapshot once opened, and
  holds no flow graph.
- [x] With more than 5 campaigns finished in 24 hours, `totals.finished_by_state` counts them
  all, and the status line and strip summary give that delivered number without counting
  abandoned campaigns.
- [x] Each recent event shows its summary text once.
- [x] Health and Recent events are in the footer, styled as described.
- [x] No `style` attribute, `<style>` element or `innerHTML` is added, and `--c-wait` and
  `--c-fail` gain no new use.
- [x] In a browser, with one parked and at least eight delivered campaigns, the parked row is
  visible without scrolling at 1280×800, and at 390 px the page has no sideways overflow and
  `?selftest=1` reports no small control.

## Test plan

- **Automated tests** (existing modules are extended; no new `tests/test_*.py`):
  - `tests/js/page_logic.test.js`, run by `tests/test_dashboard_page_logic.py`:
    - `homeModel`: buckets, deduplication, and each status-line and strip-summary wording above,
      including failed lists and failed `totals`;
    - row builder: one row per campaign, facts by list, ticking ages, unchanged card nodes across
      an age-only render, empty and error states;
    - strip builder: closed by default, open state kept across a render, entries without a flow
      graph, empty and error states;
    - events: the summary appears once per line, and the fallback without a summary;
    - update the cases that read `#counts` or `#active`, and remove the `counts_line` comparison
      and its fixture value from the Python driver.
  - `tests/test_agentic_dashboard.py`: seven `MERGED`, `HANDED_OFF` and `ABANDONED` campaigns
    inside the window and one outside give the right `finished_by_state` while `delivered` keeps
    5 rows.
  - `tests/test_dashboard_assets.py`: `index.html` section order, the strip without `open`, the
    footer rule and the graph width cap.
  - `tests/test_dashboard_page.py` and its `tests/js/page_http.test.js`: read the row facts from
    `#flow` in place of `#active`.
- **Manual verification:** serve the dashboard from the worktree
  (`server.make_server`, as in SPEC-0620) on seeded data with one parked and at least eight
  delivered campaigns. In headless or desktop Chromium, at 1280×800 and 390 px, light and dark:
  check the status line against the seeded counts, that the parked row is visible without
  scrolling, open and close the strip, reload with `?selftest=1`, and read the footer. Record the
  result in an "As shipped" note.
- **Regression guard:** `python3 tools/affected_tests.py --run uv run pytest -q`, including
  `tests/test_dashboard_tokens.py`; `python3 tools/test_tiers.py --check` exits 0;
  `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-22)

- `uv run pytest -q -n 4 tests/test_dashboard*.py tests/test_agentic_dashboard*.py`: 713 passed,
  3 skipped. This runs the node modules, the asset and token tests and the payload tests.
- `python3 tools/affected_tests.py --guards --exclude-marks integration,tui,remote,perf --include
  tests/test_agentic_dogfood_config.py --include tests/test_agentic_project.py --run uv run pytest
  -q -n 4`: 3461 passed, 6 skipped, 2 failed. Both failures were node cases that still read the old
  layout (`live.test.js`, `flow_aggregate.test.js`); they were updated and pass in the run above.
- `python3 tools/test_tiers.py --check`: exit 0. `python3 tools/spec_lint.py`: exit 0 after
  the ledger was regenerated.
- The full suite was left to gating.
- After review, two cases were added to `page_logic.test.js`: a snapshot that changes every
  facts-only field keeps the rows, cards and focus, and failed `totals` shows its error line in
  `#spend`. Adding any of the six fields to `flowSig`, or removing the error branch, fails them.
  `uv run pytest -q tests/test_dashboard_page_logic.py`: 7 passed.

### As shipped (2026-12-22)

Built to the Design, with these additions:

- A `--line` rule separates one in-flight row from the next, so that stacked facts are not read
  as belonging to the card below.
- The strip's entries are redrawn only when they change, so a focused entry keeps focus.
- `flowCard` lost its `list` argument and the `.flow-card.is-delivered` rules were removed, as no
  card is delivered any more.
- `tests/js/live.test.js` counts re-renders on `#spend` instead of `#counts`, and
  `tests/js/flow_aggregate.test.js` looks for the `In flight` heading. The Test plan did not list
  these two modules.
- At 390 px the strip summary wraps to two lines when it names abandoned campaigns and the
  number shown.

Manual check, in headless Chromium at 1280×800 and 390×844, light and dark, served by
`server.make_server` on two seeds (before the rule between rows was added):

- One park needing the human, 8 delivered and 2 abandoned: the line read `1 parked (1 needs you) ·
  8 delivered in the last 24 h` and the strip `Delivered in the last 24 h: 8 · 2 abandoned · latest
  5 shown`. At 1280×800 the parked row spanned y 461–693, visible without scrolling.
- The flow fixture plus 8 delivered: the line read `2 running · 1 waiting · 4 parked (2 need you) ·
  9 delivered in the last 24 h`, matching the seven rows.
- In every size and scheme: the strip was closed on load, opened and closed on click, and held no
  graph; `?selftest=1` reported no small control, no overflow and a live stream; a row's graph was
  448 px wide at 1280 and 322 px at 390.
- Screenshots of the first seed (1280 light, 390 dark) were read by eye, including the footer.

## Rollout / migration

Static assets and one additive snapshot key; no data migration. A running dashboard picks the
change up on restart, and an open page on reload.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual checks performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
