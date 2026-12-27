---
id: SPEC-0725
title: "Roadmap: show an open idea inside the epic it names, and stop listing closed ideas as open"
short_title: "Roadmap ideas inside their epic"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
parent: SPEC-0676
source_idea: IDEA-1763
milestone: "M9: agentic workflow"
tags: [dashboard]
depends_on: [SPEC-0681, SPEC-0706]
---

## Context

The check of the second acceptance criterion of
[SPEC-0676](./0676-work-identity.md) ("The roadmap shows SPEC-0651's items inside it") found three
faults.

- **Open ideas lose their epic.** `_items` (`src/nightwright/agentic/roadmap_map.py`) puts an open
  idea with no spec on the map only when it has an unmet wait, another item waits on it, or it has a
  live campaign. Every other open idea goes to the `ideas` key
  ([SPEC-0681](./0681-roadmap-by-project-true-dependency-map-project.md)), which the page draws as
  "Ideas without a spec" ([SPEC-0706](./0706-roadmap-ideas-bounded-group-folded-idea-chains.md))
  and which carries no epic. The epic still counts the idea (`identity.Index.epic_members`). Over
  100 live ideas are in this state.
- **Closed ideas appear as open.** `IDEA_CLOSED` in `roadmap_map.py` lacks `RESEARCHED`, so 13
  closed ideas are listed. `epic_members` likewise counts a researched idea as unfinished.
- **Three specs record `parent: none`** although they belong to
  [SPEC-0651](./0651-nw-scheduling.md): the texts of SPEC-0664 and SPEC-0671 put them under it, and
  its Breakdown covers IDEA-1132, the idea of SPEC-0678.

## Goals / Non-goals

**Goals**
- An open idea that names an unfinished epic is drawn on the roadmap as part of that epic.
- A researched idea is not shown or counted as open.
- SPEC-0664, SPEC-0671 and SPEC-0678 record SPEC-0651 as their parent.

**Non-goals**
- Any change to the approved layout: no file under `agentic/dashboard/static/` changes.
- A new lane rule for an epic whose members have no wait at all.
- Changes to open ideas with no epic, to `nw queue roadmap` text output, or to queue admission.
- Changing how `epic_members` counts `SHIPPED` or `EXPORTED` ideas, or how a wait on a researched
  idea is judged met.

## Decision

An open idea whose epic is known and unfinished becomes a `map.items` entry, so the page treats it
exactly as it treats a spec of that epic with the same waits. `RESEARCHED` is a closed idea state on
the roadmap and counts as dropped in an epic. The three specs get `parent: SPEC-0651`.

This amends SPEC-0681 (which ideas are items, and so what `ideas` holds). SPEC-0681 and SPEC-0706
stay `done`.

## Design

### Which ideas are items (`roadmap_map.py`, `_items`)

To the existing `on_map` set add every open idea `p` for which
`(records[p][0]["epic_project"], records[p][0]["epic"])` is in `m.unfinished`. The resolver returns
a spec id there only for a spec of `kind: epic`, so `none`, `not recorded` and `conflict` never
match. An epic named by `:EPIC:` and one that lists the idea in its Breakdown count alike.

- The item is built as other idea items are: `kind` `idea`, `section` `idea` without a live
  campaign, `epic` `<project>/<spec id>`, `holds`, and the `action` of
  [SPEC-0712](./0712-roadmap-add-an-idea-to-the-queue-from-the-web.md) when offered.
- `_ideas` already skips what is an item, so the idea leaves the `ideas` key. `_projects` counts it
  under `items`, not `ideas`; project order follows from those counts by the existing rule.
- An idea that names a closed epic (done, rejected or superseded), or an epic in conflict, stays in
  `ideas` as today.

No document key is added or removed.

### Where the page draws it (unchanged code)

`static/lanes.js` groups blocks by epic already:

- When the epic has a lane (a member has a wait, holds another block or is otherwise not quiet),
  the idea's block is drawn in that lane, under the epic's head.
- When no member of the epic has any of these, its members are in "No dependencies", and the
  idea's block carries the epic's name and count there, as a spec's block does. The epic keeps its
  card in "Epics to close".

The "Ideas without a spec" group then holds only ideas with no unfinished epic, and its count falls
to match. The page gets longer by one block per moved idea: the bounded height of SPEC-0706 now
applies to the ideas outside an epic only. This is accepted, since these ideas are planned work of
an epic.

### Researched ideas

- `roadmap_map.IDEA_CLOSED` gains `RESEARCHED`. A researched idea with no spec is then neither an
  idea item nor an `ideas` entry, and as a second claimer of a spec it adds no wait. With a live
  campaign it is still shown, as a `campaign` item, like any other closed idea.
- An item that waits on a researched idea lists the ref in `other_waits` with `why`
  `not on the map`, through the existing `_Map.targets`.
- `identity.Index._members` maps `RESEARCHED` to `dropped`, so the epic's `total` excludes it and
  `dropped` includes it, as for `DROPPED`.

### Parents

In the front matter of SPEC-0664, SPEC-0671 and SPEC-0678, `parent: none` becomes
`parent: SPEC-0651`. This repairs a link, as
[SPEC-0683](./0683-repair-old-records-that-lack-an-idea-epic-or.md) did; no other line of those
files changes. `docs/LEDGER.md` is regenerated.

## Alternatives considered

- **Add the epic to each `ideas` entry and show it in the ideas group:** the idea would still be
  outside its epic, and the group would need a layout the captures do not have.
- **Give every epic a lane, even when all its members are quiet:** it would move quiet specs too,
  which changes the approved layout.
- **Treat a researched idea as finished in an epic:** nothing was delivered, so it would overstate
  progress.

## Acceptance criteria

- [x] An open idea with no spec, no wait and no campaign that names an unfinished epic, by `:EPIC:`
      or by the epic's Breakdown, is in `map.items` with `kind` `idea` and that `epic`, and is not
      in `ideas`.
- [x] An open idea with no epic, a closed epic or conflicting epics, and no wait and no campaign,
      is in `ideas` and not in `map.items`.
- [x] The project's `items` and `ideas` counts include each moved idea under `items` only.
- [x] In the page model, such an idea is in its epic's lane when the epic has one, and otherwise in
      "No dependencies" with that epic as its own.
- [x] A `RESEARCHED` idea with no spec and no campaign is in neither `map.items` nor `ideas`, even
      when it names an epic or has a wait.
- [x] An item that waits on a researched idea has it in `other_waits` as `not on the map`.
- [x] A researched idea of an epic is counted in that epic's `dropped`, not in its `total`.
- [x] SPEC-0664, SPEC-0671 and SPEC-0678 have `parent: SPEC-0651`, and `python3 tools/spec_lint.py`
      exits 0 with the ledger regenerated.
- [x] No file under `src/nightwright/agentic/dashboard/static/` changes.

## Test plan

- **Automated tests**
  - `tests/test_roadmap_map.py` (existing module, `pytestmark = pytest.mark.fast`): add
    `"RESEARCHED"` to the closed idea keywords of `tests/identity_fixtures.py`. New cases: an idea
    with `:EPIC:` and one named only by a Breakdown are items and not in `ideas`; ideas with no
    epic, a `done` epic and conflicting epics stay in `ideas`; project counts; a researched idea
    with an epic and one with a wait are absent, its waiter shows `not on the map`, and the epic's
    `total` and `dropped`. Update the existing assertions that change with the new rule.
  - `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`, existing marker):
    a `model` case with an epic that has a lane and an epic whose members are all quiet, each with
    an idea item, asserting the lane ids, the `quiet` keys and each block's `own`.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** on the branch, run `uv run nw queue roadmap --json`. SPEC-0651's open
  ideas are in `map.items` with its key as `epic`, none is in `ideas`, and no researched idea is in
  either. Note the result here without idea titles.
- **Parents:** `grep '^parent:'` on the three spec files and `python3 tools/spec_lint.py`.
- **Regression guard:** `tests/test_roadmap_view.py`, `tests/test_dashboard_roadmap.py` and
  `tests/test_dashboard_roadmap_actions.py` pass, as does the queue's close gate.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_roadmap_map.py tests/test_dashboard_page_logic.py
  tests/test_roadmap_view.py tests/test_dashboard_roadmap.py tests/test_dashboard_roadmap_actions.py`:
  159 passed. The new `model` case was also run under `node --test` with the built fixture
  (1 passed, not skipped).
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- Manual, `uv run nw queue roadmap --json` on the branch: SPEC-0651 has no open idea without a
  spec today (its one open member is a spec), so that check holds with nothing to move. Over all
  epics, 122 open ideas with no spec name an unfinished epic: all are in `map.items` with that
  epic's key and none is in `ideas`. No researched idea (18) is in either.
- The affected tests and the other suites are left to the queue's gates.

## Rollout / migration

One change; no stored data moves. The roadmap reads the new rule at its next build.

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
