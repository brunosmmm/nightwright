---
id: SPEC-0761
title: "A restarting dashboard raises no late orders, and one that stays down is reported once"
short_title: "No late orders from a dashboard restart"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1832
parent: none
kind: feature
---

## Context

SPEC-0739 reports a merged part of the dashboard's project that the running server does not serve
(`order_late`, reason `not_served`). The server restarts for some seconds after every merge. The first
evaluation, on 2026-12-27 at 06:07, ran in such a gap: 141 parts merged up to two months ago counted as
unserved, 15 minutes were long over since each merge, and each raised an event whose advice is to
restart the server.

## Goals / Non-goals

**Goals**
- A part is late as `not_served` only after it was seen unserved for the 15 minutes of SPEC-0739.
- An outage is one event, whatever the number of parts.

**Non-goals**
- Any other reason of SPEC-0739.

## Decision

Count from when the outage is first seen, and report it once per evaluation.

## Design

In `agentic/order_late.py`:

- A `merged` part's record gets `unserved_since` when it is first judged, and its idle time starts there
  or at the merge, whichever is later. When the part is served again the mark and its `not_served` entry
  in `fired` are dropped, so a later outage starts over and is reported again.
- `evaluate` collects the `not_served` events of all orders and emits one, for the part with the newest
  milestone, with `parts`, the number of parts it stands for.

## Alternatives considered

- **Skip `not_served` while no server record is live** - a server that is really down would never be
  reported.

## Acceptance criteria

- [x] A server that is away for less than 15 minutes raises nothing, also for old merges.
- [x] One that stays away raises one event with the number of parts, and a second outage a second event.

## Test plan

- **Automated tests:** `tests/test_order_late.py`.
- **Manual verification:** none before merge; the restart that follows this merge is the live check.

### Test record (2026-12-27)

- `tests/test_order_late.py`: 64 passed. The new test fails on the code before this change.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
