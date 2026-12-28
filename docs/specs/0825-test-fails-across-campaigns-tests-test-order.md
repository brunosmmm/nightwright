---
id: SPEC-0825
title: Tests start no background order scout unless they are the order scout's own
short_title: "No stray order scout in tests"
status: done
kind: feature
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2007
parent: none
tags: [tests, flaky]
---

## Context

IDEA-2007 reports two tests that failed or flaked in many campaigns:
`tests/test_order_scout_integration.py::test_tick_does_not_retry_a_failed_call_on_unchanged_facts`
and `::test_tick_is_not_stopped_by_an_error_of_the_call`.

The gate logs that were read (IDEA-1736 gate 5, IDEA-1967 gate 5, IDEA-1984 gate 2) show that the
two tests are not at fault. Several tests of that module error at **setup**, in the autouse fixture
`_no_leftover_scout`, with `thread still running after 60s`: an earlier test on the same xdist
worker left an `nw-order-scout` thread alive.

Where that thread comes from, reproduced on 2026-12-28:

- A runner tick starts an order scout call after a refresh of the order record
  (`ordering_store.on_tick` calls `ordering_scout.start`). `auto` is on by default.
- The scout picks its own backend with `runner.select_runner`; it does not use the runner object a
  test passes to `queue.run`.
- Tests that run a real runner loop with the `claude` kind and the stand-in
  `tests/fixtures/fake_claude.py` therefore start a scout run as well, and end without waiting for
  it. Six tests of `tests/test_agentic_exit_paths.py` left such a thread still inside
  `ClaudeRunner._wait`.
- After `test_once_and_max_ticks_detach[kw1]` the thread was still alive 75 s later, with no
  stand-in process left to be seen. It was still waiting on a run whose test directory pytest had
  removed.

Other test modules use the same stand-in and runner loop (`test_agentic_adopt`,
`test_agentic_queue_restart`, `test_private_tmp` and others), so a fix in one module would leave
the next one to break the same way.

## Goals / Non-goals

**Goals**
- No test starts a background order scout by accident.
- The two named tests, and the rest of their module, stop failing because of another module.

**Non-goals**
- Changing how the order scout or `ClaudeRunner` behaves in a real runner. There the run directory
  stays in place, and no failure of this kind is reported.
- Longer waits or reruns for the failing tests.

## Decision

The test suite turns the background order scout off by default: a shared autouse fixture in
`tests/conftest.py` replaces `ordering_scout.start` with a stub that starts nothing. The order
scout's own integration module overrides the fixture and keeps the real function. No file under
`src/` changes.

## Design

1. `tests/conftest.py`: a new autouse fixture `_no_background_order_scout(monkeypatch)` that does
   `monkeypatch.setattr(ordering_scout, "start", lambda cfg, facts: None)`. The import of
   `nightwright.agentic.ordering_scout` is inside the fixture. Its docstring says why: the thread
   outlives its test and fails later tests on the same xdist worker.
2. `tests/test_order_scout_integration.py`: a fixture of the same name, `autouse=True`, that does
   nothing. pytest then uses it instead of the shared one, so these tests run the real `start`.
   `_no_leftover_scout` stays as it is.
3. New `tests/test_order_scout_isolation_integration.py`, with the module marker
   `pytestmark = pytest.mark.integration`. It imports the `env` and `pool` fixtures and the
   helpers it needs from `test_order_scout_integration`, and does **not** import the override.
   One test sets `auto` on, scripts an answer, ticks with a pool that has `runner_since` set, and
   asserts that no new `nw-order-scout` thread exists and that the runner journal has no
   `ordering_scout` line. The same queue and tick do start a call in the scout's own module, so
   the test fails if the shared fixture is removed.
4. `ordering_store.on_tick` calls `SC.start` as a module attribute, so the stub takes effect for
   every runner loop that runs inside the test process. A runner started as a subprocess is not
   covered and needs no cover: its daemon thread ends with that process.

```nw-picture
part: Tests
picture: none
```

## Alternatives considered

- **Join or stop the thread in `test_agentic_exit_paths.py`** — fixes one source; every other
  module with a runner loop can leak the same way.
- **Set `agentic.ordering.scout.auto: false` in each test config** — tests build configs in many
  places, and a new one would forget it.
- **Change `ordering_scout.DEFAULTS` for tests** — also changes what the settings tests read, and a
  config that sets `auto: true` would still start a thread.
- **Make the scout use the runner loop's runner object** — a product change for a test-only
  problem.
- **A longer bound in `_no_leftover_scout`** — the thread may not end at all once its run
  directory is gone.

## Acceptance criteria

- [x] `tests/conftest.py` has the autouse fixture `_no_background_order_scout`, which makes
      `ordering_scout.start` start nothing for every test that does not override it.
- [x] `tests/test_order_scout_integration.py` overrides that fixture, and all its tests pass,
      including the two tests named in IDEA-2007.
- [x] In a module that does not override the fixture, a runner tick on a queue with missing scout
      entries and `auto` on starts no `nw-order-scout` thread and journals no `ordering_scout`
      line (`tests/test_order_scout_isolation_integration.py`).
- [x] One serial pytest process that runs `tests/test_agentic_exit_paths.py` and then
      `tests/test_order_scout_integration.py` passes with no setup error.
- [x] No file under `src/` changes.
- [x] `python3 tools/test_tiers.py --check` exits 0.

## Test plan

- **Automated tests:**
  - `uv run pytest tests/test_order_scout_isolation_integration.py tests/test_order_scout_integration.py`
    passes.
  - `uv run pytest tests/test_agentic_exit_paths.py tests/test_order_scout_integration.py` (no
    `-n`, so both share one process, in this order) passes. This is the reproduction of the
    failure.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** run the new isolation test once with the body of the shared fixture
  disabled and see it fail, then restore the fixture. Note the result under `### Test record`.
- **Regression guard:** the order scout's own tests keep running the real `start`; the project's
  gates pass.

### Test record (2026-12-28)

- `uv run pytest tests/test_order_scout_isolation_integration.py tests/test_order_scout_integration.py`:
  16 passed.
- `uv run pytest tests/test_agentic_exit_paths.py tests/test_order_scout_integration.py` (serial,
  one process): 59 passed, no setup error.
- `python3 tools/test_tiers.py --check`: exit 0.
- Manual: with the body of `_no_background_order_scout` disabled, the isolation test failed (an
  `ordering_scout` line was in the runner journal); with the fixture restored it passed.
- AC1, AC3: `tests/test_order_scout_isolation_integration.py::test_a_tick_starts_no_background_scout`.
- AC2: `tests/test_order_scout_integration.py`, including
  `::test_tick_does_not_retry_a_failed_call_on_unchanged_facts` and
  `::test_tick_is_not_stopped_by_an_error_of_the_call`.
- AC4: the serial run above.
- AC5: `git diff --stat` shows no file under `src/`.
- AC6: the `test_tiers.py --check` run above.
- The affected tests and the regression suites were left to gating.

## Rollout / migration

None. The change is in tests only and takes effect on merge.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual step performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
