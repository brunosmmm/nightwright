---
id: SPEC-0764
title: "Order tracking looks at the git history once, not once per finished spec"
short_title: "Quick order tracking"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1840
parent: SPEC-0651
kind: feature
---

## Context

On 2026-12-27, with nothing running, each runner tick took 19 to 35 s, and the first one after a restart
70 s. No step starts and no result is taken in during a tick, so every campaign paid for it several
times. Nearly all of it was `orders._refresh`:

- for each `done` spec without a merged campaign (68 on that day) `_done_commit` ran its own
  `git log -G` over the history, 0.2 s each, with nothing kept;
- `_served` ran `git merge-base` for each merged part;
- a tick called `refresh` and then `raise_due`, which refreshes again.

## Goals / Non-goals

**Goals**
- A refresh costs about a second on the real data, and a tick does one.

**Non-goals**
- What an order's parts and states are.

## Decision

Ask git once for all specs and keep the answer until the commit it is about changes.

## Design

In `agentic/orders.py`:

- `_done_commits(root, base, folder)`: one `git log -G '^status: *done' --name-only` over the spec folder,
  newest commit first; the first commit that names a file is that spec's. Kept in memory for the tip of
  the base branch. The tip is read once per refresh (`_World.done_commits`).
- `_contains(root, sha, code)`: the commits of the server's `code_sha`, listed once; a commit not in the
  list is asked of git as before.
- `tick` calls `raise_due`'s body, which refreshes, and `refresh` only when the evaluation is not due.

## Alternatives considered

- **Refresh orders on a thread or less often** - the work would still be 15 s of git, and orders would be
  older when the conductor looks.
- **Keep the commits on disk** - a look costs 1.3 s once per merge or restart; not worth a file.

## Acceptance criteria

- [x] The `done` commits of any number of specs take one look at the history until the base moves, and
      are then read again.
- [x] A tick refreshes once.
- [x] On the real data the parts and states are the same as before.
- [x] (post-merge) An idle tick of the live runner takes under 5 s. Check: `last_tick_s` in
      `nw queue status --json`, several times, with nothing in flight.

## Test plan

- **Automated tests:** `tests/test_orders.py`, `tests/test_order_*.py`.
- **Manual verification:** `_refresh` three times in one process on the real data, before and after.

### Test record (2026-12-27)

- All `tests/test_order*.py`: 495 passed.
- `_refresh` on the real data: 18.8, 15.7 and 15.7 s before; 4.9, 0.9 and 0.8 s after. The list of orders,
  parts and states has the same hash.
- Live after the merge, nothing in flight, six ticks from 07:20:05 to 07:21:55: 1.8 to 2.2 s (19 to 35 s
  before).

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
