---
id: SPEC-0984
title: "The integration job collects fewer files and the spec tests stop repeating work"
short_title: "Less CPU for integration tests"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2396
parent: none
kind: feature
---

## Context

[SPEC-0980](./0980-post-merge-check-ac9-of-spec-0703-failed.md) spread the `integration` tests
evenly and made the affected-test selector faster. It showed that 120 s on 24 cpus needs the job's
CPU cost cut from at least 3,121 CPU-seconds to about 2,500 or less. IDEA-2396 asks to measure
again and to lower the per-test cost of the agentic queue and spec tests (repository and fixture
setup, subprocess starts) and the collection time, without dropping or weakening tests.

```nw-picture
part: Tests
picture: none
```

### Measured on 2026-12-29

**Close gate after SPEC-0980** (morais-server): one green `pytest-integration` run with
`--maxschedchunk=1` so far, 234.5 s on 20 cpus.

**Laptop** (8 cpus, other work running, Python 3.15, PyYAML without libyaml), in this campaign's
worktree:

- **Collection.** `pytest --collect-only -m integration` collects 22,866 tests to select 2,696 and
  takes 41.7 s. Given only the test files whose text contains `integration` (124 files), it collects
  4,430, selects the same number, 2,696, and takes 6.9 s. Every xdist worker collects for itself.
  SPEC-0980 measured 10.7 s for one collection on morais-server, and the gate runs 19 workers.
- **A sample of the agentic queue, close and spec tests** (12 files, 737 integration tests, serial):
  265 to 315 s. `test_agentic_spec_writer.py` (70 s), `test_agentic_spec_review.py` (68 s) and
  `test_agentic_spec_review_loop.py` (36 s) are the largest. Setup phases are 22 s of it.
- **Subprocess starts** in that sample: 40,040, of which 19,746 are `git rev-parse` (25 to 30 s),
  519 are shell commands (45 s) and 203 are the fixture's `python tools/spec_lint.py
  --write-ledger` (31 s).
- **The 20 cases of `test_lint_flags_placeholders_by_status`** take 4 to 6 s each. Each parses the
  whole spec corpus and validates all of it, then looks only at the problems of one spec. In a
  profiled run of the spec writer and spec review files (276 s), `spec_lint.validate` was 123 s and
  `load_specs` 63 s.

## Goals / Non-goals

**Goals**
- Stop each worker of an `integration` run from collecting files that hold no integration test.
- Remove work the spec tests repeat without testing anything with it.
- Keep every test, its assertions, budgets and timeouts.

**Non-goals**
- Dropping, skipping or weakening tests, or moving them to another tier.
- Changing the queue, the spec linter or any other product code.
- Changing the gate commands, cpus, memory or timeouts in `.nw/project.yaml`.
- Narrowing collection for any mark expression other than exactly `integration`.
- A new time target. The 270 s target and its post-merge check stay with SPEC-0980.

## Decision

Make three test-side changes. A run with `-m integration` skips collecting test files whose text
does not contain `integration`. The 20 placeholder lint cases validate only the spec they look at.
The spec writer fixture generates the ledger once per distinct input in a process and reuses it.

This does not reach 120 s. From the measurements above, the estimate is 200 to 300 CPU-seconds
saved per close gate, under 10% of 3,121. The rest is under *Split remainders*.

## Design

- **Collection filter.** A new helper `tests/collect_filter.py` holds the predicate, and
  `tests/conftest.py` defines `pytest_ignore_collect(collection_path, config)` that calls it. It
  returns `True` only when all of these hold, and `None` otherwise:
  - `config.option.markexpr`, stripped, is exactly `integration`;
  - the path is a `test_*.py` file under `tests/`;
  - the file's bytes do not contain `integration`.

  A mark is written in the file that applies it, so such a file has no integration test. The one
  way around that is a mark or a test imported from elsewhere, which a tree guard forbids:
  - no module under `tests/` other than `test_*.py` applies the `integration` mark
    (`mark.integration` or `add_marker`);
  - no `test_*.py` file without the word `integration` imports `*`, `pytestmark`, or a `test_*` or
    `Test*` name from another test module.

  The guard reads the files' syntax trees and lives in `tests/test_guard_registry.py`, which is
  already a `tree_guard` module, so affected-test runs with `--guards` always run it.

  A skipped file is no longer imported by the `integration` job, so an import error in it fails only
  the suite of its own tier.
- **Placeholder lint cases** (`tests/test_agentic_spec_review.py`). Each case copies the SPEC-0179
  file into a temporary specs directory, points `spec_lint.SPECS` at it, loads that one spec,
  applies the same change as today and calls `validate` on it alone. The parameters and both
  assertions stay as they are. `test_current_corpus_has_no_placeholders` keeps reading the whole
  corpus.
- **Ledger reuse** (`tests/test_agentic_spec_writer.py`). The two fixture calls that run
  `spec_lint.py --write-ledger` with `check=True` to prepare a repository go through one helper.
  Its key is a hash over the relative paths and bytes of everything under `docs/specs/`,
  `docs/LEDGER.md` and `tools/spec_lint.py`. On the first use of a key it runs the subprocess and
  keeps the resulting `docs/LEDGER.md`; later it writes those bytes. The cache is a module variable,
  so it is per process and nothing is shared on disk between workers. Runs of the linter that a test
  asserts on, and the queue's own regenerate command, are not changed.

## Alternatives considered

- **Pass the job a list of integration files** - the list goes stale, and the gate command comes
  from `main` while the branch's files may differ.
- **Filter on the module's `pytestmark` tier** - 29 files of other tiers mention
  `mark.integration`, and a tier filter would silently drop tests marked one by one.
- **Cache parsing and section splitting inside the linter** - changes product code to speed up
  tests that have no use for the rest of the corpus.
- **Copy a prebuilt repository per test** - the repositories hold absolute paths to their remotes,
  and setup phases are under 10% of the sample.
- **Cache `git rev-parse` results in the queue** - changes queue behavior and needs its own
  invalidation design; left as a remainder.

## Acceptance criteria

- [x] `pytest --collect-only -q -m integration` (filter on) and
      `pytest --collect-only -q -m "integration and integration"` (same selection, filter off) list
      identical node ids on the same tree.
- [x] With the filter on, the collected total (the second number of `N/M tests collected`) is at
      most 30% of the total with it off, and the median wall time of three collections is at most
      50% of the median with it off, on the same machine.
- [x] The filter skips nothing for an empty mark expression or any expression other than
      `integration`, and nothing that is not a `test_*.py` file under `tests/`.
- [x] The tree guard fails for a helper module that applies the `integration` mark and for a test
      file without the word that imports marks or tests from another test module, and passes on the
      current tree.
- [x] The 20 cases of `test_lint_flags_placeholders_by_status` keep their parameters and
      assertions, and their summed call time in a serial run is at most 15% of what it was before,
      on the same machine without a profiler.
- [x] Two fixture repositories with identical inputs built in one process start the fixture's
      `spec_lint.py --write-ledger` once, and both hold the same ledger bytes as a fresh run.
      Different inputs start it again.
- [x] No test is removed, skipped, deselected or moved to another tier, and no test's assertion,
      time budget or timeout is loosened. `.nw/project.yaml` is unchanged.

## Test plan

- **Automated tests:**
  - New `tests/test_collect_filter.py`, with `pytestmark = pytest.mark.fast`: the predicate on
    temporary files (skips a file without the word; keeps a file with a module-level mark, one with
    a function-level mark only, a helper module and a `conftest.py`); it skips nothing for `""`,
    `remote`, `integration or tree_guard` and `not (integration or tui or remote or perf)`; and the
    `pytest_ignore_collect` registered from `tests/conftest.py` gives the helper's answer.
  - `tests/test_guard_registry.py`: the tree guard above, with one failing example of each
    forbidden form built in a temporary directory.
  - `tests/test_agentic_spec_writer.py`: a test of the ledger helper for identical and different
    inputs, comparing the reused bytes with a fresh run's.
  - Run `tests/test_collect_filter.py`, `tests/test_guard_registry.py`,
    `tests/test_agentic_spec_writer.py`, `tests/test_agentic_spec_review.py` and
    `tests/test_agentic_spec_review_loop.py`. They pass.
- **Manual verification**, recorded under `### Test record`:
  - the node-id comparison of the two `--collect-only` commands (sorted lists, no difference);
  - the collected totals and three wall times of each;
  - the summed call time of the 20 lint cases before and after
    (`pytest -q tests/test_agentic_spec_review.py -k test_lint_flags_placeholders_by_status
    --durations=0`);
  - the `--durations` totals of `tests/test_agentic_spec_writer.py` before and after.
- **Regression guard:** the node-id comparison; the project's gates pass;
  `python3 tools/test_tiers.py --check` exits 0.

### Test record (2026-12-29)

Laptop, 8 cpus, other work running, Python 3.15.

**Automated.** `tests/test_collect_filter.py` and `tests/test_guard_registry.py` (41 passed),
`tests/test_agentic_spec_writer.py` (175 passed), `tests/test_agentic_spec_review.py` with
`tests/test_agentic_spec_review_loop.py` (156 passed), `tests/test_no_textual_skips.py` (14 passed).
`python3 tools/test_tiers.py --check` exits 0. The affected tests were left to gating.

**Manual.**
- Node ids: the sorted lists of the two `--collect-only` commands hold 2,717 ids each and are
  identical.
- Collection, three runs each, alternating: filter on 4,467 collected, 2.39 / 2.01 / 3.01 s; filter
  off 22,903 collected, 7.96 / 8.32 / 9.59 s. The total is 19.5% and the median time 29%.
- The 20 placeholder lint cases, summed call time: 102.45 s before, 0.21 s after.
- `tests/test_agentic_spec_writer.py`, `--durations` totals of the 170 tests it had (setup, call and
  teardown): 98.5 s before, 43.2 s after. The five new tests add 1.5 s. The load was higher during
  the run after than during the run before.

**By criterion.**
- AC1: `tests/test_collect_filter.py::test_a_run_collects_fewer_files_and_lists_the_same_tests`,
  and the manual node-id comparison on the real tree.
- AC2: the same test (collected total, on a small project); the ratios are the manual measurement.
- AC3: `tests/test_collect_filter.py::test_other_mark_expressions_skip_nothing`,
  `::test_marked_files_and_non_test_files_are_kept`,
  `::test_directories_and_files_outside_the_tests_are_kept`,
  `::test_the_conftest_hook_gives_the_helpers_answer`.
- AC4: `tests/test_guard_registry.py::test_no_integration_test_can_hide_from_the_collection_filter`,
  `::test_each_way_around_the_collection_filter_is_reported`,
  `::test_what_cannot_get_around_the_collection_filter_passes`.
- AC5: `tests/test_agentic_spec_review.py::test_lint_flags_placeholders_by_status`; the time is the
  manual measurement.
- AC6: `tests/test_agentic_spec_writer.py::test_fixture_ledger_is_generated_once_per_distinct_input`,
  `::test_fixture_ledger_is_generated_again_when_an_input_changes`.
- AC7: the diff (no test removed, skipped or moved, assertions unchanged, `.nw/project.yaml`
  untouched) and the node-id comparison.

## Rollout / migration

No data moves. The change is in `tests/` only and applies to gates that run a tree holding it. To
undo the collection filter, remove the hook from `tests/conftest.py`.

## Split remainders

- IDEA-2402 — Cut the git process starts of the queue tick and the merge path — `git rev-parse` is 19,746 of the 40,040 subprocess starts in the sampled queue, close and spec tests (25 to 30 s of 265 to 315 s), mostly branch-existence and head lookups; lower them without changing what the queue does (needs: none)
- IDEA-2407 — Reach 120 s for the integration job on 24 cpus — measure the gate again after the other changes and lower the remaining per-test cost (the tests' shell commands, repository setup, spec parsing, including whether PyYAML has libyaml where the gates run) without dropping or weakening tests, or record why 120 s cannot be reached (needs: this; Cut the git process starts of the queue tick and the merge path)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass and the manual steps are recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
