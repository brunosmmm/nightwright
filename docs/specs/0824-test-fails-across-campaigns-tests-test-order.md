---
id: SPEC-0824
title: "Order scout tests: a scout thread left by another test no longer fails them"
short_title: "Stop the order scout tests flaking"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2008
parent: none
kind: feature
tags: [tests, queue]
---

## Context

`tests/test_order_scout_integration.py::test_tick_starts_none_without_auto_or_without_a_runner`
failed or flaked in the integration gate of 13 campaigns on 2026-12-27 (IDEA-2008). The test's
own body is not what fails.

What the gate logs show:

- The failure is an `ERROR at setup`, in the file's autouse fixture `_no_leftover_scout`. It
  joins every live thread named `nw-order-scout` and gives up after 60 s:
  `AssertionError: thread still running after 60s`.
- The same error hits a run of other tests of that file in the same xdist worker (1 to 11 per
  gate). In the 13 gate logs counted, the number of `ERROR` lines of this file equals the number
  of `ERROR` lines of the whole run.

So a scout thread that was already running when those tests began did not end, and each following
test of the file waited 60 s for it and failed. The logs do not name the test that started it.

How a test can start one without meaning to: `agentic.ordering.scout.auto` is on by default, and
`ordering_store.on_tick` (`src/nightwright/agentic/ordering_store.py:240`) calls
`ordering_scout.start` after a refresh in any runner that has `runner_since`. `start` runs a model
call in a daemon thread that nobody waits for. A test of any other file that runs the queue runner
in process can therefore leave such a thread on its xdist worker, where it uses that test's fake
runner script (or, with no fake runner configured, the `claude` runner).

## Goals / Non-goals

**Goals**
- No test outside the scout's own integration file starts a background scout call in the test
  process by default.
- A scout thread that is already running when a scout test starts does not fail or delay it.

**Non-goals**
- No change to the product: `auto` stays on by default, and `ordering_scout` and `on_tick` are not
  edited.
- Finding which test started the stuck thread. Both changes hold whichever it was.
- Runners that a test starts as a separate process: their threads cannot reach the test process.

## Decision

Fix the tests in two places. `tests/conftest.py` replaces `ordering_scout.start` with a no-op for
every test, and `tests/test_order_scout_integration.py` opts out of that. The same file counts
only the scout threads that started after the current test began, and no longer joins the others.

## Design

### No background scout by default (`tests/conftest.py`)

A new autouse fixture `_no_background_scout(monkeypatch)` sets
`nightwright.agentic.ordering_scout.start` to a function `(cfg, facts)` that returns `None`.

It replaces the function and not `DEFAULTS["auto"]`, so the settings a test reads stay the real
ones (`tests/test_order_scout.py::test_settings_defaults_and_invalid_values` asserts `auto` is
true). `on_tick` looks `SC.start` up on the module at call time, so the replacement reaches it.

`tests/test_order_scout_integration.py` defines a fixture of the same name that does nothing.
pytest uses the closest definition, so the real `start` runs in that file.

### Only this test's threads (`tests/test_order_scout_integration.py`)

- A module-level set holds the scout threads that were running when the current test began.
  `ignore_running_scouts()` refills it with every live thread named `nw-order-scout`.
- `scout_threads()` returns the live `nw-order-scout` threads that are not in that set. `finish`
  and the assertions use it unchanged, so they see only this test's calls.
- The autouse fixture `_no_leftover_scout` calls `ignore_running_scouts()` instead of joining.

Each test has its own data directory, so a thread left from elsewhere holds another call lock and
does not stop this test's calls.

```nw-picture
part: Queue
picture: none
```

## Alternatives considered

- **A longer join bound** — the thread stayed alive through up to 11 waits of 60 s, so a longer
  wait only makes the gate slower.
- **Only filter the threads in the scout file** — other tests would keep starting background model
  calls that nobody waits for.
- **A bound or a join for the scout thread in the product** — no log shows a fault in the product;
  the runner is meant not to wait for this call.

## Acceptance criteria

- [x] With the shared fixtures of `tests/conftest.py`, `ordering_scout.start` returns `None` and
      starts no thread, even with `auto` at its default and entries missing.
- [x] `tests/test_order_scout_integration.py` still runs the real `start`: its tick tests that
      expect a call pass.
- [x] While a thread named `nw-order-scout` that the test did not start is blocked, a test of
      that file does not count it, its own tick starts one call, and `finish` returns without
      waiting for the blocked thread.
- [x] The autouse fixture of that file joins no thread.
- [x] No file under `src/` changes.

## Test plan

- **Automated tests:**
  - `tests/test_order_scout.py` (tier `fast`, already marked), new
    `test_the_shared_fixtures_start_no_background_scout`: build facts with missing entries, a
    config with a temporary `data_dir` and the runner `fake`, and replace `SC.call` with a
    recorder. `SC.start(cfg, facts)` returns `None`, no new `nw-order-scout` thread exists and the
    recorder was not called.
  - `tests/test_order_scout_integration.py` (tier `integration`, already marked), new
    `test_a_scout_left_running_elsewhere_is_not_counted`: start a daemon thread named
    `nw-order-scout` that waits on an event, call `ignore_running_scouts()`, assert
    `scout_threads() == []`, tick with a `Held` runner, assert one thread of its own, `finish` it
    and assert the blocked thread is still alive. Set the event and join that thread in a
    `finally`.
  - The existing tests of both files pass, among them
    `test_tick_starts_none_without_auto_or_without_a_runner`.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.
- **Regression guard:** run `tests/test_order_scout.py`, `tests/test_order_scout_integration.py`
  and `tests/test_order_drop_wait_integration.py`; the project's gates pass.

### Test record (2026-12-28)

- `uv run pytest -q tests/test_order_scout.py tests/test_order_scout_integration.py
  tests/test_order_drop_wait_integration.py`: 50 passed.
- `python3 tools/test_tiers.py --check`: exit 0.
- AC1: `tests/test_order_scout.py::test_the_shared_fixtures_start_no_background_scout` (fails with
  the replacement in `conftest.py` removed).
- AC2: `tests/test_order_scout_integration.py::test_tick_calls_off_its_thread_and_refreshes_on_the_answer`.
- AC3: `tests/test_order_scout_integration.py::test_a_scout_left_running_elsewhere_is_not_counted`.
- AC4: `tests/test_order_scout_integration.py::test_the_file_fixture_ignores_an_earlier_scout_without_joining_it`
  (errors at setup with a join put back in the fixture).
- AC5: `git diff --stat` lists only files under `tests/` and `docs/`.
- The affected tests were left to gating.

### As shipped

As designed. Added beyond the Test plan:
`test_the_file_fixture_ignores_an_earlier_scout_without_joining_it`, whose module-scoped fixture
starts a blocked thread before the autouse fixtures run, as a leftover thread would.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
