---
id: SPEC-0846
title: "Main status names each project and never shows an unchecked project as passing"
short_title: "Main status per project"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2062
parent: SPEC-0844
kind: feature
tags: [dashboard]
---

## Context

The home strip shows `✓ main green` whenever no red-main episode is open
(`src/nightwright/agentic/dashboard/snapshot.py:292` `_main_red`,
`dashboard/static/home.js` `strip()` and the `main` popover). It names no project, and it says so
with projects that were never checked, or with no project at all.

nw already records what was checked: the red episode (`red.json`), the sentinel's last green and
last run, and each cadence job's last run. This spec reads those records per project and starts no
check of its own.

## Goals / Non-goals

**Goals**
- The strip and its popover say which project is in which state, worst first.
- Green and a tick mean that a check passed on the commit main is at now.
- The dashboard and the command line read the state from one place (SPEC-0844).

**Non-goals**
- New, extra or more frequent checks (IDEA-2063).
- Hiding nw's own project (IDEA-2064) and machine names (IDEA-2066).
- A new page layout. Only the text of the `main:` fact and the content of its popover change.
- The header dot, its "main red" message and the "Held, main is red" item text.
- Changing when merges are held (SPEC-0708, SPEC-0770).

## Decision

A new module `agentic/main_state.py` gives one state per registered project: `failing`,
`not_set_up`, `passing`, `checking`, `not_checked` or `never`. Only `passing` is green, and it
requires a passing check recorded for the exact commit at the tip of the project's base branch.
The home strip names the worst state, its popover has one row per project, and
`nw queue main-status` prints the same data.

```nw-picture
part: Merging
pictures:
  - type: design change
    title: Main is green only when a check passed on its newest commit
    inside: system
    parts:
      - {name: Dashboard, mark: changed, says: "One row per project, worst state first", file: dashboard}
      - {name: Command line and terminal app, mark: changed, says: "Prints the same state per project", file: cli_queue.py}
      - {name: Merging, mark: changed, says: "Works out each state and notes tested merges", file: main_state.py}
      - {name: Tests, mark: changed, says: "Shows while a check is running", file: sentinel.py}
      - {name: Your repositories}
    links:
      - [Dashboard, Merging, reads main status]
      - [Command line and terminal app, Merging, reads main status]
      - [Merging, Tests, reads check records]
      - [Merging, Your repositories, reads newest commit]
```

## Design

### State per project (`agentic/main_state.py`)

`statuses(cfg) -> list[dict]` covers `rules.registered_projects(cfg)` plus any project with an
open red episode. It writes nothing, takes no lock and starts nothing. `tip` is the commit of the
project's base ref (the one the sentinel uses). The first matching state wins:

1. **`failing`**: a red episode is open (`redmain.read`, with `redmain.enabled`); or, with no open
   episode, a red verdict is recorded at `tip` (the sentinel's last run with `ok: false` and not
   `cleared`, or a cadence job with `last_ok: false`).
2. **`not_set_up`**: no repository resolves, there is no `.nw/project.yaml`, it cannot be read, or
   it has no close-tier gate. `reason` says which.
3. **`passing`**: at least one of these holds for `tip`:
   - the sentinel's `last_green_sha` is `tip`;
   - the merge record (below) is for `tip`;
   - every close-tier gate of the project has `cwd` `.` and a cadence job with the same `cmd`, and
     each of those jobs has `last_green_sha == tip` (`checked_at` is the oldest of their times). A
     close gate that no job covers means this way does not apply.
4. **`checking`**: a sentinel or cadence run of the project is going on.
5. **`not_checked`**: some finished check is on record, but none of the above holds. `checked_at`
   is the newest finished check. `reason` is `main has changed`, `the last check did not finish`
   (the newest attempt has no verdict) or `the last failure was cleared`.
6. **`never`**: no finished check is on record. `reason` names an attempt that did not finish, if
   there was one.

An error while reading one project (git, an unreadable record) gives `not_checked` with reason
`could not be read` for that project only, never `passing`. An unreadable record alone does not
hide a passing proof from another record.

Each row has `project`, `state`, `checked_at`, `reason`. A `failing` row also has:

- `since`: the episode's `opened_at`, else the time of the red run;
- `fix_campaign`, `recheck` (`redmain.recheck`), `escalation` (the one recorded on the episode);
- `held`: `redmain.holding` for an ordinary campaign returns a reason (so it is false with the
  hold turned off, a pull-request merge policy, `fixed_since`, or no episode);
- `untouched_may_merge`: `held`, `allow_untouched` is on and every open red is from a scheduled job
  no gate runs. Use the same eligibility test `red_area` applies before it looks at a branch,
  factored into a function both call (SPEC-0770).

Rows are sorted `failing` (not re-checking, oldest first), `failing` with `recheck`, `not_checked`,
`never`, `not_set_up`, `checking`, `passing`, then by name.

### The merge record

A close gate that just passed on the commit that became main is a check of main. Next to the
existing merge hooks in `close.py` (`_record_cadence_merge`), and for every project: when
`gate_run` is not interrupted, `gate_run.head == merged`, and every close-tier gate has a result
that ran and passed in this run (none reused, skipped or missing), write
`<agentic>/projects/<project>/main_check.json` as `{"sha": merged, "at": <iso>}` atomically.
Otherwise leave the file as it is. A write error is a minor finding, never a park. It runs no test
and does not change the sentinel or cadence state.

### "Checking now"

`sentinel.run_lock` writes the holder's pid into the lock file. It now also empties the file before
it releases the lock. A project is being checked when the lock file holds the pid of a live
process, or `remote_jobs.standalone(cfg, project)` is not empty. The probe only reads: taking the
lock to probe it could make the runner's own run fail with `Busy`.

### Snapshot

`snap.main` keeps `red` as it is and gains `projects`, the rows above. No computed age is put into
the document, so `rev` does not move with the clock.

### Page (`home.js`)

The strip's `main:` fact, in the same slot:

| Condition, first match | Text | Look |
|---|---|---|
| section failed | `main unavailable` | plain |
| a `failing` project without `recheck` | `■ main failing: NAME, 2 h` (the longest; `, +N more` for the others) | `bad` |
| a `failing` project | `main re-checking: NAME` (`, +N more`) | `warn` |
| no project | `main: no projects` | plain, no tick |
| every project `passing` | `✓ main: N passing` | tick |
| otherwise | `main: P passing, Q not checked` (Q counts every other state) | plain, no tick |

The `main` popover is headed `Main` and has one row per project in the order given: the name, the
state in words and its detail. Only a `passing` row uses the green mark (`gd`).

| State | Words and detail |
|---|---|
| `passing` | `passing`, `checked 2 h ago` |
| `failing` | `failing`, `since 2 h`, what is being done, what is held |
| `not_checked` | `not checked since 3 h ago`, the reason |
| `never` | `never checked`, the reason if any |
| `not_set_up` | `not set up (no tests)` when there is no close gate, else `not set up` and the reason |
| `checking` | `checking now` |

What is being done is the first that applies: the re-check line (`recheckLine`); the fix item's
steps and text as today; `waiting for your answer: ESC-n`; `no fix yet`. The "Open the failing
check" link stays.

What is held, with `held`: `Only NAME's merges are held. Fixes for this failure and docs-only
merges still go through.`, plus, with `untouched_may_merge`, `So does a change that does not touch
the failing scheduled check's area.` Without `held`: `NAME's merges are not held.`

The old texts `main green`, `main red`, `Main is green` and `Nothing merges until` go. On a phone
(`body.home.phone`) the fact and each row wrap; long project names break, and nothing scrolls
sideways.

### Command line

`nw queue main-status [--json]` prints one line per project (name, state words, age or reason) from
`statuses`; `--json` prints the rows. It exits 0 whatever the states are.

### Map changes

- `Merging`: Test once more, merge, and tell whether each main passes
- Add `src/nightwright/agentic/main_state.py` to the `owns` of `Merging`.
- Add `Merging: reads main status` to the `uses` of `Dashboard` and of
  `Command line and terminal app`. `Merging` already uses `Tests` and `Your repositories`.
- `_records.yaml`: new record `Main check` (where: `project folder`; fields: `commit that passed`,
  `when`), the link `[Queue item, Main check, may leave]`, placed in the free first place of the
  third row.

## Alternatives considered

- **Count only the sentinel and cadence records.** After each queue merge the project would read
  "not checked" for hours although the close gate had just passed on that commit.
- **Count a pass on an older commit as passing.** It would show untested changes as fine.
- **Probe the run lock with `sentinel.running`.** It takes the lock and can collide with a run.

## Acceptance criteria

- [x] AC1: A project whose base tip has no passing check on record is never `passing`, including a
      project never checked, one without close gates, one whose main moved after a green check and
      one whose records cannot be read.
- [x] AC2: A project is `passing` when the sentinel's green, the merge record, or cadence jobs that
      together cover every close-tier gate are all at the base tip.
- [x] AC3: An open red episode, or an uncleared red verdict at the tip, gives `failing` with its
      `since`.
- [x] AC4: A merge whose close-tier gates all ran and passed on the merged commit writes the merge
      record; a merge with a reused, skipped, missing or failed gate does not.
- [x] AC5: `checking` shows while a sentinel or cadence run holds the lock or has a standalone
      remote job, not after it ends, and reading the state takes no lock.
- [x] AC6: The strip shows the text of the table above for each condition, and a tick only when
      there is at least one project and all are `passing`.
- [x] AC7: The popover has one row per registered project, worst first, with the words and details
      above; only `passing` rows are green.
- [x] AC8: A failing row says that only that project's merges are held and names the exceptions,
      adds the SPEC-0770 sentence only with `untouched_may_merge`, and says "not held" when
      `held` is false.
- [x] AC9: At 390 px wide the strip and the popover, with several projects and a long name, have no
      horizontal overflow.
- [x] AC10: `nw queue main-status --json` returns the same rows as `snap.main.projects`.

## Test plan

- **Automated tests:**
  - New `tests/test_main_state.py`, with `pytestmark = pytest.mark.fast`: temporary git
    repositories and data dir. One case per state and reason, the order, an unregistered project
    with an open episode, a broken record, the three ways to pass, cadence jobs partly at the tip,
    a close gate that no cadence job covers with every other job at the tip (not `passing`),
    `held` and `untouched_may_merge` (AC1–AC3, AC8); the close merge hook with complete, reused,
    skipped, missing and failed gate results (AC4); the lock probe with a held, released and stale
    lock and a standalone job (AC5); the `nw queue main-status` output (AC10).
  - `tests/test_dashboard_home_data.py`: `snap.main` has `red` and `projects`, equal to
    `statuses`; `rev` is unchanged when only the clock moves (AC10).
  - `tests/js/page_logic.test.js`, run by `tests/test_dashboard_page_logic.py`: the strip text and
    tick for each table row, the popover rows, order, green marks and held sentences (AC6–AC8).
  - `tests/test_dashboard_layout.py`: the home page at 390×844 with six projects, one with a
    40-character name, strip and popover open (AC9).
- **Manual verification:** `uv run nw queue main-status` in the worktree; each registered project
  is listed and none without a recorded check says `passing`. Record the output under
  `### Test record`.
- **Regression guard:** the tests above, the existing sentinel tests touched by the lock change,
  `python3 tools/test_tiers.py --check` exits 0, `python3 tools/spec_lint.py` exits 0 and the
  project's gates pass.

### Test record (2026-12-28)

- `uv run pytest -q tests/test_main_state.py tests/test_dashboard_home_data.py
  tests/test_agentic_sentinel.py tests/test_dashboard_page_logic.py`: 193 passed.
- `nw gate test` on a worker, `tests/test_dashboard_layout.py -k "main_fact or home_fits or
  phone_preview"`: passed (GATEJOB-5374); `-k main_fact` again with a check that both cases ran and
  were not skipped: 2 passed (GATEJOB-5375).
- `python3 tools/test_tiers.py --check` exit 0; `python3 tools/spec_lint.py` exit 0.
- After the first gate run: three expectations made stale by this change were updated (the
  watermark's new last element in `tests/test_dashboard_snapshot.py`, the 12th box of the stored
  data view in `tests/test_dashboard_layout.py`, the `Main check` record in
  `tests/test_system_map.py`). `uv run pytest -q tests/test_dashboard_snapshot.py
  tests/test_dashboard_identity.py tests/test_system_map.py tests/test_skills.py
  tests/test_completion.py tests/test_picture_notes.py`: 452 passed. All of
  `tests/test_dashboard_layout.py` on a worker, none skipped: passed (GATEJOB-5376).
- The affected tests and the other suites were left to gating.
- AC1: `tests/test_main_state.py::test_main_moved_after_a_green_check`,
  `::test_never_checked_and_an_attempt_that_did_not_finish`,
  `::test_not_set_up_reasons_and_never_passing_on_a_green_record`,
  `::test_a_broken_record_is_not_passing_and_does_not_hide_another_proof`,
  `::test_a_record_of_the_wrong_shape_is_not_checked`,
  `::test_a_git_error_is_not_checked_for_that_project_only`
- AC2: `::test_each_of_the_three_ways_to_pass_at_the_tip`,
  `::test_cadence_jobs_partly_at_the_tip_are_not_passing`,
  `::test_a_close_gate_without_a_cadence_job_is_not_covered`,
  `::test_a_close_gate_in_another_folder_is_not_covered`
- AC3: `::test_an_open_episode_is_failing_with_its_fields`,
  `::test_an_uncleared_red_verdict_at_the_tip_is_failing`
- AC4: `::test_a_complete_close_run_on_the_merged_commit_writes_the_record`,
  `::test_an_incomplete_run_leaves_the_record_as_it_is`,
  `::test_a_close_writes_the_record_of_the_merged_commit`,
  `::test_a_record_that_cannot_be_written_is_a_minor_finding_not_a_park`,
  `::test_a_close_that_adds_a_close_gate_writes_no_record`,
  `::test_a_close_gate_that_the_merge_adds_or_changes_writes_no_record`,
  `::test_a_close_gate_that_the_merge_removes_still_writes_the_record`,
  `::test_a_merged_config_that_cannot_be_read_writes_no_record`
- AC5: `::test_checking_while_the_lock_is_held_and_not_after`,
  `::test_reading_without_records_writes_nothing`,
  `::test_a_stale_or_unusable_lock_file_is_not_a_run`, `::test_a_standalone_remote_job_is_a_run`
- AC6: `tests/js/page_logic.test.js` "SPEC-0846 the main fact: each row of the table…"
- AC7: same file, "SPEC-0846 the Main popover: a row per project in order…" and "…with no
  project, and with the section in error"; `tests/test_main_state.py::test_the_order`,
  `::test_a_failing_row_names_the_fix_that_has_no_outcome`
- AC8: same file, "SPEC-0846 a failing row says which merges are held";
  `tests/test_main_state.py::test_held_and_untouched_follow_the_settings`,
  `::test_fixed_since_and_a_pull_request_policy_hold_nothing`
- AC9: `tests/test_dashboard_layout.py::test_the_main_fact_and_rows_do_not_scroll_sideways_on_a_phone`
- AC10: `tests/test_main_state.py::test_main_status_prints_the_rows`,
  `tests/test_dashboard_home_data.py::test_main_has_the_red_episodes_and_every_projects_state_and_keeps_its_rev`
- Manual, `uv run nw queue main-status` in the worktree:

  ```
  RatosBar           never checked
  boardwright        never checked
  comfort-assistant  never checked
  jerome             never checked
  pwrctl             not set up     no .nw/project.yaml
  Meta-Tools         checking now   last check 2m ago
  ```

  "checking now" is the rollout case in As shipped: the running queue's old code left its process
  id in the lock file. No run held the lock.

- After the integration gate failed on an extra first build: `uv run pytest -q
  tests/test_dashboard_stream.py tests/test_main_state.py tests/test_dashboard_snapshot.py
  tests/test_dashboard_home_data.py`: 147 passed. The watermark's first call is covered by
  `tests/test_main_state.py::test_the_watermark_before_the_first_read_is_the_one_after_it`,
  `::test_a_failing_first_read_is_not_retried_by_the_watermark` and
  `::test_the_watermark_of_a_missing_data_dir_reads_no_project`.

- After the review finding on merged config changes: `uv run pytest -q tests/test_main_state.py`:
  65 passed.

### As shipped

- The merge record also needs the merged checkout's close gates (name, command, folder) to be
  among those the close ran with: a gate the merged branch adds or changes has not run, so no
  record is written.
- The dashboard now stores a color slot for the internal project even when nothing else names it
  (SPEC-0681), since `snap.main.projects` always lists it; `tests/test_dashboard_push_e2e.py`
  leaves exactly the two color files out of its no-write comparison.
- Shared with SPEC-0847, which landed first: the merge record is written by
  `sentinel.write_main_check`, only when the close reused no gate result and at least one close
  gate is required; the commit `main_state` reads is `sentinel.check_ref`, so the remote base for
  a pull-request project.
- A fourth `not_checked` reason, `not every test has run on main's newest commit`: some scheduled
  job is green at the tip but the close gates are not all covered. `main has changed` would be
  false there.
- `main_state` reads the base tip from git's ref files and asks git only when they cannot answer,
  so a dashboard build still starts no subprocess (SPEC-0661).
- `main_state.signature` is part of the dashboard watermark: the records and the ref and config
  files last read. Without it a commit made outside the queue would leave a green mark up. Its
  first call reads the states once, because the dashboard takes the watermark before its first
  build and would otherwise build twice.
- Ages use the page's existing form (`2h`, `42m`).
- `+N more` counts the other failing projects without a re-check, or the other re-checking ones
  when every failing project is re-checking.
- Rollout: a lock file written before this change keeps the last holder's pid. If that process is
  still alive (the queue runner), the project reads `checking now` until its next run releases the
  lock and empties the file. It never reads as passing for this reason.

## Rollout / migration

No migration. `main_check.json` appears with the first qualifying merge after the change; until
then a project passes only through sentinel records, or cadence records that cover every close
gate. A project that reads `not checked` where it read `main green` is the intended result.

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
