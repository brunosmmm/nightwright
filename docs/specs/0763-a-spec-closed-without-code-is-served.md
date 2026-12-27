---
id: SPEC-0763
title: "A spec closed without code counts as served, and a finished part waits for nobody"
short_title: "A spec closed without code is served"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1835
parent: SPEC-0651
kind: feature
---

## Context

On 2026-12-27 SPEC-0492, shipped in November by a campaign that a person then abandoned, was set `done` by
a spec-only merge. 15 minutes later it raised `order_late` with the reason `waiting_human`:

- For a spec without a merged campaign, `orders._served` compared the server's start with the time of the
  `done` commit. The server restarts only when code changes, so the part was not served until some later
  merge restarted it.
- `order_late` looks at who abandoned the campaign before it looks at whether the part is merged.

## Goals / Non-goals

**Goals**
- Such a part is live as soon as the running server has the code that was there when it was closed.
- A merged part is never reported as waiting for a person because of an abandoned campaign.

**Non-goals**
- Parts with a merged campaign; they are judged by their merge as before.

## Decision

Judge by code, not by time, where the server's record names its commit.

## Design

- `orders._done_commit` (was `_done_time`) gives the commit and its time. With a `code_sha` in the server's
  record the part is served when that contains the `done` commit, or when nothing under `src/` differs
  between the two. Without one, the time is compared as before.
- `order_late.reasons`: `abandoned_by: human` counts only for a part that is not `merged`.

## Alternatives considered

- **Restart the server on every merge** - a restart for a text change interrupts open pages for nothing.

## Acceptance criteria

- [x] A spec set `done` by a commit without code is live with a server on the last code commit, and not
      with one that misses that code.
- [x] A merged, unserved part whose campaign a person abandoned is reported as `not_served`.

## Test plan

- **Automated tests:** `tests/test_orders.py`, `tests/test_order_late.py`.
- **Manual verification:** `_served` for SPEC-0492 on the real data.

### Test record (2026-12-27)

- The two files and `tests/test_orders_*`: 112 passed.
- Real data: SPEC-0492 is served by the server of that time (121377f6), and not by an older one (f80ae90b).

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
