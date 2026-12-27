---
id: SPEC-0751
title: "Apply, dismiss, stats and tick events for queue order suggestions"
short_title: "Apply and dismiss order suggestions"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling]
depends_on: [SPEC-0741]
source_idea: IDEA-1810
parent: SPEC-0651
---

## Context

[SPEC-0741](./0741-queue-order-suggestions-from-known-facts-in-the.md) computes queue order
suggestions and notices from known facts, and `nw queue order list` shows them. Nothing is stored.
A person has to copy a command to take a suggestion, cannot get rid of a wrong one, and learns of a
new one only by running `list`. This spec is the part of IDEA-1790 that SPEC-0741 left out: the
record, apply, dismiss, stats, and the recompute in the runner's tick.

What exists: `ordering.compute` and `ordering_facts.collect`, `queue.plan_after` / `apply_after`,
`queue.plan_prioritize` / `apply_prioritize`, the event stream (`events.append`) and the quiet
conductor rules (`quiet.RULES`).

## Goals / Non-goals

**Goals**
- Take a suggestion with one command, recorded with who did it and why.
- Dismiss a result so that it stays away until its facts change.
- Record each new result in the event stream, without waking the conductor.
- Count how many results are open, applied, dismissed and expired.

**Non-goals**
- Priority rules and the time estimate
  (SPEC-0749, IDEA-1809). This spec only applies a `prioritize` edit.
- A model estimate and removing waits (IDEA-1791).
- The dashboard (IDEA-1792).
- Applying without a person or agent running the command, and undo (IDEA-1793).
- Holding a campaign back because of a result, or changing what counts as a met wait.

## Decision

A new module `agentic/ordering_store.py` keeps the results in `<data_dir>/ordering.json`.
`nw queue order apply`, `dismiss` and `stats` work on that record. The tick refreshes it when the
queue changed and appends one `order_suggested` event per new result. The event is held by the
quiet conductor. The tick edits no campaign, holds nothing back, and goes on when ordering fails.

## Design

### 1. The record

```json
{"schema": "nw.queue.order_record.v1", "key": "<change key>", "watched": ["<campaign id>"],
 "entries": {"<result id>": {"status": "open", "kind": "suggestion", "result": {},
             "first_seen": "<ts>", "changed_at": "<ts>", "by": null}}}
```

`kind` is `suggestion` (the result has an edit) or `notice` (`edit: null`). `result` is the last
computed result. Every write is atomic and made while holding an exclusive `flock` on
`<data_dir>/ordering.lock`; the lock is held from before the facts are read until the file is
written, so an older computation cannot overwrite a newer one. The lock is taken before any item
lock or the events lock, never inside them. A file that cannot be parsed is never overwritten: a
refresh fails and names the file, and `list` computes without it and says so.

A pure function merges a computation (suggestions and notices) into the entries:

| Entry before | Result computed | Status after | Event |
|---|---|---|---|
| none | yes | `open` | yes |
| `open` | yes | `open` | no |
| `open` | no | `expired` | no |
| `expired` or `applied` | yes | `open` | no |
| `expired` or `applied` | no | unchanged | no |
| `dismissed` | either | `dismissed` | no |

Entries are never removed. A dismissal is fingerprinted by the result id, which SPEC-0741 makes from
the deciding facts, so changed facts give a new id and the result comes back.

`ordering.compute` reads the dismissed ids from `facts["dismissed"]` and leaves those results out
before the cycle check, so a dismissed wait does not hide another suggestion. The module stays free
of I/O. `list` reads the record (no lock, no write) and so no longer shows dismissed results.

### 2. Refresh and the tick

`ordering_store.refresh(cfg, wait=...)` takes the lock, collects the facts, computes, merges, appends
the events and then writes the record. A crash between the last two repeats an event once; none is
lost.

The **change key** is a SHA-256 over: the `agentic.ordering` and `agentic.project_ordering`
settings; for each campaign that is not terminal, its id, state, priority, `priority_set`, `after`,
`after_removed`, spec id and idea id; the `remainders.json` of those and of the `watched` campaigns
(the ones in the last computation's facts); and the base branch head of each of their projects.
The tick computes the key, which is cheap, and calls `refresh` only when it differs from the
record's. A text edit that changes none of these is picked up at the next change; `list` and `apply`
always compute fresh.

The tick calls this at two places:

- after the harvest of finished steps and before admission and any slot grant;
- at the end, after the closes and `settle_remainders`, so that merges and queued split parts of
  this tick are seen.

The tick uses `wait=False`: when the lock is held it skips and tries again on a later tick. The
admission and slot code reads nothing from the record. Any exception in the key or the refresh is
caught and journaled as `ordering_failed`; the same key is not tried again by this runner (the
failed key is kept in memory on the pool), and the next change retries. With the mode `off` for a
project, no result is computed for it, so its open entries expire and no event is made.

### 3. Event

`order_suggested`, one per new entry, suggestion or notice: `campaign` is the target, `project` its
project, `by` is `nw`, data `result_id`, `rule`, `kind`, `other`, `reason`. It is added to
`EVENT_TYPES`, to `quiet.RULES` as `hold`, and to the *Always held* list in
`skills/nw-conduct/SKILL.md`. A held event wakes nobody by itself; the conductor sees it counted in
the next `conductor_digest`.

### 4. CLI (`agentic/cli_ordering.py`)

`<actor>` is `--by`, else `$NW_MAILBOX_ADDR`, else `human`, as for `nw queue after`.

**`nw queue order apply [ID...] [--project P] [--yes] [--by A] [--why T] [--for-human] [--json]`**

- It recomputes first. Without `--yes` it shows what it would do and writes nothing, the record and
  events included. With `--yes` it refreshes the record and applies while holding the lock.
- With no ids it takes every current suggestion (of `--project`), but skips those marked
  `never_automatic` or `locked` and says so. A named id applies them too.
- A named id that is not a current suggestion (unknown, gone, dismissed or a notice) is reported
  and applies nothing.
- It edits only `QUEUED` campaigns: the state is read again under the item lock, and any other
  state is refused.
- An `add_wait` edit goes through `queue.plan_after` and `queue.apply_after`; a
  `{"prioritize": {"campaign", "priority"}}` edit (SPEC-0749) through `queue.plan_prioritize` and
  `queue.apply_prioritize`. Both get `by=<actor>`, `for_human`, and as `why` the `--why` text, else
  `order suggestion <id>: <reason>`. Any other edit kind is refused.
- A refused or failed item does not stop the others. Each item is reported as applied, would
  apply, skipped or refused (with the reason). The exit code is 1 when any item was refused or a
  named id applied nothing.
- An applied entry gets status `applied` and `by`.

**`nw queue order dismiss ID... [--by A] [--json]`** refreshes, then sets each id's `open` entry to
`dismissed` with `by`. No `--yes`: it edits no campaign. An id that is already dismissed is reported
and is not an error; any other id without an open entry is an error (exit 1), and the other ids are
still dismissed.

**`nw queue order stats [--project P] [--json]`** reads the record only and prints the counts by
rule and status, with totals. With no record it prints zeros.

`apply`, `dismiss` and `stats` print through `nightwright.console`.

## Alternatives considered

- **Recompute on every tick** — the facts run git diffs and take about 2 s on the live queue.
- **Hooks at each place that changes the queue** — easy to miss one; a change key sees CLI edits
  made by other processes too.
- **Delete expired entries** — a result that comes and goes would raise an event each time, and the
  counts would be wrong.

## Acceptance criteria

- [x] A refresh writes `ordering.json` under the lock with the statuses of the table, keeps every
      entry, and never overwrites a file it cannot parse.
- [x] A dismissed result is shown by neither `list` nor `apply`, stays dismissed on unchanged facts,
      returns under a new id when its deciding facts change, and does not hide another suggestion
      through the cycle check.
- [x] `apply` without `--yes` writes nothing (campaigns, record, events).
- [x] `apply --yes` recomputes first, adds the wait through `apply_after` with the actor and reason
      recorded, changes a priority through `apply_prioritize` for a `prioritize` edit, and marks the
      entry `applied`.
- [x] `apply` refuses a target that is not `QUEUED`, a notice, a gone or unknown id and an unknown
      edit kind, and without ids skips `never_automatic` and `locked` suggestions.
- [x] `dismiss` dismisses suggestions and notices, and `stats` shows the counts by rule and status.
- [x] The tick refreshes after a queue change, a merge and a queued split part, before it grants
      slots, and does not recompute when the change key is unchanged.
- [x] Each new result gives exactly one `order_suggested` event, a repeated or returning one none,
      and `quiet.classify` holds it.
- [x] The tick changes no campaign because of a result, skips a held lock without waiting, and
      admits and runs as before when ordering raises; the failure is journaled once per change key.

## Test plan

- **Automated tests** (both files exist and keep their one tier marker):
  - `tests/test_order_suggestions.py`: the merge table row by row; `compute` with a dismissed id,
    also one whose edge would have closed a cycle; `ordering.py` still imports no I/O.
  - `tests/test_order_suggestions_integration.py`: a temporary data dir and git repo. `apply` dry
    run leaves every file as it was; `apply --yes` records `after` provenance for a human and for
    `--by conductor`; a hand-built `prioritize` result is applied; refusals for a non-`QUEUED`
    target, notice, unknown id and unknown edit; bulk skip of `never_automatic`; `dismiss`, then
    `list`, then changed facts; `stats` text and `--json`; a corrupt record is left as is; a tick
    appends one event, a second unchanged tick does not call `collect`, a merge and a queued split
    part trigger a refresh, a held lock is skipped, and a raising `collect` leaves admission working
    with one `ordering_failed` journal line.
  - The existing test that compares the held types in `skills/nw-conduct/SKILL.md` with
    `quiet.RULES` passes with `order_suggested` in both.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** on the live queue run `uv run nw queue order apply` (no `--yes`) and
  `uv run nw queue order stats`, and check that the dry run lists what `list` shows and that no
  campaign changed.
- **Regression guard:** the existing order suggestion, order provenance, event and tick tests pass,
  apart from event type lists that must now name `order_suggested`.

### Test record (2026-12-27)

- `uv run pytest tests/test_order_suggestions.py tests/test_order_suggestions_integration.py`:
  passed.
- `uv run pytest tests/test_agentic_events.py tests/test_skills.py tests/test_agentic_quiet.py
  tests/test_federation_relay.py tests/test_order_provenance.py`: passed (these include the
  held-type and `quiet.RULES` checks).
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0.
- Manual, on the live queue with no `--yes`: `nw queue order apply` showed the one suggestion
  `list` showed (not the notices, which have no edit); `nw queue order stats` printed zeros; the
  campaigns' state, priority and waits hashed the same before and after, and no `ordering.json`
  was written.
- The affected tests were left to gating.
- After review: added tests for the refresh before admission, a new notice's event, `--for-human`
  on both edit kinds, naming an applied or expired id, `apply --project`, each change-key input,
  the lock, a wrong-schema record and multi-row `stats`; both order suggestion test files passed.
  Removing each guarded behavior from the source made a test fail.
- Added a test for a person's priority set during a bulk `apply`'s recompute; both order
  suggestion test files passed.

### As shipped

- `ordering_store.compute` sets `facts["dismissed"]`; `list`, `apply` and the refresh all go
  through it.
- A dry-run `apply` takes no lock at all, not even a campaign's item lock.
- A dismissal does not change the change key, so a suggestion it stops hiding is recorded at the
  next queue change; `list` and `apply` show it at once.
- Rebased onto SPEC-0749: `ordering_store.compute` takes the facts and schedule from
  `ordering_facts.gather`, so the record holds the priority suggestions with their estimates.
- A dismissed priority suggestion or notice is left out too, and the next priority rule that
  applies to that target is then used.
- `list` prints `nw queue prioritize` for a priority edit, as SPEC-0749 says.
- The change key has no `ordered` record, slot count or past durations, which SPEC-0749 reads. A
  change to only these is recorded at the next queue change; `list` and `apply` compute fresh.
- The tick passes its lease progress callback through the refresh, called once per campaign
  (SPEC-0313). The `--by` options and result ids have shell completers.
- A bulk `apply` also skips a priority edit when the target's priority, read again under the item
  lock, is one a person set: the result's `locked` can be older than that change.

## Rollout / migration

No migration: a missing `ordering.json` is an empty record. The first tick with this code appends one
event for each result that exists then. `agentic.ordering.mode: off` stops new results and events.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual step performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated.

## Open questions

None.
