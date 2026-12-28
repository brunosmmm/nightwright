---
id: SPEC-0860
title: "Main status says 'checking now' only while a check really runs, and the strip counts it"
short_title: "True 'checking now'"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2118
parent: SPEC-0844
kind: feature
tags: [dashboard]
depends_on: [SPEC-0846]
---

## Context

SPEC-0846 gives each project's main a state, and `checking` is one of them.
`main_state.checking` (`src/nightwright/agentic/main_state.py`) says a project is being checked
when `<agentic>/sentinel/<project>.lock` names a live process, or when a standalone remote job
record exists for it.

A live process id does not show that a check runs. Seen on 2026-12-28: a lock file written by
older code still held the id of the live queue runner, so Meta-Tools read `checking now` while no
check ran, and would have until its next run, up to 24 h later. A run that is killed while it
holds the lock leaves its id in the file in the same way.

The home strip also counts a project that is being checked as `not checked`: with two checks
running it read `main: 0 passing, 6 not checked`.

This spec replaces two parts of SPEC-0846: the rule in its "Checking now" section and the last
row of its strip table. Everything else in SPEC-0846 stands.

## Goals / Non-goals

**Goals**
- `checking now` shows only while a run lock is really held or a remote check job is still going.
- The strip counts projects that are being checked as `checking`, not as `not checked`.

**Non-goals**
- Why a project is unchecked, and the key prompt of the daily check (IDEA-2117).
- A way to see held locks on a system without `/proc/locks`.
- New or more frequent checks, and any change to what makes a project `passing` or `failing`.
- A new page layout. Only the text of the `main:` fact changes.

## Decision

A run of a project is going on when the process named in its lock file holds the file lock (a
`flock`) on that very file, read from `/proc/locks`, or when the project has a standalone remote
job in a live state. A live process id alone no longer counts. Reading the state still takes no
lock and writes nothing. The strip shows how many projects are being checked, apart from those
not checked.

```nw-picture
part: Merging
picture: none
```

## Design

### The probe (`agentic/main_state.py`)

`checking(cfg, project)` is true when either of these holds:

1. The lock file holds a process id and `/proc/locks` has a held `FLOCK` entry with that process
   id and the inode of the lock file. Lines of waiting processes (`->` in the second field) do not
   count.
2. A record of `remote_jobs.standalone(cfg, project)` has a `state` in `remote_jobs.LIVE`. A
   record in a final state is no running job.

The entry is matched by process id and inode, never by device number: on btrfs `stat` and
`/proc/locks` report different device numbers for the same file. The process id keeps a lock on a
file with the same inode on another file system from counting.

`os.kill(pid, 0)` goes. The path of the lock table is a module constant, so a test can give its
own text. If it cannot be read, no lock counts as held: the state then falls to the next one that
matches, which is never `passing`.

The probe assumes that the runner and the reader share a process id namespace, as the runner and
the dashboard user services do.

`sentinel.run_lock` and `sentinel.running` stay as they are. Only the comment in `run_lock` that
describes the probe is corrected.

### Dashboard watermark

A holder that dies changes no file, so the file times in `main_state.signature` would not move and
the page could keep `checking now`. `signature` also includes which projects' run locks are held
and the ids of the live standalone jobs. It reads the lock table once per call and takes no lock.

### Strip (`dashboard/static/home.js`, `mainFact`)

The last row of the SPEC-0846 table ("otherwise") becomes: `main: P passing, C checking,
Q not checked`, plain, no tick. C counts the projects in state `checking`. Q counts the
`not_checked`, `never` and `not_set_up` ones. A part with `C = 0` or `Q = 0` is left out; `P
passing` always shows. The rows for a failed section, a failing project, no project and every
project passing are unchanged, so a failing main still comes first. The popover is unchanged. On a
phone the longer text wraps as the fact does today.

The rows of `nw queue main-status` come from the same `statuses`, so the command line needs no
change.

## Alternatives considered

- **Try the lock to see whether it is held.** A runner that starts at that moment gets `Busy` and
  loses its run (rejected in SPEC-0846).
- **Delete or empty old lock files once.** It clears the case seen but not a killed run.
- **Compare the process start time with the lock file time.** The live runner was started before
  the file was written, so it would still read as checking.

## Acceptance criteria

- [x] AC1: A lock file that names a live process which holds no lock on it does not give
      `checking`, also when that process holds the run lock of another project.
- [x] AC2: A project reads `checking` while a process holds its run lock, and no longer after the
      lock is released or the holder is killed with its id left in the file.
- [x] AC3: A held lock is recognised when `/proc/locks` reports another device number than `stat`,
      a waiting `->` line does not count, and an unreadable lock table gives no `checking` from
      the lock and no error.
- [x] AC4: A standalone remote job gives `checking` in each live state and in no final state.
- [x] AC5: Reading the state and the watermark takes no lock and writes nothing to the run lock
      files or job records.
- [x] AC6: The dashboard watermark changes when a lock holder dies without changing the file, and
      when a standalone job reaches a final state.
- [x] AC7: With no failing project and not every project passing, the strip reads as in Design:
      `checking` projects are counted apart, empty parts are left out and there is no tick.
- [x] AC8: At 390 px wide the strip with passing, checking and not checked counts has no
      horizontal overflow.

## Test plan

- **Automated tests:**
  - `tests/test_main_state.py` (extended, it keeps its marker): a lock file with the test
    process's id and no lock held, alone and while the same process holds another project's lock
    (AC1); a child process that takes the lock, writes its id and is then killed (AC2); a given
    lock table text with another device number, a `->` line and a missing table (AC3); standalone
    records in every state of `remote_jobs.STATES` (AC4); the existing no-lock, no-write test with
    `signature` added (AC5); `signature` before and after a killed holder and a finished job
    (AC6). The expectations in `test_a_stale_or_unusable_lock_file_is_not_a_run` and
    `test_a_standalone_remote_job_is_a_run` that the old rule needed are updated.
  - `tests/js/page_logic.test.js`, run by `tests/test_dashboard_page_logic.py`: the strip text for
    passing with checking, with not checked and with both, and no tick (AC7).
  - `tests/test_dashboard_layout.py`: the phone case of the main fact includes a `checking`
    project (AC8).
- **Manual verification:** `uv run nw queue main-status` in the worktree. A project reads
  `checking now` only if `/proc/locks` or a live remote job record shows a run of it. Record the
  output under `### Test record`.
- **Regression guard:** the test files above, `python3 tools/test_tiers.py --check` exits 0,
  `python3 tools/spec_lint.py` exits 0 and the project's gates pass.

### Test record (2026-12-28)

- `uv run pytest -q tests/test_main_state.py tests/test_dashboard_page_logic.py`: 113 passed.
- `nw gate test --cmd 'uv run pytest -q tests/test_dashboard_layout.py'` (GATEJOB-5423): passed.
- `python3 tools/test_tiers.py --check`: exit 0. `spec_lint` after `--write-ledger`: clean.
- The other affected tests were left to gating.

Tests per criterion (`tests/test_main_state.py` unless named):

- AC1: `::test_a_live_process_that_holds_no_lock_on_the_file_is_not_a_run`,
  `::test_a_stale_or_unusable_lock_file_is_not_a_run`.
- AC2: `::test_a_killed_holder_is_not_a_run_and_moves_the_watermark`,
  `::test_checking_while_the_lock_is_held_and_not_after`.
- AC3: `::test_the_lock_table_is_matched_by_pid_and_inode`,
  `::test_an_unreadable_lock_table_holds_no_lock`.
- AC4: `::test_a_standalone_remote_job_is_a_run_only_while_live`.
- AC5: `::test_checking_while_the_lock_is_held_and_not_after`,
  `::test_reading_without_records_writes_nothing`.
- AC6: `::test_a_killed_holder_is_not_a_run_and_moves_the_watermark`,
  `::test_a_finished_job_moves_the_watermark`.
- AC7: `tests/js/page_logic.test.js`, "SPEC-0846 the main fact".
- AC8: `tests/test_dashboard_layout.py::test_the_main_fact_and_rows_do_not_scroll_sideways_on_a_phone`
  (`not_checked` case, which now asserts the strip text with all three counts).

Changed expectations, all from this spec's new rule: a lock file with a live process id and no held
lock is no longer a run; a standalone job record counts only in a live state (the former
`test_a_standalone_remote_job_is_a_run` is replaced by the per-state test); the strip counts a
`checking` project as `checking`, not `not checked`.

Manual verification, `uv run nw queue main-status` in the worktree against the real data:

```
Meta-Tools         not checked    main has changed, last check 22m ago
boardwright        not checked    main has changed, last check 5m ago
comfort-assistant  never checked
pwrctl             not set up     no .nw/project.yaml
jerome             checking now
RatosBar           passing        checked 16m ago
```

The lock files of `jerome` and `Meta-Tools` both named the same live process. `/proc/locks` had a
held `FLOCK` for it on the `jerome` file's inode only (device `00:27`), so only `jerome` read
`checking now`.

## Rollout / migration

No migration. A lock file left by older code stops reading as a run as soon as the dashboard and
the command line run the new code.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual step performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
