---
id: SPEC-0892
title: A change to a queued item is not overwritten by the runner
short_title: "Queue edits are kept"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2240
parent: SPEC-0651
depends_on: [SPEC-0631]
---

## Context

On 2026-12-29 two waits were removed from IDEA-2182 with `nw queue after --remove --yes`. The ledger has both
edits at 05:04:44 and 05:04:45. At 05:04:50 the runner recorded the item's readiness and wrote back the whole
state it had read before them, so both waits returned although the command had said "updated".

`_write_snapshot` (SPEC-0631) keeps only `park_requested` from disk. A tick's write that changes the state checks
only `state` and `park_requested` (`_moved_since`) and has the same hole. A finished step (`finish` in `_apply`)
copies named fields onto the stored state and is not affected.

## Goals / Non-goals

**Goals**
- An edit of an item's waits, priority, order record or backend made while a tick runs is kept.
- The tick does not start an item, or record it as ready, on waits that were edited since it read them.

**Non-goals**
- Another store format or version numbers on `state.json`.
- Changing when readiness is judged; a skipped record is made on the next tick.

## Decision

The fields that only commands set on a stored campaign are named once, `EDITED_KEYS`, and every tick write takes
them from disk under the item lock. Edited waits make a readiness record or a state change of the tick stale.

## Design

In `agentic/queue.py`:

- `EDITED_KEYS`: `park_requested`, `after`, `after_removed`, `ordered`, `priority`, `priority_set`, `runner`. No tick
  code sets them on a stored campaign; the add, `after`, `prioritize`, `backend` and `park` commands do.
- `_write_snapshot` takes all of them from disk (`_keep_edits`), a key missing on disk is removed.
- `_moved_since` also reports a changed `after`, and otherwise takes the other keys from disk, since each caller
  writes the whole state next (admission, a slot for a waiting item, resume after a repaired config, park).
- `_record_backlog` writes nothing when `after` changed since the read. `nw queue after` clears `backlog`, so the
  next tick records it.

## Alternatives considered

- **Hold the item lock for the whole tick** — an edit would wait for a tick, which can take many seconds.
- **Read the state again just before each write and copy the tick's own changes** — the tick's changes are many and
  not listed anywhere; the edited fields are few.

## Acceptance criteria

- [x] A readiness record made from a state read before `nw queue after --remove` or `--add` leaves the edited waits
      and the removal record as stored, and the next record judges the new waits.
- [x] A snapshot written from an older state keeps an edited priority, order record and backend, also when the edit
      removed the key.
- [x] An item whose waits were edited after the tick read it is not admitted by that tick; one whose priority or
      backend was edited is admitted with the edit kept.

## Test plan

- [x] `tests/test_queue_edits_kept.py`: the three criteria, with real `apply_after`, `apply_prioritize` and
      `apply_backend` between the read and the write.
- [x] Existing: `tests/test_campaign_hold.py`, `tests/test_queue_hand_order.py`,
      `tests/test_queue_conflict_resolve.py`, `tests/test_split_parts.py`.

Run on 2026-12-29: 6 new tests pass and all 6 fail without the change; the 222 tests of the four existing files pass.
The affected tests run in the merge's gate.

## Definition of done

- [x] All **Acceptance criteria** checked and true.
- [x] **Test plan** executed and passing.
- [x] Spec body matches what shipped.
- [x] `docs/LEDGER.md` regenerated and `tools/spec_lint.py` exits 0.
