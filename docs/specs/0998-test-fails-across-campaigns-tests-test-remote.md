---
id: SPEC-0998
title: "Close the recurring failure of the two-worker persona cap test as fixed by SPEC-0983"
short_title: "Persona cap test flake: verify fix"
status: done
owner: user
created: 2026-12-30
updated: 2026-12-30
source_idea: IDEA-2468
parent: none
kind: feature
depends_on: [SPEC-0983]
---

## Context

IDEA-2468 reports that
`tests/test_remote_persona_limits.py::test_cap_of_two_across_two_workers_and_local_runs_two_at_once`
failed or flaked in several campaigns with `{None, 'box'} == {'box', 'box2'}` or
`{None, 'box2'} == {'box', 'box2'}`: one of the first two reviewers ran on the local machine
although both workers had a free slot.

[SPEC-0983](./0983-reviewers-that-start-together-must-not-fail-on.md) (IDEA-2397, `done`) names this
test and this failure. Two reviewers that started together collided on the worktree's `index.lock`
while taking a snapshot, so one fell back to a local run. The fix is in
`src/nightwright/agentic/remote_gates.py` (commit `4329411a`, 2026-12-29 18:52:43 -05:00). It
recorded 8 failures in 24 single runs before the fix and none after it.

What was looked at when this spec was written (2026-12-30):

- The latest failing gate that IDEA-2468 lists is `MERGE-20261229-3dd5`, 2026-12-29 18:13:33
  -05:00, before the fix.
- The campaign gate logs on this machine held 10 `pytest-remote` logs written after the fix (the
  latest 2026-12-29 23:34), and no gate log written after the fix reports this test as failed.
- The fix commit is in this campaign's base.

IDEA-2468 is therefore the same defect as IDEA-2397, reported from the gate history.

## Goals / Non-goals

**Goals**
- Confirm on the current base that the failure IDEA-2468 reports no longer happens.
- Close IDEA-2468 with that evidence.

**Non-goals**
- A second fix for the same cause.
- Changing the test named above. [SPEC-0345](./0345-persona-cap-rate-limit-backoff-affinity-and-cost-by-worker.md)
  guarantees what it asserts.
- Changing how flaky tests are collected into ideas.

## Decision

No code and no test changes. SPEC-0983 is the fix for IDEA-2468. This spec only verifies it on the
current base: the named test passes in 10 single runs in a row, its module passes, and so do
SPEC-0983's snapshot tests. The result is recorded under `### Test record`.

If a run fails, the spec is not `done`: the implementer records the assertion and the failing run's
output under `### Test record` and leaves the criterion unticked. Such a failure is new evidence
against the fix and needs its own diagnosis, which this spec does not design.

```nw-picture
part: Tests
picture: none
```

## Design

Nothing is built. The only file the implementer changes is this spec (status, `updated`, ticks,
`### Test record`, Clock Log).

At the 8-in-24 failure rate measured before the fix, 10 passes in a row would happen by chance
about 2 times in 100. Together with SPEC-0983's own 24 runs on the worker and the gate logs in
Context, that is enough to close the idea.

## Alternatives considered

- **Make the test tolerate a local reviewer** — it would hide the defect SPEC-0983 fixed and weaken
  what SPEC-0345 guarantees.
- **Add another retry or lock** — no failure after the fix points at a second cause.

## Acceptance criteria

- [x] `tests/test_remote_persona_limits.py::test_cap_of_two_across_two_workers_and_local_runs_two_at_once`,
      unchanged, passes in 10 single runs in a row.
- [x] `tests/test_remote_persona_limits.py` and `tests/test_remote_gates.py` pass on the campaign's
      base.

## Test plan

- **Automated tests:** no new tests. Existing ones:
  - `tests/test_remote_persona_limits.py`, the whole module.
  - `tests/test_remote_gates.py`, the whole module. It holds SPEC-0983's snapshot tests, among them
    `test_snapshot_waits_for_a_lock_that_is_released` and
    `test_two_snapshots_of_one_worktree_take_turns`.
- **Repeated run:** this command must print ten passing runs and no `FAILED` line:

  ```bash
  for i in $(seq 10); do uv run pytest -q "tests/test_remote_persona_limits.py::test_cap_of_two_across_two_workers_and_local_runs_two_at_once" || break; done
  ```

- **Module run:** `uv run pytest -q tests/test_remote_persona_limits.py tests/test_remote_gates.py`
- **Regression guard:** nothing changes in code or tests; the project's gates pass.

### Test record (2026-12-30)

Run on this computer, on the campaign's base (it contains the fix commit `4329411a`), with no
change to code or tests.

- **Repeated run:** the named test, 10 single runs in a row: 10 times `1 passed` (9.5 s to 21.3 s),
  no `FAILED` line.
- **Module run:** `uv run pytest -q tests/test_remote_persona_limits.py tests/test_remote_gates.py`:
  245 passed.
- `AC1: tests/test_remote_persona_limits.py::test_cap_of_two_across_two_workers_and_local_runs_two_at_once`
- `AC2: tests/test_remote_persona_limits.py` and `tests/test_remote_gates.py`, whole modules,
  including `test_snapshot_waits_for_a_lock_that_is_released` and
  `test_two_snapshots_of_one_worktree_take_turns`.
- No new tests. The affected tests and the tier suites are left to the queue's gates.

## Clock Log

Kept on IDEA-2468.

## Rollout / migration

None.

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
