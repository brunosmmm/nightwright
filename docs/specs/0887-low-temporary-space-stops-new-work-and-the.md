---
id: SPEC-0887
title: "Low temporary space stops new work, and nw says so"
short_title: "Say when temp space stops work"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2209
parent: SPEC-0865
kind: feature
depends_on: [SPEC-0880]
tags: [queue, observability, dashboard]
---

## Context

From 2026-12-28 23:57 to 2026-12-29 00:17 the runner started no new work: `/tmp` had 502 MB free for the user (quota
6283 MB), under `agentic.events.tmp_min_free_mb` (512). The pause was right (SPEC-0253), but only the event log said
why. Ready items waited under the cause `other`, `nw queue suggest` said `the queue is paused`, and the dashboard said
nothing.

What exists:

- `events.temp_pressure` checks the temp folder and the agentic folder, by free space, free inodes and the user's quota.
- The tick then sets `admission_paused = "temp_pressure"` and records the wait as `("other", "temp_pressure")`.
- `tmp_space.largest` lists the largest entries with an owner of `queue`, `session` or `unknown`. It goes only into the
  `temp_pressure` event, and does not say which session.
- `disk_clean.sweep` removes the `tmp` folders of finished campaigns, and of killed spec reviews after a day.
- `store.sweep_campaign_tmp` (every tick) and the `run.end` append already remove the folder of a run or gate whose end is
  in the campaign's ledger; a run or gate folder without that event stays until the campaign ends.
- Several nw commands make folders in the system temp folder; one that is killed leaves its folder behind.

In the 2026-12-28 event the largest entries were session folders and two folders nw cannot show it made (`/tmp/rt.Mify`,
1.3 GB, and `/tmp/nw0672`, 230 MB, whose name only looks like nw's). So cleaning alone would likely not have ended that
pause: saying why it happened, and who holds the space, is the main part.

## Goals / Non-goals

**Goals**
- Low temporary space is a cause of its own in held-up time and in the system timeline.
- The dashboard's top line says that no new work starts, why, how much is free, what is largest and who uses it.
- nw removes its own leftovers, records what it removed, and never removes a folder it did not make.

**Non-goals**
- Changing when nw pauses, its thresholds or what a pause stops.
- Removing anything a session or a person made, or judging a folder by its name.
- Changing or recording the existing removals of run and gate folders.
- Cleaning or watching temp space on workers.
- A dashboard page of the timeline (IDEA-2226) and usage limit handling (the other parts of SPEC-0865).

## Decision

`temp_space` ("low temporary space") joins `waits.CAUSES` and replaces `other`/`temp_pressure`, also for past records.
The system timeline keeps a `resource` `low_temp` period while the pause condition holds. While it holds, the dashboard
and `nw queue suggest` say so, and the dashboard lists the largest folders with who uses each. Before pausing, nw
removes its own leftovers that the existing removals miss, records them in a `temp_removed` event and checks again. A
folder is nw's only when it is inside nw's own data folder or carries nw's marker.

```nw-picture
part: Queue
pictures:
  - type: design change
    title: nw says when low temporary space stops new work, and clears its own
    inside: system
    parts:
      - {name: Queue, mark: changed, says: "Clears its leftovers, then records why it pauses", file: queue.py}
      - {name: "Private /tmp", mark: changed, says: "Marks nw's folders and names who uses the big ones", file: tmp_space.py}
      - {name: System timeline, mark: changed, says: Keeps periods of low temporary space, file: system_timeline.py}
      - {name: Dashboard, mark: changed, says: Top line says why no new work starts}
    links:
      - [Queue, "Private /tmp", asks what is large]
      - [Queue, System timeline, updates after ticks]
      - [Dashboard, Queue, reads the pause note]
```

## Design

### The cause (`agentic/waits.py`, `agentic/queue.py`)

- `CAUSES["temp_space"] = "low temporary space"`, no detail.
- `waits.normalize` turns `("other", "temp_pressure")` into `("temp_space", None)`, so earlier hours count under the new
  cause without rewriting any ledger.
- `_WAIT_ORDER` holds `("temp_space", None)` where `("other", "temp_pressure")` stood, and the tick records it for every
  ready queued item while admission is paused for this reason. Waiting and running items carry on as before.
- A usage limit does not replace it (`waits.replaced` is unchanged).
- `dashboard/static/worknames.js` gets `temp_space: "for temporary space"`; causes without words there are not shown.

### The timeline (`agentic/system_timeline.py`)

- The sample adds `kind: resource`, `what: low_temp`, `machine: local`. It is open while `events.temp_pressure` returns a
  result and ends when it returns none. There is no 25 percent margin: the period is exactly what stops new work.
- `why` is `502 MB free in /tmp`, or `9% of inodes free in /tmp` when only inodes are short.
- The check reads `statvfs` and the quota only: no subprocess and no process scan in the sample.
- `low_temp` joins waits of cause `temp_space`. This changes SPEC-0880's rule, under which local `low_disk` joined them;
  `low_disk` now joins none.
- No backfill: `temp_pressure` events have no end.

### The pause note

While admission is paused for temp space, the tick writes `<agentic>/temp-space.json`:
`{at, path, free_mb, free_inodes_pct, largest: [{path, mb, owner, who}], removed: {count, mb, at} | null}`. It is a
short-lived cache: rewritten at most once every 60 seconds, its `largest` measured (about 2 s, `tmp_space.largest`) at
most once every 5 minutes, and deleted by the first tick that finds no pressure. A failure to write it never fails the
tick.

### Who uses a folder (`agentic/tmp_space.py`)

Each row of `largest` gets `who`, a short text:

| row | `who` |
|---|---|
| a campaign's (`owner: queue`) | `queue: <campaign>` with `/<run>` when known, else `queue` |
| a live process of this user uses it | `conductor`, `helper of <project>`, else `session in <project or folder name>` |
| anything else | `owner not known` |

A process uses a folder when its `TMPDIR` or `CLAUDE_CODE_TMPDIR`, its working directory or an open file is the folder
or inside it (read from `/proc`, inside the existing time budget; only for the listed folders, only while space is low).
A process belongs to the conductor or a helper when it, or one of its ancestors, is that session's Claude Code process:
the `claude_pid` (with its start ticks, `conductor_cost.session_alive`) recorded for the conductor's reader, or for a
`steward:<project>` mailbox. The project of any other session is the registered project that holds the working
directory. nw's own runner and dashboard processes do not count.

### Removing nw's own leftovers (`agentic/disk_clean.py`, `agentic/tmp_space.py`)

**Marked folders.** A new context manager `tmp_space.made_folder(what)` creates `<temp>/nw-<what>-XXXXXXXX/` holding
`.nw-made.json` (`{schema: "nw.made.v1", path, pid, started}`) and an empty `work/`, yields `work/` and removes the whole
folder on exit. The `tempfile.TemporaryDirectory` calls of `release_archive.py`, `backlog.py`, `gate_agent_tests.py`,
`gitops.py`, `remote_personas.py`, `runner_unit.py`, `workers_bootstrap.py` and `workers_update.py` use it.

**Existing removals.** `store.sweep_campaign_tmp`, the `run.end` append, a gate run's own removal of its folder and the
terminal campaign sweep stay as they are: they emit no `temp_removed` and make no use test. The first three have no off
switch; the terminal sweep stays under `agentic.disk_clean.enabled`, as today.

**What the new cleanup may remove.** Only these, and only when no live process of this user uses the folder (the test
above):

| folder | ended when |
|---|---|
| `campaigns/<id>/tmp/run-<run_id>` | the run has no `run.end`, and its `proc.json` wrapper and `child.json` process group are gone |
| `campaigns/<id>/tmp/gate-<seq>` | its owner record names a process that is gone, and the campaign has no live close job |
| `spec-reviews/*/tmp` | its process is gone (no one-day wait while space is low) |
| `$TMPDIR` or `/tmp`: `nw-*` with a marker | the marker's `path` is this folder and its `pid`/`started` process is gone |

The gate owner record is new: `gates.py` writes `campaigns/<id>/tmp/gate-<seq>.json` (`{pid, started}` of the process
running the gate run) beside the folder when it claims or takes over the folder, and removes it with the folder. It
needs no `gate` event, and it is a process marker like `proc.json`, not inside the gate's `TMPDIR`.

A symlink, a folder of another user, a folder without a readable marker in the temp folder, and anything whose state
cannot be established (a gate folder without an owner record, a run folder without both process records) stay. The name
alone never counts. Folders made before this change have no marker and stay. The ssh control folder stays.

**When.** When a tick finds temp pressure, it runs this cleanup (at most once every 5 minutes), checks again and admits
work if the pressure is gone. The hourly sweep does the same removals. `agentic.disk_clean.enabled: false` turns this
cleanup off in both places.

**Record.** Each cleanup that removed something emits one `temp_removed` event: `{reason: "low_space"|"sweep", count, mb,
folders: [{path, mb}]}` (at most 20 folders listed; `count` and `mb` cover all). It wakes nobody and shows in the same
event scope as `temp_pressure`.

### What the human sees

- The snapshot's `health.temp` is null without pressure, else the live `temp_pressure` result plus `largest` and
  `removed` from the pause note when it is under 10 minutes old.
- The home page's top line (`troubleModel`) and the shared header (`app.js`) include, at warning level:
  `not starting new work: temporary space is low (502 MB free)`. When only inodes are short the bracket is
  `(9% of inodes free)`.
- The home page's runner card gets, as text lines inside the card: the short folder (`path`), up to five
  `<folder> — <size> — <who>` lines, and `nw removed 3 of its own folders (120 MB)` when `removed` is set. No card, panel
  or column is added or moved.
- `busy_why` (`agentic/suggest.py`) says `the queue is paused: temporary space is low (502 MB free in /tmp)`; for a
  usage limit it says `the queue is paused: a usage limit holds it`.

### Map changes

- `Private /tmp`: Scratch folders of runs and of nw, and who fills temp space
- `queue.yaml`: add `Private /tmp: asks who uses` under `uses`.
- `_records.yaml`: add record `name: Temp space note`, `where: data folder`,
  `fields: [how much is free, largest folders and who uses them, what nw removed]`, and place it in the last row as
  `[Temp space note, ~, System period]`.

## Alternatives considered

- **Keep `other` and only word the detail** — held-up totals would still hide the cause.
- **Remove everything named `nw*` in `/tmp`** — the 2026-12-28 list shows such a folder that nw cannot show it made.
- **A registry file of folders nw made** — a marker inside the folder goes with it and cannot point at another folder.
- **Measure the largest folders in the dashboard** — a 2 second walk does not belong in a snapshot.

## Acceptance criteria

- [x] A tick under temp pressure records `temp_space` for a ready queued item, and `nw queue list` and the waiting report
      name it `low temporary space`; a stored `other`/`temp_pressure` wait reads the same way.
- [x] A usage limit in force does not turn a `temp_space` wait into `usage_limit`.
- [x] The system timeline holds one `resource` `low_temp` period from the first sample under pressure to the first one
      without, with the free amount in `why`, and counts `temp_space` waiting inside it and not inside `low_disk`.
- [x] Under pressure the home page top line and the shared header hold `not starting new work: temporary space is low
      (N MB free)`, or the inode wording; without pressure neither does.
- [x] The runner card lists the largest folders with size and `who`, and what nw removed.
- [x] A folder used by a live process is listed with that session (its project, or `conductor` or `helper of …`), a
      campaign's folder with the campaign, and any other as `owner not known`.
- [x] `busy_why` names temporary space with the free amount, or the usage limit, in its paused answer.
- [x] Cleanup removes a run folder left without `run.end` whose processes are gone, a gate folder whose recorded owner
      is gone, a killed spec review's `tmp` (also one less than a day old) and a marked folder whose maker is gone, and
      emits `temp_removed` naming them with their sizes.
- [x] A gate run writes its owner record when it claims its folder and removes it with the folder.
- [x] This cleanup keeps: an unmarked folder (also one named `nw…`), a marked folder whose maker lives or whose marker
      names another path, a symlink, a run or gate not shown to have ended, and any folder a live process uses.
- [x] When the cleanup ends the pressure, the same tick admits work; with `agentic.disk_clean.enabled: false` this
      cleanup removes nothing.
- [x] Every listed `TemporaryDirectory` call makes its folder through `made_folder`, and the folder is gone after a
      normal exit.

## Test plan

- **Automated tests** (extend the modules; their tier markers stay):
  - `tests/test_waits.py`: the label, `normalize` of the old pair, no replacement by a usage limit.
  - `tests/test_waits_tick_integration.py`: the tick's record for a ready item; cleanup that clears the pressure admits
    in the same tick; the pause note is written and then deleted.
  - `tests/test_system_timeline.py`: the period's open and end, `why` for space and inodes, the join with waits.
  - `tests/test_queue_suggest.py`: both paused answers.
  - `tests/test_tmp_quota.py`: `who` for a campaign folder, a folder held by a real child process (by environment and
    by working directory), and an unused one; `who` is `conductor`, and `helper of <project>`, for a folder held by a
    sibling of the follower under a stand-in session process.
  - `tests/test_disk_clean.py`: every removed and every kept case above on a temporary tree, the event, the off switch,
    `made_folder` on normal exit and after its maker was killed, and the gate owner record of a real gate run (written,
    then removed).
- **New module** `tests/test_temp_space_notice.py` with `pytestmark = pytest.mark.fast`: `health.temp` with and without
  pressure and with a stale pause note; the top line and runner card words, running `home.js` with `node` as
  `tests/test_main_state.py` does (skipped without `node`); the cause words in `worknames.js`.
- **Tiers:** `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none; the low space condition is made in tests by patching the free figures.
- **Regression guard:** the project's gates pass; `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-29)

Ran `uv run pytest -q` on `tests/test_waits.py`, `test_waits_tick_integration.py`, `test_system_timeline.py`,
`test_queue_suggest.py`, `test_tmp_quota.py`, `test_disk_clean.py`, `test_temp_space_notice.py`,
`test_agentic_event_scope.py`, `test_agentic_quiet.py` and `test_dashboard_snapshot.py`: all passed (the `node` tests ran).
`tools/test_tiers.py --check`, `tools/system_map.py` and `tools/spec_lint.py` exit 0. The affected tests are left to
the queue's gates. The last three modules changed only because `temp_removed` and `health.temp` are new.

After the first gate run, `gitops.py` and `backlog.py` import `made_folder` inside the function that uses it, so that
both still load without `orgparse` (the bare `python3` of the spec-lint gate reaches `gitops`). Ran
`tests/test_spec_lint_epic_children.py` and `tests/test_disk_clean.py`: 70 passed.

The second gate run found the pinned list of stored records in `tests/test_system_map.py` without `Temp space note`;
the test now expects it, as Map changes says. Ran `tests/test_system_map.py`: all passed.

The third gate run found `tests/test_usage_limit_waits.py::test_each_kept_cause_stays` still listing
`other`/`temp_pressure` as a cause that is read unchanged. This spec replaces it with `temp_space`, also for past records,
so the case now lists `("temp_space", None)` and still checks that a usage limit does not replace it. The stored old record
later in that file stays. Ran `tests/test_usage_limit_waits.py`: all passed. A search of `tests/` for other expectations
of the old pair, the paused answer, the list of causes and the conductor skill's held events found none that is outdated.

- AC1: `tests/test_waits_tick_integration.py::test_queued_rows[temp]`,
  `::test_a_limit_keeps_the_temp_space_wait_and_listings_name_it`,
  `tests/test_waits.py::test_low_temporary_space_is_a_cause_of_its_own`
- AC2: `tests/test_waits_tick_integration.py::test_a_limit_keeps_the_temp_space_wait_and_listings_name_it`
- AC3: `tests/test_system_timeline.py::test_low_temp_is_one_period_from_pressure_to_none`,
  `::test_report_joins_waiting_and_cost`
- AC4: `tests/test_temp_space_notice.py::test_the_top_line_and_the_shared_header_say_why`,
  `::test_the_free_words_name_inodes_only_when_only_they_are_short`
- AC5: `tests/test_temp_space_notice.py::test_the_runner_card_lists_the_folders_and_what_nw_removed`,
  `::test_health_temp_takes_the_folders_from_a_fresh_note`
- AC6: `tests/test_tmp_quota.py::test_who_names_the_session_of_a_live_process`,
  `::test_who_names_the_conductor_and_a_helper`, `::test_who_gives_the_data_folder_to_the_queue`,
  `::test_largest_names_owners_and_deletes_nothing`, `::test_the_runner_and_dashboard_are_not_users`
- AC7: `tests/test_queue_suggest.py::test_busy_causes`
- AC8: `tests/test_disk_clean.py::test_leftovers_go_and_everything_else_stays`,
  `::test_the_sweep_does_the_same_but_keeps_a_young_spec_review`, `::test_the_event_lists_twenty_folders_and_counts_all`
- AC9: `tests/test_disk_clean.py::test_a_gate_run_writes_its_owner_record_and_removes_it`
- AC10: `tests/test_disk_clean.py::test_leftovers_go_and_everything_else_stays`,
  `::test_a_marked_folder_needs_a_readable_marker_of_its_own`, `::test_another_users_folder_stays`,
  `::test_a_linked_campaign_tmp_is_left_alone`, `::test_without_a_process_list_nothing_is_removed`
- AC11: `tests/test_waits_tick_integration.py::test_a_cleanup_that_ends_the_pressure_admits_in_the_same_tick`,
  `tests/test_disk_clean.py::test_disabled_cleanup_removes_nothing`
- AC12: `tests/test_disk_clean.py::test_the_listed_commands_make_marked_folders`,
  `::test_made_folder_is_gone_after_a_normal_exit_and_cleared_after_a_kill`

### As shipped

Built to the Design, with these additions and differences.

- `who` gives nw's data folder, and anything in it, to `queue`.
- A process whose `/proc` entries cannot be read is passed over in the use test; the folder's own end condition must
  still hold. When processes cannot be listed at all, nothing is removed.
- `temp-space.json` also holds `largest_at`, so the 5 minute limit survives a restart. A cleanup that removed
  something rewrites the note even within 60 seconds.
- `health.temp` also holds `free`, the words for how much is free.
- `nw queue list` shows `low temporary space` in the `waiting on` column of a ready queued item, from the live check
  (`temp_wait` in the payload).
- A gate folder's owner record is removed by `store.clear_child_tmp`, so `sweep_campaign_tmp` removes it too.
- The hourly sweep still keeps a killed spec review's `tmp` for a day; it now also makes the use test.
- `temp_removed` is a held event, listed with the other held ones in the conductor skill.
- The map also gets `Dashboard` uses `Private /tmp`, which reads the note.

```nw-picture
part: Queue
pictures:
  - type: design change
    title: nw says when low temporary space stops new work, and clears its own
    inside: system
    parts:
      - {name: Queue, mark: changed, says: "Clears its leftovers, then records why it pauses", file: queue.py}
      - {name: "Private /tmp", mark: changed, says: "Keeps the pause note and names who uses folders", file: tmp_space.py}
      - {name: System timeline, mark: changed, says: Keeps periods of low temporary space, file: system_timeline.py}
      - {name: Dashboard, mark: changed, says: Top line says why no new work starts}
    links:
      - [Queue, "Private /tmp", writes the pause note]
      - [Queue, System timeline, updates after ticks]
      - [Dashboard, "Private /tmp", reads the pause note]
```

## Rollout / migration

No data moves. Past waits are re-read under the new cause. Past timeline records stay as they are. Restarting the runner
and the dashboard picks up the change.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass and the queue's gates pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
