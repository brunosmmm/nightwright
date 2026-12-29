---
id: SPEC-0895
title: Idea care does not take another idea's spec for an idea's own because the number was reused
short_title: "Idea care: no flags from reused numbers"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
kind: feature
source_idea: IDEA-2246
parent: SPEC-0651
---

## Context

The first pass of [SPEC-0885](./0885-keep-the-open-ideas-sorted-and-clean-by-themselves.md), on
2026-12-29, raised 19 `spec-done` flags. Each flag also wrote a Log entry on its idea. No close
depends on a flag.

**18 are wrong** (IDEA-039, 074, 312, 344, 354, 355, 356, 358, 383, 385, 387, 390, 392 to 397, all
of Meta-Tools). `idea_care._flags` matches a done spec's `source_idea` to an open idea by number
only. Idea numbers are unique only per incarnation
([SPEC-0267](./0267-reconcile-source-idea-walk-mislinks-old-specs-to.md),
[SPEC-0281](./0281-wt-idea-spec-link.md)). All 18 specs were created between 2026-07-24 and
2026-09-09, and all 18 ideas on 2026-10-25 or later.

**IDEA-1502 (RatosBar) has another cause, and its match is right.** RatosBar's SPEC-0001 names it in
`source_idea`, is of the same project, and was created on the same day as the idea (2026-11-28). The
spec is `done` and its implementation is on `nw/integration`, the base the flag was checked against
(`6909091f`), though not on RatosBar's `main`. The idea's campaign `IDEA-1502-20261128-13dd` was
abandoned by a conductor decision (the main checkout was on another branch); the commits reached the
base anyway and nothing moved the idea out of `IDEA`. So the flag states what nw can see: the spec
work is done and the idea is still open. It is not corrected. This differs from the idea's count of
19 wrong flags.

The same number-only match exists in two other places. `suggest.spec_index` hands the raw
`source_idea` to work suggestions and to idea care's checks. The spec status sync
(`export._resolve_source_idea`, `export.pull_status`, `export.pull_clock`) writes to whichever idea
carries the number now. `specs.reconcile_ideas` and the queue's project reconcile already apply the
date rule.

`nw idea care` prints only idea ids in its flag list, and lists a pair of duplicates twice.

## Goals / Non-goals

**Goals**
- A spec is taken as written from an idea only when the date rule and the spec's project allow it,
  in idea care, work suggestions and the spec status sync.
- Each wrong flag entry gets one correcting Log entry and its flag goes, without a person.
- `nw idea care` shows each flagged idea's title and lists a group of duplicates once.

**Non-goals**
- Closing IDEA-1502, or changing how an abandoned campaign or a merge without a campaign moves an
  idea.
- Renumbering ideas or editing old specs.
- Deleting or rewriting any Log entry.
- The duplicate rule itself (the 17 duplicate flags are right).

## Decision

One helper answers "was this spec written from this idea", using the SPEC-0267 date rule and the
spec's project. Idea care's flags and checks, the suggestion spec index and the spec status sync use
it. On its first pass per project the new code reads the idea Logs once and writes a correcting
entry for each `spec-done` entry whose dates prove that the number was reused.

```nw-picture
part: Queue
picture: none
```

## Design

### The helper

In `specs.py`, next to `_pick_idea`:

`source_of(carriers, spec_id, fm, project) -> task | None`

- `carriers` are all idea headings with the number the spec's `source_idea` names, across every org
  file, closed and archived ones included.
- Keep a carrier when `idea_project(t)` is `""` or `project`, or its `:SPEC:` is `spec_id` (the
  SPEC-0281 claim). `project` is `INTERNAL_PROJECT` for a spec of `docs/specs/` of nightwright, else
  the project whose base or outbox holds the spec.
- Return the task `_pick_idea` picks from what is kept for the spec's `created` date, else `None`.
  A spec without `created` and an idea without `:CREATED:` therefore never match.

### Idea care

- `_flags` gets the headings of all ideas and the pass's project. A spec counts as the idea's own
  (`mine`) only when `source_of` returns that heading (same file and heading). The `:SPEC:` path is
  unchanged: it is a link written on the idea, not a match by number.
- `_accepted_specs` reads `suggest.spec_index`, fixed below, so it needs no rule of its own.
- Two other lookups by number stay. `_named_remainder` reads remainder lines, whose idea is filed
  after the spec, so the date rule cannot apply; a false match only stops an automatic close.
  `_mark_terms` searches idea texts for the number and writes no link.

### Work suggestions

- `suggest._idea_index` maps a number to its carrier with the newest `:CREATED:` (today: the first
  one read).
- `suggest.spec_index` sets `idea` to the spec's `source_idea` only when `source_of` returns that
  carrier. When the number has carriers and none or another one is returned, `idea` is `""`. A
  value that is no `IDEA-<n>`, or that no heading carries, stays as written.

### Spec status sync

For a `source_idea` of the form `IDEA-<n>`, `export._resolve_source_idea` returns the number only
when `source_of` returns the heading that the number resolves to. Otherwise it raises `ValueError`
with the reason (number reused, or no such idea). `pull_clock` and `_advance_source_idea_exported`
go through it instead of reading `source_idea` themselves. Callers keep their handling of
`ValueError` (warn or refuse), so nothing is written to the wrong idea. The fallback on `:SPEC:` for
a spec without `source_idea` is unchanged.

### Correcting the wrong entries

A step of `_project_pass`, before `_flag`, run until it has succeeded once per project (stamped in
the store as `retracted: {<project>: <date>}`; a store without the key loads as before).

For every idea of the project, in any state, take each Log entry that starts
`nw, not a person: flagged spec-done.` and read the spec ids of its `Evidence:` line. The entry is
wrong when all of these hold:

- no id is the idea's `:SPEC:`;
- at least one of the specs on the base names the idea's number in `source_idea`;
- the idea has a `:CREATED:` day, and it is later than the `created` day of every spec of the
  `Evidence:` line that names the idea's number in `source_idea`.

An idea or spec without a date is not corrected: nw cannot tell that the entry is wrong. The same
holds where `source_of` returns nothing for another reason (several carriers with the same
`:CREATED:`). Such a flag may still leave the store, because `_flag` does not raise it, but its Log
gets no new entry.

For a wrong entry that no later entry
`nw, not a person: the flag of <date of the wrong entry> was wrong.` follows, call `record` (pinned
to the file and heading) with the action `the flag of <date of the wrong entry> was wrong`,
`by="rule flags"`, the spec ids as evidence and the reason `<spec> was written <date>, before this
idea existed: the number belonged to another idea`. The entry reads
`nw, not a person: the flag of 2026-12-29 was wrong.`. The old entry stays. Other later entries, of
the same date too (a care check, for example), do not block the correction. The flag leaves the
store because `_flag` no longer finds it. A failed write leaves the project unstamped, so the next
pass tries again; the check for a later correcting entry keeps it to one per idea and flag date.

No ids are hard-coded. IDEA-1502 is kept because it was not created after its spec's day.

### `nw idea care` listing

- Every row of `view()["flags"]` has a `title` (the idea's heading).
- Duplicates give one row per group: `idea` is the first member in sort order, `reference` the other
  members, `title` that of `idea`.
- Human output: `  IDEA-625, IDEA-630  duplicate: <title>` and
  `  IDEA-312  spec-done (SPEC-0138): <title>`. Titles with square brackets print as written.
- `--json` keeps the schema name `nw.idea_care.list.v1`; nothing else in the repository reads its
  flag rows.

## Alternatives considered

- **Date rule inside `_flags` only** — leaves the same mistake in suggestions and the status sync.
- **A one-off repair script or command for the 18 ids** — needs a person to run it and hard-codes
  live data.
- **Retract from the flag store only** — misses an idea closed before the new code runs, whose flag
  is already pruned while its Log entry stays.
- **Also retract IDEA-1502** — would put a false statement in its Log: the spec is its own and done.

## Acceptance criteria

- [x] A done spec whose `source_idea` carries the number of an idea created after the spec's
      `created` day raises no `spec-done` flag; an idea created on or before that day still does.
- [x] A done spec raises no flag on an idea of another project that does not name it in `:SPEC:`.
- [x] An open idea whose `:SPEC:` names a done spec is still flagged.
- [x] With a standing wrong `spec-done` entry, one rule pass adds exactly one entry
      `nw, not a person: the flag of <date> was wrong.`, removes the flag and keeps the old entry,
      for an open and for a closed idea, also when an unrelated nw entry of the same date follows the
      flag; further passes add nothing.
- [x] A `spec-done` entry on an idea without `:CREATED:` gets no correction.
- [x] A `spec-done` entry whose spec passes the rule (the IDEA-1502 case) gets no correction and
      keeps its flag.
- [x] A correction whose write fails is tried again on the next pass.
- [x] `suggest.spec_index` gives `idea == ""` for a spec whose number now belongs to a later idea,
      so that idea gets neither the spec's text in its care check nor its status in suggestions.
- [x] The spec status sync writes no state and no clock entry to an idea created after the spec,
      and says why.
- [x] `nw idea care` shows each flagged idea's title and one row per group of duplicates, in the
      text and `--json` output.
- [ ] (post-merge) On the live ideas, the 18 Meta-Tools ideas named in Context each carry one
      correcting entry and no `spec-done` flag, and IDEA-1502 of RatosBar has no correcting entry.
      Check: after the runner's first rule pass on the merged code, read `nw idea care --json` and
      `nw idea show` of those 19 ideas.

## Test plan

- **Automated tests**, added to existing modules (each keeps its one speed-tier marker):
  - `tests/test_idea_care.py`: flags with a later idea, an idea of the same day, another project,
    and the `:SPEC:` link; correction of an open and a closed idea, idempotence, a failed write then
    a successful one, the kept IDEA-1502 case; an idea without `:CREATED:` gets no correction; an
    idea with another nw entry of the same date after the flag is still corrected; titles (one with square brackets) and grouped
    duplicates in `view()` and the command output.
  - `tests/test_queue_suggest.py`: `spec_index` and `_idea_index` with a reused number (two
    carriers, and one later carrier only).
  - `tests/test_export.py`: status and clock sync refuse an idea created after the spec and still
    work for the spec's own idea.
- Run those three files with `uv run pytest`. Where an existing fixture's idea has no `:CREATED:`
  or a later one than its spec, give it a date that fits.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- **Regression guard:** the existing tests of the three files, and the project's gates pass.

### Test record (2026-12-29)

`uv run pytest -n 4` on `tests/test_idea_care.py`, `tests/test_queue_suggest.py`,
`tests/test_export.py`, `tests/test_agentic_outbound_e2e.py`, `tests/test_first_run_steps.py`,
`tests/test_queue_suggest_cleanup.py` and `tests/test_queue_suggest_integration.py`: all pass.
`python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0. The affected tests
and the full suite were left to gating.

- AC1: `tests/test_idea_care.py::test_a_spec_flags_only_the_idea_it_was_written_from`
- AC2: `tests/test_idea_care.py::test_a_spec_flags_no_idea_of_another_project`,
  `::test_source_of_a_spec`
- AC3: `tests/test_idea_care.py::test_a_spec_flags_only_the_idea_it_was_written_from`
  (the `linked` idea), `::test_duplicate_and_spec_done_flags`;
  a number two ideas hold: `::test_a_number_two_ideas_hold_flags_only_the_specs_own`
- AC4: `tests/test_idea_care.py::test_a_wrong_flag_is_corrected_once_on_open_and_closed_ideas`,
  `::test_one_correction_for_each_flag_date`
- AC5: `tests/test_idea_care.py::test_a_flag_not_proven_wrong_gets_no_correction[undated-idea]`
- AC6: the same test, `[same-day]`
- AC7: `tests/test_idea_care.py::test_a_failed_correction_is_tried_again`
- AC8: `tests/test_queue_suggest.py::test_a_reused_number_is_not_the_specs_idea`
- AC9: `tests/test_export.py::test_sync_writes_nothing_on_an_idea_created_after_the_spec`,
  `::test_sync_of_a_number_two_ideas_hold`, `::test_source_idea_is_checked_by_number_and_project`
- AC10: `tests/test_idea_care.py::test_flags_are_listed_with_titles_and_one_row_per_group`

Changed assertion: `test_list_undo_keep` now expects the new duplicate line
(`IDEA-002, IDEA-777  duplicate: <title>`). Fixtures of the other modules above got a
`:CREATED:` day (in the outbound e2e also a `:PROJECT:`) that fits their spec.
`tests/test_system_map.py::test_the_repositorys_own_list_of_records` now expects the field
`projects corrected` on the `Idea care note` record, for the store's new `retracted` key; that
module passes.

### As shipped (2026-12-29)

Built to the Design. Points it left open:

- `export._resolve_source_idea` is also what `fit_log` and `postmortem` use, so they refuse a
  spec whose number was reused, with the same reason. An export warns with the reason and leaves
  the idea as it was.
- A spec of another project than nightwright's cannot be claimed by a bare `SPEC-NNNN` in
  `:SPEC:`; an outbound `PROJ-NNNN` can.
- `idea_project` reads an idea with no `:PROJECT:` but a `:CAMPAIGN:` as nightwright's own. An
  outbound spec that was linked to such an idea by hand (`source_idea` only, no `:SPEC:`) is
  therefore not synced. `nw spec new --from-idea` writes `:SPEC:`, so its ideas are unaffected.
- When two ideas hold the number, the status and clock sync cannot tell which one the number
  resolves to, so it refuses as "ambiguous" and writes nothing, as before this spec.
- A further wrong entry of the same date is covered by one correcting entry for that date.

## Rollout / migration

Lands with the runner restart after the merge. The first rule pass writes the corrections. The
store gains one optional key; no other data moves.

## Split remainders

None.

## Post-merge checks

- AC11 — pending — IDEA-2246-20261229-828e — after the runner's first rule pass on the merged code, read `nw idea care --json` and `nw idea show` of those 19 ideas.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
