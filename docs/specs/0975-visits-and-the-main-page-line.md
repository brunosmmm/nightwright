---
id: SPEC-0975
title: Visits and the main-page line
short_title: "Visits and the away line"
status: accepted
owner: user
created: 2026-12-29
updated: 2026-12-29
kind: feature
source_idea: IDEA-2361
parent: none
depends_on: [SPEC-0973]
---

## Context

SPEC-0965 serves `GET /api/story` and `POST /api/story/visit|write|hide`. SPEC-0973 built the story
page (`static/story.js`). No browser page records a visit yet, so "Since you left" exists only when
a phone answer recorded an absence, and nothing on the main page says that there is a story.

This is the second part of that work, built as the approved mockup shows it (ESC-0151, "build it as
shown"; commit `fe6d9673`, `docs/design/story-page`).

## Goals / Non-goals

**Goals**
- nw knows when a person last had the dashboard in front of them.
- After an absence the main page says, one row per project, what finished, and opens the story.

**Non-goals**
- How a story is written, checked, kept and limited, and when an absence counts (SPEC-0965). No
  server route or stored record changes.
- The story page's layout and wording (SPEC-0973).
- The phone notification with the opening sentence (IDEA-2342).

## Decision

`app.js` reports a visit when one is due and lets the story data be read only after it. `story.js`
holds that data for both the story page and a new "While you were away" line above `#h-strip` on
the main page.

## Design

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: One row per project after you were away
    inside: Dashboard
    parts:
      - {name: Page script, mark: changed, says: "Reports a visit when one is due", file: app.js}
      - {name: Story page, mark: changed, says: "Also draws the line, only after an absence", file: story.js}
      - {name: Web server, file: server.py}
      - {name: Stories}
    links:
      - [Page script, Story page, updates and holds reads]
      - [Story page, Page script, "reads, asks, hides"]
      - [Page script, Web server, sends requests]
      - [Web server, Stories, reads and records]
  - type: order of events
    title: A due visit is reported before the page reads and asks for stories
    actors: [Page script, Web server, Stories]
    steps:
      - {from: Page script, to: Web server, says: "reports a visit, if one is due", mark: new}
      - {from: Web server, to: Stories, says: "records it; a long gap is an absence"}
      - {from: Page script, to: Web server, says: "after the visit ends, reads the stories", mark: new}
      - {from: Page script, to: Web server, says: "asks for shown stories of two or more items", mark: new}
      - {from: Web server, to: Stories, says: "starts writing if needed and limits allow"}
      - {from: Page script, to: Web server, says: "reads every 5 seconds while one is written", mark: new}
```

### Visits (`static/app.js`)

- A visit is due when `env.visibility()` is not `hidden`, `env.webdriver()` returns false, and this
  open page sent none in the last 60 seconds by `env.now()` (`Date.now()` in the browser). The time
  is taken when the visit is sent, so a failed one also counts.
- The browser env gains `webdriver()`: `window.navigator.webdriver === true`. An env without it
  (the Node fakes) sends no visit.
- Due visits are sent: at load (`start()`), when `visibilitychange` leaves the document visible,
  and on a `pointerdown`, `keydown`, `wheel` or `touchstart` event with `isTrusted === true`. The
  four listeners are on the document, in the capture phase and passive.
- The request is `POST /api/story/visit` through `post()`, and so through `bounded`, with the CSRF
  header; one refused with `bad_csrf` is sent once more with a fresh value, as the other writes are.

### Reading and asking (`static/story.js`)

- `story.visit(promise)` holds back every `GET /api/story` until the promise settles (a failed
  visit too), then reads. A read already in flight is followed by another one.
- At load the visit, when due, is handed over before `route()`. With none due the data is read at
  once. Either way the load itself sends one `GET /api/story`, also when the page opens on a story
  address (reads after a write request and polls come on top). Without `#h-away` the load reads
  nothing.
- After the load the data is read again after each later visit, whatever page is open, in addition
  to the reads of SPEC-0973.
- The first read after a later visit renews the asking: the story page asks once more for the story
  it shows, and the line once more for each shown row with two or more items. A read after a POST or
  a poll asks for nothing already asked.
- While the main page is on show and `line.show` is true, the line sends `POST /api/story/write`
  `{project, period: "away"}` for each row whose project has two or more items, and none for a
  one-item project. It does so when the row first comes on show with two or more items (also when a
  poll brings it) and once more after each later visit; returning to the main page does not ask
  again. `app.js` tells the module whether the main page is on show.
- It reads again when a POST ends (also a failed one), and every 5 seconds while any story on show
  (a line row, or the story page's) is `writing` or its post-POST read has not yet succeeded. A
  story that is not on show is neither asked for nor polled.

### The line

`index.html` gains `<div id="h-away" class="hidden">` in `#main`, directly above `#h-strip`. It is
drawn by `story.js` when `line.show` is true and `periods.away` has projects, else it is hidden.

- Head: "While you were away" and the times of `away.from` to `away.to` in the browser's time.
  When they are more than 24 hours apart, both carry the day name.
- One row per project of `periods.away.projects`, in the served order: the name in the project's
  color (`pj-s<slot>`), the item count ("1 item", "3 items"), one sentence, and **Read**.
- **Read** goes to `#/story/<project>` (URL-encoded); the page's default rule of SPEC-0973 then
  shows "Since you left".
- The sentence, by the first rule that applies (`now` else `title` of an item is its `now`, or its
  title when `now` is empty):
  1. a one-item project: that item's `now` else `title`;
  2. a story (also while a newer one is being written): its opening sentence;
  3. `state` `writing`: "The story is being written…";
  4. before the first successful read after the row's POST: empty;
  5. else: `now` else `title` of the item with the latest `merged_at`.
- **Hide** sends `POST /api/story/hide` (same CSRF retry). On success the line is hidden at once;
  the server keeps it away until the next absence, also after a reload. On a failure it stays.
- All texts are set as text. No `style` attribute (CSP). A read that changes nothing redraws
  nothing. When the line appears, changes height or goes, the home page is redrawn so that its
  lists are measured again.

### Layout (`static/app.css`)

As in the mockup. Desktop: head, rows and Hide side by side; a row is name, count, sentence on one
line (cut with an ellipsis, whole in its `title` attribute) and Read. The rows box is at most
`min(9rem, 20dvh)` high and scrolls inside itself. Phone: head and Hide share the first line, the
rows take the full width, the sentence wraps under name, count and Read, and Read and Hide are at
least 44 px high.

### Files

`dashboard/static/app.js`, `story.js`, `index.html`, `app.css`. No new static file, so
`assets.ROUTES` and the packaging lists do not change. Tests add the helper
`tests/chromium_cdp.py`. No part of the system map changes.

## Alternatives considered

- **Count the snapshot poll as a visit** — an open, unattended tab would never have an absence.
- **A new test dependency for browser automation** — the DevTools pipe needs only the standard
  library and the Chromium the layout tests already use.

## Acceptance criteria

- [ ] With `navigator.webdriver` false and the document visible, a load sends one visit, and a
      trusted `pointerdown`, `keydown`, `wheel` or `touchstart`, or the document becoming visible,
      each more than a minute after the last visit, sends one.
- [ ] A second trusted event within a minute, a script-dispatched event, and any event while the
      document is hidden send none; under webdriver none is sent.
- [ ] The visit goes through `post()` with the CSRF header. With a due visit no `GET /api/story` is
      sent before the visit ends, and one follows a failed visit too. With none due at load the
      data is read at once. A load sends one first `GET /api/story`, also on a story address;
      further reads at load come only from a write request ending or from the 5-second poll.
- [ ] The data is read after each later visit; the first such read makes the story page ask once
      more for the story it shows, and the line once more for each shown row with two or more items.
- [ ] With `line.show` true the line stands above `#h-strip` with the head, the away times (day
      names beyond 24 hours) and one row per away project: color, name, count, sentence, Read and,
      for the line, Hide. With `line.show` false there is no line.
- [ ] Each row's sentence follows the five rules of the Design, and no fallback sentence shows
      before the read after the row's POST.
- [ ] The line sends one write request for each row with two or more items when it first comes on
      show and one more after each later visit, none a second time after a read that follows a POST
      or a poll, and none for a one-item project; it reads when the POST ends and every 5 seconds
      while a shown story is `writing`, and stops when none is.
- [ ] On an untouched page the opening sentence appears in the line by itself.
- [ ] Read opens that project's story page on "Since you left". Hide sends `POST /api/story/hide`,
      and the line stays away through later reads and on a load whose data has `line.show` false.
- [ ] At the desktop sizes of the home-page layout test the line adds no scroll to the document or
      to `#main`, also with eight projects. On a phone there is no horizontal scroll, and Read and
      Hide are at least 44 px high.

## Test plan

- **Automated tests**, `tests/test_dashboard_layout.py` (existing module and tier marker; skipped
  where no Chromium is installed):
  - `tests/chromium_cdp.py` (new, not a test module) starts that module's headless Chromium with
    `--remote-debugging-pipe`, speaks the protocol over file descriptors 3 and 4 with the standard
    library only, adds an init script, evaluates expressions and sends trusted input
    (`Input.dispatchMouseEvent`, `dispatchKeyEvent`, `dispatchTouchEvent`).
  - Visit tests: an init script overrides `navigator.webdriver` to false, controls `Date.now()` and
    controls `document.visibilityState`; the fetch stub logs requests and can delay or fail the
    visit. They assert the first three criteria and the read and ask after a later visit: the story
    page asks again for its story, and the line asks again for its rows after a later visit. One run
    with webdriver true asserts that no visit is sent.
  - The existing story tests' harness sets `navigator.webdriver` to true, so their request logs
    hold no visit and their assertions stay.
  - Line tests: the row order and sentences for a one-item project, a story, `writing`, no story
    before and after the read following the POST; the POSTs and the 5-second reads and their end;
    day names for an absence over 24 hours; an untouched page showing the opening sentence; Read;
    Hide, and a load with `line.show` false.
  - Layout tests: desktop sizes and a phone width, with eight projects, for the last criterion.
- `tests/test_dashboard_assets.py`: `id="h-away"` comes before `id="h-strip"` in `index.html`, and
  the existing checks of `story.js` (no style written, no parsed HTML) still pass.
- **Manual verification:** none.
- **Regression guard:** the two files above pass, `python3 tools/spec_lint.py` exits 0, and the
  project's gates pass. Record under `### Test record` whether the Chromium tests ran or were
  skipped.

## Rollout / migration

No data moves. The running dashboard serves the changed files after its usual restart. The first
absence can be recorded from the first visit after that.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; its automated tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
