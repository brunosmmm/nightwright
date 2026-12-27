---
id: SPEC-0669
title: "Record who set each wait and priority, and why"
short_title: "Who set each wait and priority"
status: done
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling]
depends_on: [SPEC-0664, SPEC-0665, SPEC-0423]
source_idea: IDEA-1631
parent: SPEC-0651
---

## Context

IDEA-1631 asks nw to detect bad queue ordering, suggest a better order and, where enabled, apply it.
On 2026-12-25 four campaigns were chained with `--after` although only some of the waits were needed.
One of the idea's limits is that an order a person set on purpose is never changed automatically.
Nothing can honour that today:

- `after` prerequisites ([SPEC-0423](./0423-idea-campaign-ordering-with-after-and-epic.md)) are
  `{ref, kind}` entries. A priority is a bare number. Neither says who set it or why.
- Removing a wait with `nw queue after --remove` leaves no record on the entry list, so a later check
  could add the same wait again.

This spec is the first part of IDEA-1631: it records that information and defines what is locked.
Detection, the model pass, the dashboard and automatic reordering are listed under Split remainders.
The scheduling epic [SPEC-0651](./0651-nw-scheduling.md) has the rule it implements. The later parts
use the measurements of SPEC-0664 and the remainders of SPEC-0665.

## Goals / Non-goals

**Goals**
- Every `after` entry and every explicitly given priority says who set it, when and why.
- A removed wait is remembered, with who removed it.
- One function answers whether an automatic change may touch a value or add a wait.

**Non-goals**
- Detecting bad ordering, suggestions, and the `nw queue order` commands (Split remainders).
- The model pass that estimates files and needs, and removing unneeded waits (Split remainders).
- Showing suggestions on the dashboard (Split remainders).
- Automatic reordering, its setting and undo (Split remainders).
- Changing what the queue starts, holds or orders. This spec only records.
- Backfilling provenance into existing campaigns.

## Decision

`after` entries and priorities carry their provenance in campaign state, removals are kept as
records, and a new pure module `agentic/provenance.py` holds the only lock rule. Anything set by a
person, on a person's behalf, or before this spec is locked.

## Design

### 1. Data

- An `after` entry gains `by`, `at`, `why` (string or null), `for_human` (bool) and `source`:
  `option` (`--after` or `nw queue after`) or `idea_after` (derived from an idea's `:AFTER:`
  property, including the order `--epic` takes from it). A ref given both ways is `idea_after`.
- `state.priority_set` is `{by, at, why, for_human}` or null. A campaign created from now on always
  has the key. It is filled only when a priority is given explicitly: `--priority` on `nw queue add`
  or `nw queue merge`, or `nw queue prioritize`. It is null for a default priority and for one the
  queue chose itself (the merge default, `--fixes-red`, the red-base fix campaigns of `redmain.py`).
  Any future dashboard action that sets a priority fills it too.
- `state.after_removed` is a list of `{ref, by, at, why, for_human}`.

`after_entries` passes the new keys through. `plan_after` matches entries by `ref`, not by whole
dict, so untouched entries keep their provenance.

### 2. Commands

- `nw queue add`, `nw queue merge`, `nw queue after` and `nw queue prioritize` take `--why TEXT` and
  `--for-human`. `--by` keeps its current default on each. `--why` applies to the waits and priority
  the command itself gives.
- To tell a given priority from the default, the commands read click's parameter source. The default
  value and its help text do not change.
- `plan_add_batch` keeps `by`, `why` and `for_human` in its params, so the re-plan in
  `apply_add_batch` writes them.
- A dashboard add (`roadmap_actions`) writes the actor it already passes as `by`.
- Split children (`_queue_split_children`, SPEC-0294) copy the parent's `priority_set` with its
  priority, or null when the parent has none. A parent without the key (created before this spec)
  gives its children no key either, so the lock of its value is inherited.

### 3. Changing and removing

- `nw queue after --remove REF` moves the entry to `after_removed` with the remover's provenance.
  Adding the ref again deletes that record.
- Adding a ref that already exists replaces its provenance when the new one is locked, and changes
  nothing otherwise. Setting a priority to the value it already has follows the same rule. So an
  agent repeating a person's order does not unlock it. A `source` of `idea_after` is kept.
- Setting a different priority replaces `priority_set`.
- The ledger `note` for an `after` edit and for a prioritize names the actor and, if given, the why.
- `nw queue backlog --json` items gain `priority_set`, `after_set` (the entries with provenance) and
  `after_removed`. No existing key changes.

### 4. The lock rule

`provenance.locked(record)` is true when `by` is `human`, when `for_human` is true, when `source` is
`idea_after`, or when the record has no `by` (written before this spec).

`provenance.priority_locked(state)`: with the `priority_set` key present, false for null and
`locked(priority_set)` otherwise. With the key absent, true when the priority is not
`PRIORITY_DEFAULT`.

`provenance.edit_locked(campaign, waited_on, edit)` covers the three changes an automatic writer can
make:

- changing a priority: locked when `priority_locked(campaign)`;
- removing a wait: locked when the entry is locked;
- adding "`campaign` waits after `waited_on`": locked when either of the two has a locked
  `after_removed` record naming the other, by campaign, idea or spec id.

### 5. Skills

The `nw-conduct` and `nw-steward` skill texts say to pass `--for-human`, and `--why` with the
human's reason, when relaying a human's ordering request.

## Alternatives considered

- **Read provenance back from the ledger notes** — text made for people, and it has no `why`.
- **Lock every order an agent set** — most chains are written by agents, so automatic reordering
  would do little.
- **Write `priority_set` on every add** — `--by` defaults to `human`, so every priority would be
  locked.

## Acceptance criteria

- [x] `nw queue add` (single and batch), `merge`, `after` and `prioritize` record `by`, `at`, `why`
      and `for_human` for the waits and priorities they are given.
- [x] An add or merge without `--priority`, and a queue-chosen priority, store `priority_set: null`
      and are not locked.
- [x] A split child carries its parent's priority provenance, including the legacy case.
- [x] An entry derived from an idea's `:AFTER:` is locked even when an agent queues it.
- [x] Editing `after` keeps the provenance of the other entries, and `--remove` writes an
      `after_removed` record that a later `--add` of the same ref deletes.
- [x] Repeating a locked wait or priority with an unlocked actor leaves it locked.
- [x] `locked`, `priority_locked` and `edit_locked` give the results of section 4, including a
      removed wait re-added in either direction and legacy state.
- [x] `nw queue backlog --json` and the ledger notes show the provenance.
- [x] Admission order and `after_met` results are unchanged, for old and new state.
- [x] No module other than `provenance.py` decides whether a value is locked.
- [x] The `nw-conduct` and `nw-steward` skills name `--for-human` and `--why`.

## Test plan

- **Automated tests:**
  - `tests/test_order_provenance.py` (new, `pytestmark = pytest.mark.fast`): the four commands with
    and without `--priority`, `--why`, `--for-human` and `--by`; batch add; a split child of a parent
    with, without and with a null `priority_set`; an `:AFTER:`-derived entry queued by an agent;
    remove and re-add; repeat by an unlocked actor; the lock rule table; backlog JSON.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** on a test data dir, queue two ideas with
  `nw queue add … --after … --why test --yes`, remove the wait, and check
  `nw queue backlog --json` shows the removal record with its actor.
- **Regression guard:** existing `after`, prioritize, split queueing and queue add tests pass
  unchanged.

### Test record (2026-12-25)

- `uv run pytest -q tests/test_order_provenance.py`: 32 passed.
- The regression guard, run with `uv run pytest -q -n 4`: `test_agentic_queue_cli`,
  `test_agentic_queue_by`, `test_agentic_queue_merge`, `test_agentic_queue`,
  `test_agentic_split_queue`, `test_idea_after`, `test_idea_ordering`, `test_idea_ordering_e2e`,
  `test_agentic_queue_visibility`, `test_agentic_lean_optin`, `test_agentic_idea_campaign`,
  `test_agentic_e2e`, `test_agentic_dashboard`, `test_redmain_e2e`, `test_tui_queue_model`,
  `test_tui_queue_parity`, `test_tui_queue_tab` and `test_skills` passed, after the assertion
  changes listed under As shipped.
- `python3 tools/test_tiers.py --check`: exit 0.
- Manual: on a temporary data dir, queued SPEC-0001, then SPEC-0002 with
  `--after SPEC-0001 --why test`, removed the wait, and `nw queue backlog --json` showed
  `after_removed: [{ref: SPEC-0001, by: human, at: …}]` with an empty `after_set`. Two specs were
  used instead of two ideas: queueing an idea writes the org, which a campaign agent may not do.
  The idea path is covered by the automated tests.
- The affected tests were left to gating.

### Test record (2026-12-25, after review)

- `uv run pytest -q tests/test_order_provenance.py`: 44 passed. Added: spec adds (single and
  batch, with and without `--priority`), split children by spec id, the `--fixes-red` and red-base
  fix priorities, a source scan for lock decisions outside `provenance.py`, a met wait, repeats on
  legacy state, and the three review fixes below.
- `uv run pytest -q -n 4` on `test_idea_ordering`, `test_idea_ordering_e2e`,
  `test_agentic_queue_cli`, `test_agentic_split_queue` and `test_agentic_queue_merge`: 179 passed.
- `python3 tools/test_tiers.py --check`: exit 0.
- The affected tests were left to gating.

### Test record (2026-12-25, after the gate)

- `uv run pytest -q tests/test_guard_registry.py tests/test_order_provenance.py`: 53 passed.
- `python3 tools/test_tiers.py --check`: exit 0.
- The affected tests were left to gating, including those the failed gate run did not reach.

### As shipped

- The regression guard did not hold literally. Eight assertions in `tests/test_idea_ordering*.py`
  compared stored `after` entries to the exact `{ref, kind}` dict; they now compare those two keys,
  because section 1 adds keys to every entry. The batch test in `tests/test_agentic_queue_cli.py`
  compared `params` exactly; it now includes `by` (section 2) and `priority_given`.
- "Explicitly given" is a `priority` other than `None` in `plan_add`, `plan_add_idea`,
  `plan_add_batch` and `plan_merge`; the CLI passes `None` when click reports the default. Add plans
  carry `priority_given`, and idea plans with `:AFTER:` refs also `after_idea` and `after_given`
  (additive keys in `--json`; hidden in the text plan).
- A wait that comes only from `:AFTER:` records who queued it, with `why` null and `for_human`
  false.
- `PRIORITY_DEFAULT` now lives in `provenance.py`; `queue.py` imports it.
- A dashboard add needed no change: it gives no wait and no priority, so `priority_set` is null.
- The `after` edit and prioritize notes carry `provenance: true`, and `park_view` skips such notes:
  an edit is not a decision on a park.
- `nw queue after` refuses a ref given to both `--add` and `--remove`.
- `apply_after` plans the edit again under the campaign lock, so a concurrent edit is not
  overwritten. `plan_after` returns the request as `edit` for this.
- `tests/test_order_provenance.py` is also marked `tree_guard` (SPEC-0421), because its lock-rule
  test scans `src`.

## Rollout / migration

No data migration. Old `after` entries and old non-default priorities read as locked. The runner
picks up the change by its usual code restart.

## Split remainders

- IDEA-1790 — Queue order suggestions from known facts, in the CLI — A user-config-only setting
  `agentic.ordering.mode` (`off`, `suggest` default) with per-project override. A pure
  `agentic/ordering.py` over facts from the branch diff, spec paths and `depends_on`, with
  `add_wait`, `incomplete_prereq` and `priority` rules, a list-schedule time estimate, no cycles,
  fingerprinted dismissals, recompute on queue changes, and `nw queue order` list, apply, dismiss and
  stats; only `QUEUED` campaigns are edited. Priority rules: (a) a prerequisite inherits a person's
  priority 1 or 2 from a dependent; (b) ready items outnumber free slots, the chain headed by B
  totals at least 45 minutes, the unrelated item ahead heads a chain of at most half that, and moving
  B ahead saves at least 10 minutes; (c) a ready `for_human` campaign, or a chain with one, is behind
  unrelated work without it. Each threshold has an at and below test. No wait for a shared file alone
  is added after a `PARKED` campaign (notice only), and a needed wait on a parked one is never
  applied automatically. Remainders of an unmerged prerequisite are read from its worktree spec, the
  tick recomputes before granting slots after a merge, and the spec says whether a needed unfiled
  remainder only warns or blocks; a named idea without a campaign is said to block until queued.
  Depends on SPEC-0669.
- IDEA-1791 — Order scout and removal of unneeded waits — A cheap read-only model pass estimating files and
  needs, cached per campaign under its title, summary and body and per pair under both texts (the
  repo file list is not in the key), only missing entries sent, with a daily spending limit. Hub
  files are removed from every source first; before a build finishes the footprint is the union of
  diff, spec and scout files; a partial diff alone or an empty set is unknown, tested with a diff of
  only spec and ledger. `drop_wait` compares the transitive closure before and after: every pair that
  loses a direct or indirect wait needs known disjoint footprints and needs `no`. The 2026-12-25
  fixture states the original chain in order, files per campaign, needs verdicts, slot count and the
  four resulting `after` lists, and yields IDEA-1627 with IDEA-1628, then IDEA-1629 with IDEA-1606.
  Includes one live run of the real model. Depends on the suggestions part.
- IDEA-1792 — Show queue order suggestions on the dashboard — An `ordering` key in the snapshot and roadmap
  documents, blocks on the home and roadmap pages with apply and dismiss, and plan and apply write
  routes with CSRF, plan token and audit. Depends on the suggestions part.
- IDEA-1793 — Automatic reordering with undo — Mode `auto`, applying only changes `provenance.edit_locked`
  allows, written as `by: ordering`, logged as `reorder` decisions, listed on the dashboard with
  Undo, and `nw queue order undo`. An applied change is not reversed on unchanged facts, and a person
  changing or removing a value that ordering wrote dismisses that suggestion; a test removes an
  auto-added wait by hand and nothing is re-added. Depends on the suggestions, scout and dashboard
  parts.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass at the queue's gates; manual step performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated.

## Open questions

None.
