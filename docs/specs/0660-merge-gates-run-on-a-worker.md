---
id: SPEC-0660
title: "Merge gates run on a worker box, bound to the exact commit that merges"
short_title: "Merge gates on the worker box"
status: done
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, remote, workers, gates]
depends_on: [SPEC-0600]
source_idea: none
parent: none
---

## Context

A close that merges locally ran its gates on the coordinator (SPEC-0346), one close at a time. On
2026-12-25 those runs took 17 to 30 minutes on the loaded desk machine, while the same campaigns'
loop gates took 4 to 6 minutes on the worker, which was otherwise idle. Four finished campaigns
waited in line and nothing merged for over two hours. SPEC-0600 built the commit-bound job for
this and left the switch to a part 2 that was never filed.

## Goals / Non-goals

**Goals**
- A close that merges locally runs its gates on a worker, bound to the commit that merges.

**Non-goals**
- More than one close at a time; moving the rebase or the merge off the coordinator; faster gates.

## Decision

`close.py` passes `bind_commit=<rebased HEAD>` instead of `local=True`. This changes two earlier
rules:

- SPEC-0346 "merge locality": the merge stays on the coordinator, its re-gate no longer has to.
- SPEC-0600 "same build": a bound job no longer needs the coordinator's build id. In this
  repository every merge that touches `src/` changes that id, so the worker is almost always
  behind and every close would fall back. The gates run the commit's own checkout, and the loop
  gates already trust the worker's gate runner. The worker's id is recorded on the `gate` event.

## Design

- `close.prepare_close`: `run_all(..., bind_commit=head)` for the `merge` policy; `local=True` only
  when `agentic.workers.close_on_worker` is `false` (default true). pr / draft-pr are unchanged.
- `close.finish_close`: a gate run from a worker must be `bound` with `head` equal to the commit
  about to merge; otherwise it is a `moved` retry, never a merge.
- `remote_gates.check_bound`: `commit` and `tree` must match as before. A missing `build_id` (a
  worker older than SPEC-0600) is still `build_mismatch`. `worker.bind_refusal` is removed.
- Every other SPEC-0600 fallback (dirty tree, transport, lost lease, gates that write files) still
  re-runs the gates on the coordinator.

## Alternatives considered

- **Update the worker after every merge.** Each update needs an idle worker, so merges would wait
  for gates and gates for updates.
- **An unbound worker run.** It would merge on a result that does not name the commit it tested.

## Acceptance criteria

- [x] A merge close gates a job bound to the commit it merges; with a worker, its `gate` event has
      `worker` and `bound: true`.
- [x] A worker run that is unbound or bound to another commit never merges.
- [x] A worker on another build runs a bound job; one that echoes no build id does not count.
- [x] `close_on_worker: false` keeps the gates on the coordinator.
- [x] On the live queue a close gates on the worker.

## Test plan

- **Automated tests:** `tests/test_agentic_close.py`, `tests/test_remote_gates.py`,
  `tests/test_remote_workers_integration.py`, plus the worker and placement test files.
- **Manual verification:** update the worker, then read the next live close's `gate` event.

**Results (2026-12-25).** `test_agentic_close.py` 55 passed; `test_remote_gates.py` 18 passed (the
bound, stale, echo, build, header, lease and golden cases); `test_remote_workers_integration.py` 24
passed; `test_worker.py` and `test_gates_placement_reason.py` 130 passed; the worker job, infra
error, retry and lease files 136 passed. The full suite was not run.

**Live.** Close gates on `morais-server`, all green with `bound: true`: IDEA-1606 (19:08, 146 s),
IDEA-1635 (19:21, 441 s), IDEA-1646 (19:27, 244 s), red-main fix 30 (20:00, 871 s) and IDEA-1645
(20:05, 215 s).

## Rollout / migration

Run `nw workers update` right after the merge: a worker still on the old code refuses a bound job
from another build, which costs a cooldown and a coordinator run.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; live check noted.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated.

## Open questions

- None.
