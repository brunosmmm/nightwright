---
id: SPEC-0706
title: "Roadmap ideas: bounded group, folded idea chains, hover card"
short_title: "Roadmap ideas group and hover card"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
milestone: "M9: agentic workflow"
tags: [dashboard]
kind: feature
parent: SPEC-0676
source_idea: IDEA-1694
depends_on: [SPEC-0690]
---

## Context

The roadmap page by project ([SPEC-0690](./0690-roadmap-page-by-project-selector-sections-true.md))
draws the items of `map.items`. It does not read the document's `ideas` key
([SPEC-0681](./0681-roadmap-by-project-true-dependency-map-project.md)), so open ideas without a spec
are not on the page, and a project with only such ideas shows nothing in All projects. A long chain
of ideas takes a full lane there, a wait chain lights only after a click, and nothing explains the
block styles. SPEC-0681 and SPEC-0690 left these out as one remainder, which is this spec. The
approved look is in [docs/design/project-identity](../design/project-identity/README.md)
(`roadmap-all.png`, `roadmap-meta-tools.png`, `roadmap-hover-dark.png`).

## Goals / Non-goals

**Goals**
- Every open idea without a spec can be found on the page, and no number of ideas makes the page
  longer than one page of blocks.
- In All projects, a chain that is only ideas takes one line.
- Hovering or focusing a block shows its wait chain and the main facts, and a key names the styles.

**Non-goals**
- Changes to the server document, `roadmap_view.py`, `roadmap_map.py`, the CLI text, the queue
  actions, the main page or the campaign page.
- Lane layout (column order, wrapping) and the lane rules of SPEC-0690.
- A panel or any action for an idea of the group.
- Folding "Epics to close" above 760 px, or restyling the selector as in the captures.
- A hover card at 760 px and below, where there is no hover.
- Shipping the mockup's code.

## Decision

The page gets an "Ideas without a spec" group per project, built from `ideas`, with a fixed page
size. Projects with nothing but ideas share one line in All projects. In All projects an idea-only
chain is folded to one line. Blocks get a hover and focus card, and the page gets a key. The change
is to the static page (`static/lanes.js`, `static/app.js`, `static/app.css`) and, for any new colour
pair, `tools/dashboard_contrast.py`.

This amends SPEC-0690 for these points only; SPEC-0690 stays `done`.

## Design

### Model (`static/lanes.js`, still pure)

- Each project view of `model(doc, project)` gets `ideas`: the entries of `doc.ideas` of that
  project, in document order (newest first). `ideas` entries are never blocks, are not counted in
  the first line's numbers and add no wait.
- A project of the model that only `ideas` names is added like the others SPEC-0690 adds.
- In All projects, a project with no block and no epic card gets no view. If it has ideas it is
  listed, in project order, in `model.bare`.
- In a one-project view the selected project has a view when it has a block, a card or an idea.
- Each lane gets `ideaChain`: true when the lane has a graph, every block of it has `kind` `idea`
  and `section` `idea`, every block of it has a `needs` link to or from another block of the lane,
  and no block of it has a `remote_waits` or `other_waits` entry. A lane that waits outside itself
  is never folded, so no wait of its own is hidden.
- A document without `map` has no `ideas`: no group and no shared line. SPEC-0690's message stays.

### The group

It is the last part under a project heading, after "Epics to close", and only when the project has
an idea.

- **Head:** `Ideas without a spec`, then `N, no order recorded`, then the `Show` / `Hide` button.
  N counts the ideas that are not follow-ups. No text on the page calls these ideas independent.
- **Fold:** closed in All projects until `Show`, open in a one-project view until `Hide`, at every
  width. The two views keep their choice apart, and a refresh keeps it.
- **Controls:** a search field (`type="search"`, labelled `Find an idea in <project>`) and three
  filter buttons with `aria-pressed`: `Ideas N` (not `follow_up`, the default), `Explored N`
  (`explored` and not `follow_up`) and `Review follow-ups N` (`follow_up`). All three are always
  shown, a filter with N of 0 disabled (never `Ideas`, the default), so the height does not depend
  on which kinds exist.
- **Search** narrows the chosen filter by a case-insensitive match on id and title. So a follow-up
  appears only under its own filter. No hit reads `No idea matches.`; a filter with no idea reads
  `No ideas here.`
- **Blocks:** list items, not buttons. Each shows the idea id (no `/ no spec yet`: the head says it)
  and the title, clamped to two lines, at one fixed height. Its `title` attribute reads
  `<title>. Explored` or `<title>. Just noted`, followed by `, last changed <updated>` when
  `updated` is not empty. Explored blocks look different from noted ones. Text enters through
  `textContent`.
- **Grid:** `repeat(5, minmax(0, 1fr))` above 760 px, one column at 760 px and below; long words wrap
  (`overflow-wrap: anywhere`).
- **Paging:** at most 15 blocks, 6 at 760 px and below. With more hits than that, `Newer`,
  `A to B of N` and `Older` follow the grid, the unusable button disabled, and a short last page is
  padded with hidden placeholders (`aria-hidden`, `visibility: hidden`) so the buttons do not move.
  Typing or changing the filter goes to the first page. A resize across 760 px repaints with the new
  size.
- **State:** the search text, filter and page are held per project while the roadmap is open. A
  refresh keeps them, keeps the search field's node and focus, and clamps the page to what is left.

A folded group builds no blocks. The same group with 16 ideas and with 219 ideas plus 171 follow-ups
has the same height when first opened.

### Projects with nothing but ideas

In All projects, `model.bare` is painted as one line after the last project:
`Nothing running or queued`, then per project its tag (a button that opens the project's view) and
`N ideas` (`1 idea`), follow-ups not counted, or `F follow-ups` (`1 follow-up`) when N is 0. The page
never says "only ideas".

The one-project view of such a project shows its heading (`nothing running`), the line
`Nothing running or queued.` and the open group. When All projects has no view and no `bare` entry,
it reads `No unfinished work.` as before; with `bare` entries only, the shared line replaces it.

### Folded idea chains

In All projects, a lane with `ideaChain` shows, instead of its graph, one line:
`N ideas in order` and `Show`. A `No epic` lane is that line alone; an epic lane keeps its epic head
and the line replaces its graph, so every epic stays shown. `Show` draws the lane as before and reads
`Hide`; the choice is kept like other lane folds, and the lines are drawn when it opens. This applies
at every width. In a one-project view the chain is drawn as before (SPEC-0690's phone folding
unchanged).

### Hover, focus and the card

Above 760 px, and while nothing is selected, `mouseenter` or `focus` on a block button (not a lane
head name, a card or a group idea):

- lights the block's wait chain (`lanes.chain`) and dims the rest, when the chain has more than the
  block itself;
- shows one card, `#road-tip` with `role="tooltip"`, named by the button's `aria-describedby`:
  - the full `title`, clamped to three lines;
  - the block's state words, if any, then `in epic <short title>`, `no epic`, `epic not recorded` or
    `epic conflict`;
  - `Waits for: ` every `needs`, `remote_waits` and `other_waits` entry (numbers, with the project
    name for another project; the ref for `other_waits`), else `nothing`;
  - `Holds up: ` the block's waiters the same way, at most six and then `and K more`, else `nothing`.

`mouseleave`, `blur`, a click and `Escape` remove the card and the light. A selection replaces them.
A refresh keeps them while the block is still drawn, else removes them. The card sits inside the
roadmap's list element, below the block, above it when there is no room below in the window, and
never past the element's left or right edge. It is placed through CSSOM (no `style` attribute, no CSP
change) and takes no pointer events.

### Key

One key, after the first line and the selector: `must finish first`, `running`, `parked`,
`nothing in its way`, `not started`, `idea`, each with a decorative (`aria-hidden`) swatch in the
block's own tokens. It is one line at 1440 px and may wrap on a narrow screen.

### No sideways scroll

With 0 and with 400 ideas, the page does not scroll sideways at 1440 and 390 px. New buttons and the
search field follow the roadmap's target size, focus and token rules.

## Alternatives considered

- **Show all ideas, folded:** an open group would be hundreds of blocks long.
- **Let search cross the filters, as the mockup does:** follow-ups would show outside their filter.
- **Put ideas in "No dependencies":** that says they wait for nothing, but no order is recorded.
- **A card from the `title` attribute only:** no keyboard access and no chain.

## Acceptance criteria

- [x] Each project with open ideas without a spec has the group under its heading (or an entry in the
      shared line); it starts folded in All and open in a one-project view, and its head reads
      `Ideas without a spec` and `N, no order recorded`. No page text says "independent" or
      "only ideas".
- [x] Search, `Ideas`, `Explored` and `Review follow-ups` select the stated ideas; a follow-up shows
      under its own filter only, also while searching.
- [x] At most 15 blocks show, 6 at 760 px and below; paging reaches every idea, and search text,
      filter, page and focus survive a refresh.
- [x] The open group has the same height with 16 ideas and with 219 plus 171 follow-ups, at 1440 and
      390 px.
- [x] Projects with no block and no card share one `Nothing running or queued` line in All, with a
      working tag and count each; the one-project view of one shows its group.
- [x] In All, an idea-only chain is one `N ideas in order` line with `Show`, at every width; a chain
      with a spec, a campaign or an outside wait is not folded, and a one-project view folds none this
      way. An epic lane keeps its head.
- [x] Hover and focus on a block light its chain and show the card with the stated lines; leave,
      blur, click and `Escape` remove it; a selection and a narrow screen show none.
- [x] The key names the six styles and is one line at 1440 px.
- [x] No sideways page scroll at 1440 and 390 px, light and dark, with 0 and with 400 ideas;
      `tools/dashboard_contrast.py` passes.

## Test plan

No new test module; each module below keeps its speed tier.

- **`tests/js/page_logic.test.js`** (run by `tests/test_dashboard_page_logic.py`), with ideas,
  follow-ups, an ideas-only project and idea chains added to the fixture built by the real builder
  (`tests/js/fakedom.js` extended as needed):
  - model: ideas per project and order, `bare`, a project only `ideas` names, `ideaChain` true and
    false (a spec in the chain, a live campaign, a remote wait, an other wait, an unlinked block),
    a document without `map`;
  - group: head words, default fold per view and its persistence, the three filters, search within
    a filter, follow-ups hidden elsewhere, 15 and 6 per page, paging ends, placeholders, the resize
    across 760 px, state and focus across a refresh, a shrinking list;
  - shared line: words, counts, follow-ups-only project, the tag's route; `No unfinished work.`;
  - chain line: All against one project, `Show` and `Hide`, epic head kept;
  - card: each line and its `nothing` form, the six-waiter cut, each way of removing it, no card
    with a selection, on a narrow screen or on a head name, a refresh during hover; the chain lit;
  - key entries.
- **`tests/test_dashboard_page_logic.py`:** CSS assertions for the group grid, the two-line clamp and
  the three-line card title.
- **`tests/test_dashboard_assets.py`:** its roadmap CSS and JS guards pass over the new rules.
- **`tests/test_dashboard_layout.py`** (headless Chromium), at 1440 and 390 px, light and dark: no
  sideways scroll with 0 and 400 ideas (long unbroken titles included); equal open-group height with
  16 ideas and with 219 plus 171 follow-ups; the key on one line at 1440 px.
- **Contrast:** `python3 tools/dashboard_contrast.py` exits 0, with any new text pair added to it.
- **Regression:** `tests/test_dashboard_roadmap.py`, `tests/test_dashboard_roadmap_actions.py`,
  `tests/test_roadmap_view.py` and `tests/test_roadmap_map.py` pass. `python3 tools/test_tiers.py
  --check` exits 0.
- **Manual verification:** serve the dashboard from this tree on the live data. At 1440 and 390 px,
  light and dark: open and page a large group, search it, use each filter, open an ideas-only project
  from the shared line, `Show` a folded chain and check its lines, hover and Tab to blocks near each
  window edge, and compare with `roadmap-all.png`, `roadmap-meta-tools.png` and
  `roadmap-hover-dark.png`. Record the result under *As shipped*.

### Test record (2026-12-26)

- `uv run pytest -q` over `tests/test_dashboard_page_logic.py` (runs `tests/js/page_logic.test.js`),
  `tests/test_dashboard_assets.py`, `tests/test_dashboard_layout.py` (headless Chromium),
  `tests/test_dashboard_roadmap.py`, `tests/test_dashboard_roadmap_actions.py`,
  `tests/test_roadmap_view.py` and `tests/test_roadmap_map.py`: 275 passed. The one later change is
  the font weight of an idea's title; `test_dashboard_assets.py` and the idea and roadmap layout
  tests were run again after it.
- `python3 tools/dashboard_contrast.py` and `python3 tools/test_tiers.py --check` exit 0. No new
  colour pair was needed.
- The affected-test selection was left to gating.

### Test record (2026-12-26, after the first gate)

- The gate's `tests/test_dashboard_tokens.py` allows `--c-wait` only on named selectors. The key's
  parked swatch (`.road-swatch.is-park`) uses it as the parked block does, so it was added to that
  list; the CSS is unchanged. `uv run pytest -q tests/test_dashboard_tokens.py`: 30 passed.
- That gate stopped at its first failure; the rest of the affected tests are left to gating.

### Test record (2026-12-26, after review)

- Tests only. Added: an explored follow-up in the ideas fixture, kept out of `Explored` (also while
  searching) and shown under `Review follow-ups`; the chosen filter across a refresh; a shown chain
  lane, with and without an epic, has `is-open` and no phone fold button; the card's whole second
  line for a mapped epic, an epic not on the map, `conflict`, `not recorded` and no epic, each with
  its state words; a resize to 760 px removes the card and the light.
- Each of these failed with the matching line of `app.js` broken in a temporary copy.
- `uv run pytest -q tests/test_dashboard_page_logic.py`: 20 passed. Earlier runs on this loaded box
  failed twice for reasons outside this spec: the selection-driver test timed out (passed alone),
  and the SPEC-0650 box test of `page_logic.test.js` depends on the clock (it also failed on the
  code from before this spec, and passed later unchanged).

### As shipped (2026-12-26)

- The ideas fixture is its own document from the real builder (`ideas_fixture`), so the SPEC-0690
  fixtures keep their counts. One SPEC-0690 page test now opens the idea chain of its fixture
  before it reads a block of it.
- A folded or folded-out chain lane has no phone fold button: the chain line is its fold.
- A card names an epic that is not on the map by its id (`in epic SPEC-NNNN`).
- Closing the panel returns the focus to the block without showing its card.
- When the focused `Newer` or `Older` becomes disabled, the focus moves to the other one.
- `last changed` shows `updated` as the document gives it.
- Manual verification: instead of a second server, this tree's static page was run in headless
  Chromium on the documents the running dashboard answered (`GET` only; 45 map items, about 700
  ideas). Screenshots at 1440 and 390 px, light and dark, showed the open group, the shared line, a
  shown chain with its line, and the hover card. A script paged, searched and used each filter,
  opened an ideas-only project from the shared line, and focused every block (19) with its card
  inside the list's sides; the card, the search text, the page and the focus held across the timed
  refresh, and `Escape` and blur removed the card. Below-or-above placement is covered by the page
  test. Against the three captures, the selector and the rules between projects stay as SPEC-0690
  drew them (non-goals).

## Rollout / migration

One change to the static page; the server document is unchanged, so reverting restores the SPEC-0690
page. SPEC-0690 gets a dated note pointing here.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
