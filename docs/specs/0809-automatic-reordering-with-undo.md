---
id: SPEC-0809
title: Automatic reordering with undo
short_title: "Automatic reordering"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1793
parent: SPEC-0651
kind: feature
tags: [agentic, queue, scheduling, dashboard]
depends_on: [SPEC-0741, SPEC-0757, SPEC-0799, SPEC-0802]
---

## Context

nw computes queue order suggestions ([SPEC-0741](./0741-queue-order-suggestions-from-known-facts-in-the.md),
[SPEC-0749](./0749-queue-order-priority-rules-and-time-estimate.md),
[SPEC-0759](./0759-removal-of-unneeded-waits-footprint-hub-files.md), with the order scout of
[SPEC-0757](./0757-order-scout-and-removal-of-unneeded-waits.md)). A person applies or dismisses
them in the CLI ([SPEC-0751](./0751-apply-dismiss-stats-and-tick-events-for-queue.md)) or on the
home page ([SPEC-0799](./0799-show-queue-order-suggestions-on-the-dashboard.md)). The queue can also
be reordered by hand ([SPEC-0802](./0802-reorder-the-queue-by-hand-from-the-dashboard.md)).

The human asked for the automatic mode on 2026-12-27 as an option that a person turns on: off by
default, never on by itself, and an order a person set by hand is never changed. The epic asks that
every automatic change is logged with its reason, visible on the dashboard and can be undone, and
that nothing flaps.

```nw-picture
part: Queue
pictures:
  - type: order of events
    title: A change nw made and a person took back is not made again
    actors: [Person, Queue]
    steps:
      - {from: Person, to: Queue, says: "turns on automatic mode (off by default)", mark: new}
      - {at: Queue, says: "applies a suggestion no person's choice forbids", mark: new}
      - {at: Queue, says: "lists the change with Undo", mark: new}
      - {from: Person, to: Queue, says: "undoes it, or changes the value by hand", mark: new}
      - {at: Queue, says: "dismisses that suggestion", mark: new}
```

## Goals / Non-goals

**Goals**
- A project set to `auto` has its safe suggestions applied by the runner, without a click.
- Every such change is logged, listed on the home page and in the CLI, and can be undone.
- What a person set, changed, removed or ordered by hand stays as they left it.

**Non-goals**
- A switch for the mode on the dashboard. The mode is set in the user config.
- New suggestion rules, or changes to what the order scout estimates.
- Changing running work.
- Undoing a move made by hand in the CLI. SPEC-0802's Undo on the home page stays as it is.

## Decision

`agentic.ordering.mode` and `agentic.project_ordering.<project>.mode` take a third value, `auto`.
The default stays `suggest`, and only the user config is read, so nothing but a person's edit turns
it on. In the runner tick, nw applies the eligible suggestions of `auto` projects as
`by: ordering`, records each change in the order record and logs it as a `reorder` decision. The
home page's suggestions panel and `nw queue order` list the changes, with Undo and
`nw queue order undo`. A change is applied at most once per suggestion, is not reversed on unchanged
facts, and a person who changes or removes what nw wrote dismisses the suggestion. An undone change
is not made again by nw, whoever undid it.

## Design

### Mode (`agentic/ordering_facts.py`, `ordering.py`, `ordering_scout.py`, `config.py`)

`MODES` becomes `("suggest", "auto", "off")`. Every place that today asks for the mode `suggest`
(gathering facts, the targets of the rules, the order scout) treats `auto` the same, through one
predicate. A value that is not one of the three still reads as `off` with a problem. The existing
key `agentic.ordering.auto` (the order scout's own setting) is unrelated and does not turn this on.
The comment on the key in `config.py` names the three values.

### Which suggestions are applied

A suggestion is eligible when all of these hold. The last four are read again from the campaign
state under the locks, just before the write.

1. Its kind is `suggestion`, its target's project is `auto`, and it is neither `never_automatic`
   nor `locked`.
2. No change record (below) has its result id, whatever that record's status.
3. No change record with status `undone` or `dismissed` made the same edit: the same campaign and
   the same added or dropped ref, or for a priority the same campaign. This holds whoever undid it
   and whatever the facts are now. Two refs are the same when they name the same waited work under
   any of its ids (idea, idea aliases, spec or campaign).
4. It does not reverse an earlier change on unchanged facts (below).
5. The target is `QUEUED`.
6. `provenance.edit_locked` allows every part of the edit: `add_wait` for each added ref (also
   under the idea aliases, as `ordering._removed` does), `remove_wait` for the dropped ref, and
   `priority` for a priority change.
7. The target holds no `place`, so it is in no order a person set by hand.
8. A priority change does not move the target, in `queue.admission_key` order, from behind to ahead
   of a `QUEUED` campaign that holds a `place`, or from ahead to behind one.

This list binds only the automatic mode. A person can still apply by name a suggestion that the
list holds back, as far as `apply` allows today: a suggestion that was undone stays `dismissed`
under its own result id, and a later one with another result id can be applied.

**Reversal on unchanged facts.** Each change record holds a `basis`, a hash of the facts that
decide that kind of edit:

- wait edits: for both campaigns of each pair, `spec_id`, `text`, `diff`, `added`, `named`,
  `scout_files` and `depends_on`, and the `needs` verdicts between them;
- priority: the ids, priorities and `for_human` of the campaigns that wait for the target, directly
  or indirectly.

An edit reverses an earlier change when it drops a wait that change added, adds a wait that change
dropped, adds the same pair the other way round, or moves a priority against the direction of that
change. Only the newest change of the same pair (or, for priority, campaign) counts. Such an edit is
eligible only when its basis, computed now over the earlier change's kind, differs from the stored
one. It stays listed as a suggestion for a person either way.

### Change records (`agentic/ordering_store.py`)

`ordering.json` gets a list `changes`; a record without it reads as empty.

```json
{"id": "<result id>", "campaign": "<id>", "other": "<ref or null>", "project": "…",
 "edit": "add_wait", "reason": "…", "at": "<ts>", "from": null, "to": null, "added": ["<ref>"],
 "basis": "<sha256>", "status": "made", "by": null}
```

`from` and `to` are the priorities of a priority change. `added` holds only the refs that the edit
newly added. `status` is `pending`, `made`, `undone`, `dismissed` or `replaced`. Records are never
removed.

**Writing.** The record is saved as `pending` before the campaign is edited and set to `made`
after; a failed edit removes it. A refresh finds a `pending` record and makes it `made` when the
campaign holds what it says, else removes it. The edit goes through the existing `_apply_one` with
`named=False`, `by="ordering"` and `for_human=False`, so the wait or priority is written with
`by: ordering`, which `provenance.locked` does not lock. The suggestion's entry becomes `applied`
with `by: ordering`.

**Reconciling.** Every refresh, before it computes, compares each `made` record of a campaign that
is not terminal with the campaign's state:

| Edit | Still as written | Dismissed by a person |
|---|---|---|
| `add_wait` | the ref is in `after` with `by: ordering` | the entry or its removal record is `locked` |
| `drop_wait` | the dropped ref is absent and each `added` ref has `by: ordering` | the dropped ref is back as a locked entry, or an `added` ref has a locked removal record or entry |
| `prioritize` | `priority` is `to` and `priority_set.by` is `ordering` | `priority_set` is `locked` |

When a person's change is found (locked, by `provenance.locked`), the record and the suggestion's
entry become `dismissed` with that person's `by`, so the suggestion is left out from then on. A
value that is no longer as written for another reason makes the record `replaced`.

### The tick

`ordering_store.on_tick` runs the automatic pass inside the same lock as its refresh. The pass takes
the first eligible suggestion, applies it, computes again from fresh facts, and repeats, at most 10
changes per pass. The record stores `auto_key`, the change key of the last complete pass. While any
project is `auto`, the tick skips only when both `key` and `auto_key` equal the current key, so a
refresh made by the CLI or the dashboard does not swallow the pass. A capped pass leaves `auto_key`
unset. Only the tick makes automatic changes: `list`, `apply`, `dismiss` and the dashboard never
do. The pass runs where the refresh runs today, before admission, so an added wait holds in the
same tick. A failure is journaled as `ordering_failed` and costs the tick nothing.

### Decision log (`agentic/decisions.py`)

`KINDS` gets `reorder`. Each automatic change writes one record: `by: queue`, kind `reorder`, rule
`ordering.apply`, the campaign, the suggestion's reason and, as `action`, the edit. Each undo writes
one with rule `ordering.undo` and the actor. `by: human` is accepted for rules that start with
`ordering.`, as it is for `park_judge.`. The record is written with no item lock held; a failure is
journaled and does not undo the change.

### Undo (`ordering_store.undo`, `agentic/cli_ordering.py`)

**`nw queue order undo [ID...] [--all] [--project P] [--by A] [--why T] [--for-human] [--json]`**.
With no id it undoes the newest listed change; `--all` undoes every listed one, newest first. A
change is *listed* when it is `made` and its campaign is `QUEUED` or `PARKED`. The actor is `--by`,
else `$NW_MAILBOX_ADDR`, else `human`.

| Edit | Undo writes, as the actor |
|---|---|
| `add_wait` | removes the added ref (`plan_after`), which leaves a removal record |
| `drop_wait` | adds the dropped ref back and removes the `added` refs, in one edit |
| `prioritize` | sets the priority back to `from` (`plan_prioritize`) |

An undone change sets its record to `undone` and the suggestion's entry to `dismissed`. A change
that reconciling finds no longer as written, an unknown id and a campaign that already started are
refused with the reason (exit 1), and the other ids are still undone. A person's undo records the
value as theirs, so it is locked against nw. An agent's undo (for example `conductor` without
`--for-human`) leaves an unlocked value; the `undone` record still keeps the automatic mode from
making that edit again (check 3).

`nw queue order` (and `list`) prints the listed changes under `changed by nw` with their ids, and
its JSON gets a `changes` list.

### Dashboard (`snapshot.py`, `suggestion_actions.py`, `server.py`, `static/`)

- The `ordering` snapshot section gets `changes`: the listed changes, newest first, each with `id`,
  `project`, `edit`, `reason`, `at`, `from`, `to`, and `target` and `other` as a suggestion has
  them. It is still read from the record without computing or writing.
- The existing trigger in the Queued head reads `N suggestions`, `N suggestions · M changed by nw`,
  or `M changed by nw`. With neither, there is no trigger, as now.
- In the existing panel's list, one row per change follows the suggestion cards: the target, the
  line `nw: now waits for <ref>`, `nw: no longer waits for <ref>` or
  `nw: priority <from> → <to>`, the reason, and one button `Undo`. "None left." shows only when
  there are no suggestions and no changes. These are lines and texts inside approved areas, so the
  page's layout does not change.
- `POST /api/order/<id>/plan|apply` takes a third form, `undo`, with the same token, CSRF, audit,
  refusal and cache rules as the two others. `apply` calls `ordering_store.undo(cfg, [id],
  by="human")` and sends the conductor the `info` mail an applied suggestion sends.

### Map changes

None.

## Alternatives considered

- **A separate `auto` flag beside `mode`** — two settings could disagree; the idea names a mode.
- **A list of changes in its own panel or page** — moves the approved layout for a few rows.
- **Undo by restoring the old state as if nothing had happened** — the value would be unlocked, and
  nw could make the same change again once a fact moved.
- **Applying from the CLI and dashboard refreshes too** — reading the queue would edit it.

## Acceptance criteria

- [x] With no ordering setting, or `suggest` or `off`, a tick edits no campaign and writes no change
      record; `auto` set for one project changes only that project's targets; a `mode` set in
      `.nw/project.yaml` turns nothing on.
- [x] With `auto`, a tick applies an `add_wait`, a `drop_wait` and a `prioritize` suggestion; each
      value written carries `by: ordering`, and the added wait holds in that tick's admission.
- [x] Each automatic change has one change record and one `reorder` decision with its reason.
- [x] A suggestion that is `never_automatic`, `locked`, forbidden by `edit_locked` (also after the
      facts were read), or whose target holds a hand `place` is not applied.
- [x] A priority change that would move the target past a campaign with a hand `place` is not
      applied, and every `place` is unchanged after a pass.
- [x] After a person removes an automatically added wait by hand, later ticks do not add it again,
      also when the footprints change, and the suggestion's entry is `dismissed`.
- [x] After a person changes an automatically set priority, or restores an automatically dropped
      wait, nw leaves the value and the entry is `dismissed`.
- [x] With unchanged basis facts no tick reverses an earlier change (drop of an added wait, add of a
      dropped one, the pair swapped, a priority moved back); with changed facts it may.
- [x] A result id is applied automatically at most once, and a refresh by the CLI before the tick
      does not stop the tick from applying.
- [x] `nw queue order undo` restores each of the three edits, takes the newest change without ids,
      every listed one with `--all`, refuses a started campaign, and no later tick redoes it, also when
  an agent ran the undo and when the shared files changed.
- [x] `nw queue order` lists the changes; the home page panel shows them with Undo, and Undo there
      undoes the change and records it as set by a person.
- [x] Replaying `tests/fixtures/order_20261225.json` with `auto` ends in the two pairs that applying
      its suggestions by hand gives.

## Test plan

- **Automated tests:**
  - New `tests/test_order_auto.py`, with the one module-level marker
    `pytestmark = pytest.mark.fast`, on a temporary queue: the mode per project and the project file
    ignored; each edit kind applied with provenance, change record and decision; every ineligible
    case of *Which suggestions are applied*; a test that removes an auto-added wait by hand, ticks
    again (also with changed footprints) and finds nothing re-added; the changed priority and the
    restored wait; an undo by `conductor` without `--for-human` of each edit kind, followed by ticks
    with changed shared files (so the result id differs), with nothing redone, and the same edit
    named under another id of the waited work; the reversal cases with unchanged and changed facts;
    the cap of 10 and
    `auto_key`; a `pending` record after an interrupted write; a record without `changes`; `undo`
    and the listing in the CLI; the 2026-12-25 replay.
  - `tests/test_dashboard_suggestion_actions.py`: both routes for the form `undo` (the edit and its
    provenance, token, a gone or started change, audit line, mail).
  - `tests/test_dashboard_snapshot.py`: the `changes` list and its filter.
  - `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`): the trigger texts,
    the change rows and the two posts of Undo.
  - `tests/test_dashboard_layout.py`: the open panel with suggestions and changes stays inside the
    window.
- **Manual verification:** none; the named tests cover the criteria.
- **Regression guard:** `tests/test_order_suggestions.py`,
  `tests/test_order_suggestions_integration.py`, `tests/test_order_actions.py`,
  `tests/test_order_drop_wait.py`, `tests/test_order_priority.py`, `tests/test_order_scout.py`,
  `tests/test_queue_hand_order.py` and `tests/test_dashboard_assets.py` pass;
  `python3 tools/spec_lint.py` exits 0; `python3 tools/test_tiers.py --check` exits 0.

### Test record (2026-12-27)

Run here, all passing: `uv run pytest -q -n 4` over `tests/test_order_auto.py` (new),
`tests/test_dashboard_suggestion_actions.py`, `tests/test_dashboard_snapshot.py`,
`tests/test_dashboard_page_logic.py`, `tests/test_order_suggestions.py`,
`tests/test_order_suggestions_integration.py`, `tests/test_order_actions.py`,
`tests/test_order_drop_wait.py`, `tests/test_order_priority.py`, `tests/test_order_scout.py`,
`tests/test_queue_hand_order.py` and `tests/test_dashboard_assets.py`;
`python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0. On a worker box
(`nw gate test`): `tests/test_dashboard_layout.py -k suggestions_panel`. The affected tests were
left to gating.

After the first gate run, `tests/test_order_provenance.py` (the priority basis read `for_human`
outside `provenance`) and `tests/test_order_auto.py` pass here, and
`tests/test_dashboard_page_logic.py` passes on a worker box.

Changed in existing tests, each because this spec changes the behavior they stated:
`test_setting_layers` used `auto` as the example of an unknown mode (now `always`) and its empty
JSON gains `changes`; `test_bad_requests_and_routes` used `undo` as an unknown form (now `redo`);
`test_ordering_is_empty_without_a_record` expects `changes`; two tests over every form now build a
change for `undo`.

- AC1: `tests/test_order_auto.py::test_without_auto_a_tick_edits_nothing`,
  `::test_auto_for_one_project_alone_turns_it_on`, `::test_only_the_auto_projects_targets_change`
- AC2: `::test_each_edit_is_applied_recorded_and_decided`,
  `::test_the_added_wait_holds_in_the_same_ticks_admission`
- AC3: `::test_each_edit_is_applied_recorded_and_decided`,
  `::test_an_interrupted_write_is_settled`
- AC4: `::test_an_ineligible_suggestion_is_not_applied`,
  `::test_a_locked_wait_is_not_dropped_though_the_facts_did_not_say`,
  `::test_a_wait_a_person_removed_is_not_added_also_under_another_id`
- AC5: `::test_a_priority_change_passes_no_placed_campaign`,
  `::test_a_priority_change_beside_a_placed_campaign_it_does_not_pass`
- AC6: `::test_a_removed_added_wait_is_not_added_again_also_with_changed_files`
- AC7: `::test_a_persons_priority_or_restored_wait_stays`
- AC8: `::test_a_wait_is_reversed_only_on_changed_facts`,
  `::test_a_priority_is_moved_back_only_on_changed_facts`,
  `::test_only_the_newest_change_of_a_pair_counts`,
  `::test_a_ticks_own_basis_holds_back_the_reversal_until_the_facts_change`
- AC9: `::test_a_result_id_is_applied_at_most_once`,
  `::test_only_the_tick_applies_and_a_cli_refresh_does_not_swallow_the_pass`,
  `::test_a_pass_makes_ten_changes_and_the_next_tick_continues`
- AC10: `::test_an_agents_undo_restores_and_is_never_redone`,
  `::test_undo_without_ids_takes_only_the_newest_change`,
  `::test_undoing_a_drop_restores_the_wait_and_removes_what_it_added`,
  `::test_undo_refuses_without_writing`,
  `::test_an_undone_or_dismissed_edit_is_not_made_again_under_any_id`
- AC11: `::test_a_persons_undo_is_locked_and_the_listing_shows_the_change`,
  `tests/js/page_logic.test.js` (the `SPEC-0809` tests),
  `tests/test_dashboard_suggestion_actions.py::test_undo_takes_the_change_back_as_human`
- AC12: `tests/test_order_auto.py::test_the_2026_12_25_replay_ends_as_applying_by_hand`

### As shipped (2026-12-27)

Built to the Design, in `ordering_store.py` (no new module; the map already owns it). Points the
Design did not settle:

- A move by hand gives every queued campaign a `place`, not only the moved one (check 7). After one
  move the automatic mode changes none of the campaigns then queued, waits included, until the move
  is undone or they leave the queue. Their suggestions stay listed. Later campaigns are eligible.
- The change key also holds each campaign's `place`, so a move or its undo runs the pass again.
- The three priority rules only raise a priority, so no current suggestion moves one back. The
  reversal check for it is built and tested on a stated suggestion.
- `nw queue order undo` refuses, before writing, an actor the decision log would not accept
  (only `human`, `conductor`, `queue` and `steward:<P>` pass).
- A snapshot change also carries `added`, and a dropped-wait row reads
  `nw: no longer waits for <ref>; now waits for <added>` when waits were added.
- A `pending` record found written gets its `reorder` decision at that refresh. A result that
  fails to apply is journaled as `ordering_failed` and the pass goes on with the next one.

## Clock Log

## Rollout / migration

Nothing changes until a person writes `mode: auto`. An existing `ordering.json` reads as having no
changes. To stop, set the mode back to `suggest`; changes already made stay listed and can still be
undone.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass and the project's gates pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
