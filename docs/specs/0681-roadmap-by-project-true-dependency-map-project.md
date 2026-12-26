---
id: SPEC-0681
title: "Roadmap map document: every project's items, waits, epics, ideas and color slots"
short_title: "Roadmap map document"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
milestone: "M9: agentic workflow"
tags: [dashboard]
kind: feature
parent: SPEC-0676
source_idea: IDEA-1675
depends_on: [SPEC-0677]
---

## Context

IDEA-1675 rebuilds the roadmap page by project, with every real wait and a bounded ideas group. The
document behind the page (`GET /api/roadmap`, `agentic/roadmap_view.py`) cannot feed it: it reads
only Meta-Tools specs, matches waits inside one project, ignores the waits and epics recorded on
ideas, and gives ideas as one count. So real waits are lost and an epic such as SPEC-0651 does not
show its items.

[SPEC-0677](./0677-one-checked-record-of-project-epic-idea-spec-and.md) added one resolver
(`src/nightwright/identity.py`, `identity.Index`) for project, epic, idea, spec and waits. IDEA-1675
is too large for one campaign. This spec is its first part: the data the new page reads. The other
parts are listed under *Split remainders*.

## Goals / Non-goals

**Goals**
- The roadmap document holds every project's unfinished items, their unmet waits, their epics, the
  open ideas and the projects, all resolved through `identity.Index`.
- No unmet recorded wait is left out of it.
- Each project has a stored color slot.

**Non-goals**
- Any change to the page, its CSS or `tools/dashboard_contrast.py`.
- The page by project: selector and route, sections and lanes, project tags, arrows, cross-project
  links, the block panel, epic cards (second part, *Split remainders*).
- Lane layout: fewer crossings and wrapped long chains (third part).
- The ideas group, idea-chain fold, hover card and key (fourth part).
- The terminal (`nw queue roadmap` text), main page, campaign page and messages (IDEA-1669).
- Repairing old records (IDEA-1674). Missing links read as the resolver reports them.
- A new mechanism for prerequisites or epics, or new queue actions.

## Decision

`nw.dashboard.roadmap.v1` gains the keys `projects`, `map` and `ideas`, built from `identity.Index`.
Its existing keys keep their values, so the page, the CLI text and the row actions of SPEC-0637 do
not change.

## Design

### Added keys

A new module `agentic/roadmap_map.py` builds them. `roadmap_view.build` calls it inside its
`Q.read_once`, with one `identity.Index` per build.

```
"projects": [{"name", "slot", "parked", "running", "queued", "items", "ideas"}]
"map": {
  "items": [{"key", "project", "id", "kind": "spec"|"idea"|"campaign", "idea_id", "spec_id",
             "title", "short_title", "epic", "section", "state", "started", "holds",
             "needs": [id], "remote_waits": [{"ref", "project", "key"}],
             "other_waits": [{"ref", "why"}], "row"}],
  "epics": [{"key", "project", "id", "title", "short_title", "finished", "dropped", "total", "row"}]}
"ideas": [{"id", "project", "title", "explored", "follow_up", "updated"}]
```

No string is null or empty, except `updated`.

### Items

- **Items** are: every unfinished spec (`draft`, `proposed`, `accepted`, `in-progress`, or unreadable
  and not clearly closed) of every project, `SPEC-0000` left out; every live campaign that is not
  part of a spec or idea item; and every open idea with no spec that has a live campaign, has an
  unmet wait of its own, or is the target of an unmet wait of another item or open idea. An open idea
  is one that is not `PROMOTED`, `EXPORTED`, `SHIPPED` or `DROPPED`.
- `key` is `project/id`, where `id` is the spec id, else the idea id, else the campaign id.
- A spec or idea and its live campaign are one item (`Q._pick_campaign` among several). `state` is
  that campaign's state or `"none"`.
- `row` is the `key` of the matching row in `sections`, or `"none"`.
- `title` is the spec title, the idea heading (cut at 160 characters) or the campaign row's title.
- **Epic specs** are not items unless they have a live campaign or an unmet wait joins them to an
  item.
- **`section`** follows `roadmap_view._section`, with `blocked` true when the item has any unmet wait;
  an idea with no campaign is `idea`. It can differ from the row's `section`, which is unchanged.
  `started` follows `roadmap_view._started`.

### Waits

Waits come from the record's `waits`; an entry with `met: true` gives nothing. Every other entry goes
to exactly one bucket:

- `needs`: the target is an item of the same project (its `id`).
- `remote_waits`: the target is an item of another project (its `project` and `key`).
- `other_waits`: there is no target item. `why` is `"not found"` (unresolved ref), `"dropped"` (a
  rejected or superseded spec, or a dropped idea) or `"not on the map"` (anything else).

A wait on an idea with several specs points at each of its unfinished specs. All waits are listed: no
transitive reduction, and members of a cycle list each other.

`holds` is the number of items that wait on this one through `needs` or `remote_waits`, directly or
not, across projects. An item never counts itself, so cycles end.

### Epics

- An item's `epic` is the epic's `key`, or `"none"`, `"not recorded"` or `"conflict"`.
- `map.epics` lists every unfinished epic spec of every project and every epic that an item names.
- Its counts come from `Index.epic_members`, so members recorded on either side are counted, ideas
  included. As in `roadmap_view._progress`, `total` leaves out dropped members, which `dropped`
  counts apart.
- `row` is the key of the epic's row in `sections`, or `"none"` (an epic of another project). The
  row keeps its `parts` counts, which cover `parent:` children only and may differ.

### Ideas

`ideas` holds the open ideas with no spec that are not items. `identity.idea_heads` also yields the
heading text. `title` is cut at 160 characters. `explored` is true when `:EXPLORED:` is 1 or more
(`explore.explored_count`) or the state is `INCUBATE`. `follow_up` is true when the heading starts
with a follow-up marker of `agentic/followups.py` (`nwfu:`, `nwfug:`, `wtfu:`, `wtfug:`). `updated`
is `:UPDATED:`, else `:CREATED:`, else `""`. Newest first, ties by id descending.

Idea ids and titles here are local output only (SPEC-0535).

### Projects

`projects` lists every project with an item or an idea, ordered by parked, then items, then ideas
(each descending), then name. `parked`, `running` and `queued` count its items by `section`; `items`
and `ideas` count its entries in `map.items` and `ideas`. An item or idea whose project reads
`"not recorded"` is listed under the name `"not recorded"`.

### Color slots

`src/nightwright/project_colors.py` stores `{name: slot}` in `<data_dir>/project-colors.json`, slots
0 to 7. A project seen for the first time gets the lowest unused slot (the internal project first,
then by name among those new in one build), or the least used one when all are taken. A stored slot
is never reassigned, so a human may edit the file. `"not recorded"` gets no stored slot and reads
`"none"`. The write is atomic and happens only when a new project appears; if the file cannot be read
or written, the build still succeeds, and an unreadable file is not overwritten. This is the one
write a roadmap build makes; the docstring of `agentic/dashboard/roadmap.py` says so. If IDEA-1669
has already landed a stored project color slot, `projects[].slot` is read from it and this module is
not added.

## Alternatives considered

- **Extend `sections` with ideas and other projects, as the mockup does**: it changes the CLI text
  and the SPEC-0637 rows. Separate keys leave both alone.
- **Let the page join rows, ideas and records itself**: the parent epic requires one resolver and no
  screen joining ids.
- **Colors from the project name or list position**: a color would change or collide when projects
  are added.

## Acceptance criteria

- [x] The roadmap document has `projects`, `map` and `ideas` as described, `summary` and `sections`
      are what they were before for the same data, and two builds give identical bytes.
- [x] Unfinished specs of Meta-Tools, outbox and project repos, live campaigns and open ideas joined
      by a wait appear as items, one per piece of work.
- [x] Every unmet recorded wait of an item is in exactly one of `needs`, `remote_waits` or
      `other_waits`, waits of ideas to and from specs and campaigns included, and `holds` counts
      dependents across projects and through cycles.
- [x] An epic's counts and items include members recorded on either side (SPEC-0651 fixture: 10
      members, 6 finished), and each epic has its `row` or `"none"`.
- [x] `ideas` holds exactly the open ideas with no spec that are not items, with `explored`,
      `follow_up` and order as described.
- [x] `projects` has the stated counts and order, with `"not recorded"` for items and ideas with no
      project.
- [x] Each named project has a stored color slot that does not change when a project is added, and an
      unreadable or unwritable slot file does not fail the build.

## Test plan

- **`tests/test_roadmap_map.py`** (new, `pytestmark = pytest.mark.fast`), on a fixture built on
  `tests/identity_fixtures.py` with two projects, an outbox and a repo spec, and the SPEC-0651
  members:
  - items: each kind, one item for a spec or idea with its campaign, `row`, `section`, keys;
  - waits: cross-project, cross-epic, idea to and from specs and campaigns, a no-epic item waiting on
    an epic item, an item held only by another project, a transitive wait, a cycle, unresolved and
    dropped targets, and `holds`;
  - epics: an outbox epic (`row` is `"none"`) and an internal epic with a member that is only an
    idea on its Breakdown (map counts include it, the row's `parts` do not);
  - ideas: follow-up, explored, no project, order; `projects` counts and order;
  - color slots: stable after a new project, ninth project, unreadable and unwritable file;
  - unchanged `summary` and `sections`, identical bytes on two builds.
- **Regression:** `tests/test_dashboard_roadmap.py`, `tests/test_roadmap_view.py`,
  `tests/test_identity.py` and `tests/test_dashboard_page_logic.py` pass; the endpoint still equals
  the CLI document.
- **Tiers:** `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** run `uv run nw queue roadmap --json` on the live data; check that
  SPEC-0651 has its members, that each project with unfinished work is in `projects`, and that
  `project-colors.json` has one slot per named project. Record the result under *As shipped*.

### Test record (2026-12-26)

- `uv run pytest tests/test_roadmap_map.py tests/test_dashboard_roadmap.py tests/test_roadmap_view.py
  tests/test_identity.py tests/test_dashboard_page_logic.py -q`: 150 passed. After the last change
  (salvage only unreadable front matter, one more test) `tests/test_roadmap_map.py`: 18 passed.
- `python3 tools/test_tiers.py --check`: exit 0. The affected-test selection was left to gating.
- Manual, `uv run nw queue roadmap --json` on the live data: the three keys are present; no
  duplicate item keys and no `needs` or `remote_waits` pointing outside `map.items`. Meta-Tools,
  jerome and boardwright (the projects with unfinished work) are in `projects`, with
  comfort-assistant, RatosBar, pwrctl (ideas only) and "not recorded". SPEC-0651 reads 7 of 7
  finished, the same members `Index.epic_members` returns today (the 10/6 case is the test
  fixture). `project-colors.json` has a slot for each of the six named projects.

After the review fixes (waits on live-campaign work, self-waits, branch-only specs, slot file
keys, more tests): `tests/test_roadmap_map.py`, `test_dashboard_roadmap.py`, `test_roadmap_view.py`
and `test_identity.py`: 142 passed. `test_dashboard_page_logic.py`: 14 of 15 passed, and the
fifteenth passed run alone; with the machine's load near 20 on 8 cores, its cases that run the
affected-test selector under a 60 s limit timed out. The tier check exits 0; the live run has no
self-wait and no wait pointing outside `map.items`.

### As shipped (2026-12-26)

Built as designed in `agentic/roadmap_map.py` and `project_colors.py`, with these differences and
choices:

- **Slot file format.** SPEC-0682 (IDEA-1669), not landed when this was built, keeps the same
  `project-colors.json`, and the live data dir already held it. A flat `{name: 0..7}` file could
  not be stored there, and each feature would have read the other's file as damaged. So the file is
  `{"schema": "nw.projectcolors.v1", "slots": {name: 1..8}}`, written under
  `project-colors.json.lock`; `projects[].slot` is the stored value minus 1 (0 to 7). The live file
  also holds names that are not projects (`a`, `b`, `P`, `O`, `other`); they were left in it. A
  file this build creates does not carry SPEC-0682's seed order. A rewrite keeps unknown top-level
  keys.
- **Who builds the map.** The endpoint and `nw queue roadmap --json`. The text listing and the row
  actions call `build(cfg, with_map=False)`, so they neither pay for it nor write.
- **Failure.** If the map cannot be built, `summary` and `sections` are served without the three
  keys and a warning is logged. Saying so on the page belongs to the page part.
- **Writes-nothing tests.** The two that guard the endpoint and the CLI now allow the slot file and
  its lock.
- **Waits.** A wait between two epics puts both on the map. An epic whose only waits are unresolved
  or dropped is not an item (the Design's join rule). A wait on an ended campaign points at the item
  holding its work, if there is one. An open idea whose `:SPEC:` claims another idea's spec counts
  as having that spec, and its waits are on that item. A wait also points at work that is on the
  map only through its live campaign (a closed idea, say). No item waits on itself: such a wait
  (its own earlier campaign, or a spec that depends on itself) reads `not on the map`.
- **Specs only on a campaign branch.** They count as unfinished whatever their status there, since
  they are not delivered until merged: a `spec` item, and `open` in `Index.epic_members` (a change
  to `identity.py`; only the map calls it), so an epic does not count them as finished.
- **Unreadable specs** read `blocked`, as in `sections`.
- **Cost.** On the live data the map adds about 3 to 5 s to a build (no libyaml on this machine, so
  `identity.Index` spends most of it parsing front matter).

## Rollout / migration

The change only adds keys, which the current page ignores. `project-colors.json` is created on the
first build. Reverting removes the keys; the file is then unused.

## Split remainders

- IDEA-1692 — Roadmap page by project — (selector, sections, blocks and waits) — needs this spec. Parent
  SPEC-0676, source IDEA-1675; look as in docs/design/project-identity.
  Criteria: every unmet wait is visible and a wait between epics is an arrow; tags are real text in
  the slot colors and pass contrast in light and dark; selector (All projects, parked counts,
  `#/roadmap/<name>` across reload and Back, native select at 390px); section order, sticky desktop
  headings, epics called "epic"; a cross-project wait is a tagged link; blocker arrows and "Holds up
  N", quiet idea blocks, abandoned not green, two-line titles, "no spec yet" never broken in a word;
  a panel for every block; no sideways scroll at 1440 and 390px, light and dark, with 2 and 8
  projects.
  Lanes: a lane is a set of items of one project joined by `needs`, together with every other item
  of the epics in it; a lane holding any epic item is an epic lane (its head lists those epics, and
  blocks with no epic read `no epic`), else a "No epic" chain. An item with no `needs` link either
  way, no `remote_waits`, no `other_waits` and `holds` 0 goes to "No dependencies"; any other item
  with no `needs` link goes to its epic lane if it has a known epic, else to "No epic". Test a
  no-epic item waiting on an epic item and an item held only by another project.
  Panel: a block with a `row` opens the panel as today, with the item's waits where they differ from
  the row's; a block without one shows its numbers, full title, state words from `section`, "Waits
  for" (needs, remote_waits, other_waits), "Holds up" (from the other items' waits) and "Part of:
  <epic>", with no marks, campaign link or action.
  Epic cards: a card for an epic with a `row` uses the SPEC-0639 words, counts and action of that
  row; any other reads `n of m finished` (plus `, r dropped`) from `map.epics`, or `No parts yet`
  when m is 0, with no action. Lane heads use `map.epics` counts. Test an outbox epic and an internal
  epic with a Breakdown-only idea member.
- IDEA-1693 — Roadmap lane layout — (fewer crossings and wrapped long chains) — `lanes.js`; before or after the
  page. Every `needs` link is drawn, or implied by drawn lines or cycle membership, as in SPEC-0638,
  and a block in a cycle reads `In a cycle with <ids>`. A 9-column chain is wholly visible at 1440px,
  wrapped, with every wait drawn or implied by drawn lines. Column ordering never has more crossings
  than the previous order, and has none for these two-column fixtures: two interleaved chains, a
  fan-out with a fan-in, and the boardwright graph reduced to two columns. Test a transitive wait and
  a cycle.
- IDEA-1694 — Roadmap ideas — (bounded group, idea-chain fold and hover card) — needs the page. "Ideas without a
  spec": folded in All, open for one project, "no order recorded", never called independent; search,
  Ideas and Explored filters, follow-ups only under their own filter; at most 15 blocks (6 on a
  phone) with paging; same height for 16 ideas and for 219 plus 171 follow-ups; no sideways scroll
  with 0 and 400 ideas. Projects with no item share one "Nothing running or queued" line, never
  "only ideas". In All, an idea-only chain is one `N ideas in order` line with Show. Hover and focus
  light the chain and show a small card; a one-line key.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
