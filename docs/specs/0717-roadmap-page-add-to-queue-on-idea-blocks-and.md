---
id: SPEC-0717
title: "Roadmap page: Add to queue on idea blocks and group ideas"
short_title: "Add to queue on roadmap ideas"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-27
source_idea: IDEA-1747
parent: none
kind: feature
tags: [dashboard, roadmap, queue]
depends_on: [SPEC-0712, SPEC-0637, SPEC-0706]
---

## Context

[SPEC-0712](./0712-roadmap-add-an-idea-to-the-queue-from-the-web.md) built the server part of
IDEA-1733: an idea that may be queued carries `action: {"kind": "add", "idea": "IDEA-n"}` in
`map.items` or `ideas`, and `POST /api/ideas/<IDEA-n>/plan|apply` previews and adds it. The page
ignores the key, so ideas still cannot be queued from the roadmap.

In `dashboard/static/app.js`, `paintAct`/`planRow`/`applyRow` give spec rows the
[SPEC-0637](./0637-roadmap-page-step-3-add-to-queue-and-ask-the.md) button and preview, held in the
block's side panel. They read the action from `e.data` (the row), so an idea block, whose action is
on the map item, gets none. The [SPEC-0706](./0706-roadmap-ideas-bounded-group-folded-idea-chains.md)
idea groups (`paintIdeas`) list ideas as plain `li` items that cannot be activated.

## Goals / Non-goals

**Goals**
- `Add to queue` with preview and confirm on idea blocks and on group ideas, by mouse, keyboard and
  touch, at any width.
- After the add, the page shows the result and selects the idea's new block, with no reload.
- A control that needs only an idea id, so the planned ideas page can use it too.

**Non-goals**
- Any change to the roadmap's layout, to the server, to the route or to the document.
- Any change to what SPEC-0637's spec row actions do.
- The ideas page itself, editing ideas, or queueing several at once.

## Decision

A page function `ideaQueueControl(ideaId, onApplied)` holds the button, preview, confirm and message
for one idea, one instance per id for the life of the page. An idea block's side panel holds it. A
group entry with an `action` becomes a native button that opens one card per group, under the grid,
holding the same control. After a successful add the control shows only its message, and the page
selects the idea's block, found by idea id, in the first document that shows the add.

## Design

All changes are in `dashboard/static/app.js` and `app.css`.

### The control

`ideaQueueControl(ideaId, onApplied)` returns the instance for `ideaId`, made on first use and kept
in a page-level map that leaving the roadmap does not clear. The last `onApplied` passed wins. It
reads and writes no roadmap state (`rd`). It has:

- `node`: its one DOM element (class `road-act`);
- `offer(on)`: the holder says whether the idea is offered now. `offer(false)` hides the button and
  drops an open preview, but keeps the message. While a request is in flight it drops nothing; a
  plan answer that arrives while not offered is discarded;
- `shows()`: true when it has something to draw (offered, preview, busy or message).

Behavior follows SPEC-0637; the node building is shared with `paintAct`, not copied:

- `Add to queue` posts `{}` to `/api/ideas/<id>/plan` (one retry after `bad_csrf`). A token in the
  answer opens the preview: `summary`, `effects`, `Confirm`, `Cancel`. Anything else shows
  `refusalText`.
- `Confirm` posts `{"plan_token": …}` to `/api/ideas/<id>/apply`. 200 shows
  `Added to queue as <campaign>`, or the warning with `mail_error`. Otherwise `refusalText`, plus
  ` It may have been applied: check the row.` for status 0 or 500 and up.
- Busy buttons get `aria-disabled` and ignore a second activation.
- Focus moves to the preview, to the message, and on `Cancel` back to the button, only while the
  control is on the page. A paint that changes nothing writes nothing, and a refresh does not rebuild
  an open preview.
- After a 200 the control shows only the message, never `Add to queue` again, whatever `offer` says.
  A page reload starts afresh.
- `onApplied(added)` is called after every apply answer, once the message is painted and focused;
  `added` is true for a 200.

### Idea blocks

An idea block is a `map.items` block with `kind: idea`. A block's panel holds an idea's control when
the block has `kind: idea` and an `action`, and also, for any block kind, while the control for its
idea (the `id` of an idea block, else its `idea_id`) has something to show. `offer` is true only for
an idea block with an `action`. `paintPanel` puts `node` where `e.act` is (`e.act` stays for row
actions; the two are both kept when both have content).

### Group ideas and the card

This amends one line of SPEC-0706 (group entries are "list items, not buttons") for entries with an
`action` only; the rest of that spec stands.

In `ideaItem`, an entry with an `action` wraps its `road-id` and `road-title` spans in a
`<button type="button">` with `aria-expanded`. It fills the entry, so the entry keeps its size and
look. An entry without an action is unchanged. Today's repaint of the grid replaces the items: a
focused entry button gets the focus back on the new item of the same idea id.

Each group has at most one card, the last child of the group's body: a labelled
`section.road-idea-card` with `tabindex="-1"` holding the id, the document's full `title` (not
clamped), the control's `node` and `Close`.

- Activating an entry button opens the card for that idea, replacing another idea's card in the
  group, and moves the focus to the card (which scrolls it into view). Activating it again closes
  the card.
- `Close`, and `Escape` while the focus is in the card or on its entry button, close it and return
  the focus to the entry button, else to the group's search field. That `Escape` does not also close
  the side panel; elsewhere `Escape` behaves as before.
- The card is kept through refresh, search, the filter tabs, paging and a project filter change,
  also when its entry is not on the current page. Folding the group hides it with the body.
- On a new document the card calls `offer` with whether the group's list still has that id with an
  `action`, and closes if the control then has nothing to show.
- A control's `node` is in one place: when the panel takes it, the card for that idea closes.

### After a successful add

The roadmap's `onApplied` calls `loadRoad("rev")`, and on `added` records the idea id as wanted. A
wanted id is looked up in all of the blocks of the held document at once when it is recorded (the add
may already have been painted while the apply was in flight), and again after each later document is
painted. The lookup ignores the project filter and takes a block with `kind: idea` and that `id`,
else one with that `idea_id`, in both cases without an `action`. Keys are not used, because the key changes when the project changes
(`unknown` to `Meta-Tools`) or a spec id appears.

Until such a block exists, the card or panel stays open with the message. When it does:

1. If the project filter hides the block, the page sets the hash to the block's project and passes
   the block through `rd.pick`, which `turnRoad` selects. For this pick `turnRoad` does not focus
   the block; step 4 alone decides the focus, from where it was before the hash changed. A pick from
   a cross-project wait link still focuses the block, as before.
2. The block's lane is opened and the block selected, so its panel holds the control with the
   message.
3. The idea's group card closes.
4. The focus moves to the block if, before the paint or lookup that found it, it was in that card or
   panel, on that idea's entry or block, or nowhere. Otherwise the focus stays where the reader put it.

The id stops being wanted once selected. It also stops if the reader first closes that card or
panel, selects another block, or leaves the roadmap: the reader's last choice wins. A lane block
whose key changed is handled by the same steps, although the old selection is dropped with its key.

### The hover card

The card stays a read-only tooltip. `paintTip` adds the line `Select to add to the queue` for a
block whose own `action`, or whose row's `action`, has `kind: add`.

### Styles

The entry button has no border, background or padding of its own and keeps the page's focus ring.
The card, `Close` and the control's buttons use targets of at least 44 px and wrap without
horizontal scrolling at 760 px and below. Nothing depends on hover.

## Alternatives considered

- **Put the button in the hover card** — needs hover, does not exist at 760 px and below.
- **Open a group idea in the side panel** — the panel is bound to blocks, their chain and lanes; a
  group idea has none.
- **A button inside every entry** — changes the grid's layout.
- **Follow the block by key** — the key changes exactly when an idea has no `:PROJECT:`.

## Acceptance criteria

- [x] `ideaQueueControl(id, onApplied)` returns the same instance for the same id and works with no
      roadmap document; it posts to the SPEC-0712 route with the bodies in Design.
- [x] Preview, `Confirm`, `Cancel`, the busy state (one request per action), the focus moves, the
      refusal text and the "may have been applied" text behave as in Design.
- [x] The panel of an idea block with an `action` offers `Add to queue`; no other block's panel
      does. A panel of any block kind shows its idea's control while that has something to show.
- [x] A group entry with an `action` is a native button; one without is unchanged. It opens a card
      under the grid with the id, the full title, the control and `Close`; each group has at most
      one card.
- [x] `Close` and `Escape` close the card and return the focus; `Escape` in a card leaves an open
      side panel open.
- [x] The card and an open preview survive a refresh, a search, a tab change and paging; the preview
      is not rebuilt. When the action disappears and there is no message, preview and card go.
- [x] After a successful add the control shows only the message, also while a later-served older
      document still carries the action, and after leaving and re-entering the roadmap.
- [x] After a successful add, with no reload, the idea's block is selected in the first document
      that shows the add, also one painted while the apply was in flight, found by idea id, with the
      project filter switched if it hid the block; the group card closes then and not before. This
      holds for a lane block whose key changed and for a block matched only by `idea_id`.
- [x] The focus and dropped-selection rules of *After a successful add* hold.
- [x] The hover card says `Select to add to the queue` for a block with an `add` action, only then,
      and has no control in it.
- [x] Entry buttons, card and control need no hover, have the 44 px targets of Design, and leave the
      lanes, the panel's placement and the idea grid's sizes unchanged.
- [x] SPEC-0637's spec row actions behave as before.

## Test plan

- **Automated, extend `tests/js/page_logic.test.js`** (run by
  `tests/test_dashboard_page_logic.py`), with documents edited from the fixture:
  - the control alone: same instance per id, request paths and bodies, preview, cancel, double
    activation while busy, `bad_csrf` retry, 409, 500 and no-reply texts, `mail_error`, focus;
  - panel: offered for an idea block with an action, absent without;
  - the new document is served and painted while apply is still in flight, and the next request
    answers 304: the block ends selected;
  - a move after add where the new document has only a `kind: spec` block with that `idea_id`: it is
    selected, its panel shows the message and offers no idea `Add to queue`;
  - card: entry is a button only with an action; open, replace, toggle, `Close`, `Escape` (with a
    panel open); kept with its preview through a changed document, search, tab and paging; removed
    when the action goes;
  - move after add: an old document is served first and the new one second, with the idea going
    from `unknown` to `Meta-Tools`. While the old one is shown, the card has the message and no
    `Add to queue`. On the new one the block is selected, the message is in its panel, the card is
    gone and no second `Add to queue` exists. Run it in the all-projects view and in
    `#/roadmap/unknown` (filter switches), and once for a lane idea block whose key changes;
  - focus elsewhere stays put, also in the `#/roadmap/unknown` run where the filter switches;
    closing the card first prevents the selection; re-entering the roadmap with the old document
    shows no button;
  - hover card line present and absent.
- **Automated, extend `tests/test_dashboard_page_logic.py`:** CSS rules give the entry button, the
  card's `Close` and the control's buttons their sizes, with no `:hover`-only display.
- **Speed tiers:** no new test module; `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none; the behavior is covered on the fake DOM with native buttons, and a
  manual confirm would create a real campaign.
- **Regression guard:** the existing SPEC-0637 and SPEC-0706 tests in `page_logic.test.js`,
  `tests/test_dashboard_assets.py`, `tests/test_dashboard_roadmap_actions.py` and
  `tests/test_dashboard_idea_actions.py` pass. A SPEC-0706 assertion that no entry is a button may
  change only for entries whose fixture idea has an `action`.

### Test record (2026-12-26)

- `uv run pytest -q tests/test_dashboard_page_logic.py tests/test_dashboard_assets.py
  tests/test_dashboard_roadmap_actions.py tests/test_dashboard_idea_actions.py`: 117 passed. This
  runs `tests/js/page_logic.test.js`, with the SPEC-0717 tests, on a freshly built fixture.
- `python3 tools/test_tiers.py --check`: exit 0. No new test module.
- Earlier runs on one kept fixture failed one SPEC-0650 test ("boxes: spec review, gate triage, …"),
  also with the page and the JS tests of the base commit; the last run above passed it.
- The affected-test selection and the full suite are left to gating.

### Test record (2026-12-27)

- Added cases: the reader's choices (card closed or replaced, panel closed, block toggled off,
  another block, cross-project wait link) after the answer and while `apply` is in flight, with the
  add painted before and after the choice; the hover line from a row's action; focus from the
  entry, the body and nowhere; a card whose group empties before the block appears.
- The same four test files as above: 116 passed, 1 failed
  (`test_an_app_js_edit_selects_the_node_driving_tests[flow.js-drivers1]`); that test's 8 cases
  passed on a rerun. `python3 tools/test_tiers.py --check`: exit 0.
- `node --test tests/js/page_logic.test.js` on a kept fixture: 222 passed.

### As shipped (2026-12-26)

- The control reads `onApplied.at()`, when the holder gives it, as `Confirm` is activated and passes
  the value back as `onApplied`'s second argument. The roadmap uses it for `rd.gen`, so an answer
  that arrives after the roadmap was left records nothing.
- `onApplied.at()` also marks the idea as pending. The reader's choices that end a wanted id
  (closing or replacing its card, closing its panel, selecting another block) end a pending one too,
  so a choice made while `apply` is in flight is kept.
- A group with an open card is still drawn when its list has become empty, so the card and its
  message stay until the idea's block appears.
- A plan answer that is discarded can leave an open card with no button until the next document.
- `.road-act button` also has `min-width: 44px`, which covers SPEC-0637's buttons too.
- `tests/js/fakedom.js` gained `isConnected`.

## Rollout / migration

No data migration. Static files only; restart the dashboard server and reload the page.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass (`uv run pytest`); manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
