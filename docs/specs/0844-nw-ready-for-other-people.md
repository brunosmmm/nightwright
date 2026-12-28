---
id: SPEC-0844
title: "nw ready for other people"
short_title: "Ready for others"
status: accepted
owner: user
created: 2026-12-28
source_idea: IDEA-2061
parent: none
kind: epic
milestone: "M9: agentic workflow"
tags: [dashboard, onboarding, docs]
---

## Context

On 2026-12-28 the human noted that nw looks built for the people who develop it: the dashboard gives nw's own status a
prominent place, checks run on "this laptop", and it is unclear whether other projects' main is ever checked. Four agents
looked into it, one of them as a new user in a sandbox. That user could register a project and save an idea, and was stopped
at the next command of the guide. The dashboard said "main green" for projects nobody had checked, and an empty roadmap was
full of nw's own epics. The human approved the nine parts below and their order (ESC-0116).

## Goals / Non-goals

**Goals**
- Someone who uses nw to build another project sees their projects, not nw's development.
- The dashboard never shows something as fine that was not checked.
- A new user gets from install to a queued item by following the guide.

**Non-goals**
- A new page layout: each part changes only the places it names.
- Services on systems without systemd. The manual route must work and be shown.
- Opening the dashboard to more networks, or any weaker sign-in.

## Decision

nw's own project becomes an ordinary project that is shown only to people who develop nw, chosen by one setting. Problems with
the running nw service still show to everyone, in plain words. What is known about a project is shown per project, with
"not checked" and "not set up" as states of their own.

## Architecture / cross-cutting design

- **`develops_nw`** in `config.yaml`, default false, decides whether nw's own project and code notices show. No other signal
  is used: the project is always registered, and installing from a clone proves nothing.
- **`machine_name`** in `config.yaml`, default the short host name, is the only name shown for the main machine. With one
  machine no place is named. The stored value `local` stays.
- **Main state per project** has one source, used by the dashboard and the command line: passing, failing, not checked since,
  never checked, not set up, checking now. Only passing is green.
- **Existing installs keep working.** A changed default does not alter a stored choice, and the human's own config gets
  `develops_nw: true`, with their OK, before the setting takes effect.
- **Every page change is checked at phone width.**

## Breakdown / sub-specs

- [ ] existing IDEA-2062 — Main status names each project (project: Meta-Tools)
- [ ] existing IDEA-2063 — Every project's main is checked once a day when it changed (project: Meta-Tools)
- [ ] existing IDEA-2064 — nw's own work and code notices are hidden unless the user develops nw (after IDEA-2062)
      (project: Meta-Tools)
- [ ] existing IDEA-2065 — An idea without a project is not nw's own work (project: Meta-Tools)
- [ ] existing IDEA-2066 — Machines are shown by name (after IDEA-2062) (project: Meta-Tools)
- [ ] existing IDEA-2067 — The Get started guide works as written (project: Meta-Tools)
- [ ] existing IDEA-2068 — The first dashboard shows the next step (after IDEA-2064) (project: Meta-Tools)
- [ ] existing IDEA-2069 — Plain words and neutral defaults (after IDEA-2068) (project: Meta-Tools)
- [ ] existing IDEA-2070 — Setup problems are reported before work starts (after IDEA-2067) (project: Meta-Tools)

Sequencing: IDEA-2062, IDEA-2063, IDEA-2065 and IDEA-2067 can run side by side. The waits keep items that edit the same
page code apart.

## Acceptance criteria

- [ ] With `develops_nw` unset, no page, `nw projects` or `nw doctor` shows nw's own project or code notices.
- [ ] A project whose main was never checked is shown as such, and a project with tests is checked within a day of a change.
- [ ] No dashboard text names a device type, and with one machine no place is named.
- [ ] An idea without a project never creates a spec in nw's own checkout unless the user chose that project.
- [ ] The documented commands, run in order in an isolated home, reach a valid queue dry run, and a test keeps it so.
- [ ] A first dashboard with no data shows no alarm and says what to do next, on a desktop and a phone.

## Test plan

- **Integration tests:** an isolated home with no projects, then one outside project and one idea; the guide's commands, the
  dashboard's data and the pages must match the criteria above. The same home with `develops_nw: true` shows nw's project.
- **Manual verification:** repeat the new-user walk of 2026-12-28 with a fresh clone and install, and take one small outside
  project from an idea to a merge. Both were outside the first walk.

## Rollout / sequencing

Each child lands alone.

## Split remainders

None.

## Definition of done

- [ ] All child specs `done`, `superseded` or `rejected`, not all rejected (the linter gates this).
- [ ] Integration test plan executed.
- [ ] Acceptance criteria met; epic body reflects what shipped.
- [ ] `docs/LEDGER.md` regenerated.

## Open questions

None.
