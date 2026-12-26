---
id: SPEC-0656
title: "Dashboard stall: one org load per snapshot and runner pass, and requests never wait for a rebuild"
short_title: "Dashboard stall fix"
status: done
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, dashboard, performance]
depends_on: [SPEC-0413, SPEC-0632]
source_idea: IDEA-1643
parent: none
---

## Context

On 2026-12-25, with 14 campaigns queued, most of them ideas, `/api/snapshot` gave no answer in
600 s and every page showed "offline". Two faults combined:

1. `backlog_readiness` looks up each queued idea with `_ideas(cfg)`, which parses every org file
   again unless it runs inside `read_once()` (SPEC-0632). One snapshot cost one parse per queued
   idea. The runner's admission pass has the same loop, so its passes took 2 to 3 minutes.
2. `SnapshotCache` counted a snapshot's age from the start of its build. A build slower than
   `max_stale_s` (30 s) was expired when it finished, so each waiting request rebuilt in turn.
   55 threads were waiting.

## Goals / Non-goals

**Goals**
- A snapshot, and a runner admission pass, load the org ideas once.
- After the first snapshot, no request waits for a rebuild.

**Non-goals**
- A cheaper org parse (SPEC-0652). Building the first snapshot in the background.

## Decision

Use `read_once()` in both places, count age from the end of the build, and serve the previous
snapshot while one caller rebuilds.

## Design

- `dashboard/snapshot.py` `build`: `dashboard_payload` runs inside `Q.read_once()`.
- `read_once(reuse_parsed=True)`, used by the snapshot and the roadmap, keeps the last parse
  while no org file moved (`org_files_mtime_signature`), and drops it when a file was written
  during the parse. Without it, a rebuild every few seconds kept the interpreter busy and the
  campaign and roadmap pages timed out. Every other reader still parses afresh.
- `queue.py` `_tick`: the readiness loop over queued campaigns runs inside `read_once()`. The
  memo ends with the loop. Admission still checks each campaign again under its item lock.
- `SnapshotCache._build` stamps the age after the builder returns. `get()` takes the lock without
  waiting once a snapshot exists; if another caller holds it, `get()` returns the previous one.
  `expire()` sets a flag instead of taking the lock; the first `get()` after a running build
  checks the watermark. A request that follows a dashboard write during a build can therefore
  see the previous snapshot; the next refresh corrects it.

## Alternatives considered

- **Raise `max_stale_s`**: hides the second fault and serves old data.
- **Wait for SPEC-0652**: cheaper parses, but the repeated loads and the expiry fault remain.

## Acceptance criteria

- [x] One snapshot build calls `load_tasks` once with 1 and with 15 queued ideas.
- [x] A build slower than `max_stale_s` serves later callers without a rebuild.
- [x] While a rebuild runs, `get()` returns the previous snapshot and `expire()` does not wait.
- [x] A later dashboard view parses org files again only after one of them changed.
- [x] The live `/api/snapshot` answers with the real queue.

## Test plan

- **Automated tests:** `tests/test_dashboard_cache.py` covers the first three criteria.
- **Regression guard:** the dashboard test files and `tests/test_agentic_queue.py`.
- **Manual verification:** time `/api/snapshot` on the live service after the merge.

## Definition of done

- [x] Automated tests pass: cache tests 15, `tests/test_agentic_queue.py` 192.
- [x] Live check after the merge (2026-12-25 15:52, 14 campaigns queued, load 17-21): first
      `/api/snapshot` after the restart 20.8 s, later ones under 0.1 s; home page 0.7 s, run page
      1.9 s in a browser.
- [x] `docs/LEDGER.md` updated.

## Known limits

The request that finds `/api/roadmap` expired still builds it itself: 17 s once and over 30 s once
at the same load. The first snapshot after a restart also waits. IDEA-1643 keeps both.
