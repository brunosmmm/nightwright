---
id: SPEC-0886
title: "Automatic ordering does not leave slots empty for shared files alone"
short_title: "No empty slots for shared files"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
kind: feature
source_idea: IDEA-2231
parent: SPEC-0651
tags: [agentic, queue, scheduling]
---

## Context

Measured 2026-12-29 over 72 hours of Meta-Tools (IDEA-2231): waits added by automatic ordering cost
74 item-hours, 22.5 of them while fewer than 3 items were working, and for about 5 clock hours slots
were empty with an ordering wait in force. Most of the 41 shared-file waits rest on one file. At
03:21 one item worked on 4 slots: IDEA-2182, 2209, 2023 and 2027 waited behind IDEA-2154, which
could not start itself (it needs IDEA-2153).

`ordering._add_wait` (`src/nightwright/agentic/ordering.py:352`) makes the later of two queued items
wait for the earlier one in slot order, whether or not the earlier one can start. Every shared file
counts the same, however rarely it conflicts. `nw queue order stats` counts suggestions by rule and
status only, so nobody sees what the waits cost.

```nw-picture
part: Queue
pictures:
  - type: design change
    title: With a slot empty, past conflicts decide if shared files wait
    inside: Queue
    parts:
      - {name: Command line and terminal app, mark: changed, says: Prints what ordering waits cost, file: cli_ordering.py}
      - {name: Order record, mark: changed, says: Measures waited and empty-slot time, file: ordering_store.py}
      - {name: Fact gathering, mark: changed, says: Adds past conflicts to the facts, file: ordering_facts.py}
      - {name: Order rules, mark: changed, says: Skips waits on held items and cheap shared files, file: ordering.py}
      - {name: Past conflicts, mark: new, says: Counts how often a shared file conflicted, file: ordering_history.py}
      - {name: History}
      - {name: Your repositories}
    links:
      - [Command line and terminal app, Order record, asks for stats]
      - [Order record, Fact gathering, gathers]
      - [Order record, Order rules, computes]
      - [Fact gathering, Past conflicts, reads]
      - [Order record, Past conflicts, reads for stats]
      - [Past conflicts, History, reads]
      - [Past conflicts, Your repositories, reads git log]
```

## Goals / Non-goals

**Goals**
- No item waits, for shared files only, on an item that is itself waiting.
- With an empty slot, a shared-file wait that past campaigns show to be rarely and cheaply needed
  is not made, and one already made by ordering is removed.
- `nw queue order stats` shows what ordering waits cost and what they bought.

**Non-goals**
- Waits a person, steward, conductor or agent set. They are left alone.
- Waits with another reason: `depends_on`, a `needs` verdict, a file one names and the other adds,
  split-off parts.
- Priority rules, and the hub-file rule of SPEC-0759 (a file in more than 3 live campaigns is
  already ignored).
- A dashboard view of the new numbers. Time before this is built is not measured afterwards.

## Decision

1. Ordering never makes an item wait, for shared files only, on a held item, and removes its own
   such waits. The item that can start therefore goes first.
2. While a slot is empty, ordering weighs a shared-only pair against the project's past campaigns.
   Where the shared files conflicted rarely and repairs were cheap, both run.
3. The runner measures ordering waits as they happen, and `nw queue order stats` prints waited
   hours, empty-slot hours and conflicts avoided.

## Design

### Terms (`agentic/ordering.py`)

- **Own wait:** an `after` entry with `by: ordering` that is not locked (`own_wait`). Only these
  are ever removed here.
- **Shared-only pair** (x waits for y): the footprints share a file and no other rule gives a
  reason: x names no file y adds, `needs[x][y]` is not `yes`, x names no part of y, y is not in x's
  `depends_on`, and `_incomplete_prereq` does not ask for it.
- **Held:** y is `PARKED`; or `QUEUED` with a non-empty wait set; or `WAITING`, not able to take a
  slot now (`slot_item` false) and not resuming into `GATING`.
- **Open slot for x:** `facts["free_slots"]` is at least the number of campaigns in the set
  "`slot_item` campaigns plus x". Without the schedule facts there is no open slot.

### Held items

`compute` yields no shared-only `add_wait` on a held y. "Held" is judged against the graph of kept
edges (`kept`), so a wait added earlier in the same computation makes its holder held: with y, x and
w queued on one file, x and w both wait for y, and w does not wait for x. A `PARKED` y keeps today's
notice, which adds no wait.

A held y that becomes free is handled by the existing rule in the next computation: whichever of the
two is later in slot order waits, or, if one is already running, the other waits for it. No reverse
wait (held item after startable item) is written ahead of time: admission already starts the free
one first, and the wait appears once it runs.

### Past conflicts (`agentic/ordering_history.py`, new)

For each `MERGED` campaign of a project, read once and cached in
`<data>/agentic/ordering_history.json` (a derived cache; a damaged one is rebuilt):

- **files:** the paths changed by its non-merge commits on the base whose subject starts with
  `nw(<campaign id>)`, without generated files. One `git log` per repo and refresh.
- **start** and **merged:** its first transition to `IMPLEMENTING` and its transition to `MERGED`.
- **conflicts:** `(ts, files)` of `rebase_resolved` events, of `finding` events with gate `rebase`
  whose title reports a conflict (`rebase conflict; resolver dispatched`; not, for example,
  regenerated files), and of the conflicts of every `rebase_conflict` park, with or without a
  resolver run. The `park` ledger event does not carry the list today: it gets a `conflicts` list
  for such a park, and for older events the files are read from the `conflicts:` list in `detail`.
- **repairs:** `(ts, seconds)` of `conflict_resolver` run ends, and of the time spent parked on
  `rebase_conflict`.

A **sample** for file F is an ordered pair (A, B) of campaigns merged in the last 60 days where A
merged while B was in flight and F is the only file both changed. It **conflicted** when B has a
conflict listing F at or after A's merge. Its repair time is B's repair time from that merge on.
Per file: `samples`, `conflicts`, `repair_s` (median over the conflicted samples). Per project:
`typical_s`, the median of `merged - start`, standing for what a wait costs. A campaign with no
such commit or no `start` is skipped. `ordering_facts.gather` puts this in `facts["history"]`;
a failure to read it leaves it empty and is added to `problems`.

### Weighing

A shared-only pair is **cheap** when every shared file has at least 10 samples and a conflict rate
of at most 0.2, and the sum over the shared files of `rate × repair_s` is below `typical_s`. One
file without enough history makes the pair not cheap. The three numbers are module constants,
chosen as a cautious start and to be tuned from the stats below.

While x has an open slot and the pair is cheap:

- `_add_wait` yields a notice instead of a wait, for example
  `x and y run together: runner.py conflicted 1 of 14 times`;
- an own wait of x on y is removed.

A full queue changes only that an existing or new wait is not weighed: with no open slot an existing
own wait stays and a new one is added as today, since neither keeps a slot empty. When a slot opens,
the own wait is weighed.

A wait removed as cheap is added again only when the pair is no longer cheap; full slots alone do
not add it again. `ordering_facts.gather` puts the pairs of the `why: "cheap"` change records (below)
in `facts["released"]`, and `_add_wait` yields the notice, with or without an open slot, for such a
pair (in either direction) while it is cheap.

### Removing and adding again

A held or cheap own wait is removed by a `drop_wait` result marked `own_lapsed`, like
`_lapsed` (SPEC-0837), so it is applied in `suggest` and `auto` mode. It applies to `QUEUED`
targets. An `after` entry that stands for several nodes is removed only when x's pair with every
one of them is shared-only and its node is held, or cheap with an open slot.

The dropped node is never counted as needed. For every other node x loses through the removal:

- If some rule gives x a reason other than shared files to wait for it (those listed under
  *Shared-only pair*), the same edit adds a wait on it, held or not. If that wait cannot be added
  (it would close a cycle, a person removed it, or it is a follow-up), the old wait stays.
- If x only shares files with it, a wait is added unless the node is held or the pair is cheap with
  an open slot.
- A node that shares no file with x, and that no such rule names, is not added, also when its
  footprint or `needs` verdict is unknown.

`_drop_wait`'s own test (`_free`) is not used here, since a held or cheap pair shares files by
definition. The wait also stays when another campaign would lose, through this removal, a node it
needs for a reason other than shared files.

The change record gets `why: "held"` or `why: "cheap"`. Such a record does not count in the
reversal check (check 4 of SPEC-0809): the rules above never re-add the wait while its ground
(the node held, or the pair cheap) holds.
When ordering adds that wait again, the result id includes the time of the removal, so check 2
does not block it. An undone or dismissed edit stays blocked (check 3).

### Measuring (`agentic/ordering_store.py`)

`on_tick` measures before its "nothing changed" return, under the same non-blocking lock.
`ordering.json` gets `measure`; a record without it reads as empty. It holds the last tick time,
totals per project and day, and what accounting needs, stored by each refresh from its gathered
facts: the own waits in force on `QUEUED` campaigns (`campaign`, `ref`, `project`, shared files,
rate) with `only_own` (no other wait holds the campaign) and `shared_only`, the number of
`slot_item` campaigns, and `free_slots`.

A tick with nothing changed adds time from these stored values and does not call `gather`. So that
they stay true, `change_key` also hashes the slot limit (`Q.slots_for`) and, per live campaign,
`Q.needs_claude`: a changed slot setting or a slot freed without a state change causes a refresh
(and a new weighing). A usage limit is not stored: every tick reads it (`waits.load_periods`,
`waits.holding_period`), and nothing is added while it holds, since the queue then admits nothing.

Each tick adds the time since the last one, at most 300 seconds:

- `waited_s`: once per campaign with an own wait and `only_own`;
- `empty_s`: the same, while a slot is empty (`free_slots` above the number of `slot_item`
  campaigns); counted campaigns are at most the empty slots;
- `empty_clock_s`: once per tick with a non-zero `empty_s`.

When an own `shared_only` wait ends because the waited campaign merged, `avoided` grows by the highest conflict rate of its
files, and `unrated` by 1 instead when no file has 10 samples.

Each pair let run together because it is cheap is recorded once under `measure.together`, with its
files. A measurement failure is journaled and costs the tick nothing.

### Stats (`agentic/ordering_store.py`, `agentic/cli_ordering.py`)

`nw queue order stats [--project P] [--days N] [--json]` (default 7 days) keeps today's lines and
adds `waited_h`, `empty_slot_h`, `empty_clock_h`, `conflicts_avoided` (expected, from past rates),
`unrated_waits`, `run_together`, and of those pairs `together_conflicted` and `repair_h`, read from
the history cache. `--json` puts them under `measured`. With no data they are 0.

## Alternatives considered

- **Also writing the reverse wait** (the held item after the startable one): a held item would
  collect a wait for each new startable item and could starve.
- **Never waiting on a named list of files** (`runner.py`, `app.css`, `config.py`): goes stale and
  ignores what actually conflicted.
- **Skipping cheap waits also with no empty slot:** changes nothing about slot use and goes beyond
  the idea.

## Acceptance criteria

- [x] Of two queued items sharing files where the earlier one in slot order has an unmet wait, the
      later one gets no wait on it and can be admitted.
- [x] No shared-only wait is added on a held item (queued with a wait, parked, or waiting), also
      when it became held earlier in the same computation.
- [x] An own shared-only wait on a held item is removed by the tick in `suggest` and `auto` mode,
      and the replayed case of four items behind a blocked one leaves a startable item with no wait.
- [x] After a held removal ordering adds the wait again once the node is no longer held, and after
      a cheap removal only once the pair is no longer cheap.
- [x] Filling and freeing a slot twice gives one cheap removal and no re-add.
- [x] A removal adds a wait on every released node x needs for a reason other than shared files,
      held or not, and leaves the old wait when that cannot be added.
- [x] A wait set by a person, steward, conductor or agent, and a wait with another reason, is
      unchanged by both rules.
- [x] A removal or addition that was undone or dismissed is not made again.
- [x] The history counts samples, conflicts and repair time as defined, from a temporary repo and
      ledgers, including a conflict with no resolver run.
- [x] With an open slot a cheap pair gets a notice and no wait, and its own wait is removed; with
      no open slot (for a pair never removed as cheap), too few samples, a rate above 0.2 or too costly
  repairs, the wait stands.
- [x] `nw queue order stats` prints the waited, empty-slot and empty-clock hours, the expected
      conflicts avoided and the run-together counts, per project and `--days`, also as JSON.
- [x] A tick with nothing changed adds measured time without calling `gather`, and adds none under
      a usage limit.
- [x] A failure in history or measurement leaves ordering and the tick working.

## Test plan

- **Automated tests**, each new file with `pytestmark = pytest.mark.fast`:
  - `tests/test_order_held.py`: held states, same-computation chains, removal in both modes,
    re-adding, undone and locked waits, other reasons, the 03:21 case (four items behind one
    that needs an unbuilt item), a held node that x needs (its wait is added in the same edit, or
    the old wait stays when it cannot be), and a slot filled and freed twice after a cheap removal
    (one removal, no re-add).
  - `tests/test_order_history.py`: history from a temporary repo and ledgers, the cache, the
    60-day window, a conflict parked and resolved by hand (with and without the event's `conflicts`
    list), the cheap rule at each limit, open slot and full slots.
  - `tests/test_order_measure.py`: tick accounting with a fake clock, an unchanged tick that does
    not call `gather`, a changed slot setting, the 300-second cap, a usage limit, avoided and unrated counts, `stats` text and JSON, damaged cache.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Regression guard:** `tests/test_order_suggestions.py`, `tests/test_order_auto.py`,
  `tests/test_order_drop_wait.py`, `tests/test_order_drop_wait_integration.py`,
  `tests/test_order_wait_loop_integration.py` and `tests/test_order_priority.py` pass. A test there
  that expects a shared-file wait on a held item is updated to the new rule.
- **Manual verification:** none; the tests drive the tick and the command.

### Test record (2026-12-29)

Run: the three new files, `tests/test_order_suggestions.py`, `tests/test_order_auto.py`,
`tests/test_order_drop_wait.py`, `tests/test_order_drop_wait_integration.py`,
`tests/test_order_wait_loop_integration.py`, `tests/test_order_priority.py` and
`tests/test_agentic_resolver.py` (516 passed); `python3 tools/test_tiers.py --check` and
`python3 tools/spec_lint.py` exit 0. No test in the regression guard needed an update. The
affected tests were left to gating.

- AC1: `tests/test_order_held.py::test_no_wait_on_a_queued_item_that_waits`
- AC2: `tests/test_order_held.py::test_held_states`,
  `::test_a_wait_added_in_this_computation_makes_its_holder_held`,
  `::test_the_older_drop_rule_adds_no_shared_only_wait_on_held_work`
- AC3: `tests/test_order_held.py::test_the_tick_removes_the_own_wait_on_held_work`,
  `::test_four_items_behind_a_blocked_one_leave_one_startable`
- AC4: `tests/test_order_held.py::test_the_tick_removes_the_own_wait_on_held_work`,
  `::test_the_tick_removes_a_cheap_wait_once_and_adds_it_back_when_costly`
- AC5: `tests/test_order_held.py::test_a_cheap_removal_is_not_undone_by_full_slots`
- AC6: `tests/test_order_held.py::test_a_released_node_x_needs_gets_the_wait_held_or_not`,
  `::test_the_old_wait_stays_when_the_needed_wait_cannot_be_added`
- AC7: `tests/test_order_held.py::test_another_actors_wait_stays`,
  `::test_a_wait_with_another_reason_stays`
- AC8: `tests/test_order_held.py::test_an_undone_held_removal_is_not_made_again`,
  `::test_a_dismissed_removal_or_notice_is_not_made_again`; an undone addition:
  `tests/test_order_auto.py::test_a_removed_added_wait_is_not_added_again_also_with_changed_files`
- AC9: `tests/test_order_history.py::test_conflicts_and_repairs_are_read_from_a_ledger`,
  `::test_samples_conflicts_and_repair_time`,
  `::test_the_history_reads_commits_once_and_rebuilds_a_damaged_cache`
- AC10: `tests/test_order_history.py::test_the_cheap_rule_at_each_limit`,
  `tests/test_order_held.py::test_an_own_wait_stays_with_full_slots_or_no_history`
- AC11: `tests/test_order_measure.py::test_stats_per_project_and_days`
- AC12: `tests/test_order_measure.py::test_an_unchanged_tick_measures_without_gathering`,
  `::test_nothing_is_added_under_a_usage_limit`
- AC13: `tests/test_order_history.py::test_a_failing_git_log_is_a_problem_and_ordering_still_computes`,
  `tests/test_order_measure.py::test_a_failure_in_measurement_is_journaled_and_the_tick_still_refreshes`

After the first gate run: `tests/test_system_map.py::test_the_repositorys_own_list_of_records`
pins the stored records, so it now lists the new `Past conflicts` record; the whole file passed
(173 passed). The affected tests were again left to gating.

After review: `tests/test_order_held.py`, `tests/test_order_history.py`,
`tests/test_order_measure.py` and the six other ordering files of the run above passed
(405 passed); the affected tests were left to gating. Two assertions changed with the behavior:
`test_a_failing_git_log_is_a_problem_and_ordering_still_computes` now expects only the failing
campaign to be left out of the history, not the whole history to be empty, and
`test_an_ended_wait_counts_what_it_avoided` expects nothing for an abandoned waiter. Added:

- AC2: `tests/test_order_held.py::test_another_waiter_brings_no_shared_only_wait_on_held_work`,
  `::test_the_old_wait_stays_when_another_waiter_needs_the_held_work`
- AC3: `tests/test_order_held.py::test_an_entry_for_two_held_nodes_is_removed_with_both_pairs`,
  `::test_an_entry_for_two_nodes_stays_while_one_of_them_is_worth_waiting_for`
- AC9: `tests/test_order_history.py::test_a_conflict_before_the_merge_or_on_another_file_does_not_count`,
  `::test_repair_time_is_the_median_of_the_conflicted_samples`,
  `::test_the_files_of_an_older_park_event`
- AC11: `tests/test_order_measure.py::test_what_holds_or_justifies_a_stored_wait`,
  `::test_only_queued_waits_are_stored`
- AC13: `tests/test_order_history.py::test_an_unreadable_campaign_leaves_the_others_read`,
  `::test_a_project_base_the_repo_lacks_falls_back_to_the_campaigns`,
  `::test_git_config_cannot_break_the_commit_search`,
  `::test_a_cache_that_cannot_be_written_is_a_problem`,
  `::test_a_history_that_fails_as_a_whole_is_empty_and_a_problem`

### As shipped (2026-12-29)

- The held and cheap checks for a new wait are in `compute`'s loop, not in `_add_wait`: a wait
  added earlier in the same computation is known only there.
- The older removal rule (`_drop_wait`) also adds no shared-only wait on a held node, or on a pair
  already let go as cheap; without this its added waits would break the second criterion. When
  another campaign needs that work for a reason other than shared files, the old wait stays.
- A campaign whose ledger or repo cannot be read is left out of the history, tried again later and
  named in `problems`; the others are still read and cached. The history is empty only when it
  cannot be read at all. A project base that a repo lacks falls back to the campaign's own base,
  then `main`.
- A wait whose waiting campaign was abandoned adds nothing to `conflicts_avoided` or
  `unrated_waits`.
- A change record of a held or cheap removal has `why`, `cheap` (the pairs let go as cheap) and
  `pairs` (every pair it removed).
- A pair under `measure.together` has its project, files and the time both were first in flight;
  a pair that never overlaps is not counted. `measure.clock` holds the empty-slot clock time over
  all projects, so two idle projects are not counted twice.
- Any computation may write the history cache, also `nw queue order list`, which writes nothing
  else. A campaign merged less than a day ago whose commits are not on the base yet is read again.
- The picture also has fact gathering reading the order record, for the pairs let go as cheap.

```nw-picture
part: Queue
pictures:
  - type: design change
    title: With a slot empty, past conflicts decide if shared files wait
    inside: Queue
    parts:
      - {name: Command line and terminal app, mark: changed, says: Prints what ordering waits cost, file: cli_ordering.py}
      - {name: Order record, mark: changed, says: Measures waited and empty-slot time, file: ordering_store.py}
      - {name: Fact gathering, mark: changed, says: Adds past conflicts to the facts, file: ordering_facts.py}
      - {name: Order rules, mark: changed, says: Skips waits on held items and cheap shared files, file: ordering.py}
      - {name: Past conflicts, mark: new, says: Counts how often a shared file conflicted, file: ordering_history.py}
      - {name: History}
      - {name: Your repositories}
    links:
      - [Command line and terminal app, Order record, asks for stats]
      - [Order record, Fact gathering, gathers]
      - [Order record, Order rules, computes]
      - [Fact gathering, Past conflicts, reads]
      - [Fact gathering, Order record, reads let-go pairs]
      - [Order record, Past conflicts, reads for stats]
      - [Past conflicts, History, reads]
      - [Past conflicts, Your repositories, reads git log]
```

## Rollout / migration

Takes effect when the runner restarts on the new code. Existing own waits are judged on the first
tick. Old `ordering.json` records read as before. The history cache is built on the first
computation.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
