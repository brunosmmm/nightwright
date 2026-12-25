---
id: SPEC-0660
title: "Merge gates run on a worker box, bound to the exact commit that merges"
short_title: "Merge gates on the worker box"
status: in-progress
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, remote, workers, gates]
depends_on: [SPEC-0600]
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

- [ ] A merge close gates a job bound to the commit it merges; with a worker, its `gate` event has
      `worker` and `bound: true`.
- [ ] A worker run that is unbound or bound to another commit never merges.
- [ ] A worker on another build runs a bound job; one that echoes no build id does not count.
- [ ] `close_on_worker: false` keeps the gates on the coordinator.
- [ ] On the live queue a close gates on the worker.

## Test plan

- **Automated tests:** `tests/test_agentic_close.py`, `tests/test_remote_gates.py`,
  `tests/test_remote_workers_integration.py`, plus the worker and placement test files.
- **Manual verification:** update the worker, then read the next live close's `gate` event.

## Rollout / migration

Run `nw workers update` right after the merge: a worker still on the old code refuses a bound job
from another build, which costs a cooldown and a coordinator run.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; live check noted.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated.

## Open questions

- None.
