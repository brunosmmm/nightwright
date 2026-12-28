---
id: SPEC-0845
title: "One bad wait must not drop the dashboard's identity records for a whole list"
short_title: "One bad wait drops no other labels"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2060
parent: SPEC-0651
kind: feature
---

## Context

Since at least 2026-12-27 21:11 the dashboard logs every few seconds
`identity records unavailable: AttributeError: 'types.SimpleNamespace' object has no attribute
'heading'`. `uv run nw dashboard snapshot --json` shows it on stderr.

- `identity.Index` keeps light idea objects (`state`, `id`, `title`, `properties`, `file`), built in
  `Index._load_ideas` (`src/nightwright/identity.py`).
- `Index._idea_met` hands them to the queue's wait rules: as `idea_task=` of `queue.after_whys`,
  and as the `ideas` of its `read_once` memo, which `queue._idea_task` then returns.
- `queue._idea_itself_met` reads `task.heading` for an idea that a passed post-merge check names and
  that its campaign and spec do not already meet (SPEC-0810). The light objects have no `heading`.
  The traceback reached it through a split remainder: `split_parts.holds` -> `of_spec` ->
  `_add_line`. A direct wait on such an idea reaches the same line.
- `_idea_met` does not catch `AttributeError`, so it leaves `records_for`, which returns None for
  the whole document. One bad wait drops the identity records (epic and waits, and the labels
  drawn from them) of every row.

Other documents have the same shape:

- `roadmap_map.build` computes records in `_items` and epic members in `_epics` with no guard, so one
  failure drops the whole map. `_identify` then assigns `identity` and `members` only when every one
  of them was computed.
- `ideas_build.build`, the ideas page, calls `Index.of_idea` for every idea with no guard, so one
  failure loses the whole document.

## Goals / Non-goals

**Goals**
- The queue's wait rules work on the ideas `identity.Index` holds.
- A failure in one record costs only that record, and the warning names the item.

**Non-goals**
- Changing when a wait is met (SPEC-0744, SPEC-0776, SPEC-0810).
- Replacing the light idea objects with parsed org tasks (SPEC-0705 chose them for speed).
- Limiting how often a warning repeats.
- Surviving a failure to build the `Index` itself: without it there are no records, as today.

## Decision

Give the ideas of `identity.Index` the `heading` field the wait rules read. Isolate failures where
they happen: a failure while reading one record's waits costs only its `waits`, and a failure in one
record costs only that record, in documents (the ideas page included) and on the roadmap. Each
failure logs a warning that names the item. This replaces SPEC-0729's rule that one failed record removes the records of the
whole document or roadmap.

## Design

```nw-picture
part: Ideas and specs
picture: none
```

All in `src/nightwright/identity.py` unless said otherwise.

**The missing field.** `Index._load_ideas` sets `heading` on each idea object, equal to `title`.
`idea_heads` already strips the keyword, the priority cookie and the tags, so it is the text a
parsed org task has as `heading`. The `fileindex` "heads" cache keeps its shape.

The other fields the wait code reads (`id`, `state`, `properties`, in `queue.py` and
`split_parts.py`) are already there. The implementer checks this against the code as it then stands
and adds any field that is missing.

**Waits of one record.** `Index._waits` catches `(Exception, SystemExit)` raised while the record's
waits are collected or resolved. It returns `not recorded` for that record's `waits` and logs one
warning naming the item (the campaign, spec and idea ids that are known), the waited-on ref when
one was being resolved, and the error. The record keeps its project, epic, idea and spec. Every
reader of a record goes through `_waits`: documents, the ideas page, the roadmap (including
`members`) and `nw links check`.

**One record.** `records_for` catches a failure of each `of_item` call separately: that entry is
None, the others are kept, and one warning names the ids of the failed ask (`campaign`, `spec_id`,
`idea_id`). The `Index` is built outside that per-record guard, so a failed build still gives one
warning and None for the whole document. Callers do not change: `with_identity` leaves a None object
as given, and `identity_doc._complete` fills `not recorded` for it.

**Roadmap.** `roadmap_map._Map.members` guards the `epic_members` lookup, which both `_epics` and
`_identify` use: a failure logs one warning naming the epic and is remembered as failed. A failed
epic keeps its `map.epics` entry with `finished`, `dropped` and `total` at 0 and gets no `members`,
on the map and on its section row. `_Map.records`, which `_items` calls, is guarded the same way: a
failed piece gets one record with every field `not recorded` (`_record()`, which keeps its default
`kind` and empty `conflicts`), so it is still built and listed, and the warning names the piece.
`_identify` guards each section row's `of_item` separately and leaves `identity` off that row only.
All guards catch `(Exception, SystemExit)`.

**Ideas page.** `agentic/dashboard/ideas_build.build` calls `index.of_idea` for each idea under its
own guard: a failure logs one warning naming the idea id and gives that idea no records (`[]`, as
for an unknown id); every other idea keeps its records.

## Alternatives considered

- **Only catch `AttributeError` in `_idea_met`** — the wait would read as "not met" without a word,
  and a passed check's idea would show as waited for.
- **Make `queue._idea_itself_met` tolerate a missing `heading`** — it would treat the idea as not
  met, a different answer from the queue's own.
- **Hand parsed org tasks to the wait rules** — takes seconds per index over the real ideas file.

## Acceptance criteria

- [x] With a real `Index`, a campaign waiting on a built idea whose spec has a split remainder naming
      an idea with a passed post-merge check gets its record: the wait is met when that idea's
      heading carries the check's marker, and is not met (with the remainder in `open_parts`) when it
      does not. In both cases it agrees with `queue.backlog_readiness` and no warning is logged.
- [x] The same holds for a campaign that waits directly on such an idea.
- [x] For an idea heading with a priority cookie and tags, the `Index` object's `heading` equals the
      `heading` of the parsed org task.
- [x] When reading one record's waits raises, that record has `waits` = `not recorded` and keeps its
      project, epic, idea and spec; every other record of the document is unchanged; the warning
      names the item and the waited-on ref.
- [x] When `of_item` raises for one ask, `records_for` returns None for that ask only, and the warning
      names its ids.
- [x] A failure to build the `Index` still logs one warning and leaves the documents without the
      records, as before.
- [x] On the roadmap, when `epic_members` raises for an epic that `map.epics` lists, the map is
      built, that epic has `finished`, `dropped` and `total` 0 and no `members` (map and section
      row), every other entry is unchanged, and the warning names the epic.
- [x] On the roadmap, when the records of one piece raise, the map is built, that piece has a record
      with every field `not recorded`, and the warning names the piece. When `of_item` raises for one
      section row, only that row has no `identity`, and the warning names the row.
- [x] On the ideas page document, when `of_idea` raises for one idea, the document is built, only
      that idea has no records, and the warning names it.

## Test plan

- **Automated tests**
  - `tests/test_split_parts.py` (tier `fast`, marker already there): with its `World` helpers and a
    real `ID.Index`, a campaign waits on a merged idea whose spec has the line
    `- IDEA-NNN — TITLE — SCOPE`; a campaign state holds a passed `deferrals` record with that idea
    id. Without the record the fault does not show, so the test must include it. Cases: heading with
    and without the marker, and a direct wait on the idea. Assert `of_campaign`, `records_for` (not
    None), agreement with `backlog_readiness`, and no warning. Add the `heading` comparison with the
    parsed org task.
  - `tests/test_identity_documents.py` (tier `fast`, marker already there):
    - make `queue.after_whys` raise for one ref and assert the affected record, the untouched ones
      and the warning text;
    - make `Index.of_item` raise for one ask and assert `records_for` and the warning;
    - rewrite `test_a_failing_record_leaves_the_map` for the new roadmap rule, with one failing
      section row (`of_item`) and one failing piece (the resolver call that `_Map.records` makes for it
      raises);
    - make `Index.epic_members` raise for an unfinished epic (one that `map.epics` lists) and assert
      that the map is built and every other entry is unchanged;
    - make `Index.of_idea` raise for one idea and assert the ideas document and the warning;
    - keep `test_a_raising_index_leaves_the_documents_as_they_were` passing.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** run `uv run nw dashboard snapshot --json >/dev/null` in the worktree;
  stderr has no `identity records unavailable` line. Record the result under `### Test record`.
- **Regression guard:** `tests/test_identity.py`, `tests/test_identity_documents.py`,
  `tests/test_split_parts.py` and `tests/test_followup_waits.py` pass; the project's gates pass.

### Test record (2026-12-28)

- `uv run pytest -q tests/test_split_parts.py tests/test_identity_documents.py
  tests/test_identity.py tests/test_followup_waits.py`: 124 passed.
- With the `heading` field taken out again, the five new tests in `tests/test_split_parts.py` fail.
- `python3 tools/test_tiers.py --check` exits 0.
- Manual: `uv run nw dashboard snapshot --json >/dev/null` in the worktree wrote nothing to stderr
  (no `identity records unavailable` line, no warning from `nightwright.identity`); the document
  carries identity records.
- The affected tests were left to gating.

By criterion (SP = `tests/test_split_parts.py`, ID = `tests/test_identity_documents.py`):

- AC1: SP::test_the_resolver_reads_a_passed_checks_idea (`direct=False`)
- AC2: SP::test_the_resolver_reads_a_passed_checks_idea (`direct=True`)
- AC3: SP::test_the_resolvers_heading_is_the_parsed_tasks
- AC4: ID::test_a_failing_wait_costs_only_that_records_waits,
  ID::test_waits_that_cannot_be_collected_are_not_recorded
- AC5: ID::test_a_failing_ask_costs_only_its_record
- AC6: ID::test_a_raising_index_leaves_the_documents_as_they_were
- AC7: ID::test_a_failing_epic_costs_only_its_members
- AC8: ID::test_a_failing_record_leaves_the_map
- AC9: ID::test_a_failing_idea_leaves_the_ideas_document

## Rollout / migration

No data moves. The running dashboard picks the fix up when it restarts on the merged code.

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
