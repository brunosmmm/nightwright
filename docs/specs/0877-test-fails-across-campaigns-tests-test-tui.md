---
id: SPEC-0877
title: A board load that ends after the terminal app closes paints nothing
short_title: "No paint after the terminal app closes"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2204
parent: none
kind: feature
---

## Context

`tests/test_tui_fixture_harness.py::test_unshifted_copy_hides_closed_campaigns` flaked at the
`pytest-tui` gate of five campaigns and one merge on 2026-12-27 and 2026-12-28. Each failure is a
`WorkerFailed` from the `desk-reload` worker, with `NoMatches` for `#board` or for `#hint`.

The cause is in the app, not in the test. On mount, `IdeaDesk` starts a board load for the Ideas
tab, also when it opens on another tab (`src/nightwright/tui/app.py:488`). `_reload_async`
(`app.py:534`) loads in a thread and then paints. The test waits only for the Queue tab, so it can
close the app while the board load is still running. Textual marks the app as not running, then
removes the widgets one by one, and cancels the workers only afterwards. A load that ends in that
window paints into a partly removed screen:

- `paint` fails at `query_one("#board")` (`app.py:617`);
- or `#board` is still there, and `set_hint` fails at `query_one("#hint")` (`app.py:890`).

A person who quits `nw tui` before the board has loaded can hit the same window.
`_search_async` (`app.py:570`) has the same shape: it awaits a thread and then paints.
`_check_external_changes` already catches `NoMatches` for this reason, but the worker that
`reload` starts has no such protection.

## Goals / Non-goals

**Goals**
- A board load or a search that ends while the app is closing, or after it, does nothing and
  raises nothing.
- The named test no longer fails from this race.

**Non-goals**
- Changing the named test or its waits. It is right to close the app as soon as the Queue tab
  has loaded.
- The loaders of the other tabs and of the campaign detail screen. The failures of this test come
  from the Ideas tab's loader only.
- Other flaky tests, such as `tests/test_tui_mutations.py::test_questions_screen_survives_a_bad_index`,
  which also failed in one of the listed gate runs.
- Waiting for, or stopping, the loading thread when the app quits.

## Decision

`IdeaDesk._reload_async` and `IdeaDesk._search_async` ask `self.is_running` before they touch the
screen, and return when the app is not running. Textual sets it to false before it removes the
first widget, so the one check covers every partly removed state.

## Design

All changes are in `src/nightwright/tui/app.py`.

`_reload_async`:

- At the start, return when `not self.is_running`, next to the `_reload_in_flight` check. It reads
  `selected_id`, which queries `#board`.
- After the awaited load, return when `not self.is_running`, before `_adopt`, `set_hint` and
  `paint`. This applies to both outcomes: the load returned, or it raised `ValueError` or
  `OSError`.
- The `finally` block still clears `_reload_in_flight`.

`_search_async`:

- After the awaited search, return when `not self.is_running`, on both outcomes. The
  `search failed` hint therefore moves below this check. While the app runs, the order stays:
  the hint first, then the check that a newer query overtook this one.

The check is for the app's state, not for a widget. Looking for one widget is not enough: in the
`#hint` failures, `#board` was still there.

The blocking path (`_reload_blocking`, used when no event loop runs) does not change.

```nw-picture
part: Command line and terminal app
picture: none
```

## Alternatives considered

- **Make the test wait for the board load** — it hides the crash from the test and leaves it for a
  person who quits early.
- **Catch `NoMatches` around `paint`** — after full teardown the query can fail with another error
  type, and the catch would also hide a wrong widget id while the app runs.
- **Look for a widget before painting (as `QueueView._has_widgets` does)** — the screen can be
  partly removed, so one widget being there says nothing about the next one.

## Acceptance criteria

- [x] A `_reload_async` whose load returns after the app has closed raises nothing, calls neither
      `paint` nor `set_hint`, and leaves `_reload_in_flight` false.
- [x] The same holds when that load raises `ValueError` after the app has closed.
- [x] A `_reload_async` that starts after the app has closed raises nothing and does not load.
- [x] A `_search_async` whose search returns, or raises `ValueError`, after the app has closed
      raises nothing and calls neither `paint` nor `set_hint`.
- [x] While the app runs, board loads and searches paint as before: the tests of
      `tests/test_tui_resilience.py` and `tests/test_tui_search.py` pass.
- [x] `tests/test_tui_fixture_harness.py` passes, with no change to that file.

## Test plan

- **Automated tests:** add to `tests/test_tui_resilience.py` (it already has
  `pytestmark = pytest.mark.tui`; no second marker). Hold the load or the search on a
  `threading.Event`, so the order is fixed and no run depends on timing:
  1. Open the app with `run_test` and wait with `tests/waits.py` until the mount load is done.
  2. Replace `app._load` (or `app._load_hits`) with a function that signals it has started and
     then waits for the event. Start `app._reload_async()` (or `app._search_async(query)`) as a
     task and wait for the signal.
  3. Leave the `run_test` block, so the app is closed. Replace `app.paint` and `app.set_hint`
     with recorders, set the event and await the task.
  4. Assert that the task raised nothing and that nothing was recorded.

  Cases: load returns; load raises `ValueError`; search returns; search raises `ValueError`; and
  a `_reload_async` called after the app closed, with a `_load` that records its calls.
  Before the change these cases fail.
- **Run:** `uv run pytest tests/test_tui_resilience.py tests/test_tui_search.py tests/test_tui_fixture_harness.py`.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none; the held load reproduces the window.
- **Regression guard:** the existing tests in the three files, and the queue's gates.

### Test record (2026-12-29)

- `uv run pytest -q -n 4 tests/test_tui_resilience.py tests/test_tui_search.py tests/test_tui_fixture_harness.py`:
  43 passed. `tests/test_tui_fixture_harness.py` is unchanged.
- `python3 tools/test_tiers.py --check`: exit 0.
- With the change to `app.py` taken out, the five `*_after_close*` cases failed.
- The affected tests were left to gating.

Tests per criterion, all in `tests/test_tui_resilience.py` unless named:

- AC1: `tests/test_tui_resilience.py::test_board_load_ending_after_close_paints_nothing[returns]`
- AC2: `tests/test_tui_resilience.py::test_board_load_ending_after_close_paints_nothing[raises]`
- AC3: `tests/test_tui_resilience.py::test_reload_starting_after_close_does_not_load`
- AC4: `tests/test_tui_resilience.py::test_search_ending_after_close_paints_nothing[returns]` and `[raises]`
- AC5: the tests of `tests/test_tui_resilience.py` and `tests/test_tui_search.py`, among them
  `tests/test_tui_resilience.py::test_failures_still_reach_the_hint_while_the_app_runs` (added:
  the failure hints, and a failed search that a newer query overtook, while the app runs)
- AC6: `tests/test_tui_fixture_harness.py`

## Rollout / migration

None. No stored data or setting changes.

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
