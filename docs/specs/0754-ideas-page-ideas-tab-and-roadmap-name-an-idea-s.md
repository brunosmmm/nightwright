---
id: SPEC-0754
title: "Ideas page, ideas tab and roadmap name an idea's unmerged spec"
short_title: "Unmerged specs on ideas and roadmap"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1823
parent: none
kind: feature
tags: [dashboard, ideas, tui]
depends_on: [SPEC-0753]
---

## Context

[SPEC-0753](./0753-an-unmerged-spec-shows-as-no-spec-yet-next-to-its.md) names an idea's unmerged
spec (on an unmerged local branch, or held by a live reservation) wherever the name comes from the
link map. Three surfaces do not take it from there and still say the idea has no spec:

- **Ideas tab** (terminal) and **Ideas page** data (`/api/ideas`,
  [SPEC-0715](./0715-ideas-page-data-list-full-detail-and-search.md)): both use `ideas_board`, which
  resolves only the idea's `:SPEC:` and prints `BoardItem.spec_text` ("no spec yet", or "no spec
  link" for a state that claims a spec).
- **Roadmap**: `roadmap_map` takes each entry's record from `identity.Index`. An idea block's line
  is drawn from the item's `spec_id`, so it reads `IDEA-n / no spec yet` (`app.js`, `numbers`).

## Goals / Non-goals

**Goals**
- An idea whose only spec is unmerged shows that spec's number in the ideas tab, in the Ideas page
  documents and on the roadmap.
- The same rules as SPEC-0753 decide which spec that is, through the same code.

**Non-goals**
- Changing what counts as delivered. An idea's bucket, section, epic, waits, roll-up, offered
  actions and the grouping by project are what they are without the unmerged spec.
- Showing the unmerged spec's title or status, or linking to its file.
- Naming a merged spec that only its `source_idea` links to the idea, where these surfaces do not
  show it today.
- The `members` lists of the roadmap document: no page prints a number from them.
- Building the Ideas page itself (SPEC-0711); it shows what the documents carry.
- New rules for finding unmerged specs; `spec_numbers` and the overlay do not change.

## Decision

The ideas board and the roadmap ask the link map's unmerged overlay (SPEC-0753) for an idea they
would otherwise report as having no spec, and show the number it returns. The board writes it as
`SPEC-NNNN unmerged`; the roadmap puts it in `spec_id`, where the pages already print it. Only names
change: `identity.Index`, buckets, sections, waits and actions do not read the overlay.

## Design

### Shared lookup (`src/nightwright/identity.py`)

`unmerged_ids(links, idea_id, created=None) -> list[str]`: the `spec_id` of each entry of
`names_of_idea(links, idea_id, created)` marked `unmerged`, in its order (highest number first);
`[]` otherwise. So an idea with a spec in the index or a `:SPEC:` gets nothing, and the date,
reused-id, branch-before-reservation and failure rules are SPEC-0753's. `links` comes from
`link_map(cfg)` (no `known`), called once per board load or roadmap build.

### Ideas tab and Ideas page (`src/nightwright/ideas_board.py`)

- `BoardItem` gains `unmerged: tuple[str, ...] = ()`.
- `load_board` fills it, after `build_board`, for items with no `link`, passing the heading's
  `:CREATED:` property as `created`. `build_board` stays pure and `classify` does not change.
- `spec_label`, when there is no `link` and `unmerged` is not empty, is `SPEC-NNNN unmerged` for the
  first id, or `SPEC-NNNN +K unmerged` with `K` further ids. It replaces both "no spec yet" and
  "no spec link".
- The tab's bucket lines, activity feed, search hits and detail pane already print `spec_text` and
  need no change. In `tui/app.py` `_item_label`, an unmerged label is `dim`; red stays for "no spec
  link".
- `ideas_build._spec` already returns `spec_text` for an item with no link, so the list and detail
  documents carry `spec: "SPEC-NNNN unmerged"`. It is one of the "terminal's own words" strings of
  SPEC-0715: no key or schema changes.

### Roadmap (`src/nightwright/agentic/roadmap_map.py`)

In `_identify`, for every `identity` record it assigns (map items, `ideas`, section rows) with
`kind: work`, a `spec_id` of `none` and an idea id: when `unmerged_ids` is not empty, the entry gets
a copy of the record with `spec_id` set to the first id. `created` is the `:CREATED:` of the idea's
heading in `_Map.tasks`. A map item's top-level `spec_id` is set to the same value, since the page's
identity line reads it. The resolver's records are not modified, and `project`, `kind`, `key`, `id`,
`section`, `action` and `epic` stay as they are. No key is added and the pages do not change.

The assignments join `_identify`'s existing all-or-nothing step, so a failure there leaves the
roadmap as it is today.

### Freshness

No watermark changes. The ideas tab shows a new or released spec at its next load. The Ideas page
build is redone at least every `MAX_AGE_S` (300 s), and the roadmap at its `max_stale_s`, which
already covers spec-file edits. No request path runs git that did not before.

## Alternatives considered

- **Put unmerged specs in `identity.Index`** — rejected in SPEC-0753: it would change waits, epic
  membership and link checks on unmerged work.
- **Make an unmerged spec a `SpecLink` on the board** — `classify` would move the idea to "in
  flight" on the strength of unmerged work, and the Ideas page would report a spec object with a
  status it does not have.
- **Join in the pages** — the pages never join ids themselves (SPEC-0692), and the tab is not a page.

## Acceptance criteria

- [x] For an idea whose only spec is on an unmerged local branch, the board item's `spec_text` is
      `SPEC-NNNN unmerged`, and the ideas tab's bucket line, search hit, activity line and detail
      pane print it.
- [x] The Ideas page list and detail documents carry `spec: "SPEC-NNNN unmerged"` for that idea.
- [x] An idea whose only trace is a live reservation is shown the same way, and as "no spec yet"
      again after the reservation is released.
- [x] An idea in a spec-claiming state with no `:SPEC:` and an unmerged spec shows the number, not
      "no spec link"; with no unmerged spec it still shows "no spec link", in red.
- [x] Two unmerged specs of one idea read `SPEC-NNNN +1 unmerged`, the higher number named.
- [x] A roadmap idea block for such an idea has that number in `spec_id` and `identity.spec_id`;
      its `ideas` entry or section row, when it is one of those instead, has it in
      `identity.spec_id`.
- [x] An idea's bucket, rail counts, roadmap section, waits, epic, key and offered action are the
      same with and without the unmerged spec.
- [x] An idea with a `:SPEC:` or a spec in the index is shown as before, even with another spec of
      it on an unmerged branch.
- [x] With a reused idea id, a spec created before the current heading is not shown for it.
- [x] In a spec directory outside git, the board and roadmap build as before and raise nothing.

## Test plan

- **Automated tests:**
  - Extend `tests/test_unmerged_spec_names.py` (its one `fast` marker stays) with its temporary
    repository, data dir and org file, through `ideas_board.load_board`, the detail-pane
    `_spec_lines`, `ideas_build.build` and `roadmap_view.build`: branch spec, reservation and
    release, claiming state, two specs, `:SPEC:` and indexed spec, reused id, non-git directory, and
    an equality check of buckets, counts and roadmap fields with and without the branch.
  - Extend `tests/test_tui_ideas_board.py` (its `tui` marker stays): the painted bucket line,
    activity line and search hit of an unmerged idea, and the styles of the unmerged and "no spec
    link" labels.
- **Affected existing tests:** `tests/test_tui_ideas_board.py`,
  `tests/test_dashboard_ideas_integration.py`, `tests/test_roadmap_map.py`,
  `tests/test_roadmap_view.py` and `tests/test_dashboard_roadmap.py` pass. A test that asserts a
  build writes nothing under the data dir may need to exempt `cache/identity-links.json` and
  `cache/identity-unmerged.json`, as `tests/identity_fixtures.py` does.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** reserve a number with `uv run nw spec reserve --from-idea IDEA-n` for an
  idea with no `:SPEC:`; open `uv run nw tui` on the ideas tab and confirm
  `SPEC-NNNN unmerged`; confirm the same number on the dashboard roadmap's block or in its document
  and in `/api/ideas` (after at most 300 s); then `uv run nw spec release` it. A campaign run uses a
  temporary data dir and org file and reads the builders directly.
- **Regression guard:** the existing expectations for ideas with a spec, and for ideas with none
  anywhere, are unchanged.

### Test record (2026-12-27)

- `uv run pytest -q -n 6` over `tests/test_unmerged_spec_names.py`, `tests/test_tui_ideas_board.py`,
  `tests/test_dashboard_ideas_integration.py`, `tests/test_roadmap_map.py`,
  `tests/test_roadmap_view.py` and `tests/test_dashboard_roadmap.py`: 225 passed.
- `python3 tools/test_tiers.py --check`: exit 0.
- Manual, with a temporary config, data, cache and org directory and this worktree's specs:
  `nw spec reserve --from-idea IDEA-9001` gave SPEC-0756 (a number of the temporary store). The
  board item, its detail pane line, the ideas tab line (headless `IdeaDesk`) and both Ideas page
  documents (`ideas_build.build`) read `SPEC-0756 unmerged`, and the roadmap
  (`roadmap_view.build`) carried `SPEC-0756`. After `nw spec release SPEC-0756 --yes` they read
  "no spec yet" and `none`. The builders were read directly, not through a running dashboard.
- The affected tests and the no-regressions run were left to gating (SPEC-0645).

### As shipped

As designed. Two existing "writes nothing" tests (`tests/test_roadmap_map.py`,
`tests/test_dashboard_roadmap.py`) now exempt the two name caches through
`identity_fixtures.without_names_files`, as the Test plan allows.

## Rollout / migration

None: no stored data changes.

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
