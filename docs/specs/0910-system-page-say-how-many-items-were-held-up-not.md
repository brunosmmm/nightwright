---
id: SPEC-0910
title: "System page: say how many items were held up, not hours added up over items"
short_title: "Held-up items, not added-up hours"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2309
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [dashboard, observability]
depends_on: [SPEC-0903]
---

## Context

The System page of [SPEC-0903](./0903-a-system-page-that-shows-what-held-work-up-and.md) heads itself
"Held up 101 h in the last 24 hours". The number is the waiting time of all items added together. The
human: "it makes no sense how can it be held for more than 24h in the last 24h".

The same added-up time is in the list "Why work was held up", in the heading of an opened list
(`summed`, `src/nightwright/agentic/dashboard/static/system.js`), and on the main page: the panel
"Where the time went today" behind "held up N%" (`timeBars`, `static/home.js`,
[SPEC-0794](./0794-show-where-the-time-goes-on-the-dashboard-working.md)) adds up working and waiting time over a
project's items.

This spec changes the wording of those figures. It amends what SPEC-0903 and SPEC-0794 show and leaves
the rest of both in force.

## Goals / Non-goals

**Goals**
- No time added up over several items is shown on the System page or in the main page's held-up details.
- The size of the hold-up is the average number of items, and the reasons are shares in percent.

**Non-goals**
- Any change to layout or colors (the human approved them).
- Any change to the documents the server sends, or to how waits are recorded.
- The chart of items held up and its tooltips (already item counts), the lanes (clock time), the length
  of a mark or bar (clock time) and the waiting time of a single item.
- The two server-side faults of the page (IDEA-2308).
- Pages other than the System page and the main page's held-up details.

## Decision

A time summed over items is shown as the **average number of items**: the summed time divided by the
length of the period it covers. A reason within it is shown as its **share in percent**. The System page
headline, its reason list, its dependency row and its opened lists follow this, and so does the main
page's "Where the time went today" panel. The change is in the dashboard's static files only.

```nw-picture
part: Dashboard
picture: none
```

## Design

### Shared wording (`static/worknames.js`)

Two helpers, exported with the others and used by both pages (`worknames.js` loads before `system.js`):

- `itemsWords(summed, period)`: with `avg = summed / period`, `"less than one item"` when `avg < 1`,
  `"about 1 item"` or `"about N items"` (`N = Math.round(avg)`) otherwise. It is only asked for
  `summed > 0`; a zero is worded by the caller.
- `shares(values)`: whole percents by largest remainder, so that they add up to 100. A tie goes to the
  earlier value. All zero gives all zero.

A share is written `36%`. A value above zero whose whole percent is 0 is written `under 1%`.

### System page (`static/system.js`)

The period is the chosen one (6, 24 or 48 hours). The held-up time is the one the headline counts today:
every reason except "Waiting for another item", inside the window.

- **Headline:** `About 4 items were held up at any time in the last 24 hours. Main reason: no free slot (36%)`.
  Singular: `About 1 item was held up …`. Under one: `Less than one item was held up at any time in the
  last 24 hours`, followed by the same `Main reason` sentence. The periods read "6 hours", "24 hours" and
  "2 days". The main reason is chosen as now (never "Between steps, or not recorded"; no sentence when
  nothing else is there) and its percent is the one the list shows. "Nothing was held up in the last …"
  stays.
- **Why work was held up:** the line "Time added up over all items" is removed. Each reason's right-hand
  value is its share of the held-up time, `none` when zero. The shares are computed in one place for the
  headline and the list. Order, which rows appear and the dependencies toggle stay as now.
- **Waiting for another item:** outside the shares. Its small line reads `about 8 items, planned order,
  not in the chart`, or `…, in the chart` when the toggle is on. Its right-hand value is empty. With no
  such waiting the small line is `planned order, not in the chart` (or `in the chart`) and the value is
  `none`.
- **Opened lists** (a reason, a bar, a mark): the heading is `Held up 2 items` (`1 item`), without
  `for … in all`. It counts the listed items, so no average is needed. Each item's row keeps its own
  time, and "Held nothing up" stays.
- **Chart label:** its `aria-label` no longer says the list has the same numbers; it says the list has
  each reason's share.

### Main page (`static/home.js`)

"held up N%" on the status line is a ratio with no hours and stays. In "Where the time went today" the
period runs from `waits_today.day_start` to the later of `waits_today.until` and the page's server clock
(`serverNow` in `app.js`, handed to `home.js`), cut to the whole minute, at least 60 seconds, and is
worked out when the panel is drawn. `until` alone is not used: an unchanged document answers 304, so the
browser's `until` can be hours old. For each project:

- **Working** and **Waiting** read `itemsWords(…)`, or `none` when zero.
- Each cause row reads its share of the project's waiting, with `shares` over the rows `waitCauses`
  returns, so that the shown rows add up to 100.
- The turn line reads `about 3 items waiting their turn behind other work, not counted` (same rule for
  when it appears as now).
- One line under the heading says `Items at any time today, on average`, when a project is listed.

Bar widths, rows and colors stay. "Time so far" on a card is one item's time: it keeps durations, so
`timeBars` takes the period as an optional argument and words durations without it.

## Alternatives considered

- **Keep the hours and label them "item-hours"** — the human asked that added-up hours not be shown
  anywhere.
- **Give an opened list an average too** — its heading already counts items, and an average over a
  restart of a few seconds says little next to that count.
- **Send averages and shares from the server** — the page already holds the waits and picks the period,
  so the server would have to send three sets of the same figures.

## Acceptance criteria

- [x] With 101 hours of held-up time in 24 hours, split as 36 h for a free slot, 35 h 21 min for the
      Claude usage limit and 29 h 39 min for another merge, the headline reads "About 4 items were held
      up at any time in the last 24 hours. Main reason: no free slot (36%)".
- [x] Below an average of one (0.7 included) the headline starts "Less than one item was held up at any
      time in"; from 1 up to below 1.5 it reads "About 1 item was held up"; the 6 hour and 2 day periods
      divide by their own length.
- [x] The reason list has no line "Time added up over all items", shows percents that add up to 100
      (three equal reasons read 34%, 33%, 33%), `under 1%` for a share below one and `none` for a reason
      with no time, and the headline's percent equals the list's.
- [x] The "Waiting for another item" row reads "about N items, planned order, not in the chart", follows
      the toggle with "in the chart", shows no duration and is not part of the shares.
- [x] The heading of an opened reason, bar or mark list counts items and shows no summed time; each row
      keeps its item's time.
- [x] "Where the time went today" shows Working, Waiting and the turn line as average numbers of items
      over the time since the start of the day (up to the server clock, also when the document's `until`
      is hours old), and the causes as percents adding up to 100, with no duration in the panel.
- [x] "held up N%", "Time so far", the chart and its tooltips and the lanes read as before.

## Test plan

- **Automated tests:**
  - `tests/js/system_page.test.js`, run by `tests/test_dashboard_system_page.py`: update the headline,
    period and list assertions; add cases for the 101 hour example, under one (0.7), exactly one, each
    period's divisor, shares adding to 100 (equal thirds, a share under 1%), the dependency row in both
    toggle states and with no dependency, and the headings of the three opened lists.
  - `tests/js/page_logic.test.js`, run by `tests/test_dashboard_page_logic.py`: update the SPEC-0794
    hover test; assert the average numbers over the time from `day_start`, cause shares adding to 100,
    the turn line, `none` for zero, the SPEC-0872 limit label still shown and "Time so far" unchanged;
    add the case that a document whose `until` is hours behind the server clock divides by the time up
    to the server clock.
  - Both Python files already carry their tier marker; no new test file.
- **Manual verification:** None.
- **Regression guard:** the two files above; the project's gates pass.

### Test record (2026-12-29)

- `uv run pytest -q tests/test_dashboard_system_page.py tests/test_dashboard_page_logic.py`: 32 passed.
- `node --test tests/js/system_page.test.js` (26 passed) and `tests/js/page_logic.test.js` (176 passed,
  173 skipped, none of the skipped ones about this spec).
- The affected tests were left to gating.
- AC1: `tests/js/system_page.test.js::SPEC-0910 the headline: 101 hours in 24 is about 4 items, with the
  main reason's share`
- AC2: `system_page.test.js::SPEC-0910 the headline: under one, about one, and each period divides by its
  own length`
- AC3: `system_page.test.js::SPEC-0910 the reason list: shares add up to 100 and the headline says the
  list's`; `::the reasons: shares, other last, waiting for another item off until chosen` (`under 1%`,
  `none`)
- AC4: `system_page.test.js::SPEC-0910 waiting for another item: items on average, no duration, outside
  the shares`
- AC5: `system_page.test.js::SPEC-0910 opened lists: the heading counts items and shows no summed time`
- AC6: `tests/js/page_logic.test.js::SPEC-0794 status hover: bars and causes per project, the turn line,
  the parked note`; `` ::SPEC-0910 status hover: the day runs to the later of `until` and the server
  clock, 60 s at least ``
- AC7: `page_logic.test.js::SPEC-0794 status line: held up N% …` and the `Time so far` tests;
  `system_page.test.js::the chart stacks by reason, and the five lanes total their time or their count`,
  `::a bar lists what was held at that time, with this machine's line`

### As shipped

- `worknames.js` has a third helper, `shareText(value, percent)`, so that both pages write `under 1%`
  the same way.
- `under 1%` follows the Design: it is written for a reason with time whose whole percent is 0 after
  largest remainder. A share below one that takes a spare point reads `1%`.
- When two reasons have exactly the same time, the headline names the one the list shows first.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
