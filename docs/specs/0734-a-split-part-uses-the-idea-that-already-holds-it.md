---
id: SPEC-0734
title: "A split-off part uses the idea that already holds it"
short_title: "No duplicate split parts"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
parent: none
source_idea: IDEA-1755
milestone: "M9: agentic workflow"
tags: [queue, specs, ideas]
depends_on: [SPEC-0702]
---

## Context

[SPEC-0702](./0702-split-off-parts-of-a-merged-spec-are-never-queued.md) files each unfiled
`## Split remainders` line as an idea and queues it. It reuses an idea only when an earlier run of the
queue filed it. On 2026-12-27 the same work was queued twice, in two ways:

- SPEC-0710 split off "Applying park judgements". A person had already filed that part as IDEA-1683,
  which waited on SPEC-0710's idea. The queue filed and queued IDEA-1752 for it again.
- SPEC-0727 split off "Links set at creation and enforced" (IDEA-1768) while IDEA-1764, in the same epic,
  was being built for that scope. The titles differ, so no title match could have found it: the spec
  writer had never been told that IDEA-1764 existed.

## Goals / Non-goals

**Goals**
- A part that a person already filed as an idea is not filed again.
- The spec writer knows the unfinished ideas next to its own before it splits off scope.

**Non-goals**
- Comparing scopes by meaning in code, or merging two ideas that exist already.
- Changing the format of the section, or what a tracked line means.

## Decision

Before the queue files a part it looks for one idea that holds it by title and is linked to this work.
The writer's prompt lists the unfinished ideas linked to this work and says how to point at one.

## Design

An idea is **linked** to a campaign when its `:AFTER:` names the campaign's idea or spec, or when it has
the epic of the work (`remainders._linked`).

- **Filing** (`_written_by_hand`, called by `_file_one` under the ideas-file lock when no `:REMAINDER:`
  matches): an idea of the part's project, without `:REMAINDER:`, open or with a spec, not dropped,
  linked, whose heading, or its heading up to the first colon, equals the part's title (case and
  spacing ignored). With exactly one match the queue writes `:REMAINDER:` on it and uses it as if
  it had filed it; its text and `:AFTER:` stay. An idea that already has a spec or a campaign is then
  skipped by SPEC-0702's own rule. With two matches the queue does not guess and files the part.
- **Writing** (`planned_text`, added to the epic text of the writer's first prompt): up to 40 ideas of
  the project in state `IDEA`, `INCUBATE` or `SPECCED` that are linked, those that wait on this work
  first, then the newest, each with its id, heading and spec. Review follow-ups are left out. A
  resumed writer session keeps the list of its first prompt. A spec made from a public request
  gets no list, because its writer must not see private ideas.

## Acceptance criteria

- [x] A part whose title an idea already carries, linked by `:AFTER:` or by the epic, creates no idea and
      no second campaign.
- [x] An idea with another epic, project or title, or another spec's `:REMAINDER:`, is not used, and two
      matches are not guessed between.
- [x] The writer's prompt lists the linked unfinished ideas, with or without a spec, and no others.
- [x] A spec made from a public request gets no such list.

## Test plan

- `tests/test_agentic_remainders.py`: the four criteria. `tests/test_agentic_spec_writer.py`: the list is
  in the prompt of a real writer step.
- **Manual verification:** on the live data, read only, the filing rule finds IDEA-1683 for the part that
  became IDEA-1752.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions (the close gate runs every suite).
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated.

## Open questions

None.
