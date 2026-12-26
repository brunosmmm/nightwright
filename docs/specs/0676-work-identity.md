---
id: SPEC-0676
title: "Every item shows its project, epic, idea and spec, from one checked record"
short_title: "Work identity"
status: accepted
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

- [ ] existing IDEA-1673 — One checked record of project, epic, idea, spec and waits
- [ ] existing IDEA-1674 — Repair old records (after IDEA-1673)
- [ ] existing IDEA-1669 — Tags and both numbers on the main page, campaign page, terminal and
      messages (after IDEA-1673)
- [ ] existing IDEA-1675 — Roadmap by project, with every real wait and a bounded ideas group
      (after IDEA-1673)
- [ ] existing IDEA-1692 — Roadmap page by project (split off IDEA-1675)
- [ ] existing IDEA-1693 — Roadmap lane layout (split off IDEA-1675)
- [ ] existing IDEA-1694 — Roadmap ideas group (split off IDEA-1675, after IDEA-1692)
- [ ] existing IDEA-1695 — Dashboard tags and both numbers (split off IDEA-1669)
- [ ] existing IDEA-1696 — Messages and remaining terminal views (split off IDEA-1669)
- [ ] existing IDEA-1697 — Require idea and epic links in specs (split off IDEA-1674)

Sequencing: IDEA-1673 first. The other three need only it, and can run side by side.

## Acceptance criteria

- [ ] Every surface the audits listed names an item by project, idea and spec, or says which is
      missing.
- [ ] The roadmap shows SPEC-0651's items inside it, with an arrow for each recorded wait.
- [ ] A wait between two projects is visible on the roadmap.
- [ ] Creating a spec or campaign without its links is refused or recorded as a decision.
- [ ] No broken link is left unreported.

## Test plan

- **Integration tests:** one fixture store with two projects, a cross-project wait, an epic whose
  members are recorded on either side, and items missing each link; the CLI, the dashboard documents
  and the pages must name every item alike.
- **Manual verification:** compare the live pages with the captures, and follow one item through the
  terminal, the main page, the roadmap and a notification.

## Rollout / sequencing

Each child lands alone. Until the repair lands, old gaps read "not recorded".

## Split remainders

None.

## Definition of done

- [ ] All child specs `done`, `superseded` or `rejected`, not all rejected (the linter gates this).
- [ ] Integration test plan executed.
- [ ] Acceptance criteria met; epic body reflects what shipped.
- [ ] `docs/LEDGER.md` regenerated.

## Open questions

None.
