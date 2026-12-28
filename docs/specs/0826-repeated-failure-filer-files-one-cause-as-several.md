---
id: SPEC-0826
title: The repeated-failure filer files one cause as one bug
short_title: "One cause, one repeat bug"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2012
parent: SPEC-0552
kind: feature
tags: [agentic, queue, scheduling]
depends_on: [SPEC-0742, SPEC-0748]
---

## Context

The repeated-failure filer ([SPEC-0742](./0742-repeated-test-failures-and-doubled-stage-times.md),
`_test_candidates` in [repeats.py](../../src/nightwright/agentic/repeats.py)) puts failing tests in
one bug only when they are in the same test file and failed in exactly the same set of campaigns.
Tests with one cause rarely flake in exactly the same campaigns.

IDEA-2007, IDEA-2008 and IDEA-2009 all name `tests/test_order_scout_integration.py`, share most of
their campaigns (13, 13 and 12, no two sets equal) and had one cause: a leftover order-scout thread
reported at setup by the module's fixture `_no_leftover_scout`, as
`AssertionError: thread still running after 60s`. They ran as three campaigns (SPEC-0825, SPEC-0824,
SPEC-0823) costing 1.97 + 2.06 + 3.17 = 7.20 USD and used the whole daily limit of 3 new bugs.

The gate logs hold the error text: under a pytest section header such as
`___ ERROR at setup of test_x ___`, the lines that start with `E `. The short summary lines of these
logs carry no message.

## Goals / Non-goals

**Goals**
- Failing tests of one file whose campaign sets overlap become one bug that lists all of them.
- Tests of one file with clearly different errors stay separate.
- While such a bug is open, a newly qualifying test with the same cause is added to it and does not
  get a bug of its own.

**Non-goals**
- Grouping tests of different files, also when they show the same error.
- Merging or closing repeat bugs that are already filed.
- Changing when a test qualifies, the daily limit, the red-base rule or the stage-time bugs.
- Reading error text from logs that are not pytest output. Such tests are grouped by overlap alone.

## Decision

In one test file, two failing tests have **the same cause** when their campaign sets share at least
one campaign and their errors are not clearly different. Errors are **clearly different** only when
both sides have an error text read from their gate logs and no text is common to both. This replaces
SPEC-0742's "exactly the same set of campaigns". The same rule adds a newly qualifying test to an
open repeat bug: the test is appended to that bug's Summary and gets its marker.

```nw-picture
part: Queue
picture: none
```

## Design

All in `agentic/repeats.py`. `repeats.json` keeps its schema.

### Error texts

The error texts of a test are a set of strings read from the gate logs of its failures in the
7-day window (all kept failures, not only the latest per campaign).

- The evidence of a failure in `_test_failures` keeps the result's `log` and, after it, the logs of
  the result's `attempts` whose `failing` names the test. The first of these logs that yields a
  text is used for that failure.
- A section of the test starts at a header line of underscores around `<name>`,
  `ERROR at setup of <name>` or `ERROR at teardown of <name>`, where `<name>` is the id after its
  first `::`, with further `::` written as `.`. It ends at the next such header (of any test) or at
  a `=== ... ===` line. The traceback's own `_ _ _` separators do not end it.
- Each section gives its first line that starts with `E `, normalized: the `E` and surrounding space
  removed, runs of space collapsed, hex addresses, absolute paths and then digit runs replaced by
  fixed placeholders, cut to 200 characters.
- A missing, unreadable or non-pytest log gives no text and raises nothing. Of a log over 20 MiB
  only the last 20 MiB are read. Each log is read once per pass.

A header does not name the file. When two files have a test of the same name in one log, the texts
of both are taken; this only makes two tests less likely to count as different.

### Grouping new tests

The qualifying tests of one project and one file (the id up to the first `::`) start as one group
each. In sorted order, two groups are merged while at least one test of one group shares a campaign
with a test of the other **and** no pair of tests across the two groups has clearly different
errors. So a test with no error text cannot join two tests whose errors differ. It goes with the
first of them in sorted order.

A group is one bug, as today: every test has its own marker pointing at the idea, and the bug's
place in the filing order uses all its campaigns.

The Summary of a new bug gets, after the `- test:` lines, one `- error: <text>` line for each
distinct error text of the group (at most 10, sorted).

### Adding to an open bug

This step runs before grouping, for each qualifying test that no marker and no `- test:` line
already covers. An open repeat bug is an open `nwrep:` idea of the same project with a `- test:`
line. Its side of the comparison, for the file of the new test, is:

- tests: its `- test:` lines of that file;
- campaigns: those in its Summary's per-campaign lines, and those in which its tests of that file
  failed in the 7-day window;
- error texts: its `- error:` lines, and the texts read from the logs of those window failures. So a
  bug filed before this spec is compared too.

When the test has the same cause as such a bug, it is added to the lowest-numbered one:

- The Summary is kept as it is and a block is appended: a line saying when and that the test has
  the same cause, its `- test:` line, any new `- error:` line, and its latest failing gate per
  campaign in the format the bug already uses. It is written without org markup conversion.
- The test's marker takes the bug's `idea_id`, `filed_at = now` and the campaign of the bug's other
  markers. Then the state is saved.
- Nothing is added to `filed`, so it does not count against the daily limit and also happens when
  the limit is reached. No new idea or campaign is made.

A test added in this pass counts as part of the bug for the tests after it. A failed Summary write
is logged, leaves the test unmarked for a later pass, holds that test back from filing in this pass
and does not stop the pass.

A bug whose campaign has already written its spec still gets the test. If the fix does not cover it,
it is filed again from failures after the bug closed (SPEC-0742's `cutoff`).

## Alternatives considered

- **Require most campaigns to be shared** — needs a threshold, and the error text already keeps
  different causes apart.
- **Group by error text alone** — short texts such as `assert False` are common to unrelated tests.
- **Keep the bug's tests and errors in `repeats.json`** — lost with the state file, and empty for
  bugs filed before this change. The Summary and the ledgers already hold them.
- **File the new test and mark the idea as a duplicate** — still uses the daily limit.

## Acceptance criteria

- [x] Four tests of one file with the campaign sets of IDEA-2007 (two tests), IDEA-2008 and
      IDEA-2009 and one common setup error yield one bug that lists all four tests, and one queued
      campaign; the same holds when the gate logs are missing.
- [x] Two tests of one file with overlapping campaigns and different errors yield two bugs. Errors
      that differ only in numbers, addresses or paths yield one.
- [x] Tests of different files yield separate bugs, also with equal campaigns and errors.
- [x] Two tests of one file with no shared campaign yield two bugs.
- [x] Two tests with different errors are not put in one bug by a third test that has no error text.
- [x] A test that qualifies while a repeat bug of its file and cause is open is appended to that
      bug's Summary, with the earlier text unchanged, and gets its marker. No idea or campaign is
      added, also when the daily limit is reached, and a later pass appends nothing more.
- [x] The same happens for an open bug whose Summary has no `- error:` line, and after
      `repeats.json` is deleted.
- [x] A test with a clearly different error, or with no shared campaign, is not added to the open
      bug and is filed on its own. A closed bug gets nothing.
- [x] A new bug's Summary has the group's error texts as `- error:` lines.
- [x] The error text is read from the output of a real pytest run for a failed call, an error at
      setup and a method of a test class, and from a retry attempt's log when the result's own log
      does not hold it.
- [x] A failed Summary write files no second bug for that test, leaves it for a later pass and does
      not stop the pass.

## Test plan

- **Automated tests:** extend `tests/test_repeats.py`, which already has its one marker
  `pytestmark = pytest.mark.fast`; add no second tier. It keeps its temporary data dir, ideas file,
  hand-written ledgers and injected `now`, and adds gate logs.
  - Replay: the three real campaign sets (IDEA-2007: campaigns 1736, 1795, 1833, 1852, 1853, 1879,
    1887, 1894, 1908, 1930, 1943, 1967, 1984; IDEA-2008: 1736, 1795, 1833, 1852, 1853, 1879, 1887,
    1894, 1908, 1930, 1936, 1943, 1984; IDEA-2009: 1736, 1846, 1852, 1879, 1887, 1894, 1895, 1908,
    1930, 1943, 1967, 2003), with and without logs: one idea, four tests.
  - One case per other criterion. The real-output case runs pytest in a subprocess on a small
    module written to the temporary dir and reads the texts from its output.
  - A case of SPEC-0742 that expects different campaign sets to give separate bugs is changed to
    the new rule.
- **Regression guard:** the other cases of `tests/test_repeats.py` pass unchanged;
  `python3 tools/test_tiers.py --check` exits 0 when that tool exists; `python3 tools/spec_lint.py`
  exits 0.
- **Manual verification:** none.

### Test record (2026-12-28)

`uv run pytest -q tests/test_repeats.py tests/test_test_waits.py`: 92 passed. `python3 tools/test_tiers.py --check` and
`python3 tools/spec_lint.py` exit 0. The affected tests were left to gating. All tests below are in
`tests/test_repeats.py`.

- AC1: `::test_replay_of_one_cause_in_four_tests_is_one_bug` (with and without logs)
- AC2: `::test_errors_decide_between_overlapping_tests`
- AC3: `::test_other_files_stay_separate`
- AC4: `::test_same_file_with_no_shared_campaign_is_another_idea` (SPEC-0742's "other campaigns"
  case, renamed; its sets share no campaign, so its body holds under the new rule)
- AC5: `::test_a_test_without_error_text_does_not_join_two_causes`
- AC6: `::test_a_later_test_is_added_to_the_open_bug`, `::test_an_added_test_is_part_of_the_bug_for_the_next_one`
- AC7: `::test_an_old_bug_is_compared_by_its_logs`
- AC8: `::test_cases_that_do_not_join_the_open_bug`
- AC9: `::test_new_bug_lists_the_errors_of_all_failures`, `::test_new_bug_lists_at_most_ten_errors`
- AC10: `::test_error_texts_of_real_pytest_output`, `::test_a_retry_log_gives_the_text_the_result_log_lacks`
- AC11: `::test_a_failed_summary_write_is_retried`

Added after review:

- teardown and parametrized header names: `::test_error_texts_of_real_pytest_output`
- a test id listed in another project's bug: `::test_cases_that_do_not_join_the_open_bug`
  (`same_id_other_project`)
- the result log before a retry log: `::test_a_retry_log_gives_the_text_the_result_log_lacks`
- failures that give no text: `::test_a_failure_outside_the_window_gives_an_open_bug_no_error`,
  `::test_a_failure_that_does_not_count_gives_a_new_bug_no_error`
- the cap of an appended block: `::test_an_appended_block_lists_at_most_ten_new_errors`
- no log read without a shared campaign: `::test_logs_of_a_bug_with_no_shared_campaign_are_not_read`
- the Summary lock: `::test_a_summary_write_during_an_append_is_not_lost`

### As shipped (2026-12-28)

As designed, with these details:

- Only the `::` before a parameter list becomes `.` in a section name; a `::` inside `[...]` is
  kept, as pytest prints it.
- An `E ` line that is empty after normalizing is skipped.
- An appended block writes at most 10 new `- error:` lines, as a new bug does.
- The Summary is read and rewritten under the org write lock.
- An open bug's logs are read only when it shares a campaign with the test.

## Rollout / migration

1. Land the change. No data migration; open repeat bugs are read from their Summaries.
2. The runner restarts on the code change. `agentic.orders.file_repeats: false` still turns the
   filer off.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
