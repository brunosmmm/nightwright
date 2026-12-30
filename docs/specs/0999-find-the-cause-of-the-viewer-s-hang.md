---
id: SPEC-0999
title: "Find the cause of the run pane viewer's hang in full test runs"
short_title: "Find why the viewer hung"
status: done
owner: user
created: 2026-12-30
updated: 2026-12-30
source_idea: IDEA-2474
parent: none
kind: feature
tags: [tests, herdr, flaky]
---

## Context

[SPEC-0997](./0997-test-fails-across-campaigns-tests-test-herdr-py.md) gave the child of
`tests/test_herdr.py::test_typed_command_runs_the_campaign_viewer` its own home, cache and working
directory, sent its stderr to a file, and made a hang report the child's output, signal state and
Python stack. Its `### As shipped` says the hang was not reproduced and the cause is not known.

What is known:

- Before that change, full-suite integration gates on the worker (19 workers, more than 2000 tests)
  took 150 s in this test: 120 s without the ready line, then 30 s in which the child did not end
  after SIGTERM. Seen for example in the `*-pytest-integration.log` files under the `gates/` folders
  of campaigns IDEA-2454-20261229-92b0 and IDEA-2466-20261230-e8a0. Alone it took about 1.3 s.
- Whether the child printed nothing at all is **not** known. Those logs show only that the ready
  line did not appear.
- One full run after the change (gate 3 of IDEA-2467-20261230-44cc, 19 workers, 2739 passed) did not
  hang. The new report has not fired in any gate log seen so far, and may never fire, because the
  change also removed the conditions under which the child hung.

So waiting for the report is not enough: the old conditions have to be put back one at a time, with
the report in place.

The old child differed from today's in these ways: `NW_CACHE_DIR` and `NW_ORG_CACHE_DIR` were
dropped and `HOME` was the runner's own; the working directory was the repository; stderr was a pipe
that nothing read while the child ran.

## Goals / Non-goals

**Goals**
- Name the cause of the hang, backed by a reproduction, or record what was ruled out.
- Say whether the real run pane viewer can hang the same way, and fix it if it can.

**Non-goals**
- Raising the waits, retrying the test, skipping it or moving it to another tier.
- Undoing the isolation of SPEC-0997 in the committed test.
- Other flaky tests.

## Decision

Use the report of SPEC-0997 if it has fired; in any case, reproduce the hang by putting the old
conditions back one at a time. A cause counts as found only when a test reproduces it. Fix what is
still there to fix, where it lies. Record the answer for the real pane viewer either way.

## Design

**1. Existing reports.** Search the gate logs under `<data_dir>/agentic/campaigns/*/gates/`, read
only, for the helper's reports (`child was not ready within`, `child did not end within`). If one
exists, start from its stack and status lines. A computer without those logs records that.

**2. Probes.** Temporary local runs of the viewer with the report of `_run_child`, not left in the
tree. Where `_run_child` cannot set a condition up (it always sends stderr to a file), a probe uses a
temporary changed copy of it. A probe that needs the runner's cache uses a copy of it under a
temporary `HOME`, so no user file is written. Each hypothesis is tried and recorded:

| Id | Hypothesis | How to try it |
|---|---|---|
| H1 | The child filled the unread stderr pipe and blocked | run with the old environment and folder; measure the stderr bytes written before the ready line and compare with the pipe's size |
| H2 | The child inherited SIGTERM ignored or blocked from the process that runs the tests | read how a remote gate job starts pytest (`agentic/worker_job.py`, `agentic/runproc.py`, `agentic/private_tmp.py`); start the child that way and read `SigIgn` and `SigBlk`. This alone cannot explain the missing ready line |
| H3 | Without the suite's cache folders the child waited on a lock or a slow rebuild in the runner's cache | run with the two variables dropped, also while other processes use that cache |
| H4 | Naming the campaign from the repository (specs, git state) was slow or waited under load | run with the repository as the working directory, under load |
| H5 | Another test in the same pytest worker left something in the environment or the process that the child inherited | find tests that change `os.environ`, signal handlers, signal masks or the working directory without restoring them |

Parallel load for a probe comes from running `tests/test_herdr.py` with `-n 19`. Another cause found
on the way is recorded in the same manner.

**3. A found cause.** It gets a test with short waits that puts the responsible condition in place,
using only files under its temporary directory. The child is the viewer as the typed command runs it,
not a stand-in. The test goes through `_run_child` where `_run_child` can set the condition up, else
it starts the child itself and kills and reaps it.

- If this campaign changes code for the cause (in `src/`, a test or a test helper), the test fails
  without that change and passes with it.
- Where the change is to the code that produces the condition (what starts gate jobs, or a test that
  leaves something behind), the test calls that code and checks that the child no longer gets the
  condition. It is in `tests/test_herdr.py` or in that module's test file.
- If the isolation of SPEC-0997 already removed the condition and neither a pane nor another test
  that starts the viewer can have it, nothing else is changed, and the test shows that the child
  hangs with the condition and is ready and ends without it.

**4. The real pane viewer.** A herdr pane runs the typed command with the user's home and cache, the
herdr server's environment and signal settings, and a terminal as stderr. The answer is `yes`, `no`
or `unknown`, with the reason: which of the conditions of the cause a pane can have. On `yes`, the
fix is in `src/` and the test of step 3 covers it.

**5. Not found.** `### As shipped` says so, with the table of hypotheses, what was run and what was
seen. No file under `src/` changes and the pane answer is `unknown`. The report of SPEC-0997 stays,
so a recurrence fails a gate with the evidence.

```nw-picture
part: Command line and terminal app
picture: none
```

## Alternatives considered

- **Wait for the next report.** The isolation may have removed the trigger, so none may ever come.
- **Commit a test that runs the viewer under the old conditions in every full run.** It would use the
  runner's cache, against [SPEC-0652](./0652-nw-idea-commands-take-about-20-s-each-every-call.md), and
  could cost 150 s and a failed gate each time.
- **Close the idea because the test passes now.** One passing full run does not say why it hung, or
  whether a user's run pane can hang.

## Acceptance criteria

- [x] `### As shipped` names the cause or says it was not found, and in both cases lists H1 to H5,
      each as confirmed, ruled out or not testable, with what was run and seen (or why it could not
      be run).
- [x] `### As shipped` says whether a helper report was found in the gate logs, and what it showed.
- [x] A named cause has a test that reproduces it, as in Design step 3; `### Test record` says that
      the test failed without this campaign's fix and passes with it, or, when no fix was left to
      make, that the child hung with the condition and did not without it.
- [x] `### As shipped` answers `yes`, `no` or `unknown` to whether the real run pane viewer can hang
      the same way, with the reason. On `yes`, `src/` holds a fix covered by a test in
      `tests/test_herdr.py`. When the cause was not found, the answer is `unknown` and no file under
      `src/` changed.
- [x] No probe is left in the tree, and `test_typed_command_runs_the_campaign_viewer` passes with its
      present isolation, waits and assertions.

## Test plan

- **Automated tests** (`tests/test_herdr.py`, `pytestmark = pytest.mark.integration` as now):
  - For a named cause: the reproducing test of Design step 3. A test that calls what starts gate
    jobs, or other code that produces the condition, may be in that module's test file instead.
  - `test_typed_command_runs_the_campaign_viewer` and the `test_child_*` tests, unchanged.
- **Manual verification:** the probes of Design step 2, and
  `uv run pytest -q tests/test_herdr.py -n 19`; record the commands and results under
  `### Test record`.
- **Regression guard:** `uv run pytest -q tests/test_herdr.py tests/test_test_waits.py`,
  `python3 tools/test_tiers.py --check` exits 0, and the project's gates pass. A change under `src/`
  also gets the test file that covers the changed module run.

### Test record (2026-12-30)

- AC1, AC2, AC4: `### As shipped` below.
- AC3: `tests/test_herdr.py::test_viewer_is_ready_beside_an_index_full_of_vanished_files`. With
  `src/nightwright/fileindex.py` as on the base it failed (`child was not ready within 30s`, the
  stack in `fileindex.py` `_prune`); with the fix it passed in 2.1 s. It reproduces the missing
  ready line, not the ignored SIGTERM.
- The fix's other half (every kind of row of a vanished path goes, those of a present one stay):
  `tests/test_fileindex.py::test_rows_of_vanished_files_and_old_databases_go`.
- AC5: `tests/test_herdr.py::test_typed_command_runs_the_campaign_viewer`, unchanged, passed. The
  probe scripts ran from a temporary `tests/zz_probe*.py` that was removed after each run.
- `uv run pytest -q tests/test_herdr.py -n 19`: 64 passed, 2 skipped.
- `uv run pytest -q tests/test_herdr.py tests/test_test_waits.py tests/test_fileindex.py -n 8`:
  119 passed, 2 skipped. `python3 tools/test_tiers.py --check`: exit 0.
- Probes: one local pytest run of the old child (audit hook, stderr size, signal state) and three
  `nw gate test --cmd 'uv run python tests/zz_probe2474.py'` runs on a worker. Results below.
- The affected tests and the other tiers were left to gating.

### As shipped

**Cause (found): the daily prune of the file index was quadratic.** The old child had no
`NW_CACHE_DIR`, so it used the runner's cache. Naming the campaign reads the specs, which stores
rows in the index there ([SPEC-0700](./0700-read-commands-index.md)), and the first store of a day
runs `fileindex._prune`. It deleted the rows of vanished files with `WHERE path=?`. No index starts
with `path`, so every vanished path read the whole table.

On the worker the index was 26 databases, 3.3 GB. In the largest (477 MB) all 32,202 rows were of
deleted files, and the old delete took 0.041 s a path: about 1,300 s for the prune.

This explains both symptoms. The ready line comes after the naming, so the child printed only the
screen clear. The delete is one `executemany` call, and Python runs its SIGTERM handler only after
the call returns. A killed child rolls the prune back, so the next one starts it again. Likely,
and not checked: a gate's targeted rerun passed because the old test never killed its child, which
ran on and held the index's write lock, so the rerun did without the index.

**Fix:** `src/nightwright/fileindex.py` `_prune` deletes by `(kind, path)`, the first columns of the
table's key. No schema change. `fileindex.py` is one of the sources hashed into the database's name,
so a checkout with the fix starts a new database, and a later prune removes the old ones.

On a worker, with a copy of the 477 MB database under the fixed code, the old-style viewer was ready
in 17 s and ended 0.7 s after SIGTERM. A second copy, signalled 3 s after start, ended 14.6 s later.
So SIGTERM still waits for a statement in progress, now one pass over the rows and not one per path.

**Helper reports in the gate logs:** none. Searched every file under
`<data_dir>/agentic/campaigns/*/gates/` on the computer that runs the queue. 14 logs, from 12-27 to
12-30, show the failure of the test as it was before SPEC-0997, with no child output.

**Hypotheses**

| Id | Result | What was run and seen |
|---|---|---|
| H1 | ruled out | Old child, run locally: ready in 1.3 s with 0 bytes on stderr (pipe size 65,536). On the worker the hung child was running in `_prune`, not writing. |
| H2 | ruled out | Children started inside a worker gate job: `SigBlk` 0, `SigIgn` 0000000001001000 (SIGPIPE and SIGXFSZ, not SIGTERM). The hung child had a SIGTERM handler and was still running 20 s after the signal. |
| H3 | confirmed | Old environment on the worker, `HOME` a copy of the runner's cache: 3 of 3 children one after another were not ready in 90 s and did not end 20 s after SIGTERM, in state R, the stack in `_prune`. 19 at a time, sharing that cache: 1 of 57 hung, median ready 1.8 s. It was a slow prune, not a wait for a lock: the others give up on the held write lock and go on. |
| H4 | ruled out | Reading the repository's specs is what makes the first store, but it took little: 1.3 s locally with the repository as the working directory, median 1.8 s with 19 at a time on the worker. |
| H5 | ruled out | The hang reproduced in a script that runs no other test. A search of `tests/` for changes to the environment, signal handlers, masks and the working directory showed restored ones, ones in child processes and `NW_` variables, which the old child dropped. |

**The real run pane viewer: yes, it could hang the same way.** A pane runs with the user's home and
cache, where this index is, and campaigns delete worktrees whose specs it has stored. The queue
computer's index was 1.6 GB in 75 databases. The fix above is in `src/`, and the test of AC3 covers
it. SPEC-0997's isolation had removed the condition for the test only.

## Rollout / migration

No data moves. A change to what starts gate jobs on a worker reaches the worker by the normal worker
update.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
