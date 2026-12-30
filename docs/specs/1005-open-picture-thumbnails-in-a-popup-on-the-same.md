---
id: SPEC-1005
title: "Open picture thumbnails in a popup on the same page"
short_title: "Pictures open in a popup"
status: done
owner: user
created: 2026-12-30
updated: 2026-12-30
source_idea: IDEA-2538
parent: SPEC-0865
kind: feature
tags: [dashboard]
---

## Context

A stored picture's thumbnail on the dashboard is a link with `target="_blank"`: a click leaves the page for a new browser
tab. The user asked on 2026-12-30, looking at ATSCONTROLLER-0006, for a popup inside the same page.

All stored-picture thumbnails are built by one function, `strip` in `static/runpanels.js:209` (SPEC-0994). Its callers
are the question cards (`static/app.js:782`), the run page's findings pane, other pictures and decisions
(`static/app.js:4216`), the run page's item panel (`static/runitems.js:887`) and the idea page's stored entries
(`static/ideas_reader.js:544`). The other `_blank` link (`static/ideas_reader.js:361`) is a web link in text, not a
picture.

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: Stored picture thumbnails open in a popup on the same page
    inside: Dashboard
    parts:
      - {name: Pages, mark: changed, says: "Home preview stays open under the popup", file: home.js}
      - {name: Thumbnail strip, mark: changed, says: "Opens the popup on a plain click", file: runpanels.js}
      - {name: Picture popup, mark: new, says: "Shows one entry's pictures over the page", file: picview.js}
    links:
      - [Pages, Thumbnail strip, builds with]
      - [Thumbnail strip, Picture popup, opens]
```

## Goals / Non-goals

**Goals**
- Every stored-picture thumbnail opens its picture in a popup on the same page.
- The popup works with a mouse, a keyboard and a phone, in light and dark.
- Closing it returns the reader to where they were.

**Non-goals**
- Any other layout change, and any change to the thumbnails' look.
- Links to web pages in text, and the drawn pictures of specs and the system map (`static/pictures.js`): neither is a
  stored-picture thumbnail.
- A zoom control of our own, rotating, downloading, or stepping from one finding's pictures to another's.
- Any change to how pictures are stored or served (`GET /api/attachments/<sha256>`).

## Decision

A new script, `static/picview.js`, shows a modal `<dialog>` over the page. `strip` asks it to open on a plain click of a
thumbnail, so every caller gets the popup. The thumbnail stays a link with the same `href`, `target` and `rel`, so
middle click and Ctrl or Cmd click still open a tab. The popup holds its own copy of the pictures and hangs from
`body`, outside every part the refresh redraws. Opening it adds one history entry, so the phone's back gesture closes it.

## Design

### Opening

`strip` (`static/runpanels.js`) adds a `click` listener to each thumbnail link. It does nothing, and the link behaves as
today, when the event's button is not 0, when Ctrl, Cmd, Shift or Alt is held, or when `picview.js` is not loaded.
Otherwise it calls `preventDefault()` and `open(doc, pictures, index, link)`. `pictures` lists `{url, caption, role}` for
the entry's files with a valid checksum, in their order: the pictures of one finding, decision, question or attached
record. Enter on a focused thumbnail is a click, so it opens the popup too.

`picview.js` exposes `window.nwPicView` in the browser and `module.exports` under node, like `runpanels.js`. It is added to
`assets.py` and to `index.html` before the scripts that use it. All text is set as text content.

### The popup

A `<dialog class="picview">` opened with `showModal()`, filling the window but for a small margin (`dvh`, so a phone's
browser bars do not cover the buttons). Planned layout:

- Top bar: "Picture 2 of 3" (only with several pictures) and a **Close** button.
- Stage: the picture, scaled up or down to the largest size that fits the stage with its shape kept.
- Bottom bar: **Previous**, the caption and role (joined with ` · ` as in the large strip), **Next**. Previous and Next
  exist only with several pictures. A long caption wraps, and scrolls in the bar past a quarter of the window's height.

The colors are the page's existing variables, so the popup follows the light and dark theme. Buttons are at least 44 px
high on a phone. A picture that fails to load shows "The picture could not be loaded" in the stage.

**Full size.** A tap or click on the picture switches between fit and full size. Full size is the picture's natural
pixels in a stage that scrolls both ways (`overflow: auto`, `overscroll-behavior: contain`), starting with the tapped
point in view. A change of picture starts in fit.

**Previous and next** stop at the first and last picture. The button that cannot act gets `aria-disabled="true"` and stays
focusable. Left and Right arrows do the same as the buttons in fit. In full size the arrows scroll the picture (the stage
takes the focus), and the buttons still change pictures.

**Pinch zoom** is the browser's own: the popup handles no touch or pointer-move events, sets no `touch-action`, and the
viewport meta stays as it is.

### Closing

Four ways close it: the Close button, Escape (also the dialog's `cancel` and `close` events), a click outside the picture,
and going back. Outside means the backdrop, or the empty part of the stage around the drawn picture in fit. A click on the
bars does not close. The drawn rectangle is computed by a pure function from the stage's size and the picture's natural
size, centered.

The popup stops `keydown` and `click` events from reaching the document, so Escape does not also close the run page's
item panel or the home preview, and the ideas page's `j`, `k`, `[` and `]` do nothing behind it. The home page's
capture-phase "click outside closes the preview" handler (`static/home.js:2298`) runs before that, so it also skips a
click whose target is inside `.picview`.

**Back gesture.** `open` calls `history.pushState` with the unchanged address, so no `hashchange` fires. A `popstate`
while the popup is open closes it. Closing in any other way calls `history.back()` once to take the entry away; until its
`popstate` arrives, a new `open` is ignored. `history.scrollRestoration` is `manual` from the open until that `popstate`,
then gets its earlier value back. A reload with the popup open leaves one entry that looks the same as the page; that is
accepted.

**Same place.** While the popup is open the root element has `overflow: hidden` and `scrollbar-gutter: stable`, so the
page behind neither scrolls nor shifts. On close the focus goes to the thumbnail with `preventScroll`. A refresh may have
replaced that node: then the focus goes to the first `a.pane-pic` whose `nwKey` equals the one the opener had when clicked
(`ideas_reader.js` gives its thumbnails its own key, which is why the key is read at the click). If no such thumbnail
exists any more, the focus is left alone.

**Refresh.** A redraw, a new snapshot or the closing of the panel that held the thumbnail changes nothing in an open
popup.

## Alternatives considered

- **Put the popup code in `runpanels.js`** — that file holds the run page's chart and findings; a popup used by four pages
  with its own history handling is easier to test alone.
- **A hand-made overlay `div`** — `<dialog>` already gives the top layer, an inert page behind and Escape.
- **A route in the address (`#/picture/…`)** — the router would redraw the page and move the reader.

## Acceptance criteria

- [x] A plain click or Enter on a thumbnail in each caller of `strip` opens the popup and no tab.
- [x] Middle click and Ctrl, Cmd or Shift click are not intercepted, and the link keeps its `href`, `target` and `rel`.
- [x] In fit, the picture is as large as the stage allows with its shape kept, and its caption and role are shown; this
      holds at 390 and 1280 px widths without the page scrolling sideways.
- [x] A click on the picture switches to natural size, where the stage scrolls both ways; a second click returns to fit.
- [x] With several pictures of one entry, Previous, Next and, in fit, the arrow keys step through them and stop at the
      ends; with one picture there are no such buttons.
- [x] The popup adds no touch or pointer-move handler and no `touch-action`, and the viewport meta is unchanged.
- [x] Close, Escape, a click outside and going back each close it, and each leaves the history at the entry it had before
      the open.
- [x] After closing, the page is at the same scroll position and the thumbnail has the focus, also when a redraw replaced
      the thumbnail while the popup was open.
- [x] A redraw or a new snapshot while the popup is open leaves it open on the same picture and in the same size mode.
- [x] Escape and clicks in the popup close or change nothing behind it: the home preview, the run page's item panel and
      the ideas page's selection stay as they were.
- [x] The popup takes its colors from the page's theme variables, in light and in dark.

## Test plan

- **Automated tests:**
  - `tests/js/picview.test.js` (new, on `tests/js/fakedom.js`, extended as needed): the drawn-rectangle function; open,
    fit and full size; Previous, Next and arrows at the ends and with one picture; each way of closing and the calls to
    `history`; a second open while a back is pending; focus return to the same node and to a replacement with the same
    key; stopped `keydown` and `click`; a load error; the caption and role text; no touch or pointer-move listener and no
    `touch-action` set; after the opener's part of the page is redrawn, the popup stays open on the same picture in the
    same size mode.
  - `tests/js/page_logic.test.js`: with a pinned home preview, a click whose target is inside `.picview` leaves the
    preview open, and a click elsewhere outside it still closes it (run through `tests/test_dashboard_page_logic.py`).
  - `tests/js/runpanels.test.js`: `strip` opens the popup with the entry's valid pictures on a plain click, and not on a
    modified or non-primary click; the link attributes are unchanged.
  - `tests/test_dashboard_page_logic.py`: a new function runs `picview.test.js`. The module keeps its one tier marker.
  - `tests/test_dashboard_assets.py` and `tests/test_dashboard_packaging.py`: list `picview.js`. `test_dashboard_assets.py` also
    asserts that the viewport meta in `index.html` is unchanged and that the `.picview` rules in `app.css` set no
    `touch-action`.
  - `tests/test_dashboard_layout.py`: add `picview.js` to `SCRIPTS`; in headless Chromium at 390 and 1280 px, open a
    popup with a wide picture and measure fit, full size, the absence of sideways page scroll, the unchanged page scroll
    position after closing with `history.back()`, and a background color that differs between light and dark.
- **Manual verification:** none required.
- **Regression guard:** the files above, plus `tests/js/runitems.test.js` and `tests/js/ideas_reader.test.js` run through
  `tests/test_dashboard_page_logic.py`; the queue's gates run the rest.

### Test record (2026-12-30)

Ran locally: `node --test tests/js/picview.test.js tests/js/runpanels.test.js` and `uv run pytest -q
tests/test_dashboard_page_logic.py tests/test_dashboard_assets.py tests/test_dashboard_packaging.py
tests/test_dashboard_run_items.py` (94 passed and the new `picview` run failing on one assertion of the test itself;
fixed, and `picview.test.js` then passed 26 of 26). `tests/test_dashboard_layout.py` passed on a worker box
(`nw gate test`, GATEJOB-6092), and its popup tests ran locally with headless Chromium. One screenshot at 390 px was
compared with the planned layout. The affected tests are left to gating.
After the review's fix: `node --test tests/js/picview.test.js` passed (27 of 27), and `tests/test_dashboard_assets.py`
with the `picview` run of `tests/test_dashboard_page_logic.py` passed.

Below, `picview` is `tests/js/picview.test.js`, `layout` is
`tests/test_dashboard_layout.py::test_the_picture_popup_fits_and_returns_to_the_same_place`.

- AC1: `tests/js/runpanels.test.js`::"a plain click opens the entry's valid pictures…" (the one function every caller
  uses); `layout` (a real click and Enter, and no new tab).
- AC2: `tests/js/runpanels.test.js`::"a plain click opens…" and "without picview.js the link behaves as before".
- AC3: `layout` (390 and 1280 px); `picview`::"the drawn rectangle is the largest of the shape…", "open shows a modal
  dialog…".
- AC4: `picview`::"a click on the picture goes to full size…"; `layout`.
- AC5: `picview`::"Previous, Next and the arrows step and stop at the ends", "one picture has no Previous, Next or
  count…", "an arrow with Alt, Ctrl, Cmd or Shift is the browser's own…".
- AC6: `picview`::"no touch or pointer listener…";
  `tests/test_dashboard_assets.py::test_the_picture_popup_leaves_pinch_zoom_to_the_browser`.
- AC7: `picview`::"<way> closes it and goes back once…", "going back closes it without another back"; `layout`
  (`history.state` after each way).
- AC8: `picview`::"the focus goes to a replacement with the key…", "with no such thumbnail left…"; `layout` (scroll
  position and focus).
- AC9: `picview`::"a redraw of the opener's part leaves it open…".
- AC10: `picview`::"keys and clicks in the popup do not reach the document"; `tests/js/page_logic.test.js`::"a click in
  the picture popup leaves a pinned home preview open".
- AC11: `layout` (dialog background in light and dark);
  `tests/test_dashboard_assets.py::test_the_picture_popup_leaves_pinch_zoom_to_the_browser` (no literal color).

### As shipped

As designed, with three details:

- `scrollbar-gutter: stable` is set only when the page shows a scrollbar at the open. On a page without one, such as
  the home page, a reserved gutter would itself shift the page.
- Where no picture is drawn (still loading, or failed to load), a click anywhere in the stage counts as outside and
  closes the popup.
- An arrow key held with Alt, Ctrl, Cmd or Shift does not step through the pictures, so Alt+Left and Cmd+Left still go
  back, which closes the popup.

In the picture, the pages that build thumbnails are `app.js`, `runitems.js` and `ideas_reader.js`; `home.js` changed
only its click-outside handler. The corrected block:

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: Stored picture thumbnails open in a popup on the same page
    inside: Dashboard
    parts:
      - {name: Pages, mark: changed, says: "Home preview stays open under the popup", file: src/nightwright/agentic/dashboard/static/}
      - {name: Thumbnail strip, mark: changed, says: "Opens the popup on a plain click", file: runpanels.js}
      - {name: Picture popup, mark: new, says: "Shows one entry's pictures over the page", file: picview.js}
    links:
      - [Pages, Thumbnail strip, builds with]
      - [Thumbnail strip, Picture popup, opens]
```

## Rollout / migration

No stored data changes. The new script ships with the other static files and is used after the dashboard restarts.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions: the project's gates pass.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
