---
id: SPEC-0823
title: A test's order scout call no longer outlives it and fails the scout tests
status: done
owner: user
kind: feature
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2009
parent: none
---

## Context

`tests/test_order_scout_integration.py::test_list_and_apply_call_no_model` failed or flaked in the
integration gate of twelve campaigns (IDEA-2009). The test itself is not at fault. In the gate logs
it is an error at setup, not a failed assertion: the module's autouse fixture `_no_leftover_scout`
joins every `nw-order-scout` thread of the process, and one thread is still running after 60s. In
the log of IDEA-2003 gate 2 all ten errors are tests of that module, waiting on the same thread.

The thread comes from an earlier test on the same xdist worker. A diagnostic run of the
integration modules that drive the queue loop found scout calls started by tests in
`tests/test_agentic_exit_paths.py` still alive after their test ended, inside
`ClaudeRunner._wait` (`src/nightwright/agentic/runner.py`). The chain is:

1. `agentic.ordering.scout.auto` is on by default, so a tick of a test's queue loop starts a scout
   call in a daemon thread (`ordering_store.on_tick`, `ordering_scout.start`).
2. Those tests set the runner to `claude` with `tests/fixtures/fake_claude.py` on `PATH`, so the
   call is a real detached run of the fake. Nothing in the test stops it or waits for it.
3. pytest removes a passing test's temp folder, and with it the run folder.
4. Read from the code: with the folder gone the run's status is `unclaimed`, and a wait without
   hooks (the scout passes none) polls on that for ever.

So the thread never ends, and every later test that joins scout threads in that process errors.
Step 4 is also a small product fault: an attached run whose folder is removed never returns, and
for the scout it keeps `ordering_scout_call.lock` held until the process ends.

## Goals / Non-goals

**Goals**
- No test starts an order scout call unless it is a test of that call.
- An attached run whose run folder is removed ends with an error.

**Non-goals**
- Changing the default of `agentic.ordering.scout.auto` or what the runner's tick does.
- Changing how a campaign's own runs (the ones with hooks) wait, detach or are adopted.
- Changing the bound of `tests/waits.py`.

## Decision

Stop the leak where it starts: the test suite turns the tick's scout start off by default, and the
scout's own test module turns it back on. Separately, `ClaudeRunner._wait` raises when an attached
run's folder no longer exists, so such a thread can never poll for ever.

```nw-picture
part: Agent runs
picture: none
```

## Design

**Suite default (`tests/conftest.py`).** A new autouse fixture `_no_tick_scout` imports
`nightwright.agentic.ordering_scout` and monkeypatches its `start` with a function that returns
None. It patches `start`, not `DEFAULTS`: `tests/test_order_scout.py` asserts the defaults, and
`ordering_store.on_tick` looks `start` up on the module at each call.

**The scout's tests (`tests/test_order_scout_integration.py`).** The module defines a fixture of
the same name, `_no_tick_scout`, that does nothing, which overrides the conftest one, so its tick
tests start real calls as today. `_no_leftover_scout` stays as it is. A later test module that
needs the tick's call overrides the fixture the same way; the conftest docstring says so.

A test that runs the queue in a subprocess is not patched and needs no change: the daemon thread
ends with that process.

**The wait (`src/nightwright/agentic/runner.py`, `ClaudeRunner._wait`).** In the loop, before the
run's status is read: when `hooks is None` and `run_dir` is not a directory, raise
`FileNotFoundError` naming the folder. The existing handler of `run` applies. `ordering_scout.call`
already catches the error, stores no answer and journals the call as `failed`, and the call lock is
released. Runs with hooks are not touched.

## Alternatives considered

- **Make `_no_leftover_scout` ignore threads of other tests** — the ten errors would stop, but the
  thread would go on polling for the rest of the worker's life and the tick tests count threads.
- **Terminate the scout run in the `world` fixture's teardown** — covers one fixture. Any other test
  that ticks a queue loop with two queued campaigns can leak the same way.
- **A longer join bound** — the thread never ends, so no bound is long enough.

## Acceptance criteria

- [x] With the suite's default fixtures, a tick of a runner with scout entries missing makes no
      scout call (`test_the_suite_default_starts_no_scout_call`).
- [x] An attached `ClaudeRunner` run whose run folder is removed while its child still runs raises
      `FileNotFoundError` within the test wait bound
      (`test_an_attached_run_ends_when_its_folder_is_removed`).
- [x] `tests/test_agentic_exit_paths.py` followed by `tests/test_order_scout_integration.py` in one
      serial process passes with no errors.
- [x] The tick tests of `tests/test_order_scout_integration.py` still start scout calls and pass,
      and `tests/test_order_scout.py` passes unchanged.
- [x] `tests/test_agentic_adopt.py`, which covers runs with hooks, passes unchanged.
- [x] `python3 tools/test_tiers.py --check` exits 0.

## Test plan

- **Automated tests:** a new `tests/test_order_scout_leak_integration.py` with
  `pytestmark = pytest.mark.integration`.
  - `test_the_suite_default_starts_no_scout_call`: with the `env` and `pool` fixtures and the
    `tick`, `scout_threads` and `calls` helpers imported from `test_order_scout_integration` (not
    its override of `_no_tick_scout`), tick once, join any scout thread with `waits.join`, and
    assert that `calls(env)` is empty. Without the conftest fixture the journal holds a call.
  - `test_an_attached_run_ends_when_its_folder_is_removed`: `claude` on `PATH` is a link to
    `tests/fixtures/fake_claude.py` with a long `FAKE_CLAUDE_SLEEP_S` and a
    `FAKE_CLAUDE_RELEASE` file outside the run folder. Run a request from `ordering_scout.request`
    with `ClaudeRunner` in a thread, wait with `waits.until` for `child.json`, keep its contents,
    remove the run folder, `waits.join` the thread and assert the `FileNotFoundError`. In a
    `finally`, write the release file and kill the child's process group, so no process is left.
- **The reported failure:**
  `uv run pytest -q -n 0 tests/test_agentic_exit_paths.py tests/test_order_scout_integration.py`
  passes. Record the result under `### Test record`.
- **Regression guard:**
  `uv run pytest -q tests/test_order_scout_leak_integration.py tests/test_order_scout.py tests/test_agentic_adopt.py`
  passes, and `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.

### Test record (2026-12-28)

- `uv run pytest -q tests/test_order_scout_leak_integration.py tests/test_order_scout.py tests/test_agentic_adopt.py`:
  59 passed.
- `uv run pytest -q -n 0 tests/test_agentic_exit_paths.py tests/test_order_scout_integration.py`:
  59 passed.
- `python3 tools/test_tiers.py --check`: exit 0.
- Each new test failed with its piece removed: the conftest patch, the folder check, and the
  `hooks is None` half of the check.
- AC1: `tests/test_order_scout_leak_integration.py::test_the_suite_default_starts_no_scout_call`
- AC2: `tests/test_order_scout_leak_integration.py::test_an_attached_run_ends_when_its_folder_is_removed`
- AC3: the serial run of the two modules above.
- AC4: the tick tests (`test_tick_*`) of `tests/test_order_scout_integration.py` and
  `tests/test_order_scout.py`.
- AC5: `tests/test_agentic_adopt.py`
- AC6: the tier check above.
- The affected tests were left to gating.

### As shipped

The product and fixtures are as designed. The tests differ from the plan in two ways:

- The removed-folder test also waits until the runner is polling in `_wait`, and asserts the new
  message. Waiting for `child.json` alone let the folder go while the runner was still waiting for
  the wrapper's claim, which ends in another `FileNotFoundError`, so the test passed without the
  check.
- `test_a_run_with_hooks_waits_on_without_its_folder` was added: no existing test failed when the
  check also applied to runs with hooks.

Merged onto SPEC-0824 / SPEC-0825, which landed first and each replace `ordering_scout.start` in
`tests/conftest.py` too. All three fixtures are kept, and
`tests/test_order_scout_integration.py` overrides all three. So removing `_no_tick_scout` alone no
longer makes `test_the_suite_default_starts_no_scout_call` fail, as the test record above says it
did on the branch before the merge.

## Rollout / migration

No data moves and no configuration changes. The runner change takes effect when the runner next
loads the code.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions (the project's gates pass).
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
