---
id: SPEC-0816
title: "Main dashboard shows a parked item: top line, card, order and fold"
short_title: "Parked items show on the main page"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1984
parent: none
kind: feature
---

## Context

The human reported on 2026-12-27 that IDEA-1910 "shows as parked only if I go to its run directly,
but nothing shows up in the main dashboard". A campaign parked with the conductor is in the
snapshot section `conductor_handling`, and the main page
(`src/nightwright/agentic/dashboard/static/home.js`) hides it in three ways:

1. **Top line.** `troubleModel` builds its own health text and ignores `conductor_handling`, so it
   says a green "all good". `assess()` in `app.js` counts the same park as amber "N parked", as
   [SPEC-0618](./0618-dashboard-opaque-sticky-header-and-the-global.md) requires.
   [SPEC-0661](./0661-main-dashboard-page-one-screen-grid-of-running.md) lost this on the main page.
2. **Card.** It looks like a running one: no amber, last in the grid, the step dots show a green
   current step, the run line says "Between steps 7h 34m", and the text "Parked, waits for …"
   gives no reason.
3. **Fold.** In a window that is too short, `foldCalm` folds the cards sent back least, then the
   cheapest, whatever their kind. A parked card is then among the first folded, under
   "+ N more running".

```nw-picture
part: Dashboard
picture: none
```

## Goals / Non-goals

**Goals**
- The main page's top line is amber and counts parks as the shared header does.
- A parked card is recognizable at a glance and says why it is parked and what it waits for.
- Parked cards come first and are never folded away.

**Non-goals**
- A layout change or a new mockup: the idea asks for a small change to the approved page.
- Changes to the snapshot, the queue or any park decision; the page already receives every field
  it needs.
- Changes to the campaign page, the roadmap, the TUI or `assess()`.
- Parks owned by the human: they stay needs bars, not cards
  ([SPEC-0661](./0661-main-dashboard-page-one-screen-grid-of-running.md)).

## Decision

Change `home.js` (and one rule in `app.css`) so that the main page follows
[SPEC-0618](./0618-dashboard-opaque-sticky-header-and-the-global.md)'s rule for parks, draws a
parked card with the existing amber mark and a reason line, lists parked cards first and never
folds them. This replaces, for conductor-parked cards only, three rules of
[SPEC-0661](./0661-main-dashboard-page-one-screen-grid-of-running.md): "no amber", their place
after the waiting cards, and their part in the fold. SPEC-0661 is otherwise unchanged and is not
superseded.

A "parked card" below is a card of kind `conductor`. A running campaign with a park request that
is not yet applied stands in both `active` and `conductor_handling`; it stays a running card.

## Design

### Top line

`troubleModel` adds the warning `"<n> parked"` right after the "need you" part, where `<n>` is the
length of `snap.conductor_handling` when it is an array, else 0. This is the rule `assess()` uses,
so a pending park request counts too.

Every park shows on the line whoever owns it, in SPEC-0618's words: a park owned by the conductor
(including one that waits for a steward or for the queue) as "N parked", a park owned by the human
as "N need you", as today. A park is not counted in both. The dot is amber (`w`) unless a red
state (runner down, conductor down, main red) or a lost connection wins, as today.

### Order

`cardsOf` keeps its duplicate rule (a campaign in `active` or `waiting` keeps that card) and then
moves the parked cards to the front with a stable partition. The order becomes parked, running,
waiting; inside each group it stays oldest `created_at` first.

### Card

`cardModel`, for kind `conductor`:

- `parkText` (the reason line and the preview text) is the first of:
  1. `park.decision.text` (the latest note after the park, normally the conductor's), without a
     leading `decision <word> (<rule>): `;
  2. `park.detail`;
  3. the reason words (`park.reason`, else `progress.park_reason`, else "parked", with
     underscores as spaces), capitalized.
  It is the first non-empty line of that text.
- `parkDetail` is `park.detail` when it is non-empty and differs from `parkText`, else null.
- `say` and `sayLong` stay as today ("Parked, waits for …" or "Parked, the conductor has it",
  plus ", overdue"): they name what the park waits for.

`card`, for a parked card, at every density (L, M, S and the phone's M):

- classes `pk` (the existing 2 px amber border) and `parked`;
- the headline span also has `wt` (amber text);
- the run line (who, gauge, time: "Between steps 7h 34m") is replaced by one amber line with
  `parkText`, cut with an ellipsis (`el wt`). Cost and cap stay where they are. The card keeps its
  height and its number of lines, and the time in state stays in the card's head.

`app.css` adds one rule so that the current step dot of a parked card is amber, not green:
`body.home .it.parked .steps u.c { border-color: var(--c-wait); }`.

The item preview of a parked card shows `parkText` in full under "Parked" and, when `parkDetail`
is not null, the detail below it.

### Fold

`foldCalm(cards, k)` picks its `k` cards only from cards whose kind is not `conductor`, with the
same ranking; it returns fewer than `k` when there are fewer such cards. `body` uses the returned
list for `view.folded`, the tile's count and the list preview. With nothing folded there is no
tile. A parked card can therefore never stand under "+ N more running", and the label keeps its
words. When the parked cards alone do not fit, the grid holds them all and `#main` scrolls
(`overflow: auto`, as it does below the design size). `gridLayout` does not change.

## Alternatives considered

- **Count human-owned parks in "N parked" too** — counts one park twice beside "N need you" and
  differs from the shared header and SPEC-0618.
- **Call `assess()` from `home.js`** — the home line also has "main red", "main re-checking" and
  the answered-escalation filter, which `assess()` does not have.
- **Add a reason line to the parked card** — a card of density S or M has a fixed height; the run
  line says nothing on a parked card, so the reason takes its place.
- **A separate section for parked items** — a layout change to an approved page.

## Acceptance criteria

- [x] AC1: With a healthy runner and conductor and one conductor-owned park, the main page's top
      line reads "1 parked" with the amber dot, not "all good".
- [x] AC2: With one human-owned park and one conductor-owned park the line reads
      "1 need you, 1 parked"; with a down runner and a park the dot stays red; with no park it is
      as before.
- [x] AC3: Parked cards come before running and waiting cards, oldest first among themselves; a
      running campaign with a pending park request is one running card.
- [x] AC4: A parked card has the classes `pk` and `parked` and an amber headline that says what it
      waits for, at densities L, M and S.
- [x] AC5: A parked card shows one reason line, chosen as in the Design (latest note without its
      `decision …:` prefix, else the park detail, else the reason words), and does not show
      "Between steps".
- [x] AC6: The current step dot of a parked card is styled amber by the new `app.css` rule.
- [x] AC7: The parked card's preview shows the reason in full and, when different, the park
      detail.
- [x] AC8: When cards are folded, no parked card is folded, even when it has the fewest
      send-backs and the lowest cost; the tile's count and list hold only other cards.
- [x] AC9: When all cards that do not fit are parked, every parked card is in the grid and there is
      no "more running" tile.

## Test plan

- **Automated tests:** extend `tests/js/page_logic.test.js` (run by
  `tests/test_dashboard_page_logic.py`, which keeps its `fast` marker), with tests named
  `SPEC-0816 …`:
  - page logic with one conductor-owned park: top line (AC1), `pk`, `parked` and `wt` (AC4),
    reason line and no "Between steps" (AC5), first in the grid (AC3), and not folded in a small
    window with many running cards that rank above it for folding (AC8);
  - `troubleModel`: the cases of AC2;
  - `homeView`: the order and the pending-request row (AC3);
  - `cardModel`: each of the three reason sources, the prefix, a multi-line text and
    `parkDetail` (AC5, AC7); the preview's text (AC7);
  - the drawn card at L, M and S (AC4, AC5);
  - `foldCalm` and the page with only parked cards over capacity (AC8, AC9).
  - Update the existing tests that expect the old order (active, waiting, conductor) or the old
    `foldCalm` picks.
- **Style check:** a test in the same module reads `static/app.css` and finds the parked step dot
  rule (AC6). `uv run pytest tests/test_dashboard_page_logic.py tests/test_dashboard_assets.py`
  passes.
- **Manual verification:** none.
- **Regression guard:** the two test files above; the project's gates pass.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_dashboard_page_logic.py tests/test_dashboard_assets.py`: 83 passed.
- `node --test tests/js/page_logic.test.js`: 131 passed, 0 failed (fixture-only tests skip
  without the pytest driver, which runs them above).
- AC1: `tests/js/page_logic.test.js::SPEC-0816 one conductor-owned park: amber line, amber card with its reason, first in the grid`
- AC2: `…::SPEC-0816 troubleModel: parks by owner, a pending request, a red state and no park`
- AC3: `…::SPEC-0816 homeView: parked, running, waiting, oldest first; a pending request stays running`
- AC4, AC5: `…::SPEC-0816 the drawn parked card at densities L, M and S`
- AC5: `…::SPEC-0816 cardModel: the reason line's three sources, its prefix, several lines and the detail`
- AC6: `tests/test_dashboard_page_logic.py::test_a_parked_cards_current_step_dot_is_amber`
- AC7: `…::SPEC-0816 the parked card's preview: the reason in full and, when different, the detail`
- AC8: `…::SPEC-0816 a small window folds running cards, never a parked one`
- AC9: `…::SPEC-0816 foldCalm and the page: parked cards over capacity are all drawn, with no tile`
- The affected tests and the no-regressions run were left to gating.

## Clock Log

## Rollout / migration

None: static page files only. The dashboard serves the new files once the change is merged.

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
