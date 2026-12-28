---
id: SPEC-0837
title: "A wait added by automatic ordering is not reported as unneeded, and a removed one is not re-added without a new shared file"
short_title: "No add and remove loop for waits"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2031
parent: SPEC-0651
kind: feature
tags: [agentic, queue, scheduling]
---

## Context

Two rules contradict each other.

- Automatic ordering (`ordering.py` `_add_wait`, applied by `ordering_store.py` `_auto_pass` with
  `by: ordering`) adds a wait when two campaigns change the same files.
- The lateness check (`order_late.py` `_blockers`) counts a wait as needed only if it comes from
  `depends_on`, is locked, or has `by: queue`. Every wait by `ordering` is therefore reported as
  `unneeded_wait`, with the step `nw queue after <campaign> --remove <ref> --by conductor`.

The conductor obeys. Its removal is not locked (`provenance.locked`), so `ordering._removed` ignores
it. `_reconcile` marks the change `replaced`, which `_made_before` does not count, and `_reversed`
sees no reversal in a second `add_wait`. When the shared files change the result gets a new id, so
ordering adds the wait again.

Seen on 2026-12-28: IDEA-878-20261228-bf69 got four shared-file waits at 08:29, the conductor removed
them from 08:43 to 08:46, ordering put IDEA-2017 back at 08:46:50 (suggestion `0c05f122605d`), and it
was reported late and removed again at 09:02.

## Goals / Non-goals

**Goals**
- The lateness check and ordering give the same answer on a wait that ordering wrote.
- Ordering removes its own wait when the reason for it has gone, with no conductor turn.
- A wait the conductor or a person removed stays removed unless the facts changed.

**Non-goals**
- Changing when ordering first adds a wait, or which files count.
- Waits from `depends_on`, from `by: queue`, or set by a person, and unlocked waits that an agent
  other than ordering set: they are judged as before.
- The other lateness reasons and the conductor's decision table.

## Decision

Ordering is the only judge of the waits it wrote.

1. While ordering is on for the project (mode `suggest` or `auto`), the lateness check counts a wait
   with `by: ordering` as needed. In mode `off` nothing computes, and the wait is judged as before.
2. Ordering removes its own wait itself, in `suggest` and `auto` mode, once nothing justifies it.
3. After the conductor or an agent removes a wait, ordering adds a wait between the same two again
   only when they have a file in common that they did not have at the removal. A person's removal
   is locked and stays final, as today (SPEC-0669): the epic says an order a person set is never
   changed automatically.

```nw-picture
part: Queue
pictures:
  - type: order of events
    title: A wait that ordering added is not removed and re-added in a loop
    actors: [Ordering, Late check, Conductor]
    steps:
      - {at: Ordering, says: adds a wait for shared files}
      - {from: Late check, to: Ordering, says: "asks: is this wait yours, and are you on?", mark: new}
      - {at: Late check, says: "if so, does not report it as unneeded", mark: new}
      - {at: Ordering, says: removes its own wait once nothing calls for it, mark: new}
      - {at: Conductor, says: if it removes a wait for another reason}
      - {at: Ordering, says: adds it again only for a new shared file, mark: new}
```

## Design

### One shared answer (`ordering.py`, `order_late.py`)

`ordering.py` gets `keeps_wait(cfg, project, entry) -> bool`: the `after` entry has `by: ordering`,
is not locked, and `ordering_facts.mode_for(cfg, project)` satisfies `suggesting`. `AUTO_BY` is
defined once (moved to `ordering.py`, imported by `ordering_store.py`). `order_late._blockers` adds
`keeps_wait` to the terms of `needed`. It computes no facts and reads no diffs.

A kept wait is then a needed wait in every respect, the split-off parts of a built idea (SPEC-0776)
included.

### Lapsed own waits (`ordering.py`, `ordering_store.py`)

For each `after` entry that `keeps_wait` accepts on a QUEUED target, `_removals` decides whether it
has **lapsed**. A pair `(x, y)` is *apart* when both footprints are known and disjoint, `x` names no
file that `y` adds, `x`'s text names no part of `y` (`_names_part`), and the order scout does not say
that `x` needs `y`. A wait has lapsed when all of these hold:

- its ref resolves to at least one campaign, none of them named by the target's `depends_on`;
- the target and each of those campaigns are apart, and so is every pair the removal would release
  (`_lost`);
- `_unfiled_joins` is false.

An unknown footprint keeps the wait. No scout answer of `no` is required, unlike `_free`: the wait
was written for shared files only. A lapsed wait gives a `drop_wait` result with `add: []` and
`own_lapsed: true`; its `deciding` value is the entry's `at`, so a later wait on the same ref has a
new id. It replaces any `drop_wait` result `_drop_wait` would give for the same entry. A kept wait
that has not lapsed is dropped by `_drop_wait` only under its existing rules.

`ordering_store` applies an `own_lapsed` result through `_apply_auto`, so it is a recorded change, in
the decision log with its reason, and can be undone like any other:

- `_eligible` does not require mode `auto` for it and skips the `_reversed` basis check.
  `dismissed` and `_made_before` still apply.
- `_allowed` does not refuse it for a hand-set place (SPEC-0802): it moves no place.
- `on_tick` also runs the pass when a QUEUED campaign holds a kept wait, not only when some project
  is in mode `auto`. In `suggest` mode the pass applies `own_lapsed` results only.

### Removed waits stay removed (`ordering_store.py`, `ordering.py`)

The order record gets a map `removed`: key `"<campaign> <ref> <at>"` of an `after_removed` record
whose `by` is not `ordering` and that is not locked, value the sorted **pair files** when the record
was first seen. Pair files of `x` and `y` are the footprints' intersection, plus the files `x` names
that `y` adds, plus the reverse. They are empty when the ref resolves to no campaign.

`compute` fills missing keys between gathering the facts and computing the suggestions, drops keys
whose record no longer exists, and hands the map to `ordering.compute` in the facts. A record file
without the map reads as an empty one.

`ordering.compute` leaves out an `add_wait` edit, before the cycle check, when a removal record in
either direction between the two campaigns (matched by every id either goes by, as `_removed` does)
has a baseline and the current pair files are a subset of it. This covers the shared-file, the
named-file and the `incomplete_prereq` rules. Locked records are handled by `_removed` as today.

The same test applies to each wait in the `add` list of a `drop_wait` result: when a removal baseline
covers the pair and the pair files have not grown, `_drop_wait` returns no result, as it does for a
locked removal.

An `add_wait` result between two campaigns that have a removal baseline includes each matching
removal record's `at` and the current pair files in its `deciding` value, for the shared-file,
named-file and `incomplete_prereq` rules. It therefore has a new id, and `_eligible` does not refuse
it because an earlier change added the same wait. Without this, a named-file or `incomplete_prereq`
result would keep the id of the change the conductor reversed, and the automatic pass would never
apply it again.

`_allowed` also refuses an `add_wait`, and a `drop_wait` with such an added ref, when the campaign
state holds a removal record for the pair that the facts did not have, so a removal made during a
pass is not overwritten.

## Alternatives considered

- **Count every `by: ordering` wait as needed, in all modes** — with ordering off nothing would ever
  remove a stale one.
- **Lock the conductor's removal** — a lock ignores new facts, and the idea asks that a new shared
  file may bring the wait back.
- **Compare the `basis` hash of SPEC-0809** — it changes with any edit of a spec's text, so the wait
  would return without a new shared file.
- **Let a person's removal lapse on new facts too** — it would weaken SPEC-0669's lock.
- **The lateness check computes the reason itself** — it would read every diff a second time and
  could again disagree with ordering.

## Acceptance criteria

- [x] With ordering in mode `auto` or `suggest`, the lateness check reports no `unneeded_wait` for a
      wait with `by: ordering`. In mode `off` it reports it as before, and an unlocked wait by the
      conductor or another agent without a dependency is still reported in every mode.
- [x] In `auto` and in `suggest` mode, a wait by `ordering` whose two campaigns are apart is removed
      by the next ordering tick, also on a hand-placed campaign; the change is in the decision log
      and `nw queue order` can undo it.
- [x] A wait by `ordering` is kept while the two share a file, one names a file the other adds, its
      text names a part of the other, the scout says it needs it, or a footprint is unknown.
- [x] After the conductor removes a shared-file wait, later ticks do not add it again, in either
      direction, while the pair files do not grow, also when the set shrinks or the spec text
      changes. A `drop_wait` does not add it back either.
- [x] After such a removal, a new file in common brings the wait back. In `auto` mode it is applied
      again under the shared-file, named-file and `incomplete_prereq` rules, unless the result is
      never automatic (a parked other).
- [x] A wait a person removed is not added again, also after a new shared file.
- [x] A removal made between the facts and the write of an automatic pass is not overwritten.
- [x] An order record without `removed` loads, and its existing removal records get a baseline at the
      first computation.
- [x] Running ordering and the lateness check in turn over the same campaigns for several rounds
      produces one `add_wait`, no `unneeded_wait` and no further wait edit.

## Test plan

- **Automated tests:**
  - New `tests/test_order_wait_loop_integration.py`, with `pytestmark = pytest.mark.integration`:
    real campaign states, the ordering tick and the lateness check on the same campaigns, several
    rounds in turn. It asserts one added wait, no `unneeded_wait` and no further edit; then a
    `--by conductor` removal that stays removed; then a new shared file that brings the wait back;
    then files that move apart, after which ordering removes it with no conductor action.
  - `tests/test_order_auto.py`: lapsed removal in `auto` and `suggest`, hand-placed target, undo,
    each keep condition, the removal baseline (subset, growth, reverse direction, person's removal,
    record without `removed`, removal during a pass). It includes: in `auto` mode, a named-file wait
    that the conductor removed is applied again after a new file in common, and so is an
    `incomplete_prereq` wait; a `drop_wait` whose `add` list holds a removed pair gives no result
    while the pair files have not grown.
  - `tests/test_order_late.py`: `by: ordering` in each mode, and another agent's wait unchanged.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** N/A — the integration test runs both rules together.
- **Regression guard:** `tests/test_order_drop_wait.py`,
  `tests/test_order_drop_wait_integration.py` and `tests/test_order_suggestions.py` pass; the
  project's gates pass.

### Test record (2026-12-28)

Run: `uv run pytest -q` on `tests/test_order_auto.py`, `tests/test_order_late.py`,
`tests/test_order_wait_loop_integration.py`, `tests/test_order_drop_wait.py`,
`tests/test_order_drop_wait_integration.py`, `tests/test_order_suggestions.py`,
`tests/test_order_suggestions_integration.py`, `tests/test_order_scout.py`,
`tests/test_order_actions.py` and `tests/test_order_priority.py`: 487 passed.
`python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0. The affected tests
were left to gating.

- AC1: `tests/test_order_late.py::test_orderings_own_wait_is_needed_while_ordering_is_on`
- AC2: `tests/test_order_auto.py::test_a_lapsed_own_wait_is_removed_logged_and_can_be_undone`,
  `::test_a_tick_removes_a_lapsed_wait_a_cli_refresh_has_seen`,
  `::test_suggest_mode_applies_only_the_lapsed_results`,
  `::test_a_tick_keeps_a_wait_that_is_not_orderings_to_remove`
- AC3: `tests/test_order_auto.py::test_an_own_wait_is_kept`,
  `::test_a_wait_between_two_that_are_apart_has_lapsed`
- AC4: `tests/test_order_auto.py::test_a_removed_wait_stays_removed_until_the_two_share_a_new_file`,
  `::test_the_baseline_holds_named_files_in_both_directions`,
  `::test_a_drop_does_not_add_a_removed_wait_back_until_the_two_share_a_new_file`
- AC5: `tests/test_order_auto.py::test_auto_applies_a_removed_wait_again_after_a_new_file_in_common`,
  `::test_a_parked_other_is_never_applied_automatically_after_new_files`
- AC6: `tests/test_order_auto.py::test_a_wait_a_person_removed_stays_removed_also_after_a_new_file`
- AC7: `tests/test_order_auto.py::test_a_removal_made_during_the_pass_is_not_overwritten`,
  `::test_a_lapsed_result_removes_only_a_wait_that_is_still_orderings`
- AC8: `tests/test_order_auto.py::test_an_old_record_gets_baselines_and_keeps_them_while_ordering_is_off`
- AC9: `tests/test_order_wait_loop_integration.py::test_ordering_and_the_lateness_check_agree`
  (with `::test_the_same_check_reports_a_conductors_wait` as the control)

### As shipped

- `keeps_wait` is in `ordering_facts.py`, beside `mode_for`, not in `ordering.py`: that module
  reads no config (`test_ordering_does_no_io`). The `after`-entry half of the test is
  `ordering.own_wait`. `AUTO_BY` is defined in `ordering.py` as designed.
- A lapsed wait is removed at the next tick that recomputes: the change key moved, or no pass is
  complete for it. A change of diffs, spec text or footprints alone does not move the key; the
  removal follows at the next change that does.
- An order record without `removed` is computed anew at the first tick, although its key has not
  moved.
- The automatic pass also skips a lapsed result when the wait is no longer ordering's own (another
  actor replaced or removed it after the facts were read).
- When every project's mode is `off` the facts hold no campaigns, so the `removed` map is kept as
  it is.
- As the Design says, `_made_before` still applies to a lapsed removal: after an undone or dismissed
  drop of a campaign's wait on a ref, ordering does not remove a later own wait on that ref.

## Rollout / migration

Takes effect when the runner runs the new code. Waits already written by `ordering` are judged by the
new rules at the first tick. Removal records that exist then get their baseline at that tick.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; `python3 tools/spec_lint.py` exits 0.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
