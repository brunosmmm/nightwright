---
id: SPEC-0699
title: "Spec lint and numbering: one schema validator, one git batch, no scan under the lock"
short_title: "Faster spec lint and reserve"
status: accepted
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

- **Validator:** check the schema once, reuse one validator, and report the same message and the
  same chosen error (`jsonschema.exceptions.best_match`, as `validate` does). `CSafeLoader` when
  available; the tool runs with plain `python3`, so it stays standalone (no `nightwright` import).
- **Refs:** one `git cat-file --batch` (0.13 s measured) reads the trees for every commit, walking
  nested tree paths of the specs directory and treating a missing object as an empty listing, as a
  failed `ls-tree` does today.
- **Lock:** scan before taking the lock; under it re-read reservations and the ref list and scan
  again only the refs that moved and the worktree numbers, then pick the number.
- **Test loop:** a deadline, and exit when its directory is gone.

## Alternatives considered

- **Cache ref listings on disk** - unnecessary at 0.13 s.

## Acceptance criteria

- [ ] A lint run checks the schema once; messages and error choice equal the previous code.
- [ ] A scan of N ref commits starts a constant number of git processes, independent of N.
- [ ] Concurrent reservers in a temp repository get distinct numbers.
- [ ] No ref scan of unchanged refs runs while the lock is held.
- [ ] `spec_lint` and `check-numbers` output and exit status equal the previous code on this repo.
- [ ] The test gate loop ends on its own when the test dies.

## Test plan

- **Automated tests:** schema-check counter; invalid frontmatter messages against
  `jsonschema.validate`; git process counter; nested directory and missing object cases;
  concurrent reserve processes; the orphaned-loop case with `tests/waits.py`.
- **Manual verification:** run old and new `spec_lint` and `nw spec check-numbers` on this repo and
  diff. Do not reserve real numbers for testing.
- **Regression guard:** existing spec_lint, spec_numbers and remote job record tests.

## Rollout / migration

No data move.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated.

## Open questions

None.
