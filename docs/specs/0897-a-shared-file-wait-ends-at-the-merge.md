---
id: SPEC-0897
title: A wait for shared files ends when the other item merges
short_title: "Shared-file waits end"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2259
parent: SPEC-0651
depends_on: [SPEC-0744, SPEC-0886]
---

## Context

A wait on an idea also waits for the parts split off its spec (SPEC-0744), since a waiter may need what a part
still has to build. Automatic ordering writes the same kind of wait for another reason: two items change the same
file. That reason ends when the other item merges, but the wait moved on to its parts, and to theirs.

On 2026-12-29 IDEA-2023, queued for 23 hours, and IDEA-2188 waited for IDEA-2027 because of one shared file. It
merged at 05:31; both then waited for its part IDEA-2243, and after that merge for that one's part IDEA-2257. The
same moved IDEA-2182 from IDEA-2153 to IDEA-2235.

## Goals / Non-goals

**Goals**
- A wait ordering added for shared files alone is met when that item merges.

**Non-goals**
- Waits set by a person or a session, waits the queue sets, and ordering waits for a needed file or part. They keep
  including the parts.
- When ordering adds a shared-file wait (SPEC-0886).

## Decision

`ordering.files_wait(entry)` says whether an `after` entry is ordering's own, not locked, and given for shared
files alone. Everything that follows a wait to split-off parts leaves such an entry out. A part that shares a file
with the waiter is a pair of its own, which ordering judges by its rules when both are in the queue.

## Design

- `agentic/ordering.py`: the reason text of a shared-file `add_wait` is built from one constant, `SAME_FILES`, and
  `files_wait` looks for it in the entry's `why`. The entry keeps no other trace of the rule, and waits already in
  the queue are recognized too.
- `agentic/queue.py`, `after_whys`: a built idea has no parts to wait for when the entry is a `files_wait`.
- `agentic/split_parts.py`: `waited` (what ordering reads) returns only the ref itself for one, `_waits_for` does not
  follow one to the parts, and `notices` says nothing about its unfiled parts.

## Alternatives considered

- **A new field on the entry naming the rule** — would not cover the waits already stored, and `why` already has it.
- **Let ordering remove the wait at the merge** — it runs after the readiness check, so the item could stay blocked,
  and it needs the automatic mode to be on.

## Acceptance criteria

- [x] An unlocked ordering wait for shared files on an idea is met once that idea merges, although a part split off
      its spec is open, and is not met before.
- [x] The same wait set by a session, locked for a person, or added for a needed file still waits for the part.
- [x] The reason ordering writes for a shared-file wait is recognized by `files_wait`.

## Test plan

- [x] `tests/test_split_parts.py`: the three criteria, for `after_whys` and `waited`.
- [x] Existing: the rest of `tests/test_split_parts.py`, `tests/test_idea_ordering.py`,
      `tests/test_idea_ordering_e2e.py` and the ordering tests the affected selection names.

Run on 2026-12-29: 852 tests of the split-part and ordering files pass; the shared-files case fails without the change.
The affected tests run in the merge's gate.

## Definition of done

- [x] All **Acceptance criteria** checked and true.
- [x] **Test plan** executed and passing.
- [x] Spec body matches what shipped.
- [x] `docs/LEDGER.md` regenerated and `tools/spec_lint.py` exits 0.
