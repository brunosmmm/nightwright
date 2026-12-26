---
id: SPEC-0681
title: "Roadmap by project: true dependency map, project selector and a bounded ideas group"
short_title: "Roadmap by project"
status: proposed
owner: user
created: 2026-12-26
milestone: "M9: agentic workflow"
tags: [dashboard]
kind: feature
parent: SPEC-0676
source_idea: IDEA-1675
depends_on: [SPEC-0677]
---

## Context

The roadmap page (`#/roadmap`, [SPEC-0638](./0638-roadmap-page-replace-the-list-with-project-lanes.md))
calls epics "projects", draws a wait only between specs of one project, reads only Meta-Tools specs
(`agentic/roadmap_view.py`), and shows ideas as one count. So real waits have no arrow, and an epic
such as SPEC-0651 does not show its items.

[SPEC-0677](./0677-one-checked-record-of-project-epic-idea-spec-and.md) added one resolver
(`src/nightwright/identity.py`, `identity.Index`) for project, epic, idea, spec and waits. This spec
rebuilds the page on it. The approved look is in
[docs/design/project-identity](../design/project-identity/README.md): `patch.py` and the
`roadmap-*.png` captures. They are references for the look, not code to ship.

## Goals / Non-goals

**Goals**
- The page shows every project's unfinished specs and every real wait between open items.
- One project can be chosen, and the choice survives reload and Back.
- The page stays short however many ideas exist.

**Non-goals**
- The main page and campaign page, the terminal (`nw queue roadmap` text) and messages (IDEA-1669).
- Repairing old records (IDEA-1674). Missing links read as the resolver reports them.
- Deciding the order of any project's ideas, or a new mechanism for prerequisites or epics.
- Adding queue actions for ideas or for other projects' specs.

## Decision

`GET /api/roadmap` gains a map built from `identity.Index`: the items of every project, their waits,
the epics, the open ideas and the projects. The page draws that map in one section per project, with
a project selector, arrows for real waits, and a paged "Ideas without a spec" group. Existing keys of
the document keep their values, so the CLI text and the row actions of SPEC-0637 do not change.

## Design

### Document (fields added to `nw.dashboard.roadmap.v1`)

A new module `agentic/roadmap_map.py` builds the added keys. `roadmap_view.build` calls it inside its
`Q.read_once`, with one `identity.Index` per build. `summary` and `sections` are unchanged.

```
"projects": [{"name", "slot", "parked", "running", "queued", "items", "ideas"}]
"map": {
  "items": [{"key", "project", "id", "kind": "spec"|"idea"|"campaign", "idea_id", "spec_id",
             "title", "short_title", "epic", "section", "state", "started", "holds",
             "needs": [id], "remote_waits": [{"ref", "project", "key"}],
             "other_waits": [{"ref", "why"}], "row"}],
  "epics": [{"key", "project", "id", "title", "short_title", "finished", "dropped", "total"}]}
"ideas": [{"id", "project", "title", "explored", "follow_up", "updated"}]
```

- **Items** are: every unfinished spec (`draft`, `proposed`, `accepted`, `in-progress`, or unreadable
  and not clearly closed) of every project; every live campaign with no listed spec; and every open
  idea with no spec that has a campaign or an unmet wait linking it to or from another item. An open
  idea is one that is not `PROMOTED`, `EXPORTED`, `SHIPPED` or `DROPPED`. `key` is `project/id`,
  where `id` is the spec id, else the idea id, else the campaign id.
- A campaign and its spec or idea are one item. `row` is the key of the matching row in `sections`,
  or null; `state` is the live campaign's state or `"none"`.
- **Epic specs** are not items unless they have a live campaign or an unmet wait links them.
- **Waits** come from the record's `waits`; an entry with `met: true` draws nothing. A wait whose
  target is an item of the same project goes to `needs`. A target item of another project goes to
  `remote_waits`. Everything else (unresolved, dropped or rejected target, or no item) goes to
  `other_waits` with `why` in `"not found"`, `"dropped"`, `"not on the map"`. No unmet wait is left
  out. A wait on an idea with several specs points at each of its unfinished specs.
- **`section`** follows `roadmap_view._section` for specs (any unmet wait is `blocked`); an idea with
  no campaign is `idea`.
- **`holds`** is the number of items that wait on this one, directly or not, across projects.
- **`epic`** is the epic's key, or `"none"`, `"not recorded"` or `"conflict"`. `map.epics` counts come
  from `Index.epic_members`, so members recorded on either side are counted.
- **`ideas`** are the open ideas with no spec that are not items. `identity.idea_heads` also yields
  the heading text. `title` is cut at 160 characters. `explored` is true when `:EXPLORED:` is 1 or
  more (`explore.explored_count`) or the state is `INCUBATE`. `follow_up` is true when the heading
  starts with a follow-up marker of `agentic/followups.py` (`nwfu:`, `nwfug:`, `wtfu:`, `wtfug:`).
  `updated` is `:UPDATED:`, else `:CREATED:`, else `""`. Newest first, ties by id descending.
- **No project**: an idea or campaign whose project reads `"not recorded"` is listed under
  `"not recorded"`, which the page words "No project".

### Project colors

`src/nightwright/project_colors.py` stores `{name: slot}` in `<data_dir>/project-colors.json`, eight
slots. A project seen for the first time gets the lowest unused slot (the internal project first,
then by name among those new in one build), or the least used one when all are taken. A stored slot is
never reassigned, so a human may edit the file. The write is atomic and happens only when a new
project appears; if the file cannot be read or written, the build still succeeds. If IDEA-1669 has
already landed a stored project color slot, the roadmap reads that one and this store is not added.

`app.css` declares the light and dark colors of the eight slots, in the order listed in the design
README, and `tools/dashboard_contrast.py` checks them. A tag is a real text element with the full
project name (11.5px/17px, weight 600, padding 0 6px, radius 4px), never CSS generated content.

### Page: selector and route

- A row of links: "All projects", then each project with its parked count when not zero, ordered by
  parked, then items, then ideas, then name. At 760px and narrower it is a native `select`.
- The address is `#/roadmap` or `#/roadmap/<encoded name>`. A change of project repaints from the
  last document without a new fetch. Reload and Back keep the choice. The header link goes to
  `#/roadmap`. An unknown name shows All projects with the line `No project called <name>`.

### Page: sections

One section per project, headed by its tag and `N running, M parked, K queued` (zero parts left out)
or "nothing running". The heading is sticky below the top bar on desktop, static on a phone. In a
one-project view only that section shows, and tags equal to the heading's are left out. Within a
section, in this order:

1. **Epic chains.** One lane per epic that has a drawn wait or a `remote_waits` / `other_waits`
   entry. Epics joined by a wait share one lane, whose head lists each with its progress
   (`n of m finished`) and whose blocks name their epic, so waits between epics are arrows.
2. **"No epic" chains**, for linked items with no known epic.
3. **"No dependencies"**: items that wait for nothing and hold nothing up, including those of epics
   with no chain (with the note `Epic <name>, n of m`).
4. **"Epics to close"**, folded: the unfinished epics with no item, with the SPEC-0639 card words.
5. **"Ideas without a spec"**.

The page says "epic" wherever it said "project" for an epic.

In All projects, projects with no item share one final line headed "Nothing running or queued", each
entry its tag and open-idea count, linking to its view. The page never says "only ideas". Selected
alone, such a project shows its heading with "nothing running or queued" and its ideas.

### Page: blocks, arrows and layout

- A block reads `IDEA-n / SPEC-n`, `IDEA-n / no spec yet` or `no idea / SPEC-n`; each side is
  `white-space: nowrap`, so a line breaks only at ` / `. Campaigns with no idea or spec keep their
  own names. Titles are at most two lines.
- Ideas have their own quiet style (dotted grey border). Abandoned (`stopped`) items are never green.
- Every `needs` link has an arrow. An item with `holds >= 1` and no unmet wait is a blocker: heavier
  border, heavier arrows out of it, and "Holds up N".
- A `remote_waits` entry is a small link on the waiting block, with the other project's tag and the
  item's numbers, to `#/roadmap/<that project>`; following it lights the target. `other_waits` read
  `Waits for <ref> (<why>)`.
- **Long chains.** A lane with five or more columns puts its head above the graph, which then has the
  full width. Columns are at least 160px. When they do not fit, `lanes.js` wraps them into bands, and
  a line between bands runs through the gap between the bands to its target. At 760px and narrower,
  columns stack as in the mockup. Nothing is clipped and the page never scrolls sideways.
- **Fewer crossings.** `lanes.layout` orders each column by barycenter sweeps (four down and up),
  keeps the order with the fewest crossings, the current order included, and breaks ties by the
  current rule (holds, then id), so the result is the same on every build.
- **Idea chains in All.** A connected chain made only of ideas is left out of the lanes; each project
  shows one line, `N ideas in order` with Show. With one project selected they are open.
- **Hover and keyboard focus** light the whole chain, cross-project links included, and show one card:
  title, state, epic, "Waits for", "Holds up". No card while a block is selected, none at 760px and
  narrower; Escape, leave and blur remove it. Click keeps the SPEC-0636/0637 panel; a block with no
  `row` shows no action.
- **Key**, one line: must finish first, running, parked, nothing in its way, not started, idea.

### Page: "Ideas without a spec"

Heading with the count of ideas that are not follow-ups, and the words "no order recorded". The page
never calls these ideas independent. Folded in All, open when one project is selected. It holds a
search box (id and title, ignoring case, within the chosen filter), filters "Ideas n" (default,
follow-ups left out), "Explored n" (no follow-ups) and "Review follow-ups n" (only when there are
some), at most 15 small blocks (6 at 760px and narrower), and "Newer" / "Older" with
`a to b of n`. Only the shown page of blocks is in the DOM. An empty result reads "No idea matches."
Filter, search and page survive a refresh of the document.

## Alternatives considered

- **Extend `sections` with ideas and other projects, as the mockup does**: it changes the CLI text
  and the SPEC-0637 rows. A separate `map` leaves both alone.
- **One graph drawn across project sections**: long lines across a tall page cannot be followed; a
  tagged link can.
- **Overlay arrows between separate epic lanes**: lines would cross lane heads; merging the joined
  epics reuses the column layout.
- **Colors from the project name or list position**: a color would change or collide when projects
  are added.

## Acceptance criteria

- [ ] The roadmap document has `projects`, `map` and `ideas` as described, and `summary` and
      `sections` are what they were before for the same data.
- [ ] Unfinished specs of Meta-Tools, outbox and project repos appear as items.
- [ ] Every unmet recorded wait of an item is in exactly one of `needs`, `remote_waits` or
      `other_waits` and is visible on the page; waits of ideas, to and from specs and campaigns,
      included.
- [ ] An epic's counts and items include members recorded on either side (SPEC-0651 fixture: 10
      members, 6 finished), and a wait between two epics of one project is an arrow.
- [ ] Each project has one stored color slot that does not change when a project is added; its tag is
      real text and passes the contrast check in light and dark.
- [ ] The selector lists All projects then each project with its parked count; `#/roadmap/<name>`
      survives reload and Back, the header link returns to All, and at 390px it is a `select`.
- [ ] Sections and their groups appear in the stated order, headings are sticky on desktop only, and
      the page calls epics "epic".
- [ ] A cross-project wait is a tagged link that reaches the other item.
- [ ] Blockers have heavier arrows and "Holds up N"; idea blocks have the quiet style; abandoned
      items are not green; titles are at most two lines; "no spec yet" never breaks inside a word.
- [ ] A chain of 9 columns is wholly visible at 1440px, wrapped, with a line for each wait.
- [ ] The column ordering has no more crossings than the previous order, and none for a two-column
      graph that can be drawn without them.
- [ ] In All, an idea-only chain is one `N ideas in order` line with Show; in its project view it is
      open.
- [ ] Hover and keyboard focus light the chain and show the card, under the stated conditions, and the
      one-line key is present.
- [ ] The ideas group is folded in All and open in a project view, says "no order recorded", holds at
      most 15 blocks (6 at 390px), pages, searches, filters by Explored, and shows follow-ups only
      under their own filter.
- [ ] With 219 ideas and 171 follow-ups, the open group's height equals its height with 16 ideas.
- [ ] Projects with no item share the "Nothing running or queued" line, and "only ideas" appears
      nowhere.
- [ ] At 1440px and 390px, light and dark, with 2 and 8 projects and 0 and 400 ideas, the page does
      not scroll sideways.

## Test plan

- **`tests/test_roadmap_map.py`** (new, `pytestmark = pytest.mark.fast`): a fixture built on
  `tests/identity_fixtures.py` with two projects, an outbox and a repo spec, a cross-project wait, a
  cross-epic wait, the SPEC-0651 members, idea waits to and from specs and campaigns, unresolved and
  dropped targets, follow-up and explored ideas, and an idea with no project. Asserts the items,
  wait buckets, `holds`, epic counts, `ideas` fields and order, `projects` counts, unchanged
  `summary` / `sections`, identical bytes on two builds, and color slots (stable, ninth project,
  unwritable file).
- **`tests/test_dashboard_roadmap_layout.py`** (new, `pytestmark = pytest.mark.fast`): headless
  Chromium in the way of `tests/test_dashboard_layout.py`, skipped without Chromium. At 1440 and
  390px, light and dark, with 2 and 8 projects, 0 and 400 ideas and a cross-project wait: no sideways
  scroll, selector form, sticky headings, a 9-column chain inside the viewport, "no spec yet" on
  unbroken words, two-line titles, at most 15 / 6 idea blocks and equal group height for 16 and 390
  ideas.
- **`tests/js/page_logic.test.js`** (run by `tests/test_dashboard_page_logic.py`): update the roadmap
  tests and add: route per project and unknown name, group order, merged epic lane, remote link,
  blocker and abandoned classes, idea-chain fold, hover and focus card and Escape, filters, search,
  paging and state kept across a refresh, the "Nothing running or queued" line, and `lanes.layout`
  crossing counts and band wrapping.
- **`tests/test_dashboard_roadmap.py`** and **`tests/test_roadmap_view.py`**: still pass; the endpoint
  still equals the CLI document.
- **Tiers and contrast:** `python3 tools/test_tiers.py --check` exits 0, and
  `python3 tools/dashboard_contrast.py` exits 0.
- **Manual verification:** open the dashboard served from this branch against the live data; compare
  All projects, Meta-Tools, boardwright, jerome and the phone width with the captures, follow one
  cross-project link if present, and check that boardwright's crossings are fewer than in
  `roadmap-boardwright.png`. Record the result under *As shipped*.

## Rollout / migration

Read-only page change. `project-colors.json` is created on the first build. Reverting the change
restores the old page; the file is then unused. A running dashboard picks up the page on restart.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
