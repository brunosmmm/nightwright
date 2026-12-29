---
id: SPEC-0973
title: "Visits, the main-page line and the story page"
short_title: "While you were away: line and page"
status: proposed
owner: user
kind: feature
created: 2026-12-29
source_idea: IDEA-2349
parent: none
depends_on: [SPEC-0970]
---

## Context

[SPEC-0965](./0965-the-story-of-what-happened-while-i-was-away.md) writes and keeps a story of what
finished per project and period, and serves `GET /api/story` and `POST /api/story/visit|write|hide`.
[SPEC-0970](./0970-show-what-happened-while-you-were-away-the-main.md) added what went wrong, the
automatic decisions, the pauses and each project's color slot. No page uses any of it: no browser
records a visit, so there is no absence, and no story is asked for.

The layout and wording are the approved mockup (ESC-0151, option 1, "build it as shown"): branch
`story-mockup`, commit `fe6d9673`, `docs/design/story-page` (`template.html`, `mock.js`,
`README.md`), readable with `git show fe6d9673:docs/design/story-page/<file>`. Its data is made by
hand.

## Goals / Non-goals

**Goals**
- A person's browser records visits, so nw knows when the person was away.
- The main page says in one line per project what finished during the absence.
- A story page tells the rest, built as the mockup shows it.
- Stories appear without any input from the person once they are written.

**Non-goals**
- How a story is written, checked, kept and limited (SPEC-0965) and how "What went wrong" is made
  (SPEC-0970). No server route or stored record changes.
- A new navigation entry.
- The phone notification with the opening sentence (IDEA-2342).

## Decision

A new static module, `story.js`, draws the main-page line and the story page
(`#/story/<project>`) on the story routes, with the mockup's layout and wording. `app.js` sends the
visits, routes to the page and feeds `story.js` with the home page's "needs you" entries.

## Design

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: A main-page line and a new story page show what you missed
    inside: Dashboard
    parts:
      - {name: Visit reporter, mark: new, says: "Tells nw when a person is using the page", file: app.js}
      - {name: Away line, mark: new, says: "One row per project on the main page", file: story.js}
      - {name: Story page, mark: new, says: "Stories, chart, needs you, what went wrong", file: story.js}
      - {name: Answer panel, file: home.js}
      - {name: Web server, file: server.py}
      - {name: Stories}
    links:
      - [Visit reporter, Web server, reports visits]
      - [Away line, Story page, opens]
      - [Away line, Web server, reads and asks]
      - [Story page, Web server, reads and asks]
      - [Story page, Answer panel, opens]
      - [Web server, Stories, reads and asks]
  - type: order of events
    title: The page records your visit first, then reads, then asks for stories
    actors: [Open page, Web server, Stories]
    steps:
      - {from: Open page, to: Web server, says: "if a visit is due, reports it", mark: new}
      - {from: Open page, to: Web server, says: reads the story data, mark: new}
      - {from: Open page, to: Web server, says: asks for the stories it shows, mark: new}
      - {from: Web server, to: Stories, says: starts writing if one is needed}
      - {from: Open page, to: Web server, says: reads every 5 seconds while writing, mark: new}
```

### Files

- `dashboard/static/story.js` (new): the line and the page. Listed in `assets.ROUTES` and loaded by
  `index.html` before `app.js`. `app.js` still works where the module is absent.
- `index.html`: a container for the line on top of the main page (above `#h-strip`) and one for the
  story page, hidden unless its route is open.
- `app.css`: the mockup's styles, including the story colors `--t0` to `--t5`.
- The CSP allows no inline style or script. Colors and sizes are set with classes (`pj-s<slot>` for
  the project color) or through the element's `style` object, never a `style` attribute. All story,
  item and project texts are set as text, never parsed as HTML.

### Visits (`app.js`)

- A visit is `POST /api/story/visit`, sent when the page loads, when it becomes visible, and on a
  `pointerdown`, `keydown`, `wheel` or `touchstart` event with `isTrusted` true.
- It is due only while `document.visibilityState` is `visible`, `navigator.webdriver` is not true,
  and at least 60 s (by `Date.now()`) passed since this page last sent one.
- It goes through the page's bounded request helper, so it always ends. A due visit ends, also a
  failed one, before the story data is read. When no visit is due at load, the data is read at once.
- The data is read again after each later visit.

### Reading and asking

- A story is **shown** when its row is in the line on the visible main page, or its project and
  period are on the story page. For each shown story of a project with two or more items the page
  sends `POST /api/story/write` `{project, period}`; a one-item project asks for none.
- It asks when a story comes on show and after a read that followed a visit, never after the read
  that follows a POST or a poll. The server decides whether a model is called.
- It reads `GET /api/story` again when the POST ends (also a failed one), and then every 5 seconds
  while any shown story has `state` `writing`. Before that first read it shows neither "No story
  could be written." nor the being-written note.
- A kept story is shown even while a newer one is being written (items it does not hold are among
  the smaller ones, as served). The being-written texts are for `writing` with `story` null.
- A read that changes nothing redraws nothing, so focus, scroll and the chosen story stay.
- When the read fails and no data is held, there is no line and the page says "nw could not read the
  story data." A later failed read keeps the data held.

### The line

Shown when `line.show` is true, on top of the main page, desktop and phone:

- "While you were away" and the times of `away.from` to `away.to` in the browser's time ("11 pm to
  7:50 am"), with the day names when the absence is longer than 24 hours.
- One row per project of the `away` period: the project's name in its color, "N items" ("1 item"),
  one sentence, and Read, which opens the story page of that project on "Since you left".
- The sentence: a one-item project, that item's `now`, else its title. A story, its opening
  sentence. Being written, "The story is being written…". No story, the newest item's `now`, else
  its title.
- Hide sends `POST /api/story/hide` and removes the line; the server keeps it away after a reload.

The line takes height from the main page; a main page that does not scroll at desktop size without
the line does not scroll with it.

### The story page (`#/story/<project>`)

It is reached from Read or by its address. While it is open the main page is hidden.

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

- **Draw the line and page inside `home.js`** — it is already large, and the story page is not part
  of the home page.
- **Add Playwright for the browser tests** — a new dependency. A small helper that drives the
  headless Chromium the layout tests already use, over its DevTools pipe with the standard library,
  gives the init script and real (trusted) input.

## Acceptance criteria

Visits:
- [ ] With `navigator.webdriver` false, a load sends one visit and a real click more than a minute
      later sends one more; a second real click within a minute sends none.
- [ ] A script-dispatched event sends none, any event while the document is hidden sends none, and
      under `navigator.webdriver` true none is sent.
- [ ] Becoming visible sends a visit when one is due.
- [ ] A due visit ends, also with an error, before `GET /api/story` is sent; the data is read again
      after a later visit.

Asking:
- [ ] Each shown story of a project with two or more items is asked for with `POST
      /api/story/write`; a one-item project is not.
- [ ] The data is read when the POST ends and every 5 seconds while a shown story is `writing`, and
      "No story could be written." is not shown before that read.
- [ ] On an untouched page, the opening sentence appears in the line, and the story on the story
      page, once it is written.

Line:
- [ ] It is on the main page at desktop and phone size when `line.show` is true and absent
      otherwise, with the title, times, rows and Read as designed.
- [ ] Its row sentence follows the four cases: one item, story, being written, no story.
- [ ] Hide sends `POST /api/story/hide` and the line stays away after a reload.
- [ ] With the line shown, the main page does not scroll at 1440×900 and has no horizontal scroll at
      390×844.

Story page:
- [ ] `#/story/<project>` opens it, from Read and by address; no navigation entry is added.
- [ ] Tabs, counts, the "needs you" mark, both periods and the disabled "Since you left" work as
      designed.
- [ ] The heading, the chart (colors by story; half-hours with gray pauses up to 36 hours, days
      beyond), the stories and the smaller-items row are as designed.
- [ ] Choosing a story shows its items with name link, time, now, before and trouble, beside the
      list (a sheet on a phone), and dims the others in the chart.
- [ ] Being written, no story, and one item are shown as designed.
- [ ] "Needs you" lists the project's escalations and parks, and Answer opens the home page's answer
      panel over the story page.
- [ ] "Decided automatically" shows only above zero; "What went wrong" shows the sentences and
      times, "Nothing." and "nw could not read its records." in their cases.
- [ ] The page does not scroll at 1440×900 and has no horizontal scroll at 390×844.

Files:
- [ ] `/story.js` is in `assets.ROUTES`, loaded by `index.html` and in the built package; the page
      uses no `style` attribute, inline script or HTML parsing of story texts.

After merge:
- [ ] (post-merge) A real Sonnet story of nightwright's own project (`Meta-Tools`) groups its items
      sensibly and does not tell fixed problems as having happened. Check: read the kept story file
      of `Meta-Tools` (`stories.story_path`) with the summaries of the items it names; each story's
      items belong together, and no sentence presents a problem an item fixed as something that went
      wrong in the period. No kept story written by Sonnet yet is no data, not a failure.

## Test plan

- **Automated tests**, in `tests/test_dashboard_layout.py` (already marked `fast`), with `story.js`
  added to its `SCRIPTS` and `/api/story` to its fake `fetch`, which records every request in order:
  - A helper `tests/chromium_cdp.py` (not a test module) drives the same headless Chromium over
    `--remote-debugging-pipe`: an init script (`Page.addScriptToEvaluateOnNewDocument`), real input
    (`Input.dispatchMouseEvent`) and evaluation. Skipped where no Chromium is installed.
  - Visits: an init script overrides `navigator.webdriver` to false and makes `Date.now` a clock the
    test advances. Load and a later real click send one each; a click within a minute, a
    script-dispatched event and events while `visibilityState` is overridden to `hidden` send none;
    under webdriver true none is sent; the visibility change; a failing visit still precedes the
    read.
  - Asking, on an untouched page: a fake that answers `writing`, then a story; the opening sentence
    shows in the line and the story on the page; write POSTs only for projects with two or more
    items; no "No story could be written." before the read.
  - Line: present and absent, the four sentences, Read, Hide (and a reload with `show` false), no
    scroll at 1440×900 and 390×844.
  - Page: tabs and periods, chart bars and pauses for a short and a long period, choosing a story,
    the sheet at 390×844, the three no-story cases, the side area's cases, Answer opening `#h-pv`,
    no scroll at both sizes, and no element with a `style` attribute written in markup or parsed
    from a story text (a text with `<img>` shows literally).
- `tests/test_dashboard_assets.py`: `/story.js` is served with the JavaScript type and `index.html`
  loads it before `app.js`; `story.js` uses no `innerHTML`.
- `tests/test_dashboard_packaging.py`: the built package holds `story.js`.
- **Regression guard:** `tests/test_dashboard_page_logic.py` passes, the existing tests of the three
  modules above pass, the project's gates pass, and `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.

## Rollout / migration

No data moves. The running dashboard serves the new files after its usual restart. The first absence
is recorded from the first visits after that.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
