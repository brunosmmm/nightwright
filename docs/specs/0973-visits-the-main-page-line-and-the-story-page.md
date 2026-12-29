---
id: SPEC-0973
title: "The story page: what finished and what went wrong"
short_title: "While you were away: the story page"
status: done
owner: user
kind: feature
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2349
parent: none
depends_on: [SPEC-0970]
---

## Context

[SPEC-0965](./0965-the-story-of-what-happened-while-i-was-away.md) writes and keeps a story of what
finished per project and period, and serves `GET /api/story` and `POST /api/story/visit|write|hide`.
[SPEC-0970](./0970-show-what-happened-while-you-were-away-the-main.md) added what went wrong, the
automatic decisions, the pauses and each project's color slot. No page shows any of it, and no story
is asked for.

The layout and wording are the approved mockup (ESC-0151, option 1, "build it as shown"): branch
`story-mockup`, commit `fe6d9673`, `docs/design/story-page` (`template.html`, `mock.js`,
`README.md`), readable with `git show fe6d9673:docs/design/story-page/<file>`. Its data is made by
hand.

This is the first of two parts of IDEA-2349. It builds the story page, reached by its address. The
visits and the main-page line are the second (*Split remainders*).

## Goals / Non-goals

**Goals**
- A story page tells what finished in a period and what went wrong, built as the mockup shows it.
- Its stories appear without any input from the person once they are written.

**Non-goals**
- How a story is written, checked, kept and limited (SPEC-0965) and how "What went wrong" is made
  (SPEC-0970). No server route or stored record changes.
- A new navigation entry.
- The phone notification with the opening sentence (IDEA-2342).

## Decision

A new static module, `story.js`, draws the story page (`#/story/<project>`) on the story routes,
with the mockup's layout and wording. `app.js` routes to the page and feeds it the home page's
"needs you" entries.

## Design

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: A new story page tells what finished and what went wrong
    inside: Dashboard
    parts:
      - {name: Page router, mark: changed, says: "Opens the story page by its address", file: app.js}
      - {name: Story page, mark: new, says: "Stories, chart, needs you, what went wrong", file: story.js}
      - {name: Answer panel, file: home.js}
      - {name: Web server, file: server.py}
      - {name: Stories}
    links:
      - [Page router, Story page, shows and feeds]
      - [Story page, Web server, reads and asks]
      - [Story page, Answer panel, opens]
      - [Web server, Stories, reads and asks]
  - type: order of events
    title: The page asks for a story, then reads again while it is written
    actors: [Story page, Web server, Stories]
    steps:
      - {from: Story page, to: Web server, says: reads the story data, mark: new}
      - {from: Story page, to: Web server, says: "asks for a story of two or more items", mark: new}
      - {from: Web server, to: Stories, says: "if one is needed and limits allow, starts writing"}
      - {from: Story page, to: Web server, says: reads again when the request ends, mark: new}
      - {from: Story page, to: Web server, says: reads every 5 seconds while writing, mark: new}
```

### Files

- `dashboard/static/story.js` (new): the page. Listed in `assets.ROUTES` and loaded by `index.html`
  before `app.js`. `app.js` still works where the module is absent.
- `index.html`: a container for the story page, hidden unless its route is open.
- `app.css`: the mockup's styles for the page, including the story colors `--t0` to `--t5`.
- The CSP allows no inline style or script. Colors and sizes are set with classes (`pj-s<slot>` for
  the project color) or through the element's `style` object, never a `style` attribute. All story,
  item and project texts are set as text, never parsed as HTML.

### Reading and asking

- The page reads `GET /api/story` when it opens.
- For the shown project and period with two or more items it sends `POST /api/story/write`
  `{project, period}`; a one-item project asks for none.
- It asks when a story comes on show (the page opens, or another tab or period is chosen), never
  after the read that follows a POST or a poll. The server decides whether a model is called.
- It reads again when the POST ends (also a failed one), and then every 5 seconds while the shown
  story has `state` `writing`. Before that first read it shows neither "No story could be written."
  nor the being-written note.
- A kept story is shown even while a newer one is being written (items it does not hold are among
  the smaller ones, as served). The being-written text is for `writing` with `story` null.
- A read that changes nothing redraws nothing, so focus, scroll and the chosen story stay.
- When the read fails and no data is held, the page says "nw could not read the story data." A later
  failed read keeps the data held.

### The page (`#/story/<project>`)

It is reached by its address. While it is open the main page is hidden.

- **Tabs:** one per project of the chosen period, in its color, with its item count, and "needs you"
  when the project has an open escalation or park.
- **Period:** "Since you left" (disabled when there is no `away` period) and "Last 7 days". The
  default is "Since you left" when the addressed project has items in it, else "Last 7 days". An
  unknown project shows the first tab. With nothing finished in the period the page says "Nothing
  finished in the last 7 days."
- **Heading:** the period's times and the project's opening sentence. With no story, the project's
  name and item count.
- **Chart:** finished items stacked over time, colored by story (`--t0` to `--t4`, repeating; the
  smaller items `--t5`; one color when there is no story). A period of at most 36 hours has
  half-hour bars and the `pauses` in gray, with the title "When the items were finished" plus
  "(gray: stopped by a usage limit)" when there is a pause. A longer one has a bar per local day,
  titled "Items finished per day". The pauses hold every backend's limits, so no backend is named.
- **Stories:** headline, text and item count each; then, when there are smaller items, one row "N
  smaller items" with their text and "show".
- **Chosen story:** choosing a row lists its items beside the list (a sheet from the bottom on a
  phone) and dims the other stories in the chart. Each item has its name, a link to `#/c/<id>`; its
  time (with the day when the period is longer than 36 hours); `now`, else the title; "Before: …"
  and the trouble when there are any. Close, Escape or choosing the row again ends it, and so does
  another tab or period.
- **Without a story:** being written, the page says "The story is being written…"; with none and
  none being written, "No story could be written." Both show the plain list of items, each drawn as
  above. A one-item project shows the item without either note.
- **Side area** (no story chosen):
  - "Needs you": the home page's own entries of that project (`needsOf` in `home.js`: open
    escalations and parks, without those just answered), each with the home list's text and an
    Answer button ("Answer ESC-n" for an escalation) that opens the same answer panel
    (`home.open(key, true)`). The panel works over the story page, and the list follows each
    snapshot. None: "Nothing in this project."
  - "Decided automatically: N", one line, only when `decided_auto` is above zero.
  - "What went wrong": the `wrong` sentences. For a period of at most 36 hours, a sentence with one
    to three spans also gets their clock times in the browser's time (an open span reads "since
    <time>"). Empty: "Nothing." Null: "nw could not read its records."

At desktop size (60rem wide or more) the page does not scroll; the stories and the side area scroll
inside themselves. On a phone there is no horizontal scroll.

## Alternatives considered

- **Draw the page inside `home.js`** — it is already large, and the story page is not part of the
  home page.

## Acceptance criteria

- [x] `#/story/<project>` opens the page by its address, with no new navigation entry; its tabs,
      counts, "needs you" mark, both periods, the disabled "Since you left", the default period and
      the nothing-finished text work as designed.
- [x] The shown story of a project with two or more items is asked for with `POST /api/story/write`
      when it comes on show, a one-item project is not, and the data is read when the POST ends and
      every 5 seconds while the story is `writing`.
- [x] On an untouched page the story appears once it is written, and "No story could be written." is
      not shown before the read that follows the POST.
- [x] The heading, the chart (colors by story; half-hours with gray pauses up to 36 hours, days
      beyond), the stories and the smaller-items row are as designed.
- [x] Choosing a story shows its items with name link, time, now, before and trouble, beside the
      list (a sheet on a phone), and dims the others in the chart.
- [x] The being-written, no-story and one-item cases are shown as designed.
- [x] The side area lists the project's escalations and parks with Answer opening the home page's
      answer panel over the page, shows "Decided automatically" only above zero, and shows "What
      went wrong" with its times, "Nothing." and "nw could not read its records." in their cases.
- [x] The page does not scroll at 1440×900 and has no horizontal scroll at 390×844.
- [x] `/story.js` is in `assets.ROUTES`, loaded by `index.html` before `app.js` and in the built
      package; the page uses no `style` attribute, inline script or HTML parsing of story texts.
- [ ] (post-merge) A real Sonnet story of nightwright's own project (`Meta-Tools`) groups its items
      sensibly and does not tell fixed problems as having happened. Check: read the kept story file
      of `Meta-Tools` (`stories.story_path`) with the summaries of the items it names; each story's
      items belong together, and no sentence presents a problem an item fixed as something that went
      wrong in the period. No kept story written by Sonnet yet is no data, not a failure.

## Test plan

- **Automated tests**, in `tests/test_dashboard_layout.py` (already marked `fast`), with `story.js`
  added to its `SCRIPTS` and `/api/story` to its fake `fetch`, which records every request in order.
  They use the module's headless Chromium (skipped where none is installed):
  - Asking, on an untouched page: a fake that answers `writing`, then a story; the story shows on
    the page; one write POST for a project with two or more items and none for a one-item project;
    a read after the POST and another 5 seconds later (with the virtual time budget raised as
    needed); no "No story could be written." before the first read after the POST.
  - Page: opening by address, tabs and both periods, chart bars and pauses for a short and a long
    period, choosing a story, the sheet at 390×844, the three no-story cases, the side area's cases,
    Answer opening `#h-pv`, no scroll at 1440×900 and 390×844, and a story text holding `<img>`
    shown literally.
- `tests/test_dashboard_assets.py`: `/story.js` is served with the JavaScript type, `index.html`
  loads it before `app.js`, and the source of `story.js` uses no `innerHTML` and sets no `style`
  attribute.
- `tests/test_dashboard_packaging.py`: the built package holds `story.js`.
- **Regression guard:** `tests/test_dashboard_page_logic.py` passes, the existing tests of the three
  modules above pass, the project's gates pass, and `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.

### Test record (2026-12-29)

- On this computer: `uv run pytest -q tests/test_dashboard_assets.py tests/test_dashboard_packaging.py
  tests/test_dashboard_page_logic.py` (the assets module again after a CSS move): passed.
- On a worker: `nw gate test --cmd 'uv run pytest -q tests/test_dashboard_layout.py'`: passed.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`. The affected tests were left
  to gating.
- Screenshots of the page at 1440×900 and 390×844 were compared with the mockup.
- After the first gate: the tab colors are per-slot rules (each token is declared once), and
  `tests/test_dashboard_tokens.py` allows `--c-wait` on the "needs you" mark and entry. That module,
  with the assets, packaging and page-logic modules, and the layout module on a worker: passed.

Tests by criterion (`layout` is `tests/test_dashboard_layout.py`, `assets` is
`tests/test_dashboard_assets.py`):

- AC1: `layout::test_the_page_opens_by_address_with_tabs_and_periods`,
  `::test_nothing_finished_and_no_absence`, `::test_a_failed_first_read_says_so`
- AC2: `layout::test_the_story_is_asked_for_and_appears_on_an_untouched_page`,
  `::test_each_story_coming_on_show_is_asked_for_and_leaving_stops_reading`,
  `::test_a_one_item_project_is_not_asked_for_and_a_second_item_is`,
  `::test_a_write_that_ends_during_a_read_is_read_after_it`,
  `::test_a_write_refused_for_its_csrf_value_is_sent_once_more`
- AC3: `layout::test_the_story_is_asked_for_and_appears_on_an_untouched_page`,
  `::test_a_failed_write_still_reads_and_says_no_story`,
  `::test_a_failed_read_after_the_write_is_tried_again`,
  `::test_a_kept_story_stays_and_an_unchanged_read_redraws_nothing`
- AC4: `layout::test_heading_chart_stories_and_choosing_one`,
  `::test_a_period_of_up_to_36_hours_has_half_hours`
- AC5: `layout::test_heading_chart_stories_and_choosing_one`,
  `::test_the_phone_page_has_no_horizontal_scroll_and_a_sheet`
- AC6: `layout::test_without_a_story_the_items_are_listed`
- AC7: `layout::test_the_side_area_and_the_answer_panel`,
  `::test_unreadable_questions_are_not_nothing`,
  `::test_leaving_the_story_page_closes_its_answer_panel`
- AC8: `layout::test_the_desktop_page_does_not_scroll_and_text_stays_text`,
  `::test_the_phone_page_has_no_horizontal_scroll_and_a_sheet`
- AC9: `assets::test_the_story_page_loads_before_app_js_and_sets_no_style`,
  `assets::test_app_js_forbidden_tokens[story.js]`,
  `tests/test_dashboard_packaging.py::test_wheel_contains_the_page_files`,
  `layout::test_the_desktop_page_does_not_scroll_and_text_stays_text`

### As shipped

As designed, with these points settled or added:

- A story is asked for when it comes on show, also when a poll first brings it (a second item, for
  example). A read after a POST or a poll never asks again for a story already on show.
- The story page keeps `body.home` (the answer panel is styled under it) and adds `body.is-story`.
  `home.open` takes the Answer button as a fourth argument: the panel stands by it, in the middle of
  the window when opened otherwise, and a snapshot redraw does not move or close it. Leaving the
  page closes it.
- A project that is unknown or has nothing in the chosen period shows the first tab. The default
  period follows the address until a period or a tab is picked on the page.
- "Since you left" with nothing finished says "Nothing finished since you left.", not the text about
  7 days, which would be untrue there.
- "Needs you" says "Open questions are unavailable." when the snapshot's inbox cannot be read.
- A failed read after a POST is tried again every 5 seconds. A POST refused with `bad_csrf` is sent
  once more with a fresh value, as the dashboard's other writes are.
- The half-hour bars start at the hour at or before the period's start.

## Rollout / migration

No data moves. The running dashboard serves the new files after its usual restart. Until the second
part records visits, "Since you left" is there only when an absence was recorded by a phone answer.

## Split remainders

- IDEA-2361 — Visits and the main-page line — The second part, after the story page, built as the approved mockup
  shows it (ESC-0151, "build it as shown"; commit `fe6d9673`, `docs/design/story-page`). (needs: this)
  Visits (`static/app.js`): `POST /api/story/visit` when the page loads, becomes visible, and on a
  trusted `pointerdown`, `keydown`, `wheel` or `touchstart` event; only while the document is visible
  and `navigator.webdriver` is not true; at most once a minute per open page (by `Date.now()`). Sent
  through the page's bounded request helper. A due visit ends (also a failed one) before the story
  data is read; with none due at load the data is read at once; it is read again after each later
  visit, and the story page also asks for the story it shows after such a read.
  Visit tests in `tests/test_dashboard_layout.py`: with `navigator.webdriver` overridden to false by
  an init script and a controlled clock, a load and a real click more than a minute later each send
  one visit, a second click within a minute sends none, a script-dispatched event and any event
  while the document is hidden send none; under webdriver none is sent. A helper
  `tests/chromium_cdp.py` (not a test module) drives the module's headless Chromium over
  `--remote-debugging-pipe` for the init script and trusted input, with no new dependency.
  Line (`static/story.js`, on top of the main page above `#h-strip`, desktop and phone): when
  `line.show` is true, "While you were away", the times of `away.from` to `away.to` in the browser's
  time (with day names beyond 24 hours), one row per project of the away period (project color from
  `slot`, name, item count, one sentence, Read, which opens the story page on "Since you left") and
  Hide (`POST /api/story/hide`; it stays away after a reload). The sentence: a one-item project,
  that item's `now`, else its title; a story, its opening sentence; being written, "The story is
  being written…"; no story, the newest item's `now`, else its title.
  The line asks `POST /api/story/write` for each shown story of a project with two or more items and
  none for a one-item project, reads again when the POST ends and every 5 seconds while any story
  shown (line or page) is `writing`, and shows no no-story state before that read; a layout test
  shows the opening sentence on an untouched page. The main page gains no scroll at desktop size and
  has no horizontal scroll on a phone. Extend the assets and packaging tests as needed.
  Picture texts: the visit is reported only when due ("A due visit is reported before the page reads
  and asks for stories"), writing starts only if needed and limits allow, and the line is shown only
  after an absence ("One row per project after you were away").

## Post-merge checks

- AC10 — pending — IDEA-2349-20261229-5913 — read the kept story file of `Meta-Tools` (`stories.story_path`) with the summaries of the items it names; each story's items belong together, and no sentence presents a problem an item fixed as something that went wrong in the period. No kept story written by Sonnet yet is no data, not a failure.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
