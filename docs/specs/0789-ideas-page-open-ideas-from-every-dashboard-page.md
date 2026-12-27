---
id: SPEC-0789
title: "Ideas page: open ideas from every dashboard page, and add an idea to the queue from it"
short_title: "Ideas page: links and add to queue"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1737
parent: SPEC-0711
kind: feature
tags: [dashboard, ideas, queue]
depends_on: [SPEC-0780, SPEC-0712]
---

## Context

The ideas page (`#/ideas`, [SPEC-0780](./0780-ideas-page-browse-by-project-and-read-one-idea-in.md))
exists, but nothing else in the dashboard leads to it: the main page, the roadmap and a run page
show `IDEA-n` as text. The idea view links nowhere and cannot act.

The action exists. [SPEC-0712](./0712-roadmap-add-an-idea-to-the-queue-from-the-web.md) serves
`POST /api/ideas/<IDEA-n>/plan|apply`, and
[SPEC-0717](./0717-roadmap-page-add-to-queue-on-idea-blocks-and.md) built the page control
`ideaQueueControl(ideaId, onApplied)` in `static/app.js`, which the roadmap uses.

The mockup in `docs/design/ideas-page/` is the reference for the look of the buttons and links.

## Goals / Non-goals

**Goals**
- An idea id on the main page, the roadmap, a run page and an epic opens that idea.
- The idea view links to its runs, its epic on the roadmap and its prerequisites.
- An idea can be added to the queue from the ideas page, with the same preview, confirm and
  refusals as on the roadmap.

**Non-goals**
- The full idea reader (Summary, questions, Log, progress line, side column, action sentences,
  Escape): IDEA-1902, part of the split of SPEC-0780.
- Any change to the action of IDEA-1733: its route, checks, words and control behavior.
- Making `IDEA-n` written inside free text (titles, reasons, log lines, hover cards) a link. This
  spec links the ids the page draws from an id field.
- Other layout changes to the main page, roadmap or run page.

## Decision

Every idea id that a dashboard page draws from an id field is a link to `#/ideas/IDEA-n`. Where the
id sits inside another control, it stays text there, and what that control opens carries the link.
The idea view gets links to runs, epic and prerequisites, `Open its run` for a live run, and the
existing `ideaQueueControl` for an idea that can be queued.

## Design

Paths are under `src/nightwright/agentic/`.

### The link (`dashboard/static/worknames.js`)

- `ideaLink(doc, id)` returns `<a class="idea-ref">` with `a.href = "#/ideas/<id>"` and the id as
  its text, when `id` matches `IDEA-<digits>`. Anything else returns a text node, so `no idea`,
  `none` and `not recorded` are never links.
- `nameNode(doc, identity, fallback, tag, link)` gains `link` (default false). When true, the idea
  part of `idea / spec` is `ideaLink`; the ` /` stays outside the anchor. A merge or repair name is
  unchanged.
- A link is never placed inside an `a`, a `button` or a pop-up trigger.
- Links are ordinary anchors: they open in a new tab, and Back returns to the page left.
- A hidden pop-up card, sheet or panel of the page left does not stay open over the ideas page.

### Main page (`home.js`)

Names inside row buttons and pop-up triggers stay text. Every pop-up card or sheet opened from a row
that names an idea shows that id as a link, in its head row and in the rows naming the items it
waits for or waits behind. A name outside any control is a link.

### Run page (`app.js`, `runitems.js`, `runpanels.js`)

The header name, the parked and escalation cards, the `Follow-up filed: IDEA-n` step and the
follow-up entries of the panels link their idea id, under the same rule about controls. The browser
tab title stays text.

### Roadmap (`app.js`, `roadmap_map.py`)

- Blocks, group entries that are buttons, and epic cards and heads stay single controls.
- The side panel of a selected block gets the line `Open IDEA-n` (a link) for its idea (`id` of an
  idea block, else `idea_id`).
- The side panel of a selected epic gets the same line from the epic's `idea_id`.
  `map.epics` entries gain `idea_id`: the epic spec's `source_idea` when it is an `IDEA-<digits>`
  id, else `"none"`.
- In a group, the id of an entry that is not a button, and the id on an idea's card, are links.
- New address `#/roadmap/<project>/<SPEC-id>` (project URI-encoded): shows that project and selects
  the block, lane head or epic card with key `<project>/<SPEC-id>`, once, on the first document
  drawn for that address. A later refresh does not select it again. When the key is not drawn (for
  example a finished epic), the project is shown with nothing selected. `#/roadmap` and
  `#/roadmap/<project>` work as before.

### List document (`dashboard/ideas_build.py`)

A row gains `epic_project`: the project of the epic in `epic`, else `"none"`. The schema name stays.
The page treats a missing key as `"none"`.

### The idea view (`ideas.js`)

The view is SPEC-0780's minimal view, or IDEA-1902's reader when that is already in place. Each of
the links and actions below appears once. In the minimal view they follow the title; in the reader
they take the matching places of the mockup (actions under the progress line, the rest in the side
column), and replace the plain text there.

| Entry | Content |
|---|---|
| Queue runs | every entry of `runs`, newest first, as a link to `#/c/<campaign>` with its day and state; `none` when empty |
| Epic | when `epic` is a spec id and `epic_project` is known: the spec id, linking to `#/roadmap/<epic_project>/<epic>`. When the idea's own spec has `kind: epic`: its spec id, linking to `#/roadmap/<row project>/<spec id>`. Else `epic`'s value as text |
| Waits for | each ref of `after`. An `IDEA-n` the list holds links to that idea. A spec ref links to an idea only when exactly one row's spec `id` or `via` equals it. Any other ref is text. `none` and `unknown` as words |

Actions:

- **Open its run**: when the idea has a live run (SPEC-0780), a link with that text to
  `#/c/<campaign>`.
- **Add to queue**: `createIdeas` is given `queueControl`, which `app.js` sets to
  `ideaQueueControl`. The control is *offered* when the row's `bucket` is `open` or `in-flight`,
  `spec` is exactly `"no spec yet"` and there is no live run. The view calls `offer` on each paint
  and places `node` while offered or `shows()` is true. A control with nothing to show is not placed.
- The view's redraws leave a placed `node` attached, so an open preview, a message and the focus
  stay. Opening another idea places that idea's control instead.
- `onApplied` asks for the list again at once, so `Open its run` and the pill follow.
- The page does not repeat the server's checks. An offered idea that the queue refuses (project
  does not load, a spec claims it, an epic idea) shows the refusal from the preview, verbatim.
- The control is one per idea for the whole page, so after an add neither the roadmap nor the ideas
  page offers that idea again.

The preview's lines are the server's (SPEC-0712), not the mockup's sample lines. Styles are in
`app.css`, scoped as SPEC-0780's are; `.road-act` must look right and wrap on the ideas view at phone
width.

## Alternatives considered

- **Make the whole row open the idea** — main page rows and roadmap blocks already open cards and
  panels.
- **A link inside a row button** — invalid HTML, and one click does two things.
- **A second add control in `ideas.js`** — two copies of the busy, refusal and token rules.
- **Select the epic through page state only** — the link could not be opened in a new tab or shared.

## Acceptance criteria

- [x] On the main page, every card or sheet of a row that names an idea has a link to
      `#/ideas/IDEA-n`, and no `a` or `button` contains another.
- [x] The run page header, parked card, follow-up step and panel follow-up entries link their idea
      id; a name without an idea is not a link.
- [x] On the roadmap, the panel of a block and of an epic with an idea has `Open IDEA-n`; a group
      entry that is not a button and an idea's card link the id.
- [x] `map.epics` entries carry `idea_id`, and list rows carry `epic_project`.
- [x] `#/roadmap/<project>/<SPEC-id>` selects that epic or block once; a key that is not drawn shows
      the project with nothing selected, and the two older roadmap addresses behave as before.
- [x] The idea view links each queue run, the epic (or the idea's own epic spec) and each
      prerequisite that resolves to an idea, and shows the others as text.
- [x] An idea with a live run shows `Open its run` leading to that run's page, and no `Add to queue`.
- [x] `Add to queue` is offered exactly for an `open` or `in-flight` row with `spec` "no spec yet"
      and no live run; it gives the preview, confirm, refusal and message of `ideaQueueControl`.
- [x] A redraw keeps an open preview and the focus; after an add the list is asked for again and
      `Add to queue` does not come back, on this page or on the roadmap.
- [x] No page script gains `innerHTML`, `insertAdjacentHTML` or a `style` attribute.

## Test plan

- **Automated tests:**
  - Extend `tests/js/ideas.test.js`: the three entries for each case of the table; `Open its run`;
    the offer rule, case by case; preview, confirm, refusal and message through the real
    `ideaQueueControl` over a faked request; redraw with an open preview and focus; the list asked
    again after apply; no second button after an add; `ideaLink` and `nameNode` with and without an
    idea.
  - Extend `tests/js/page_logic.test.js`: main page cards link the id and no control nests another;
    the roadmap panel lines for a block and an epic, group entries and card; the new roadmap address
    (selected once, unknown key, older addresses); run page header, parked card and follow-ups; a
    source check for `innerHTML`, `insertAdjacentHTML` and `setAttribute("style"`.
  - Extend `tests/js/runpanels.test.js` and `tests/js/runitems.test.js` for the follow-up entries.
  - Extend `tests/test_roadmap_map.py`: `idea_id` of an epic with and without `source_idea`.
  - Extend `tests/test_dashboard_ideas_integration.py`: `epic_project` with an epic, without one and
    with a conflict.
  - `tests/test_dashboard_page_logic.py` runs the JavaScript files; it and
    `tests/test_dashboard_assets.py` pass.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification** (read only, this checkout's dashboard on a spare port without replacing
  the running one's `server.json`; never press `Confirm` against the live store): follow an id from
  the main page, a roadmap block, a roadmap epic and a run page, and use Back; on the ideas page
  follow a run, an epic and a prerequisite; open the preview of an open idea and cancel; repeat at
  390 px in light and dark and check the console for CSP errors.
- **Regression guard:** the existing page-logic, asset, roadmap and ideas tests named above pass;
  roadmap add-to-queue tests are unchanged.

### Test record (2026-12-27)

Passed: `uv run pytest -q tests/test_dashboard_page_logic.py tests/test_dashboard_assets.py` (it runs
the JavaScript files), `tests/test_roadmap_map.py`, `tests/test_dashboard_ideas_integration.py`,
`node tests/js/{ideas,page_logic,parked,runitems,runpanels}.test.js`, and
`python3 tools/test_tiers.py --check`. The other affected tests were left to gating.

- AC1: `tests/js/page_logic.test.js::SPEC-0789 main page: every card of a row links the idea, the rows stay text, nothing nests`
  and `::SPEC-0789 main page: a queued row's card links what it waits for and waits behind`
- AC2: `page_logic.test.js::SPEC-0789 run page: the header links the idea, and a name without one is not a link`,
  `parked.test.js::SPEC-0692: the resume and abandon forms say which item, above the submit button`,
  `runitems.test.js::SPEC-0789: the follow-up step and the out-of-scope entry link the idea they filed`
- AC3: `page_logic.test.js::SPEC-0789 roadmap: the panel of a block and of an epic has `Open IDEA-n`
  and `::SPEC-0789 roadmap: a group entry that is not a button and an idea's card link the id`,
  and `::SPEC-0789 roadmap: the panel of an idea block links the block's own id`
- AC4: `tests/test_roadmap_map.py::test_an_epic_carries_the_idea_it_came_from`,
  `tests/test_dashboard_ideas_integration.py::test_epic_and_prerequisites_are_the_resolvers`
- AC5: `page_logic.test.js::SPEC-0789 roadmap: #/roadmap/<project>/<SPEC-id> selects the block or epic once`
  and `::SPEC-0789 roadmap: the address from inside the view, an unknown key and the older addresses`,
  and `::SPEC-0789 roadmap: an encoded address opens the folded lane that holds the block`
- AC6: `ideas.test.js::the idea view links its runs, its epic and the prerequisites that name an idea`
- AC7: `ideas.test.js::a live run gives Open its run, and Add to queue is offered only where the table says`
- AC8: the AC7 test, `ideas.test.js::preview, confirm and message through the real control; then no second Add to queue`
  and `::a refusal from the preview is shown as it was said, and cancel drops a preview`
- AC9: the `preview, confirm and message` test and `ideas.test.js::an add that lands while the list is being read asks for it once more`
- AC10: `page_logic.test.js::SPEC-0789: no page script writes markup or sets a style attribute`

After the first gate: `tests/test_dashboard_layout.py` passes whole (81 tests, 1440x900 and 390x844),
its `test_tags_and_numbers_are_whole` cases covering a linked name. The other dashboard and roadmap
tests of the gate's tiers were run without `-x`: `test_dashboard_page_logic.py` and
`test_dashboard_server.py::test_snapshot_serves_full_inbox` failed once under parallel load and passed
alone. `test_dashboard_roadmap.py::test_a_spec_file_edit_shows_after_max_stale` fails here with and
without this change, on the merge base too (`b1965c75`), and was left as it is.

After the second gate: `roadmap_map.py` reads `source_idea` through `spec_links.link_value`;
`tests/test_identity.py` and `tests/test_roadmap_map.py` pass (66 tests). A run of 51 fast test files
that scan files or sources had 2598 passed, 6 skipped and one failure, the roadmap test above.

After the review: the two tests added above pass (`page_logic.test.js`, 259 tests). The idea block
case fails when the panel reads `idea_id` alone.

Manual, read only: this checkout's server on port 8799 against the live store, with its own files in a
temporary directory (no `server.json` written), driven in headless Chromium. An id was followed from a
main page card, a roadmap block, a roadmap epic and a run page, and Back returned each time. On the
ideas page a run, an epic (selected on the roadmap) and a prerequisite were followed. The preview of an
open idea was opened and cancelled at 1500 px, and at 390 px in light and dark, with no overflow. The
only POSTs were three `plan` requests, `Confirm` was never pressed, and the console had no errors.

### As shipped (2026-12-27)

- The auto-answered card's head keeps the name inside its `Open campaign` button, so it is text
  there; the run page it opens carries the link. The roadmap panel's waits and holds-up lines stay
  text, and the panel's link is the `Open IDEA-n` line.
- The follow-up entries of the panels are drawn by `runitems.js`; `runpanels.js` has none, so their
  tests are in `runitems.test.js`, and `runpanels.test.js` is unchanged.
- A queue run's link reads its day, as in the mockup, or the campaign id when it has no day.
- The idea view's element stays in place across redraws, which keeps the control's preview and focus.
- `.np` in `app.css` is `position: relative`: without its own box, Chromium reports a linked name
  part as two rectangles on one line (the link and the ` /`).

## Rollout / migration

One change, no data moves. Restart the dashboard server to serve the new scripts and keys.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
