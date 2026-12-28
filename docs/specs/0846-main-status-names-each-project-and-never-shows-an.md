---
id: SPEC-0846
title: "Main status names each project and never shows an unchecked project as passing"
short_title: "Main status per project"
status: accepted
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

- [ ] AC1: A project whose base tip has no passing check on record is never `passing`, including a
      project never checked, one without close gates, one whose main moved after a green check and
      one whose records cannot be read.
- [ ] AC2: A project is `passing` when the sentinel's green, the merge record, or cadence jobs that
      together cover every close-tier gate are all at the base tip.
- [ ] AC3: An open red episode, or an uncleared red verdict at the tip, gives `failing` with its
      `since`.
- [ ] AC4: A merge whose close-tier gates all ran and passed on the merged commit writes the merge
      record; a merge with a reused, skipped, missing or failed gate does not.
- [ ] AC5: `checking` shows while a sentinel or cadence run holds the lock or has a standalone
      remote job, not after it ends, and reading the state takes no lock.
- [ ] AC6: The strip shows the text of the table above for each condition, and a tick only when
      there is at least one project and all are `passing`.
- [ ] AC7: The popover has one row per registered project, worst first, with the words and details
      above; only `passing` rows are green.
- [ ] AC8: A failing row says that only that project's merges are held and names the exceptions,
      adds the SPEC-0770 sentence only with `untouched_may_merge`, and says "not held" when
      `held` is false.
- [ ] AC9: At 390 px wide the strip and the popover, with several projects and a long name, have no
      horizontal overflow.
- [ ] AC10: `nw queue main-status --json` returns the same rows as `snap.main.projects`.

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

## Rollout / migration

No migration. `main_check.json` appears with the first qualifying merge after the change; until
then a project passes only through sentinel records, or cadence records that cover every close
gate. A project that reads `not checked` where it read `main green` is the intended result.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual step performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
