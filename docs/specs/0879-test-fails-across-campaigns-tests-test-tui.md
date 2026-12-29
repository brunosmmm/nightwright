---
id: SPEC-0879
title: The terminal app's reload tests wait for the startup reload before they act
short_title: "Fix the flaky TUI reload tests"
status: proposed
owner: user
created: 2026-12-29
source_idea: IDEA-2205
parent: none
kind: feature
---

## Context

`tests/test_tui_resilience.py::test_overlapping_reload_async_coalesces` failed or flaked in six
campaigns. The gate logs read for this spec (IDEA-2156 gate 3 and IDEA-2025 gate 3) show
`assert 0 == 1` on `len(calls) == 1`: the patched board load was never called.

The cause is a race in the test. `IdeaDesk.on_mount` schedules `reload`
(`src/nightwright/tui/app.py:488`), which runs `_reload_async` in a worker and loads the board on an
executor thread. The test's one `await pilot.pause()` does not wait for that thread. When the
startup reload is still running, `_reload_in_flight` is set, so both of the test's `_reload_async`
calls return at once (`src/nightwright/tui/app.py:536`) and nothing calls the patched load. A loaded
test box makes the startup load slow enough for this.

Two other tests in the same module start a reload right after the same single pause and so have the
same race: `test_manual_reload_does_not_block_the_event_loop` and
`test_concurrent_poll_ticks_only_run_one_reload`.

The product code behaves as SPEC-0129 and SPEC-0134 say: a reload that overlaps another is skipped.

```nw-picture
part: Command line and terminal app
picture: none
```

## Goals / Non-goals

**Goals**
- The three reload tests give the same result however slow the startup load is.
- A test reproduces the slow startup load on every run, so the race cannot come back unnoticed.

**Non-goals**
- Changing the terminal app: the in-flight guard, the startup reload and the change poll stay as
  they are.
- Changing how gates detect or report flaky tests.

## Decision

Fix the tests, not the app. In `tests/test_tui_resilience.py`, the three reload tests wait until the
startup reload has finished before they patch the load, change the org files or start a reload of
their own. The wait polls a condition with `pilot_until` (SPEC-0269); it is not a longer sleep. A
new test makes the startup load slow on purpose and checks that overlapping reloads still load once.

## Design

All changes are in `tests/test_tui_resilience.py`.

A module helper holds the wait:

```python
async def _startup_loaded(pilot, app):
    """Wait for the reload that on_mount schedules (SPEC-0879)."""
    assert await pilot_until(
        pilot, lambda: app._org_signature is not None and not app._reload_in_flight)
```

`_org_signature` starts as `None` and `_reload_async` sets it only after it has loaded and painted,
so the condition is false both before the startup reload has started and while it runs.
`pilot_until` is already imported by the module.

The three tests named in Context call `await _startup_loaded(pilot, app)` in place of their
`await pilot.pause()`, before anything else they do inside `run_test`.

The new test, `test_overlapping_reload_async_waits_out_a_slow_startup_load`, patches
`ideas_board.load_board` before `run_test` with a wrapper that sleeps 0.5 s and then calls the real
load, so the startup reload is certainly still running after one pause. It then calls
`_startup_loaded`, patches the counting load, starts two overlapping `_reload_async` calls and
asserts that the counting load ran exactly once. The 0.5 s sleep only makes the startup slow; no
assertion depends on it being long enough for something to finish.

If a test still fails after the wait, the implementer looks for the second source of the reload and
fixes the test for it. The expected counts stay `== 1`; they are not relaxed.

## Alternatives considered

- **A longer pause or sleep after mount** — still a race on a loaded box, and SPEC-0269 forbids it.
- **Assert `len(calls) <= 1`** — passes when nothing is loaded, so it no longer tests coalescing.
- **Queue a second reload in the app when one is in flight** — changes product behavior and would not
  stop the startup reload from overlapping the test's calls.

## Acceptance criteria

- [ ] `test_overlapping_reload_async_coalesces`, `test_manual_reload_does_not_block_the_event_loop`
      and `test_concurrent_poll_ticks_only_run_one_reload` each wait through `_startup_loaded` before
      they patch the load, change the org files or start a reload.
- [ ] `test_overlapping_reload_async_waits_out_a_slow_startup_load` exists, delays the startup load,
      and asserts that two overlapping reloads call the load exactly once.
- [ ] The new test fails with `0 == 1` when its `_startup_loaded` call is replaced by
      `await pilot.pause()`, and passes with the call in place.
- [ ] No assertion of the three existing tests is removed or weakened.
- [ ] No file under `src/` changes.

## Test plan

- **Automated tests:** `uv run pytest -q tests/test_tui_resilience.py` passes. The module keeps its
  one `pytestmark = pytest.mark.tui` marker and adds no second one;
  `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** replace the new test's `_startup_loaded` call with `await pilot.pause()`,
  run `uv run pytest -q tests/test_tui_resilience.py -k slow_startup`, see it fail with `0 == 1`,
  restore the call and see it pass. Record both results under `### Test record`.
- **Regression guard:** the other tests of `tests/test_tui_resilience.py` still pass; the project's
  gates pass.

## Rollout / migration

None: the change is to tests only.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
