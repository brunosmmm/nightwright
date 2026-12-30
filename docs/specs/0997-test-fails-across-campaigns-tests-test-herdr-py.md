---
id: SPEC-0997
title: "The run pane viewer test: an isolated child, and a report when it hangs"
short_title: "Viewer test hangs in full runs"
status: done
owner: user
created: 2026-12-30
updated: 2026-12-30
source_idea: IDEA-2467
parent: none
kind: feature
tags: [tests, herdr, flaky]
---

## Context

`tests/test_herdr.py::test_typed_command_runs_the_campaign_viewer` starts the command that nw types
into a herdr run pane ([SPEC-0366](./0366-herdr-run-tabs-one-tab-per-campaign-named-after.md)) and
waits for the viewer to print `waiting for the next run`. It failed or flaked in 12 campaigns from
2026-12-27 to 2026-12-29 (IDEA-2467).

What the gate logs show (for example gate 5 of IDEA-2442-20261229-bba9 and gate 1 of
MERGE-20261229-9be6):

- The line did not appear within 120 s. After that the viewer did not end within 30 s of SIGTERM.
- In all five full-suite logs that have timing lines (19 workers, more than 2000 tests) the test
  took 150 s. In runs of one or a few tests it took 1.2 to 1.4 s. It passes alone in a checkout.
- The cause is **not known**. The logs hold neither what the viewer printed nor its stderr:
  `proc.wait(timeout=30)` raises `TimeoutExpired` before anything reports them, and the child is
  left running.

What the test does that can tie the child to the machine and the run around it:

- It drops every `NW_` variable, including `NW_CACHE_DIR` and `NW_ORG_CACHE_DIR`, which
  `tests/conftest.py` sets so that no test subprocess reads or writes the user's cache
  ([SPEC-0652](./0652-nw-idea-commands-take-about-20-s-each-every-call.md), SPEC-0695). The child uses the
  worker user's real home and cache.
- The child starts in pytest's working directory, so it reads this repository's specs and git state
  to name the campaign.
- stderr is a pipe that nothing reads while the child runs, so a child that writes much to it blocks.

## Goals / Non-goals

**Goals**
- The viewer child of the test reads and writes nothing outside the test's temporary directory,
  apart from the code it runs.
- A viewer that does not become ready, or does not end, fails the test with enough to find the
  cause, and leaves no process behind.

**Non-goals**
- Raising the waits, retrying the test, skipping it or moving it to another tier.
- Changing what the run pane viewer prints or how nw types it into the pane.
- Other flaky tests.

## Decision

Run the test's viewer in its own home, cache and working directory, with stderr going to a file.
When it does not become ready or does not end, fail with its output, its stderr, its signal state
and its Python stack, and kill it. If the report or a repeated local run shows a cause in `src/`,
fix it there too.

## Design

All changes are in `tests/test_herdr.py`, which keeps its one `integration` marker.

**The child's environment.** Built by one helper used by the test:

- Start from `os.environ` without `HERDR_*` and `NW_*`, **except** `NW_CACHE_DIR` and
  `NW_ORG_CACHE_DIR`, which stay.
- Remove `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_CACHE_HOME` and `XDG_STATE_HOME`.
- Set `HOME` to a new folder under `tmp_path`, `COLUMNS=200` and `PYTHONFAULTHANDLER=1`.
- `cwd` is `tmp_path`.

The command is still `RPN.tail_command(cfg, cid)`, unchanged, run as
`/bin/sh -c "ulimit -c 0; exec <command>"` (no core file from the abort below).

**Running it.** One helper takes the command, the environment, the folder, the text that means
ready, the two waits (defaults: 120 s to be ready, 30 s to end after SIGTERM) and an optional
started text. It runs whatever command it is given in the `/bin/sh -c` form above. With a started
text, it first waits up to 120 s for that text on stdout, and the ready bound counts from there, so
a test with a short ready bound does not depend on how fast its child starts:

1. stdout is read by a thread as now; stderr goes to a file under the folder.
2. It waits until the ready text appears **or the process ends**.
3. Ready and still running: it sends SIGTERM and waits for the end.
4. Not ready, or not ended: while the process is alive it reads the `State`, `SigBlk`, `SigIgn` and
   `SigCgt` lines of `/proc/<pid>/status` (left out where that file does not exist), then sends
   SIGABRT, which makes `faulthandler` write the Python stack of every thread to stderr even when
   the main thread is stuck in C code. After 10 s it sends SIGKILL. It then raises `AssertionError`
   holding the failed step, the return code, the status lines, the last 4000 characters of stdout;
   of stderr, the text from `Fatal Python error` on, cut at its end to 16000 characters (the stacks
   come first, innermost call first), and the last 4000 characters before it; when there is no
   `Fatal Python error`, the last 4000 characters of stderr.
5. On every way out, an exception included, the child is killed if still alive and then reaped.

The test keeps its present assertions on the successful run: still running when ready, return code
130, output starting with the clear code, the run's transcript lines.

**The cause.** The implementer runs `tests/test_herdr.py` with parallel workers
(`uv run pytest -q tests/test_herdr.py -n 19`) to try to reproduce the hang with the report in
place. A cause found in `src/` is fixed there, with a test in `tests/test_herdr.py`; otherwise no
file under `src/` changes. `### As shipped` says whether the hang was reproduced, and the cause if
it was found.

The isolation removes what the child shared with the machine, but it is not proven to end the hang.
It could also hide a fault of the real pane viewer, which does read the user's home and repository:
see *Split remainders*.

```nw-picture
part: Command line and terminal app
picture: none
```

## Alternatives considered

- **Longer waits.** The viewer is ready in about a second when it works; the failures print nothing
  in 120 s.
- **A retry or a flaky mark.** Keeps a 150 s hang in full runs and hides the cause.
- **Call `follow_campaign` in-process.** Already covered by the next test in the module; this one
  exists to prove that the typed command runs.
- **Only add the report, change nothing else.** Leaves the test reading the worker user's cache,
  against SPEC-0652, and failing until someone acts on the next report.

## Acceptance criteria

- [x] The viewer test gives its child a `HOME` and working directory under `tmp_path`, keeps
      `NW_CACHE_DIR` and `NW_ORG_CACHE_DIR`, passes no `XDG_*_HOME` of the four named and no other
      `NW_` or `HERDR_` variable, and sends the child's stderr to a file.
- [x] A child that is ready and ignores SIGTERM makes the helper raise `AssertionError` whose text
      holds the child's stdout, the `SigIgn` line and the Python stack, and the child is reaped.
- [x] A child that stays alive and never prints the ready text makes the helper raise
      `AssertionError` after the ready bound, naming that step and holding the child's stderr and
      Python stack, and the child is reaped. With a stack dump longer than 4000 characters, the
      report still holds `Fatal Python error` and the innermost frame.
- [x] A child that ends before it is ready makes the helper raise `AssertionError` with its return
      code and stderr, without waiting out the ready bound.
- [x] `test_typed_command_runs_the_campaign_viewer` passes with its present assertions.
- [x] `### As shipped` says whether the hang was reproduced, and the cause if it was found.
- [ ] (post-merge) The viewer test passes in full integration gate runs after the merge. Check:
      read the `*-pytest-integration.log` files under the campaigns' `gates/` folders written after
      the merge whose `timing: workers=` line reports more than 2000 tests; none of the first five
      lists `test_typed_command_runs_the_campaign_viewer` as `FAILED`. Fewer than five such logs is
      no data.

## Test plan

- **Automated tests** (`tests/test_herdr.py`, `pytestmark = pytest.mark.integration` as now):
  - `test_typed_command_runs_the_campaign_viewer`: uses the two helpers; also asserts the
    environment and folder it passes (first criterion) and that the stderr file exists.
  - A test with a Python child that ignores SIGTERM, prints a ready text and sleeps, run with a
    short end bound: asserts the report's stdout, `SigIgn` line (on Linux), `Fatal Python error`
    stack and that the child was reaped.
  - A test with a Python child that ignores SIGTERM, writes to stderr, prints a started text and
    sleeps without printing the ready text, in a function `innermost` reached through 90 recursive
    calls (a dump longer than 4000 characters), run with a short ready bound: asserts the failed
    step, the stderr text, the `Fatal Python error` stack, `in innermost` and that the child was
    reaped.
  - A test with a Python child that writes to stderr and exits 3 before the ready text: asserts
    the return code and the stderr text in the report.
- **Manual verification:** `uv run pytest -q tests/test_herdr.py -n 19`, run several times; note
  the result under `### Test record`.
- **Regression guard:** `uv run pytest -q tests/test_herdr.py`, `python3 tools/test_tiers.py
  --check` exits 0, and the project's gates pass.

### Test record (2026-12-30)

- `uv run pytest -q tests/test_herdr.py`: 63 passed, 2 skipped (the opt-in real-herdr tests).
- `uv run pytest -q tests/test_herdr.py -n 19`, 8 runs on an 8-CPU computer: 63 passed, 2 skipped
  each time. The viewer test took 3.5 to 8.8 s.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0.
- The affected tests and the project's other gates are left to gating.
- After the first gate run, `_run_child`'s two numeric thread joins became `waits.until` polls (the
  SPEC-0269 wait guard). `uv run pytest -q tests/test_test_waits.py tests/test_herdr.py`: 68 passed,
  2 skipped.

Tests per criterion, all in `tests/test_herdr.py`:

- AC1: `tests/test_herdr.py::test_typed_command_runs_the_campaign_viewer`
- AC2: `tests/test_herdr.py::test_child_report_when_ready_but_deaf_to_sigterm`
- AC3: `tests/test_herdr.py::test_child_report_when_alive_and_never_ready`
- AC4: `tests/test_herdr.py::test_child_report_when_it_ends_before_ready`
- AC5: `tests/test_herdr.py::test_typed_command_runs_the_campaign_viewer`
- AC6: the `### As shipped` section below.
- Other paths: `test_child_report_when_it_had_ended_after_ready`,
  `test_child_that_survives_sigabrt_is_killed`, `test_child_is_reaped_when_the_wait_raises`,
  `test_child_report_parts`.

### As shipped (2026-12-30)

- The hang was **not reproduced** (8 runs of the module with 19 workers), so its cause is **not
  known**. No file under `src/` changed. The next failure in a full run reports the viewer's
  output, signal state and Python stack.
- Built as designed, in `tests/test_herdr.py` only: `_viewer_env` builds the child's environment
  and `_run_child` runs it.

## Rollout / migration

Test-only unless a cause in `src/` is found. No data moves.

## Split remainders

- IDEA-2474 — Find the cause of the viewer's hang — If this spec's As shipped does not name the cause, use the test's new report to find why the viewer printed nothing and ignored SIGTERM in full parallel runs, and whether the real run pane viewer can hang the same way; if it does name it, nothing is left to do. (needs: this)

## Post-merge checks

- AC7 — pending — IDEA-2467-20261230-44cc — read the `*-pytest-integration.log` files under the campaigns' `gates/` folders written after the merge whose `timing: workers=` line reports more than 2000 tests; none of the first five lists `test_typed_command_runs_the_campaign_viewer` as `FAILED`. Fewer than five such logs is no data.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
