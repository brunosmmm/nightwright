---
id: SPEC-0676
title: "Every item shows its project, epic, idea and spec, from one checked record"
short_title: "Work identity"
status: done
owner: user
created: 2026-12-26
kind: epic
milestone: "M9: agentic workflow"
tags: [dashboard, cli, specs, ideas]
source_idea: IDEA-1672
---

## Context

On 2026-12-26 the human asked which spec IDEA-1630 had, and called it a recurring problem everywhere.
The project of an item is rarely shown, the roadmap calls epics "projects", and real waits have no
arrow. Three audits found the cause in the data: the links between project, epic, idea and spec are
optional, each reader resolves them its own way, and nothing reports a missing one.

## Goals / Non-goals

**Goals**
- Anyone looking at an item sees its project, idea and spec without looking them up.
- The roadmap shows the true dependencies of every project.
- A missing or conflicting link is caught when it is made.

**Non-goals**
- New layouts for the main page and the campaign page.
- Deciding the epics or the order of any project's ideas.

## Decision

Fix the data first: one resolver and its checks. Then repair old records. Then every screen reads the
resolver. The approved look and its rules are in
[docs/design/project-identity](../design/project-identity/README.md).

## Architecture / cross-cutting design

- **One resolver** gives project, epic, idea, spec, waits and kind. No screen joins ids by itself.
- **The key is (project, id).** Spec numbers repeat across projects.
- **Unknown is explicit**: "none" or "not recorded", never blank.
- **Ideas keep their existing links**, `:AFTER:` (SPEC-0562) and `:EPIC:` (SPEC-0307). The record and the
  roadmap read them; no second mechanism is added.
- **JSON documents gain fields only.**
- **Private idea ids** stay out of commits, branches and PR titles (SPEC-0535).

## Breakdown / sub-specs

- [x] existing IDEA-1673 — One checked record of project, epic, idea, spec and waits
- [x] existing IDEA-1674 — Repair old records (after IDEA-1673)
- [x] existing IDEA-1669 — Tags and both numbers on the main page, campaign page, terminal and
      messages (after IDEA-1673)
- [x] existing IDEA-1675 — Roadmap by project, with every real wait and a bounded ideas group
      (after IDEA-1673)
- [x] existing IDEA-1692 — Roadmap page by project (split off IDEA-1675)
- [x] existing IDEA-1693 — Roadmap lane layout (split off IDEA-1675)
- [x] existing IDEA-1694 — Roadmap ideas group (split off IDEA-1675, after IDEA-1692)
- [x] existing IDEA-1695 — Dashboard tags and both numbers (split off IDEA-1669)
- [x] existing IDEA-1696 — Messages and remaining terminal views (split off IDEA-1669)
- [x] existing IDEA-1697 — Require idea and epic links in specs (split off IDEA-1674)

A later child, SPEC-0709 (roadmap look as approved), has no line above.

Sequencing: IDEA-1673 first. The other three need only it, and can run side by side.

## Acceptance criteria

- [x] Every surface the audits listed names an item by project, idea and spec, or says which is
      missing.
- [x] The roadmap shows SPEC-0651's items inside it, with an arrow for each recorded wait.
- [x] A wait between two projects is visible on the roadmap.
- [x] Creating a spec or campaign without its links is refused or recorded as a decision.
- [x] No broken link is left unreported.

## Test plan

- **Integration tests:** one fixture store with two projects, a cross-project wait, an epic whose
  members are recorded on either side, and items missing each link; the CLI, the dashboard documents
  and the pages must name every item alike.
- **Manual verification:** compare the live pages with the captures, and follow one item through the
  terminal, the main page, the roadmap and a notification.

### Test record (2026-12-27)

All eleven child specs are `done`. Two of the five criteria hold, so the epic stays open.

- **Integration test:** `tests/test_work_names_everywhere.py`, on one store with two projects. The
  roadmap, main page, campaign and ideas documents, the page's `worknames.js`, six terminal commands
  and an event line name each item alike. It covers epic members recorded by `parent`, by `:EPIC:`
  and by a Breakdown line, a cross-project wait, and items with no project, idea, spec or epic.
  On the worker: the integration tier, 2054 passed and 7 skipped (GATEJOB-5217); the roadmap, page
  and name modules, 238 passed (GATEJOB-5218).
- **Every surface: true after a fix.** `nw queue roadmap` (text) showed one number, and no project
  for Meta-Tools: SPEC-0681 and SPEC-0682 had each left it to the other. Its rows now start with the
  project and both numbers. The ids after `blocked:` and `also needs` are still bare. The other
  surfaces rest on the tables and tests of SPEC-0682, SPEC-0690, SPEC-0692 and SPEC-0693; the audits
  are not in this repository.
- **SPEC-0651's items: false.**
  - An open idea that names an epic but is in no recorded wait and has no campaign is listed under
    "Ideas without a spec", without its epic, while the epic counts it. IDEA-1727 was such a member
    of SPEC-0651.
  - SPEC-0664, SPEC-0671 and SPEC-0678 record `parent: none`, although the text of the first two
    puts them under SPEC-0651. So they are not in its count.
  - `roadmap_map.IDEA_CLOSED` lacks `RESEARCHED`, so ideas closed as researched are listed as open.
  - Arrows: SPEC-0651 has one item on the live map, SPEC-0714, and no unmet wait. The arrow per wait
    is shown by the fixtures only.
- **A wait between two projects: true, on fixtures.** The new test finds it in the document, and
  SPEC-0690's page tests cover the link. The live data has no such wait today.
- **Creation without links: false for campaigns.** Specs are covered by SPEC-0707. `nw queue add` of
  an accepted, reviewed spec with neither key creates the campaign without a word (tried on a
  fixture). This was in SPEC-0677's split remainder on links set at creation (`--set-epic`,
  `--no-epic`), and SPEC-0707 did not take that part.
- **No broken link unreported: false.** `nw links check` reports 456 findings for Meta-Tools
  (322 `missing_epic`, 130 `reused_id_mismatch`, 2 `conflicting_epic`, 2 `unresolved_spec`). It does
  not report a Breakdown line that names no idea (tried on a fixture, none live), nor a campaign
  whose spec or idea names nothing. Ten ended campaigns have such a spec.
- **Open split remainders:** the ledger counts six. Three are in SPEC-0677 (links at creation,
  identity in machine documents, `nw spec status` on a campaign branch). Two in SPEC-0682 and one in
  SPEC-0683 match SPEC-0692, SPEC-0693 and SPEC-0707, but their lines do not name those specs.
- **Manual, read-only:** IDEA-1761 / SPEC-0722 reads the same in `nw queue status`,
  `nw campaign show`, the main page, campaign, ideas and roadmap documents, and
  `nw queue events --text`. The live pages were not compared with the captures in a browser.

### Second check (2026-12-27, after the gaps were built)

All five criteria hold. The epic stays open for one part, IDEA-1787 (conflicting links in the linters),
split from SPEC-0730.

- **SPEC-0651's items: true.** SPEC-0725 put open ideas inside their epic and recorded the three
  missing parents, and SPEC-0731 keeps review follow-ups off the map. On the live roadmap the epic
  counts 14 of 14 parts finished and 1 dropped, each with its waits recorded. All waits are met,
  so no arrow of this epic can be seen live. SPEC-0694, SPEC-0552 and SPEC-0711 do show theirs.
- **Creation without links: true.** SPEC-0726 and SPEC-0730: an item created from 2026-12-28 on is
  refused by `nw queue add`, `nw spec new --from-idea` and `nw spec reserve --from-idea` when its epic is
  missing, unknown or conflicting; `none` is recorded as a decision. Older items warn.
- **No broken link unreported: true.** SPEC-0727: `nw links check` also reports campaigns and
  Breakdown lines that name nothing. The ten ended campaigns found above are now listed.
- **Open split remainders:** the six counted above are settled (SPEC-0692, SPEC-0693, SPEC-0707,
  SPEC-0729, SPEC-0730, SPEC-0732).
- **In a browser:** the live roadmap was read during SPEC-0725, SPEC-0731, SPEC-0724 and SPEC-0735.
  The other live pages were not compared with the captures, nor was a real notification followed.

### Closed (2026-12-27)

IDEA-1787 / SPEC-0738 merged as `56fb7dda`; no split remainder is open. In a browser, the live main page and
run page show the tag and both numbers as approved. Two small flaws were seen and filed: raw campaign ids in
the waiting text of roadmap boxes (IDEA-1804), and "no spec yet" for a spec that is only on its branch
(IDEA-1805).

## Rollout / sequencing

Each child lands alone. Until the repair lands, old gaps read "not recorded".

## Split remainders

None.

## Definition of done

- [x] All child specs `done`, `superseded` or `rejected`, not all rejected (the linter gates this).
- [x] Integration test plan executed.
- [x] Acceptance criteria met; epic body reflects what shipped.
- [x] `docs/LEDGER.md` regenerated.

## Open questions

None.
