---
id: SPEC-0834
title: nw queue status does not crash when a queued item has no backlog entry
short_title: "Queue status without a backlog entry"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-1676
parent: none
kind: feature
---

## Context

`nw queue status` (the alias of `nw queue list`) crashed once, on 2026-12-26, right after
`nw queue add`, with `KeyError: 'backlog'` in `_queue_table`. A few seconds later it worked.

The table assumes that every item in state `QUEUED` carries a `backlog` object:

- `_queue_table` sorts the queued items by `it["backlog"]["position"]`
  (`src/nightwright/agentic/cli_queue.py:196`).
- `_backlog_table` reads `it["backlog"]` for each row (`src/nightwright/agentic/cli_queue.py:306`).

`queue_payload` (`src/nightwright/agentic/queue.py`) adds `backlog` only when the backlog view
holds the campaign. The likely cause of the crash is that the two were read separately, so a
campaign that changed state in between was `QUEUED` in one and absent from the other.
SPEC-0697, committed on 2026-12-26, changed this: `queue_payload` now lists the campaigns once
and passes that listing to `backlog_view(campaigns=listed)`. No test pins this as a guarantee of
consistency, and the table still fails on any item without the object.

## Goals / Non-goals

**Goals**
- The queue table shows a `QUEUED` item without a `backlog` object instead of crashing.
- A test keeps the items and their backlog entries built from one read of the campaigns.

**Non-goals**
- Changing the `nw.queue.v1` payload: no default or invented `backlog` object is added.
- The dashboard payload and the terminal app, which already accept a missing `backlog` object
  or position.

## Decision

The queue table treats the `backlog` object of a queued item as optional. An item without it is
listed in the Backlog table with `-` as its position, after the items of its project group that
have a position.

The "one read" half of the fix is already in the code (SPEC-0697). This spec keeps it and adds a
regression test for it.

## Design

All code changes are in `src/nightwright/agentic/cli_queue.py`.

- **Sort (`_queue_table`).** Queued items sort by a key that puts items with a
  `backlog.position` first, in position order, and items without one last. Items without a
  position keep the order they have in the payload. The sort is applied before `WN.grouped` puts
  the rows under one heading per project, so the order holds within a project group; the grouping
  is unchanged.
- **Row (`_backlog_table`).** `b = it.get("backlog") or {}`.
  - `#`: `b["position"]`, or `-` when there is none.
  - `waiting on`: from `b["blocked_by"]`, or nothing when there is none. The cell must not show
    `✓ ready` for an item without a backlog entry, because its readiness is unknown. A
    `restart_wait` text still shows.
  - `pri`: `b["priority"]`, or else the item's own `priority`.
  - The other cells are unchanged, and the item counts in the `Backlog (N)` heading.

`queue_payload` is not changed. It already builds the items and the backlog entries from the
same listing.

```nw-picture
part: Command line and terminal app
picture: none
```

## Alternatives considered

- **Fill a default `backlog` object in `queue_payload`** — it would invent a position and a
  readiness, and change what `--json` consumers read.
- **Leave such an item out of the table** — the campaign that was just added would seem to be
  missing.
- **Only rely on the single listing** — the table would still crash on any other payload that
  lacks the object, and the whole listing would be lost for one row.

## Acceptance criteria

- [x] `_queue_table` renders, without an exception, a payload that holds a `QUEUED` item with no
      `backlog` key, at a wide (200) and a narrow (80) width.
- [x] That item has a row in the Backlog table with `-` as its position, its campaign id and its
      priority, without `✓ ready`, and the heading counts it.
- [x] Within each project group of the Backlog table, items with a position are listed in
      position order, and items without one come after them.
- [x] `nw queue status` and `nw queue list` exit 0 when the payload holds such an item.
- [x] Every `QUEUED` item of `queue_payload` has a `backlog` object even when a campaign's state
      changes on disk right after the campaigns are listed.

## Test plan

- **Automated tests**, added to `tests/test_agentic_queue_cli.py` (already marked `fast`):
  - A payload with two queued items that have a position and one with no `backlog` key: render
    `_queue_table` at widths 200 and 80; assert the row order, the `-` position, the priority,
    no `✓ ready` on that row and `Backlog (3)`. All three items belong to the same project.
  - Run `nw queue status` and `nw queue list` through the CLI with `queue_payload` wrapped to
    remove `backlog` from one queued item; assert exit code 0 and that the campaign id is in the
    output.
  - Wrap `store.list_campaigns` so that, after its first call returns, a queued campaign's state
    is changed on disk to a state other than `QUEUED`; call `queue_payload` and assert that every
    item in state `QUEUED` has a `backlog` object with a `position`.
- **Manual verification:** N/A — the race cannot be produced by hand on demand.
- **Regression guard:** the other tests in `tests/test_agentic_queue_cli.py` pass unchanged, and
  the project's gates pass.

### Test record (2026-12-28)

`uv run pytest -q tests/test_agentic_queue_cli.py`: 68 passed. With `cli_queue.py` as before the
change, the five table and CLI tests below fail; with `backlog_view` listing the campaigns a
second time, the one-read test fails. `python3 tools/test_tiers.py --check` is clean. The
affected tests were left to gating. Manual verification: N/A, as above.

All names are in `tests/test_agentic_queue_cli.py`.

- AC1: `tests/test_agentic_queue_cli.py::test_queue_table_item_without_backlog` (200 and 80)
- AC2: `tests/test_agentic_queue_cli.py::test_queue_table_item_without_backlog`
- AC3: `tests/test_agentic_queue_cli.py::test_backlog_order_and_cells_with_partial_entries`
- AC4: `tests/test_agentic_queue_cli.py::test_queue_status_and_list_exit_0_without_backlog`
- AC5: `tests/test_agentic_queue_cli.py::test_queue_payload_backlog_comes_from_the_same_listing`

## Rollout / migration

None. No stored data or payload schema changes.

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
