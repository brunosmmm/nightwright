---
id: SPEC-0659
title: "Dashboard requests never wait for a slow refresh: rebuild on a background thread"
short_title: "Dashboard: background refresh"
status: done
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, dashboard, performance]
depends_on: [SPEC-0656]
source_idea: none
parent: none
---

## Context

After [SPEC-0656](./0656-dashboard-stall-one-org-load-per-snapshot.md), the request that finds the
snapshot or the roadmap due still rebuilds it itself. After an org file changed, `/api/snapshot`
took 7 to 28 s and once over 30 s (2026-12-25 16:13), and `/api/roadmap` 17 to over 30 s.

## Goals / Non-goals

**Goals**
- Once a first snapshot or roadmap exists, no request waits for a slow rebuild of it.

**Non-goals**
- The wait for the first build after a restart, a "loading" state, a faster roadmap build and the
  CLI views (IDEA-1646).

## Decision

Requests read the caches with `SnapshotCache.peek()`, which refreshes on its own thread and waits
for at most one second.

## Design

- `dashboard/snapshot.py` `peek(wait_s=1.0)`: without a snapshot it is `get()`. When a refresh is
  due it starts one daemon thread that calls `get()`, or joins the one running, waits up to
  `wait_s`, and returns the current snapshot. A quick refresh is therefore as fresh as before,
  also after a dashboard write. A refresh that fails within the wait raises, so the request still
  answers 503. When nothing is due, no thread starts.
- `/api/snapshot`, `/api/roadmap` and a new stream subscriber use `peek()`. The stream's own
  thread keeps `get()` and pushes the new snapshot when it is ready.

## Alternatives considered

- **Always return at once**: a page that just sent an answer would read the old state even when the
  refresh takes milliseconds.

## Acceptance criteria

- [x] While a refresh runs, `peek()` returns the previous snapshot and starts no second refresh.
- [x] A refresh that ends within the wait is served, and its failure reaches the request.
- [x] No thread starts when nothing is due.

## Test plan

- **Automated tests:** `tests/test_dashboard_cache.py`, the two SPEC-0659 tests.
- **Regression guard:** the dashboard server, stream, live, answers, restart, read-only, roadmap and
  dual-listen test files (149 passed, 1 skipped with the cache tests).
- **Manual verification:** time the live endpoints after the merge.

## Definition of done

- [x] Automated tests pass.
- [x] `docs/LEDGER.md` updated.
