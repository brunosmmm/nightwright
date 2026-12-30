---
id: SPEC-0980
title: "The integration job spreads tests evenly and the affected-test selector runs faster"
short_title: "Faster integration test job"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2115
parent: none
kind: feature
---

## Context

[SPEC-0703](./0703-one-test-file-makes-the-integration-job-take-8.md) AC9 asked for the
`integration` job to take under 120 s on 24 cpus. It failed: the runs after the merge took 140 to
667 s. IDEA-2115 asks to measure again, remove the largest causes without dropping, skipping or
weakening tests, and, if 120 s cannot be reached, record why and set a target the evidence supports.

```nw-picture
part: Tests
picture: none
```

### Measured on 2026-12-29 (morais-server)

**Queue close gates** (`pytest-integration`, 20 cpus, `-n 19`, beside the other suites): recent
green runs took 275 to 341 s, mostly near 300 s, for about 2,690 passed tests, using 3,121 to
3,735 CPU-seconds.

**One tree, 16 cpus, `-n 15`, one run each** (`nw gate test`):

| Scheduling | Job | pytest time | CPU-seconds | Result |
|---|---|---|---|---|
| default (`--dist load`) | GATEJOB-5786 | 322 s | 3,216 | 1 failed: `test_two_campaigns_use_both_workers`, after waiting 60 s |
| `--dist worksteal` | GATEJOB-5788 | 248 s | 3,144 | 1 error: `test_history_fixture.py` 20.3 s, over its 20 s budget |
| `--maxschedchunk=1` | GATEJOB-5793 | 261 s | 3,361 | green |

**Where the time goes** (GATEJOB-5786, `--durations=0`, phases of 0.05 s or more):

- **Per test:** 2,432 s summed. 565 tests take over 1 s (1,885 s together), 76 over 5 s, 7 over 30 s.
- **Setup:** 131 s of that sum (call 2,295 s, teardown 6 s). The job's dependency step took 1.5 s.
- **Collection:** 10.7 s, timed alone with `--collect-only`.
- **Waiting for cpus inside the job:** 2 s of CPU stall in 324 s. Waiting for a worker slot is not
  part of a gate's duration.
- **Spread:** 2,432 s over 15 workers is about 162 s, and the run took 322 s. Per-worker time was
  not recorded. That uneven spread is a main cause is inferred from the table above: with the same
  tree and cpus, finer scheduling alone saved 60 to 74 s. By default xdist hands each worker long
  contiguous runs of tests, so slow neighbors in one file land on one worker.
- **Largest single cause of CPU:** tests that run the real affected-test selector
  (`tools/affected_tests.py`) over the whole tree. `test_affected_tests_replay.py` (158 s), tests
  in `test_dashboard_page_logic.py`, `test_pi_exec_js.py`, `test_redmain_area.py` and
  `test_guard_registry.py` are among the slowest, each slow case taking about 27 to 57 s. One
  `select()` call took 29 s on the laptop under cProfile: about 9 s in `_tree_roots`, which passes
  over every node of every module four times, and about 11 s in `ast.walk`. The 29 s is under
  cProfile; time without a profiler was not measured.
- The rest is spread over many agentic queue tests of 1 to 3 s each.

### 120 s is not reachable by this change

The close gates use at least 3,121 CPU-seconds. On 24 cpus (23 workers) that is at least 136 s
with perfect spread and no collection. 120 s needs the suite's CPU cost cut to about 2,500
CPU-seconds or less, which the selector speed-up alone does not do.

## Goals / Non-goals

**Goals**
- Spread the integration tests evenly over the workers.
- Make the affected-test selector cheaper, with the same results.
- Replace the 120 s target with one the measurements support.

**Non-goals**
- Dropping, skipping, weakening or moving tests to another tier, or raising any test's time budget
  or timeout.
- Limiting how many tests agents run.
- Changing the cpus, memory or timeout of any gate or cadence job.
- Changing the scheduling of the `fast`, `tui`, `remote` or `perf` suites.
- Fixing `test_two_campaigns_use_both_workers`, which failed once in the baseline run.

## Decision

The integration command gets `--maxschedchunk=1`, and the selector's tree scan is made faster
without changing what it selects. The new target is 270 s for the close gate on 20 cpus:
10% under today's 300 s and below the fastest recent green run (275 s). Scaling the single 261 s run
by the close gate's load (300 / 322) gives about 243 s; the margin covers that run being one sample,
the other suites' load and the suite growing.

`--maxschedchunk=1` is chosen over `--dist worksteal`: both removed most of the spread loss in one
run each, but work stealing put a whole module on one worker and broke its 20 s budget. Its extra
CPU (about 7% over the default in one run) is accepted.

## Design

- **`.nw/project.yaml`:** add `--maxschedchunk=1` to the `&integration-cmd` anchor, which the
  `pytest-integration` close gate and the `integration` cadence job share. `retry_cmd` (`-n 0`)
  and every other command stay as they are. The option needs pytest-xdist 3.2 or newer; 3.8.0 is
  installed. A comment there gives the measurement.
- **`tools/affected_tests.py`:**
  - `_tree_roots` first returns an empty set for a module that holds no call that can scan a tree
    (`glob`, `rglob`, `iterdir`, `walk`, `scandir`, `listdir`), and its fixed-point passes run only
    over the binding nodes (`Assign`, `For`, `comprehension`), collected once, in the same order.
  - `Index.__init__` keeps one traversal per module; it replaces `ast.walk` with a cheaper
    traversal that yields the same nodes in the same order.
  - `select`, `import_graph`, `Index` and the command line keep their signatures and results.
    No cache on disk and no cache shared between processes.
- **Same results:** before and after, on the same tree, compare for every module the forward
  imports, `tree_roots`, `guard`, `consts` and `pathparts`. Load the old tool from
  `git show <merge base with main>:tools/affected_tests.py` into a temporary directory. They must be equal. The
  script is not committed; the outcome goes under `### Test record`.

## Alternatives considered

- **`--dist worksteal`** - 13 s faster in one run, but red on a module budget; fixing that means
  changing tests that this spec has no other reason to touch.
- **More cpus for the job** - takes room from other gates and does not lower the CPU cost.
- **Cache the selector's result between tests** - tests would no longer run the real selector.
- **Skip collecting files of other tiers** - collection is about 11 s, and a wrong filter would
  silently drop tests.

## Acceptance criteria

- [x] The `pytest-integration` gate and the `integration` cadence job run the same command, which
      contains `--maxschedchunk=1`; their `retry_cmd`, resources and timeouts are unchanged.
- [x] One `affected_tests.select(<repo>, ["src/nightwright/agentic/cli_workers.py"])` call takes at
      most 80% of the time it took before the change (median of three, same machine and tree, no
      profiler).
- [x] For every module of the tree, the old and new tool give equal forward imports,
      `tree_roots`, `guard`, `consts` and `pathparts`.
- [x] No test is removed, skipped, deselected or moved to another tier, and no test's assertion,
      time budget or timeout is loosened.
- [x] (post-merge) The `integration` close gate takes at most 270 s on 20 cpus. Check: in
      `~/.local/share/nightwright/agentic/campaigns/*/gates/*-pytest-integration.json`, take the
      first three green runs with `resources.request.cpus` 20 whose `cmd` contains
      `--maxschedchunk=1`, and compare the median `duration_s` with 270. For a run with more than
      2,900 passed tests, first multiply its `duration_s` by 2,700 and divide by its passed count.
      Fewer than three such runs means not happened yet.

## Test plan

- **Automated tests:**
  - `tests/test_agentic_dogfood_config.py`: new test that the gate's and the cadence job's
    integration commands are equal and contain `--maxschedchunk=1`, and that `retry_cmd` has no
    scheduling option.
  - `tests/test_affected_tests.py`: a test that a module scanning a tree root through each of
    `glob`, `rglob`, `iterdir`, `os.walk`, `os.scandir` and `os.listdir` is still reported,
    including through a name bound from another name, and that a module with no scan reports none.
  - Run `tests/test_affected_tests.py`, `tests/test_affected_tests_replay.py`,
    `tests/test_guard_registry.py` and `tests/test_agentic_dogfood_config.py`. They pass.
- **Manual verification:** record under `### Test record` the three `select()` timings before and
  after, the outcome of the old-against-new comparison, and the `--durations` of
  `tests/test_affected_tests_replay.py` before and after.
- **Regression guard:** the replay cases above; the project's gates pass. No new test module;
  `python3 tools/test_tiers.py --check` exits 0.

### Test record (2026-12-29)

Run on the laptop (8 cpus, load 2 to 3 from other work), Python 3.15.2, without a profiler.

- `uv run pytest -q -n 4 tests/test_affected_tests.py tests/test_guard_registry.py
  tests/test_agentic_dogfood_config.py`: 210 passed.
- `uv run pytest -q tests/test_affected_tests_replay.py --durations=0`: 6 passed, before and after.
- `python3 tools/test_tiers.py --check`: exit 0.
- The affected tests were left to gating.

**`select()` timings** (`src/nightwright/agentic/cli_workers.py`, seconds). The load made single
runs vary widely, so two series are given; the after/before ratio of the medians of three is below
80% in both.

| Series | Before | After | Ratio |
|---|---|---|---|
| one process per tool, one after the other | 17.00, 13.93, 16.36 | 7.96, 10.21, 11.25 | 62% |
| old and new alternating in one process | 13.64, 15.75, 10.38 | 10.59, 9.51, 10.61 | 78% |

The alternating series had two more runs each (before 14.11, 10.42; after 7.15, 8.68): median of
five 13.64 and 9.51 (70%), median CPU time 13.55 and 9.45. A second series of the old tool alone
gave 13.04, 14.15, 12.94 (78% against the first series' 10.21).

**Old against new** (old tool from `git show <merge base with main>`, same tree, 948 modules):
forward imports, `tree_roots`, `guard`, `consts`, `pathparts`, `mods` and `shadow_deps` all equal,
0 differences; `_walk` yields the same node objects in the same order as `ast.walk` for every module.

**`--durations` of `tests/test_affected_tests_replay.py`** (call, seconds):

| Case | Before | After |
|---|---|---|
| `tests/data/remote_gates_golden.json` | 25.79 | 12.59 |
| `cli_workers.py` | 24.95 | 14.00 |
| `.nw/project.yaml` | 22.86 | 13.52 |
| whole file (wall) | 75.96 | 42.57 |

**Tests per criterion:**

- AC1: `tests/test_agentic_dogfood_config.py::test_dogfood_integration_jobs_share_one_command_with_fine_scheduling`
- AC2: the timings above; `tests/test_affected_tests.py::test_tree_roots_evaluates_nothing_in_a_module_without_a_scan_call`
  guards the early exit.
- AC3: the comparison above; `tests/test_affected_tests.py::test_walk_yields_the_nodes_of_ast_walk_in_its_order`,
  `::test_tree_roots_reports_every_scan_call_through_rebound_names`,
  `::test_tree_roots_follows_loop_and_comprehension_names` and
  `::test_tree_roots_detects_scans_of_the_tests_and_src_trees_only`.
- AC4: the diff only adds tests.

### As shipped (2026-12-29)

- Built as designed. The cheaper traversal is `_walk` in `tools/affected_tests.py`.
- `--maxschedchunk=1` stands before `-m integration`, so the command still ends with the marker.
- How to read the post-merge check, from the spec review: take the runs in `started_at` order; skip
  a result with an `attempts` key (a rerun adds its time to `duration_s`); scale every run with
  more than 2,700 passed tests, so that the scaling has no jump.
- Most of what is left of `select()` is `ast.parse` (about 5 of 8.6 CPU-seconds in one run).

## Rollout / migration

No data moves. The queue reads the gate list from `main`, so the new scheduling applies to closes
and cadence runs after the merge; this campaign's own close runs the old command. To undo it,
remove the option.

## Split remainders

- IDEA-2396 — Cut the CPU cost of the integration tests toward 120 s on 24 cpus — measure again after this change and lower the per-test cost of the agentic queue and spec tests (repository and fixture setup, subprocess starts) and the collection time, without dropping or weakening tests (needs: this)

## Post-merge checks

- AC5 — passed 2026-12-30 — IDEA-2115-20261229-a397 — in `~/.local/share/nightwright/agentic/campaigns/*/gates/*-pytest-integration.json`, take the first three green runs with `resources.request.cpus` 20 whose `cmd` contains `--maxschedchunk=1`, and compare the median `duration_s` with 270. For a run with more than 2,900 passed tests, first multiply its `duration_s` by 2,700 and divide by its passed count. Fewer than three such runs means not happened yet. — evidence: 23 integration gate files contain `--maxschedchunk=1`. The three earliest by `started_at`, all green (`ok` true) with `resources.request.cpus` 20 and 2,703 passed (under 2,900, so no scaling), are: - MERGE-20261229-3dd5 gates/002, 2026-12-29T18:32:23, `duration_s` 234.501 - MERGE-20261229-e4ce gates/001, 18:54:38, 212.948 - MERGE-20261229-9be6 gates/001, 19:09:20, 333.424 The median is 234.501 s, which is under 270 s. MERGE-20261229-3dd5 gates/001 (18:07) has no `--maxschedchunk=1` in its `cmd`, so I left it out. The next runs are IDEA-2402 at 19:20 and IDEA-2396 at 19:27.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
