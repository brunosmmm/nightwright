---
id: SPEC-0690
title: "Roadmap page by project: selector, sections, true waits"
short_title: "Roadmap page by project"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
milestone: "M9: agentic workflow"
tags: [dashboard]
kind: feature
parent: SPEC-0676
source_idea: IDEA-1692
depends_on: [SPEC-0681]
---

## Context

The roadmap page (`#/roadmap`, `static/app.js`, `static/lanes.js`) draws
[SPEC-0638](./0638-roadmap-page-replace-the-list-with-project-lanes.md)'s lanes from `sections`. It
calls epics "projects", does not group by project, and misses waits recorded across projects, between
epics and on ideas. [SPEC-0681](./0681-roadmap-by-project-true-dependency-map-project.md) added the
keys `projects`, `map` and `ideas` to the same document, which the page ignores. This spec is the
page that reads them: the first remainder of SPEC-0681. The approved look is in
[docs/design/project-identity](../design/project-identity/README.md).

## Goals / Non-goals

**Goals**
- The page is grouped by project, can show one project, and shows every unmet wait.
- Projects are tagged in their stored colors, epics are called "epic", and every block has a panel.

**Non-goals**
- Lane layout changes (fewer crossings, wrapped long chains, `In a cycle with` on blocks that have no
  row): the second remainder of SPEC-0681.
- The ideas group, the shared "Nothing running or queued" line, the idea-chain fold, the hover card
  and the key: the third remainder of SPEC-0681. The `ideas` key is not read here.
- Changes to `roadmap_view.py`, `roadmap_map.py`, the CLI text, the queue actions, the main page or
  the campaign page.
- Shipping the mockup's code.

## Decision

The page draws its blocks from `map.items` and its epics from `map.epics`, grouped under one heading
per project, with a project selector in the route. Each block is joined to its `sections` row by
`item.row`, so row words, marks and actions stay as they are. The change is to the static page and
`tools/dashboard_contrast.py` only.

These rules replace SPEC-0638's lanes ("Which lane"), block height steps, `Holds up` threshold and
project mark, and SPEC-0639's count line words. Fetching, timers, messages, patching, reading
position, the action area, phone folding, lines, gaps and the CSP rules stay.

## Design

### Model (pure function in `static/lanes.js`)

`model(doc, project)` returns the projects, and for each shown project its lanes, "No dependencies"
items and epic cards. It does no DOM work, so node tests call it directly.

- **Blocks** are `map.items`. A non-epic row that no item's `row` names, and, in a document without
  `map`, every non-epic row, becomes a block made from the row: `needs` matched to rows of its project
  (others become `other_waits` with `why` `not on the map`), `epic` from `parent`. So no row is lost.
- **Projects** of the model are `projects[]`, followed, by name, by every project of a `map.epics`
  entry that `projects[]` lacks (an epic whose parts are all finished has no item), with slot `none`
  and zero counts. These have headings and selector entries like the others.
- **Waiters** of a block are the blocks of any project that wait on it through `needs` or
  `remote_waits`, directly or not, never itself (so cycles end). The model sets `holds` to their
  number, over the whole document, which equals `item.holds` when no block is made from a row.
- **Epics** are `map.epics`; without `map`, the epic rows with counts from `parts`.
- `lanes.holds` returns each block's `holds`. `layout` and `chain` take blocks.
- A block that is itself an epic (its key is in `map.epics`) belongs to that epic.
- An item **has a known epic** when `epic` is a key of `map.epics`, or it is an epic itself.

A document without `map` (SPEC-0681 *Failure*) also shows `Some projects, waits and counts are
missing: the project map could not be built.` in the message line. Its projects come from the rows,
each with slot `none`, and the unknown numbers read `not recorded`.

### Lanes, per project

1. Join items connected by `needs`, then merge every group holding items of the same epic (union of
   both relations).
2. Every group of two or more joined by a `needs` link is a lane, with every other item of its epics.
3. A remaining item is **quiet** when it has no `needs` link either way, empty `remote_waits` and
   `other_waits`, and `holds` 0. A remaining item that is not quiet and has a known epic goes to that
   epic's lane (made if missing).
4. A lane takes every other item of its epics, quiet ones included: lane membership wins over
   "quiet".
5. Of what is left, quiet items go to **No dependencies**. The others have no known epic: they share
   one `No epic` lane.

A lane holding any item with a known epic is an **epic lane**: its head lists those epics, and its
blocks without one read `no epic` (`epic not recorded` or `epic conflict` when the item says so). Any
other lane is titled `No epic`. A quiet item with a known epic reads `Epic <short title>`.

An epic's items may lie in several projects. Each project lists the epic in at most one lane head, the
lane holding that project's items of it. The epic's own project shows it exactly once: in a lane head
there, else as a card under **Epics to close**, even when another project's lane head lists it. Head
and card counts are the global `map.epics` counts.

So an internal epic with a boardwright child is, in All projects and in the Meta-Tools view, in one
Meta-Tools lane head or card. When boardwright has a lane with its items, that lane head lists it too,
in All projects and in the boardwright view. When boardwright's items of it are all quiet, the
boardwright view names it only on those blocks (`Epic <short title>`).

**Order.** Projects in the model's order. Under a project heading: lanes, then No dependencies, then
Epics to close. Lanes are ordered by their hottest item (`parked`, then `running`, then `queued`,
then the rest), then by size (larger first), then by first key. No dependencies uses the same heat
order, then key.

**Headings** are the project tag and `R running, P parked, Q queued` (zero parts omitted), else
`nothing running`. Above 760 px they are sticky under the top bar. In All projects, a project with no
block and no card has no heading. A selected project with neither reads `Nothing running or queued.`

### Selector and route

- `All projects` and one entry per project of the model, in that order. Above 760 px they are links, with
  `aria-current="page"` on the shown one and `N parked` when N is above 0. At most 760 px wide they
  are one native `<select>` whose option text is the name plus the non-zero parked and running counts.
- The route is `#/roadmap` or `#/roadmap/<encodeURIComponent(name)>`, so reload and Back keep the
  project. An unknown or undecodable name shows All projects.
- A change between these routes repaints from the held document, without a fetch, and clears the
  selection.

### Words

Epics are called "epic" everywhere on the page: `Epics to close` (was `Ready to close`), `No epic`
(was `Not in a project`), and the first line `N items have nothing in their way, M are waiting, K
epics are ready to close.` followed by running, queued and free slots as today. N, M and K count the
shown projects; idea blocks are counted in neither N nor M. In a one-project view running and queued
are that project's; free slots stay global. The `Epics to close` count line keeps SPEC-0639's three
groups, with `epic` for `project`; a card without a row counts as not ready.

### Tags and numbers

- A tag is a real element whose text is the full project name, with class `ptag p<slot>` (`p-none`
  for slot `none`): 11.5px/17px, weight 600, padding `0 6px`, radius 4px, first in its identity line,
  never cut. It is on headings, selector links, cross-project links and the panel. It is left out under
  a heading with the same tag and in a one-project view (except selector entries and cross-project
  links). A lane-head name and a panel for another project's epic carry its tag in every view, since
  spec numbers repeat across projects. The text `project` mark on blocks and panel is removed.
- `app.css` `:root` gets `--proj-0` to `--proj-7` as `light-dark()` pairs, in the order of the
  mockup README's eight colors, with `--card` as tag text. `tools/dashboard_contrast.py` checks all
  eight and the neutral tag, both schemes, at 4.5:1, plus the text of the idea block. If SPEC-0682
  has already added a tag class or tokens, the page uses them and adds none.
- Every block and panel shows `idea / spec` from `idea_id` and `spec_id`, in full
  (`IDEA-1630 / SPEC-0655`). `none` reads `no idea` or `no spec yet`; `not recorded` and `conflict`
  read `idea not recorded`, `spec conflict` and so on. A campaign with neither an idea nor a spec
  shows its id alone. Each half is a `white-space: nowrap` span, so a line breaks only at ` / `.

### Block

A native button: numbers, `short_title` clamped to two lines, state words, marks, `Holds up N`, the
epic words above and the written waits.

- **State words and marks:** SPEC-0638's tables on the row, for a block with a row. A block without
  one has no marks and reads from `section`: `Parked`, `Queued`, `Running: <state>`, `Stopped earlier`,
  `Can start`, `Needs acceptance`, `Idea`; `blocked` reads `Not started`, or `Started, nobody on it`
  when `started`; `unattended` reads `Started, nobody on it`; `open_projects` and `to_close` have none.
  When the item has any entry in `needs`, `remote_waits` or `other_waits`, the block is never green,
  and where the row's words would be `Can start` or `Blocked` it reads `Not started` (or `Started,
  nobody on it` when `started`), keeping `, needs acceptance` for a draft or proposed spec. The row
  misses waits across projects and on ideas, so the item decides.
- **Waits:** a `needs` link is an arrow between blocks, also between two epic blocks. A `needs` entry
  that no drawn line shows or implies (cycle members) is written `Waits for <numbers>`; at most 760 px
  every one is written. Each `other_waits` entry is written `Waits for <ref> (<why>)`.
- **Cross-project waits:** each `remote_waits` entry is a link, `Waits for`, the target project's tag
  and the target's numbers. It sits beside the button in the same cell, never inside it. Activating it
  opens the target's project view with that block selected and focused.
- **Blockers:** a block with `holds` of 1 or more and no unmet wait of its own has a thicker border,
  reads `Holds up N` (N is `holds`), and its outgoing lines are heavy `--fg` lines with arrows. Other
  lines are `--grey`. Other blocks do not read `Holds up`, and the `road-hN` height steps go.
- **Look:** SPEC-0638's, except that a block with a wait (above) or in section `stopped` (abandoned)
  or `idea` is never green, a spec block without a row is green only in section `can_start`,
  and an idea block is quiet: `--bg`, dotted grey border.

### Lane heads and cards

- A lane head shows, per epic, its short title, `n of m finished` (plus `, r dropped`, or `No parts
  yet` when m is 0) and the two-part bar, all from `map.epics`. Every epic in a head is a button that
  opens its panel; one with a row also shows SPEC-0638's epic state words and marks. An epic with an
  open child epic still says `Also waits for`.
- A card for an epic with a row uses SPEC-0639's words, counts and action of that row. Any other
  card reads `n of m finished` (plus `, r dropped`), or `No parts yet` when m is 0, with no action.

### Panel

Every block, lane-head epic and card opens the one panel.

`Holds up` lists every item that waits on this one through `needs` or `remote_waits`, directly or not
(the block's waiters, the same set `holds` counts), each with its numbers, and with its project tag
when it is in another project. This holds with and without a row, in place of the row's `frees_ids`.

- **With a row:** the panel as today, except `Holds up`. When the item's waits (`needs`,
  `remote_waits`, `other_waits`) differ from the row's `needs`, its `Waits for` line lists the item's.
- **Block without a row:** numbers, full `title`, state words from `section`, `Waits for` (all three
  buckets, else `Nothing in its way`), `Holds up` and `Part of: <epic>`. No marks, campaign link or
  action.
- **Epic without a row:** the numbers of its item when it is one, else its `id` alone, then its title,
  the project tag (where the tag rules show it) and its count words, with no action. When it is also a
  block, the panel adds the block's `Waits for`, `Holds up` and `Part of`.

An epic can be shown more than once: as a block (it has a live campaign or a wait), as a name in lane
heads and as a card. Those buttons share one selection and one action area: all read `aria-pressed`,
any of them opens or closes the same panel, and Close or `Escape` returns focus to the one that was
activated (the block if that one is gone, else the first that remains).

Selection state is keyed by block or epic key, with the existing campaign fallback through the row
when a key changes. Lane keys for folding are the project plus the lane's sorted epic keys, or the
first item key, or the group name.

### No sideways scroll

At 1440 and 390 px the page never scrolls sideways: the selector wraps, grid tracks are
`minmax(0, …)`, long titles wrap with `overflow-wrap: anywhere`, and only a lane box with a long chain
scrolls inside itself. Text enters through `textContent`; no `innerHTML`, `style` use or CSP change.

## Alternatives considered

- **Add the new waits to `sections` on the server:** it changes the CLI text and the SPEC-0637 rows,
  which SPEC-0681 kept apart on purpose.
- **Keep the old lanes as a fallback when the map is missing:** two renderings to keep. Blocks made
  from rows give the fallback through the same code.
- **Follow the mockup and drop epic lanes without lines:** it hides an epic's head and action. Cards
  keep every epic reachable.

## Acceptance criteria

- [x] Every entry of `map.items` and every non-epic row is exactly one block, under its project.
- [x] Every unmet wait is visible: `needs` as a drawn or implied line or written text, `remote_waits`
      as a tagged link that opens the target, `other_waits` as text; a wait between two epics of one
      project is an arrow.
- [x] Lanes follow the five rules, including a no-epic item waiting on an epic item (same epic lane,
      reads `no epic`), an item held only by another project (not in No dependencies) and a quiet item.
- [x] Projects, lanes, No dependencies and Epics to close are in the stated order, headings are
      sticky above 760 px, and the page's words call epics "epic".
- [x] The selector offers All projects and each project with parked counts, a project that has only
      an epic card included; `#/roadmap/<name>` survives reload and Back; at 390 px it is a native
      select.
- [x] Tags are real text in the stored slot's color and `tools/dashboard_contrast.py` passes for all
      of them in light and dark.
- [x] Numbers read `idea / spec` with the stated words, and `no spec yet` is never broken inside.
- [x] Blockers have heavy arrows and `Holds up N`; idea blocks are quiet; an abandoned or idea block
      is not green; no block that shows a wait is green or reads `Can start`; titles take at most two
      lines.
- [x] Every block, lane-head epic and card opens the panel, with and without a row, as described; the
      panel's `Holds up` lists N entries for a block reading `Holds up N`; the buttons of an epic
      shown more than once share pressed state, panel and action area.
- [x] Each epic of `map.epics` is shown exactly once in its own project (lane head or card) and in the
      lane head of every other project with a lane of its items, with row words and action or
      `map.epics` counts, including an outbox epic and an internal epic with a Breakdown-only idea
      member.
- [x] A document without `map` still shows every row and says what is missing.
- [x] No sideways page scroll at 1440 and 390 px, light and dark, with 2 and with 8 projects.

## Test plan

- **`tests/js/page_logic.test.js`** (run by `tests/test_dashboard_page_logic.py`, which keeps its
  tier). The fixture it builds from the real builder gains two projects, a cross-project wait, a wait
  between two epics, an outbox epic, an internal epic with a Breakdown-only idea member, an internal
  epic with an outbox child in a second project, and an epic in a project that has no item and no
  idea.
  - model: every item and row once; the five lane rules with the no-epic item, the remotely held item
    and a quiet item; order; each epic once in its own project, and the cross-project epic in the
    second project's lane head, in All and in both one-project views; the epic-only project's card and
    selector entry; a document without `map`; a row no item names;
  - page: headings, tags and their omission, numbers and their words, written waits and the
    cross-project link, blockers, classes for idea and stopped blocks; a row with empty `needs` whose
    item has a remote wait (not green, `Not started`);
  - panel with a row (waits differing and equal) and without one, for a block and for an epic;
    `Holds up` on a three-item chain, with and without a row; cards with and without a row;
  - a wait between two epics: both buttons of an epic pressed, one panel and action area, focus back
    on the activated button;
  - route: All, a project, an unknown name, a project switch without a fetch, the select's change,
    a hash set before the first load;
  - the existing roadmap and lanes tests are updated for the new words and block shape; the
    refresh, focus, fold and action tests still pass.
- **`tests/test_dashboard_page_logic.py`:** CSS assertions for the two-line clamp, the nowrap number
  spans, sticky headings above 760 px and the select shown only below.
- **Contrast:** `python3 tools/dashboard_contrast.py` exits 0.
- **Regression:** `tests/test_dashboard_roadmap.py`, `tests/test_dashboard_roadmap_actions.py`,
  `tests/test_roadmap_view.py` and `tests/test_roadmap_map.py` pass. `python3 tools/test_tiers.py
  --check` exits 0.
- **Manual verification:** serve the dashboard from this tree in a browser, on a fixture with 2 and
  with 8 projects and on the live data. At 1440 and 390 px, light and dark: check
  `document.documentElement.scrollWidth <= window.innerWidth`, sticky headings, the native select,
  reload and Back on a project route, a cross-project link and a panel with and without a row.
  Compare with the `roadmap-*.png` captures and record the result under *As shipped*.

### As shipped (2026-12-26)

The model is `model(doc, project)` in `static/lanes.js`; `app.js` draws it. Choices the Design left
open, and the points the admitting review asked for:

- The selector entries and cross-project waits are buttons styled as links that set the route. No
  `href` is written from data (SPEC-0413).
- `M` counts the shown blocks that are neither ideas nor epics and have an entry in `needs`,
  `remote_waits` or `other_waits`, or whose row is in a cycle or `blocked`; `N` counts the other
  such blocks.
- The neutral tag (`p-none`) is `--card` text on `--fg`.
- A block made from a row takes its `spec_id` from the row's `id` when the row has a `spec_status`;
  its other numbers read `not recorded`.
- A cross-project link changes the route, which clears the selection, then selects and focuses its
  target, opening the target's lane when it is folded on a phone.
- A project heading keeps its tag in a one-project view too.
- A card for an epic with a row uses that row's counts. A lane head uses `map.epics` counts, so the
  two can differ for an epic with a child in another project (card `No parts yet`, head
  `0 of 1 finished`).
- Because of lane rules 3 to 5, an epic whose items are all quiet has no lane: its items are under
  No dependencies, reading `Epic <short title>`, and the epic has a card.
- `tests/js/fakedom.js` gained `removeAttribute`. The roadmap CSS guard in
  `tests/test_dashboard_assets.py` now allows `white-space: nowrap` on `.road-no` only.

Visual comparison with `roadmap-all.png`: headings, tags, epic and `No epic` lanes, numbers,
blocker weight and arrows match. The key, the ideas groups and the shared "Nothing running or
queued" line are the third remainder of SPEC-0681; the selector entries are links, not the capture's
bordered pills.

### Test record (2026-12-26)

- `tests/test_dashboard_page_logic.py` (node tests of the page, with the new two-project fixture
  from the real builder, and the CSS assertions), `tests/test_dashboard_assets.py`,
  `tests/test_dashboard_layout.py` (new: no sideways scroll at 1440 and 390 px, light and dark, 2
  and 8 projects, in headless Chromium).
- `python3 tools/dashboard_contrast.py`: all pairs pass, the eight project colors in both schemes.
- `python3 tools/test_tiers.py --check`: passes.
- Manual, in headless Chromium: the static files of this tree inlined with the live
  `nw queue roadmap --json` document and with fixtures of the mapped, 2-project and 8-project
  cases, at 1440 px light and 390 px dark. No sideways scroll; headings sticky at 1440 px; the
  native select at 390 px; a cross-project link selects and focuses its target and Back returns;
  the panel opens. Screenshots were looked at (1440 px light and dark, 500 px dark); this found the
  card heading style upper-casing the tag in headings, now fixed.
- Manual, served: this tree's dashboard server on a loopback port with the live data; a fresh load
  of `#/roadmap/Meta-Tools` (what a reload does) showed that project only, marked current, with no
  Content Security Policy message.
- Regression: `test_dashboard_page_logic.py`, `test_dashboard_assets.py`,
  `test_dashboard_roadmap.py`, `test_dashboard_roadmap_actions.py`, `test_roadmap_view.py` and
  `test_roadmap_map.py`: 195 passed. The new classes are `road-group*`, since `road-project` is one
  of the removed SPEC-0612 diagram's names, which a guard test keeps out.
- The affected-test selection was left to gating.

### As shipped, after review (2026-12-26)

- The queue actions threw a `TypeError` whenever a roadmap button was on screen: `repaintAct` still
  read the anchor as an entry. Fixed. The node tests had passed because no action test gave the
  blocks a box, so there was no anchor.
- A row that the project filter hides keeps its entry while it is in the model, so a project switch
  during a plan or an apply keeps the busy state, the preview and the result.

### Test record (2026-12-26, after review)

- Added node tests: an action's plan, Cancel and Confirm with blocks on the screen, and a project
  switch during a request (both failed before the fix); parked, running and queued in the selector,
  the headings and the first line; the words for missing and conflicting numbers and epics; the
  state words and green of blocks without a row and of waiting drafts; a cross-project link opens
  the target's lane.
- `tests/test_dashboard_page_logic.py`, `tests/test_dashboard_roadmap.py`,
  `tests/test_dashboard_roadmap_actions.py`, `tests/test_roadmap_view.py` and
  `tests/test_roadmap_map.py` pass.

### As shipped, after the second review (2026-12-26)

- Selecting an epic that is also a block lights its wait chain and dims the rest, by any of its
  buttons, since they share one selection. An epic that is no block dims nothing.
- The unused `rd.msg` state is gone.

### Test record (2026-12-26, after the second review)

- Added tests: the epic block's lit chain (failed before the fix); only a blocker's lines are
  heavy; the `no epic` words; a project with no block and no card; the heat order of lanes and of
  No dependencies, with the first-key tiebreak; each tag class's color token; the blocker and idea
  styling. The parked counts and option texts were already covered by the review's earlier tests.
- `tests/test_dashboard_page_logic.py`, `tests/test_dashboard_assets.py`,
  `tests/test_dashboard_roadmap.py`, `tests/test_dashboard_roadmap_actions.py`,
  `tests/test_roadmap_view.py` and `tests/test_roadmap_map.py` pass.

### As shipped, after the rebase on SPEC-0692 (2026-12-26)

- SPEC-0692 landed first with a tag class and color tokens, so, as *Tags and numbers* says, the
  page uses them and adds none: `pj pj-s<slot + 1>` and `--pj-1` to `--pj-8` replace
  `ptag p<slot>` and `--proj-0` to `--proj-7` (same colors). A tag without a slot is `pj pj-none`,
  `--card` on `--fg`.
- Inside `#road`, `.pj` wraps (SPEC-0692's is `nowrap`), so a long project name never makes the
  page scroll sideways.

## Rollout / migration

One change to the static page and the contrast tool; the server document is unchanged, so reverting
restores the old page. SPEC-0638 and SPEC-0639 get a dated note pointing here.

Note (2026-12-26): [SPEC-0706](./0706-roadmap-ideas-bounded-group-folded-idea-chains.md) adds the
ideas without a spec, the line of the projects with nothing else, the folded idea-only chain in All
projects, the hover card and the key.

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
