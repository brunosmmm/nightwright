---
id: SPEC-0988
title: "Record that cheaper tests have not brought the integration job to 120 s, and print where its time goes"
short_title: "Show where integration time goes"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2407
parent: none
kind: feature
depends_on: [SPEC-0984, SPEC-0985]
---

## Context

IDEA-2407 asks to measure the `integration` job again after the other changes and to lower the
remaining per-test cost toward 120 s on 24 cpus, without dropping or weakening tests, or to record
why 120 s cannot be reached. The other changes are merged:
[SPEC-0984](./0984-cut-the-cpu-cost-of-the-integration-tests-toward.md),
[SPEC-0985](./0985-cut-the-git-process-starts-of-the-queue-tick-and.md) and
[SPEC-0987](./0987-cut-the-other-git-process-starts-of-the-queue.md).

```nw-picture
part: Tests
picture: none
```

### Measured on 2026-12-29

**The job after all three changes.** The `pytest-integration` close gate of IDEA-2405 ran on a tree
holding them (commit `218811d7`): 256.4 s on 20 cpus (`-n 19`), 2,214 CPU-seconds, 2,724 tests
passed, beside the other suites. This is one run.

**Before them.** Before [SPEC-0980](./0980-post-merge-check-ac9-of-spec-0703-failed.md) added
`--maxschedchunk=1`, close gates took 275 to 341 s, mostly near 300 s, for about 2,690 tests and
3,121 to 3,735 CPU-seconds. After that change and before the three CPU changes, one close gate took
234.5 s on 20 cpus (SPEC-0984). The latest run, 256.4 s, is not faster than that one. The last two
are single runs, but CPU cost has fallen by about 30% or more and no fall in job time shows that
can be credited to it.

**What the CPU numbers say.** The latest run kept 8.6 of its 20 cpus busy on average. On 24 cpus
(23 workers) its 2,214 CPU-seconds are 96 s per worker if spread evenly, plus collection (10.7 s
before SPEC-0984's filter, not measured on the gate box since). So CPU cost alone does not rule out
120 s. More workers alone would give at best 23/19 = 1.2 times (about 210 s). The job loses its
time elsewhere: tests waiting, contention with other work on the box, or workers idle while others
still run. The gate logs hold no per-test times, so which of these it is has not been measured.

**The costs the idea names:**

| Cost | What was found |
|---|---|
| Shell commands in tests | 519 of 40,040 process starts and 45 s of a 265 to 315 s sample (SPEC-0984). The shell itself is cheap; the time is in the commands the tests configure and check. |
| Repository and fixture setup | Setup phases are 131 s of 2,432 s summed test time, 5% (SPEC-0980). Repositories a test builds in its own body are not counted there and have not been measured apart. |
| Spec parsing | The repeated parsing was removed by SPEC-0984. The linter already uses the libyaml loader when there is one (SPEC-0699). What still uses the pure Python loader there is the picture check: 147 calls, 0.44 s of a 7.5 s lint of the whole corpus on a laptop, and few tests lint the whole corpus. |
| PyYAML with libyaml where the gates run | Gate logs show Python 3.12 and `uv.lock` holds PyPI's `cp312` manylinux wheel of PyYAML, which carries libyaml. This is inferred; the run has not reported it itself. The laptop (Python 3.15) has no libyaml. |

A serial sample on the laptop (8 cpus, four files of the queue, close, spec writer and herdr tests,
436 passed) took 104 s for 91 CPU-seconds, so there those tests are mostly bound by CPU.

## Goals / Non-goals

**Goals**
- Record what was measured and what it does and does not show about 120 s.
- Make every `integration` run say in its own log where its time went, and whether PyYAML there
  has libyaml.

**Non-goals**
- Dropping, skipping or weakening tests, or moving them to another tier.
- Changing product code under `src/`, or the gate commands, cpus or timeouts in `.nw/project.yaml`.
- A new time target. The 270 s target and its post-merge check stay with SPEC-0980.

## Decision

**120 s is not reached, and cutting more CPU cost from the tests is not expected to reach it on
its own. Whether 120 s can be reached is not known.** A cut of about 30% or more in CPU cost has
not shown as a shorter job (234.5 s before, 256.4 s after, one run each), the job uses less than
half of its cpus, and no large repeated cost is known among those the idea names. No existing test
and no product code is changed for speed.

The time lost beside CPU cost is not yet explained. To explain it, every run with `-m integration`
prints a short timing summary at its end, so ordinary gate runs record the evidence. Acting on it
is under *Split remainders*.

## Design

- **Helper `tests/timing_summary.py`.** A plugin object that collects test reports and writes the
  summary. It imports only the standard library, pytest and `yaml`.
- **Registration** (`tests/conftest.py`, in `pytest_configure`): registered only when
  `config.option.markexpr`, stripped, is exactly `integration` and the process is not an xdist
  worker (`config` has no `workerinput`). Under xdist the controller receives every worker's
  reports.
- **Collected.** For each report of `pytest_runtest_logreport`: its duration, added to its test
  (setup, call and teardown) and to its worker (`report.node.gateway.id`, or one worker in a serial
  run), and the time it arrived.
- **Printed** by `pytest_terminal_summary`, every line starting with `timing: `:

  ```
  timing: workers=19 wall=250.3s test-phase=232.1s tests=2724 summed=1650.2s busy=37%
  timing: last report per worker spread 40.2s; summed time per worker 60.1s to 210.0s
  timing: libyaml=yes python=3.12.16
  timing: slowest tests (setup+call+teardown):
  timing:   31.2s tests/test_x.py::test_y
  ```

  - `wall`: from session start to the summary. `test-phase`: from the first test's start (arrival
    of the first report minus its duration) to the last report. `wall` minus `test-phase` is
    start-up and collection.
  - `summed`: the durations of all reports. `busy`: `summed / (workers × test-phase)`.
  - `last report per worker spread`: the time between the first and the last worker to send its
    final report, 0 in a serial run.
  - `libyaml`: `yaml.__with_libyaml__`.
  - At most 30 slowest tests.
  - A run with no test reports prints nothing.
- **How to read it.** A low `busy` with a large spread means uneven distribution. `summed` far
  above the job's CPU-seconds (in the gate's `.json` record) means tests wait inside, on disk,
  locks, timers or a cpu.
- The summary changes no exit code, and no line of it may be read as a result by
  `gate_results.parse_pytest` (`src/nightwright/agentic/gate_results.py:97`). Test ids are printed
  after the `timing:` prefix, never after `FAILED` or `ERROR`.

## Alternatives considered

- **Cut more per-test cost now** - the last cuts did not show in the job's time, and no large
  repeated cost is known among those the idea names.
- **Add `--durations` to the gate command** - changes `.nw/project.yaml`, lists phases without
  workers, and says nothing about idle workers or libyaml.
- **Load the picture blocks with libyaml** - a product change for under half a second per
  full-corpus lint without libyaml, in a test set that rarely lints the whole corpus.
- **Record 120 s as impossible** - the CPU numbers do not support that.

## Acceptance criteria

- [x] A run with `-m integration` and xdist workers prints the `timing:` lines of the Design once,
      from the controller, with the worker count, the number of tests and at most 30 slowest tests
      in falling order.
- [x] `summed` is the sum of the setup, call and teardown durations of all reports, `busy` is
      `summed / (workers × test-phase)`, and a serial run reports `workers=1` and a spread of 0.
- [x] Nothing is printed for an empty mark expression or any expression other than `integration`,
      by an xdist worker, or by a run without test reports.
- [x] With the summary in the output, `gate_results.parse_pytest` gives the same counts and failing
      ids as without it, and the run's exit code is the same, for a green and for a red run.
- [x] A run of `tests/test_agentic_e2e.py` with `-m integration` on a worker box prints a
      `timing: libyaml=` line, and its value and the summary are recorded under `### Test record`.
- [x] No test is removed, skipped, deselected or moved to another tier, and no test's assertion,
      time budget or timeout is loosened. `src/` and `.nw/project.yaml` are unchanged.
- [x] (post-merge) The first three green full `pytest-integration` gate runs that print the summary
      report `libyaml=yes`. Check: in
      `~/.local/share/nightwright/agentic/campaigns/*/gates/*-pytest-integration.log`, take in
      start order the first three green runs of the whole tier (no test ids in the `cmd` of the
      matching `.json`) with a line starting `timing: workers=`. As evidence give, for each, the
      cpus, `duration_s` and CPU-seconds from the `.json`, `summed`, `busy`, the spread and the
      three slowest tests. Fewer than three such runs is no data.

## Test plan

- **Automated tests:** new `tests/test_timing_summary.py`, with
  `pytestmark = pytest.mark.fast`:
  - the sums, `busy`, spread, worker count and ordering from made-up reports with a fake clock,
    for two workers and for a serial run, and nothing for no reports;
  - registration from `tests/conftest.py`: registered for `integration` on a controller, not for
    `""`, `remote`, `integration or tree_guard` or a config with `workerinput`;
  - a small temporary project that uses the helper, run with `-n 2 -m integration`, green and with
    one failing test: the lines appear once, and `parse_pytest` and the exit code match a run of
    the same project without the helper.
- Run `tests/test_timing_summary.py`, `tests/test_collect_filter.py` and
  `tests/test_guard_registry.py`. They pass.
- **Manual verification:** with `nw gate test`, run
  `uv run pytest -q -n 4 -m integration tests/test_agentic_e2e.py` on a worker box and record the
  `timing:` lines under `### Test record`.
- **Regression guard:** the project's gates pass; `python3 tools/test_tiers.py --check` exits 0.

### Test record (2026-12-29)

- `uv run pytest -q tests/test_timing_summary.py tests/test_collect_filter.py
  tests/test_guard_registry.py`: 57 passed (laptop).
- `python3 tools/test_tiers.py --check`: exit 0.
- Manual step, `nw gate test` (GATEJOB-5828, passed, 40 tests, 37.2 CPU-seconds, 16 cpus
  requested): `uv run pytest -q -n 4 -m integration tests/test_agentic_e2e.py` printed
  `libyaml=yes`. The summary (the first 5 of its 30 slowest tests):

  ```
  timing: workers=4 wall=12.3s test-phase=10.2s tests=40 summed=38.6s busy=94%
  timing: last report per worker spread 0.8s; summed time per worker 9.4s to 10.2s
  timing: libyaml=yes python=3.12.16
  timing: slowest tests (setup+call+teardown):
  timing:   4.6s tests/test_agentic_e2e.py::test_sigterm_mid_run_leaves_state_and_releases_lease
  timing:   1.9s tests/test_agentic_e2e.py::test_e2e_triager_not_run_for_a_clean_pass_or_a_must_fix
  timing:   1.7s tests/test_agentic_e2e.py::test_e2e_review_fix_then_pass_merges
  timing:   1.5s tests/test_agentic_e2e.py::test_e2e_triage_fix_over_minor_findings_needs_no_loop
  timing:   1.5s tests/test_agentic_e2e.py::test_e2e_outbound_pr_hands_off
  ```

- The affected tests and the other suites are left to gating.
- AC1: `tests/test_timing_summary.py::test_a_run_prints_it_once_and_reads_the_same`,
  `::test_only_the_thirty_slowest_tests_are_listed_slowest_first`
- AC2: `::test_a_two_worker_run`, `::test_a_serial_run_is_one_worker_with_no_spread`,
  `::test_a_test_phase_of_no_length_gives_busy_zero`
- AC3: `::test_the_conftest_registers_nothing_elsewhere`,
  `::test_the_conftest_registers_it_for_an_integration_run`,
  `::test_a_run_without_the_mark_expression_prints_nothing`, `::test_nothing_is_written_without_reports`
- AC4: `::test_a_run_prints_it_once_and_reads_the_same[green]` and `[red]`
- AC5: the manual step above; `::test_without_libyaml_the_line_says_no` covers the other value.
- AC6: the diff adds `tests/timing_summary.py` and `tests/test_timing_summary.py` and four lines of
  registration in `tests/conftest.py`; no existing test, `src/` or `.nw/project.yaml` changed.

## Rollout / migration

No data moves. The change is in `tests/` only and applies to gates that run a tree holding it. To
remove the summary, delete the registration in `tests/conftest.py`.

## Split remainders

- IDEA-2417 — Find where the integration job loses time beside its CPU cost — use the timing summary of at least three full gate runs to tell uneven spread, waiting inside tests and contention on the box apart, then remove the cause toward 120 s on 24 cpus or record why it cannot be removed, without dropping or weakening tests (needs: this)

## Post-merge checks

- AC7 — passed 2026-12-30 — IDEA-2407-20261229-0612 — in `~/.local/share/nightwright/agentic/campaigns/*/gates/*-pytest-integration.log`, take in start order the first three green runs of the whole tier (no test ids in the `cmd` of the matching `.json`) with a line starting `timing: workers=`. As evidence give, for each, the cpus, `duration_s` and CPU-seconds from the `.json`, `summed`, `busy`, the spread and the three slowest tests. Fewer than three such runs is no data. — evidence: Whole-tier runs (cmd `... -m integration`, no test ids), ok:true, with `timing: workers=` and `timing: libyaml=yes python=3.12.16`. There are 17 such runs. The three earliest by `started_at` are below. The later runs started 2026-12-29T21:12 or after. 1. IDEA-2407-20261229-0612 gate 002, started 2026-12-29T20:12:28-05:00. cpus 20, duration_s 249.47, cpu_s 2087.14. Log: workers=19 wall=244.0s test-phase=221.3s tests=2731, summed=2413.5s, busy=57%. Spread 105.4s (per-worker summed 115.7s to 220.7s). Three slowest: 150.0s tests/test_herdr.py::test_typed_command_runs_the_campaign_viewer; 121.5s tests/test_guard_registry.py::test_no_integration_test_can_hide_from_the_collection_filter; 35.1s tests/test_affected_tests_replay.py::test_recorded_fallback[SPEC-0354 new src/nightwright/agentic/cli_workers.py]. 2. IDEA-2409-20261229-27e1 gate 003, started 2026-12-29T20:47:38-05:00. cpus 20, duration_s 266.579, cpu_s 1895.046. Log: workers=19 wall=256.0s test-phase=233.7s tests=2731, summed=2819.5s

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass and the manual step is recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
