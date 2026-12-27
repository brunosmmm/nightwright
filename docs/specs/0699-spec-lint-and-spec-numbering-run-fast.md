---
id: SPEC-0699
title: "Spec lint and numbering: one schema validator, one git batch, no scan under the lock"
short_title: "Faster spec lint and reserve"
status: done
owner: user
created: 2026-12-26
source_idea: none
tags: [performance, specs, tooling]
parent: SPEC-0694
---

## Context

Owned files: `tools/spec_lint.py`, `src/nightwright/spec_numbers.py`,
`tests/test_remote_job_records.py` and direct tests of these.

1. `tools/spec_lint.py` calls `jsonschema.validate` (:369), which rechecks the schema for each of
   663 specs: 18.8 of 25 s.
2. `spec_numbers.py` `_ref_files` (:92) runs one `git ls-tree` per distinct ref commit: 185
   commits, about 190 processes, 4.1 s.
3. `reserve` (:238) and `spec new` run that scan while holding `spec-reservations.lock`.
4. `tests/test_remote_job_records.py:49` has a gate loop `while [ ! -f GO ]` that spins forever when
   the test dies (8 orphans found).

## Goals / Non-goals

**Goals**
- Same output and exit codes, much less work.
- Two concurrent reservers never get the same number.

**Non-goals**
- Changing lint rules or the schema.
- Fixing the findings `check-numbers` reports today (it exits 1 before any change).

## Decision

Build one validator, read all refs through one `git cat-file --batch`, scan before the lock and
re-check under it, and give the test loop a deadline.

## Design

**Common rules** (from [SPEC-0694](./0694-speed-the-nw-cli-on-large-data.md)): output
unchanged unless stated; a corrupt, missing, locked or old-version cache falls back to the source
files and never fails the command; writes are atomic; the schema or parser version is in the cache
file name; Python 3.12 keeps working.

- **Validator:** `schema_validator` checks the schema once per `validate` run and the one validator
  is reused; the reported error is `jsonschema.exceptions.best_match`, as `validate` picks it.
- **YAML:** frontmatter goes through `nightwright.yamlio.safe_load` (libyaml with the pure loader
  as fallback), loaded by path like the link reader so the tool stays standalone; a copy of the
  linter outside the checkout uses `yaml.safe_load`.
- **Refs:** one `git cat-file --batch` asks for `<commit>:<specs dir>` for every uncached commit, so
  git walks nested paths itself; each distinct tree object is parsed once. A missing object or a
  non-tree lists as empty, as `ls-tree` did. A commit the batch did not answer (git failed, output
  cut off, a newline in the directory name) is read by its own `ls-tree`, so a failed batch never
  hides used numbers.
- **Lock:** `reserve` reads the refs before taking the lock; `reservations` and `release` do so only
  when the store holds a record for the key. Under the lock the ref list is re-read and only commits
  not seen yet are read; worktree numbers are read under the lock as before. This costs one extra
  `for-each-ref`.
- **Test loop:** the gate exits 1 when its directory is gone or after `2 * NW_TEST_WAIT_S` of ticks.

## Measured

This repository (675 specs, 192 distinct ref commits), busy machine, CPU = user + sys:

| what | before | after |
|------|--------|-------|
| `python3 tools/spec_lint.py` | 31.9 s | 8.5 s |
| `nw spec check-numbers` (with `uv run`) | 5.4 s | 2.4 s |
| ref scan alone | 1.66 s, 193 git processes | 0.21 s, 2 git processes |
| ref list re-read under the lock, nothing moved | (full scan) | 0.02 s, 1 git process |

## Alternatives considered

- **Cache ref listings on disk** - unnecessary at 0.13 s.

## Acceptance criteria

- [x] A lint run checks the schema once; messages and error choice equal the previous code.
- [x] A scan of N ref commits starts a constant number of git processes, independent of N.
- [x] Concurrent reservers in a temp repository get distinct numbers.
- [x] No ref scan of unchanged refs runs while the lock is held.
- [x] `spec_lint` and `check-numbers` output and exit status equal the previous code on this repo.
- [x] The test gate loop ends on its own when the test dies.

## Test plan

- **Automated tests:** schema-check counter; invalid frontmatter messages against
  `jsonschema.validate`; git process counter; nested directory and missing object cases;
  concurrent reserve processes; the orphaned-loop case with `tests/waits.py`.
- **Manual verification:** run old and new `spec_lint` and `nw spec check-numbers` on this repo and
  diff. Do not reserve real numbers for testing.
- **Regression guard:** existing spec_lint, spec_numbers and remote job record tests.

Executed: `test_spec_lint_validator.py` (new), the SPEC-0699 cases in `test_spec_numbers.py`
(concurrent reserve is the existing `test_concurrent_allocate_distinct`), the gate-loop case in
`test_remote_job_records.py`, and the spec_lint, remote job record and spec tests: all pass. The
`ls-tree` process counts in two SPEC-0583 tests now count the batch. Old and new output of
`spec_lint` and `check-numbers` (exit 1 before and after) were identical on this repository.

**Gates 2026-12-26** (worker box, no failure): on the merge with main the full regular, integration
and tui selections and `tests/test_history_perf.py` (GATEJOB-5177, 5175, 5176, 5178); after the
last SPEC-0695 change the affected, integration, tui and history tests (GATEJOB-5181, 5180, 5179,
5182).

## Rollout / migration

No data move.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated.

## Open questions

None.
