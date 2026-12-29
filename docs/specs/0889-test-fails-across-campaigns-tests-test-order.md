---
id: SPEC-0889
title: "The order scout's call lock is free as soon as it is released, so its tests stop failing on a held lock"
short_title: "Scout call lock is freed on release"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2203
parent: none
kind: feature
tags: [agentic, queue, tests]
depends_on: [SPEC-0870, SPEC-0823, SPEC-0824, SPEC-0825]
---

## Context

IDEA-2203 lists eleven tests of `tests/test_order_scout_integration.py` that failed or flaked
across campaigns, with three error texts. All the gate runs it cites are from 2026-12-27. Three
fixes were committed on 2026-12-28 between 00:09 and 00:26: [SPEC-0823](./0823-test-fails-across-campaigns-tests-test-order.md),
[SPEC-0824](./0824-test-fails-across-campaigns-tests-test-order.md) and
[SPEC-0825](./0825-test-fails-across-campaigns-tests-test-order.md).

| Error text in the idea | State |
|---|---|
| `thread still running after <n>s` | fixed by SPEC-0824: the module's fixture ignores an earlier scout thread instead of joining it |
| `assert not [<Thread(nw-order-scout, …)>]` | fixed by SPEC-0824: an earlier scout thread is not counted; SPEC-0823 and SPEC-0825 stop other tests from starting one |
| `assert ([False, False, True] and False)` | **not explained by those fixes** |

On 2026-12-29 the 586 campaign gate pytest logs written since 2026-12-28 00:27 held no `FAILED`
or `ERROR` line for that module.

The third error is from `test_tick_chains_a_partial_answer_to_a_second_call` (gate 3 of
IDEA-1211-20261227-8c93). The test notes, at each save of the scout's cache that holds answers,
whether the call lock is free. Two calls give three such saves: the first answer (free), the
second call's spend reservation (held) and the second answer (free). The failing run has exactly
these three entries, with the first one "held". So no foreign thread added a save: the lock was
still held right after the first call had released it.

The release is `os.close(fd)` (`agentic/ordering_scout.py`, `_background`). A `flock` lock stays
held while any duplicate of the descriptor is open, and a child process has such a duplicate from
its fork until its exec. The tick's own thread starts subprocesses while the scout thread runs, so
this window can be hit. That this is what happened in the failing run is an inference; that a
duplicate keeps the lock held after `os.close` is how `flock` works, and the new tests show it
without timing. Outside tests the effect is that a tick which refreshes on a stored answer can find
the lock held and not start the next call.

## Goals / Non-goals

**Goals**
- Releasing a background model call's lock frees it at once, whatever duplicates of its
  descriptor exist.
- The eleven listed tests pass.

**Non-goals**
- Changing when the scout or the work suggestions call a model, what they ask or what they spend.
- Merging the three `conftest.py` fixtures that SPEC-0823, SPEC-0824 and SPEC-0825 each added.
- Changing how repeated test failures are filed as ideas.
- Other failing tests in the cited logs.

## Decision

The shared lock helper (`agentic/metered.py`) gets a `release(fd)` that unlocks the lock
explicitly and then closes the descriptor. Every release of a lock taken through that helper uses
it. The two other error texts need no further change.

## Design

### 1. `agentic/metered.py`

```python
def release(fd: int) -> None:
    """Unlock, then close. Closing alone leaves the lock held while a child process still has a
    duplicate of the descriptor (between its fork and its exec)."""
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
```

`flock()` calls `release(fd)` in its `finally`. The docstring of `acquire` names `release` as the
way to free the lock.

### 2. Callers

The explicit `os.close` of a lock descriptor becomes `M.release` in:

- `agentic/ordering_scout.py`: `_background`'s inner `release` and the `finally` of `start`;
- `agentic/suggest.py`: the two places that close the call lock taken with `M.acquire`.

`release` stays callable once per descriptor; `_background` keeps its guard against a second call.

### 3. Tests

- `tests/test_order_scout.py`: a lock taken with `metered.acquire`, with an `os.dup` of its
  descriptor kept open, can be taken again after `metered.release`; the same holds after leaving
  `metered.flock`.
- `tests/test_order_scout_integration.py`: with `SC._acquire` wrapped to keep a duplicate of the
  descriptor it returns (standing for the forked child), a tick's call stores its answer and the
  call lock is free at that save. The test closes the duplicate in a `finally`.

```nw-picture
part: Queue
picture: none
```

## Alternatives considered

- **Close the idea with no code change** — the third error has a cause the earlier fixes do not
  touch, so it can come back.
- **Make the test wait or retry for the lock** — hides that a tick can find the lock held after an
  answer is stored.

## Acceptance criteria

- [x] After `metered.release(fd)`, and after leaving `metered.flock`, the lock can be taken again
      while a duplicate of the descriptor is still open.
- [x] A scout call started by a tick leaves the call lock free when its answer is stored, while a
      duplicate of the lock's descriptor is still open.
- [x] No `os.close` of a descriptor returned by `metered.acquire` remains in `metered.py` (outside
      `release` and `acquire`'s own error paths), `ordering_scout.py` or `suggest.py`.
- [x] The eleven tests named in IDEA-2203 pass.
- [x] The order scout's and the work suggestions' existing tests pass.

## Test plan

- **Automated tests:** the two tests of Design §3 are added. Both fail when `release` only closes
  the descriptor; see each fail that way before the fix and note it under `### Test record`.
  `uv run pytest tests/test_order_scout.py tests/test_order_scout_integration.py
  tests/test_order_scout_isolation_integration.py tests/test_queue_suggest.py
  tests/test_queue_suggest_integration.py` passes. The first of these files holds the lock test,
  the second the tick test and the eleven tests of the idea.
- **Manual verification:** none.
- **Regression guard:** the existing tests in the files above, and the project's gates pass.

### Test record (2026-12-29)

- With `metered.release` only closing the descriptor, the new tests failed: both cases of the lock
  test, the tick test (the lock was held when the answer was stored) and the three release-site
  tests below. The unlock-error test failed too. All pass with the explicit unlock.
- `uv run pytest -q tests/test_order_scout.py tests/test_order_scout_integration.py
  tests/test_order_scout_isolation_integration.py tests/test_queue_suggest.py
  tests/test_queue_suggest_integration.py`: 122 passed, three runs in a row.
- `python3 tools/test_tiers.py --check` passed. The affected tests and the full suite were left to
  gating.
- AC1: `tests/test_order_scout.py::test_a_released_lock_is_free_while_a_duplicate_of_its_descriptor_is_open`;
  the unlock error path: `::test_release_closes_the_descriptor_when_the_unlock_fails`.
- AC2: `tests/test_order_scout_integration.py::test_a_ticks_call_frees_the_lock_while_a_duplicate_of_it_is_open`.
- AC3, one test per release site outside the helper:
  the tick test above (the scout's thread);
  `tests/test_order_scout_integration.py::test_a_start_that_makes_no_call_frees_the_lock_while_a_duplicate_of_it_is_open`;
  `tests/test_queue_suggest.py::test_the_check_thread_frees_the_lock_while_a_duplicate_of_it_is_open`;
  `tests/test_queue_suggest_integration.py::test_a_thread_that_cannot_start_frees_the_lock_while_a_duplicate_of_it_is_open`.
- AC4: `tests/test_order_scout_integration.py`, the whole file.
- AC5: the five files above.

### As shipped

As designed. Besides the two tests of Design §3, tests cover the unlock error path and the other
release sites (see the test record).

## Rollout / migration

None: no data or setting changes. A running runner uses the new release once it runs the new code.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
