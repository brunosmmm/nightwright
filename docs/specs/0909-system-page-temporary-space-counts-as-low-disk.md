---
id: SPEC-0909
title: "System page: temporary space is not low disk, and a run in progress is no gap"
short_title: "Low disk and gaps on the System page"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2308
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [dashboard, observability]
---

## Context

Two faults were seen on the live System page ([SPEC-0903](./0903-a-system-page-that-shows-what-held-work-up-and.md))
on 2026-12-29.

1. "Test machines and disk" showed low disk from 02:49 with "3.4 GiB free (44%)". The local sample of
   `low_disk` reads both the data folder and the temporary folder
   (`src/nightwright/agentic/system_timeline.py`, `_take_sample`), and `_disk_level` calls any filesystem with
   under 5 GiB free low. The temporary space here is 7.7 GB in all. It already has its own period, `low_temp`,
   and its own limit ([SPEC-0887](./0887-low-temporary-space-stops-new-work-and-the.md)).
2. The page's last line read "Not all could be read: IDEA-...: run 004-implementer: no run record; ... no
   run.json". That run was still going. `_run_rows` (`src/nightwright/agentic/history.py`) reports a missing
   record for any run without one, and `system_doc.build` passes the raw text on.

## Goals / Non-goals

**Goals**
- The temporary space is judged by its own limit only.
- A drive is low by its free size only when it is much larger than that size, else by its free share.
- The open wrong low-disk period ends.
- A run in progress is no gap.
- A real gap is said once per item, in plain words, without file names.

**Non-goals**
- Changing the look of the page. The approved layout (branch `system-page-mockup`) stays, and
  `dashboard/static/` is not edited.
- Changing the temporary space's limit, its `low_temp` period or when new work pauses.
- Rewriting the timeline's log. The wrong period gets an end and leaves the page as it ages out of the
  2-day window.
- The wording of gaps outside the System page (run page, history, `nw system timeline`).

## Decision

The local `low_disk` sample reads the data folder's filesystem only. A filesystem of 20 GiB or more, or of
unknown size, is low under 5 GiB free; every filesystem is low under 5 percent free. A run that the ledger
has not ended, in a campaign that is still open, reports no gap for its record files. The System document
says each item with a real gap once, by its work name.

```nw-picture
part: History
picture: none
```

## Design

### Low disk (`agentic/system_timeline.py`)

This changes the "Low disk" rule of
[SPEC-0880](./0880-a-timeline-of-the-system-s-state-apart-from-the.md).

- `_take_sample` passes only `_disk(cfg["data_dir"])` to `low("low_disk", LOCAL, ...)`. A temporary folder
  on the same filesystem as the data folder is still covered by that reading. The temporary space is judged
  by `_sample_temp` alone.
- `_disk_level` applies the size limit only when `total` is unknown or `total >= 4 * LOW_DISK_BYTES`
  (20 GiB):
  - low: `(by_size and free < LOW_DISK_BYTES) or share < LOW_DISK_SHARE`;
  - clear: `(not by_size or free >= LOW_DISK_BYTES * CLEAR) and share >= LOW_DISK_SHARE * CLEAR`;
  - with an unknown size the share parts do not apply, as today.
- The factor 4 means the size limit can call a drive low only with 25 percent free or less.
- The open wrong period needs no migration: the first sample with the new code finds the data folder's
  drive clear and ends it.

### A worker's drive size (`agentic/worker.py`)

`nw worker info --json` gains `total_bytes`, the size of the filesystem `free_bytes` is read from.
`_sample_worker` passes it to `_disk_level`. A worker that does not report it (an older `nw`) has an unknown
size and is judged by size, as today.

### A run in progress (`agentic/history.py`)

`_run_rows` also takes the campaign's state. A run is in progress when the state is not in
`store.TERMINAL_STATES` and the ledger has no `run.end` for it. For such a run it adds no `no run.json`,
`no run record`, `run.json malformed` or `result.json malformed` gap. Its row is otherwise unchanged. All
three callers pass the state.

A run that ended without a record, or that a closed campaign never ended, keeps its gaps. The queue writes a
`run.end` for a run it finds lost, so a lost run of an open campaign is reported from then on.

### Plain gaps (`agentic/dashboard/system_doc.py`)

`build` turns the gaps of `periods` and `window_segments` into at most these texts, without repeats:

- `times of <name> are incomplete`, one per item: every gap whose text before the first `": "` is a campaign
  id, whatever follows. `<name>` is the item's `worknames.work_name`, as in `items`, falling back to the
  campaign's label or id. Two campaigns with the same name give one text. Sorted by name.
- `parts of the system's history are incomplete`, once, for every other gap (the runner's journal, the event
  log, the timeline's log, usage limits, gate slots).

The page already shows `gaps` after "Not all could be read: ", so it needs no change.

## Alternatives considered

- **Raise or lower the 5 GiB limit** — any one size is wrong for a small filesystem.
- **Skip only memory-backed temporary folders** — the temporary space has its own limit wherever it is.
- **Drop all gaps from the page** — an item with missing times would look complete.
- **Ask the run's processes whether it is alive** — the run rows are kept in a cache that a process exit
  does not renew; the ledger's `run.end` does.

## Acceptance criteria

- [x] With the temporary folder at 3.4 GiB free of 7.7 GiB and the data folder's drive clear, a sample opens
      no `low_disk` period.
- [x] A drive of 20 GiB or more, or of unknown size, is low under 5 GiB free; a smaller drive with under
      5 GiB free is low only under 5 percent free; any drive under 5 percent free is low.
- [x] A local `low_disk` period that is open while the data folder's drive is clear ends at the next sample,
      also when the temporary folder is still under 5 GiB free.
- [x] Temporary pressure still opens and ends the `low_temp` period as before.
- [x] `nw worker info --json` reports `total_bytes`; a worker's small drive is judged by share, and a worker
      that reports no `total_bytes` is judged as before.
- [x] A run without `run.end` in an open campaign adds no record-file gap.
- [x] A run that ended without a record, and an unended run of a closed campaign, still add their gaps.
- [x] The System document's `gaps` name each item with a gap once by its work name, give one text for all
      other gaps, and contain no file name and no run id.

## Test plan

- **Automated tests:**
  - `tests/test_system_timeline.py` (extended): the temporary folder's reading opens no `low_disk`; the
    thresholds for a small, a large and an unknown-size drive; an open wrong period ends at the next sample;
    `low_temp` as before; a worker with and without `total_bytes`. Cases that expect the temporary folder to
    open `low_disk` are changed.
  - `tests/test_history.py` (extended and changed): a run in progress adds no gap; an ended run without a
    record and an unended run of a closed campaign do. The two direct calls of `_run_rows` pass a state, and
    the case that expects `run r3: no run record` for an unended run of an open campaign now expects no gap.
  - `tests/test_flow.py` (changed): `test_cli_text_parked_with_unplaced_other_and_gaps` gives run 003 a
    `run.end`, so it still shows `run 003: no run record`.
  - `tests/test_history_fixture.py` (changed): `test_history_bad_inputs_become_gaps` adds a `run.end` for
    the run `missing` to the ledger, so both of its gaps remain.
  - `tests/test_dashboard_system_doc.py` (extended): two runs with gaps in one campaign give one text with
    its work name; a journal gap gives the system text; no file name or run id appears. The assertion on
    `runner.jsonl: missing` is changed to the system text.
  - `tests/test_worker.py` (extended): the key set of `worker info` has `total_bytes`.
- **Manual verification:** none.
- **Regression guard:** `tests/test_history_fixture.py`, `tests/test_flow.py` (both with the changes above)
  and `tests/test_dashboard_system_page.py` pass. `python3 tools/test_tiers.py --check` exits 0.

### Test record (2026-12-29)

- `uv run pytest -q tests/test_system_timeline.py tests/test_history.py tests/test_flow.py
  tests/test_history_fixture.py tests/test_dashboard_system_doc.py tests/test_worker.py
  tests/test_dashboard_system_page.py`: 505 passed and 2 failed. Both failures were wrong item names
  expected by the two new system document tests.
- After correcting them, `tests/test_dashboard_system_doc.py` was run again with
  `tests/test_worker_disk_guard.py`, `tests/test_dashboard_flow_drill.py` and
  `tests/test_agentic_campaign_export.py`: 133 passed, 3 skipped.
- `python3 tools/test_tiers.py --check`: exit 0.
- The affected tests and the full suite were left to the gates.

Tests per criterion:

- AC1: `tests/test_system_timeline.py::test_the_temporary_folder_is_not_low_disk`
- AC2: `tests/test_system_timeline.py::test_low_disk_thresholds`,
  `::test_low_disk_ends_25_percent_above_each_limit`,
  `::test_a_large_drive_stays_low_under_the_size_end_limit`
- AC3: `tests/test_system_timeline.py::test_an_open_low_disk_period_ends_with_the_temporary_folder_still_low`
- AC4: `tests/test_system_timeline.py::test_low_temp_is_one_period_from_pressure_to_none`
- AC5: `tests/test_worker.py::test_info_json_keys`,
  `tests/test_system_timeline.py::test_worker_drive_is_judged_by_its_size`,
  `::test_a_worker_period_ends_when_its_small_drives_size_is_reported`
- AC6, AC7: `tests/test_history.py::test_only_a_run_in_progress_has_no_record_file_gap`
- AC8: `tests/test_dashboard_system_doc.py::test_gaps_name_each_item_once_and_all_others_in_one_text`,
  `::test_two_campaigns_of_one_name_give_one_text_and_no_other_text_without_cause`,
  `::test_no_gaps_give_no_text`

## Rollout / migration

No stored data changes. The runner samples with the new rule once it has loaded the new code, which ends the
wrong period. A worker reports its drive's size after its `nw` is updated. Gap texts that were cached for a
run still going at that moment are renewed when the run ends.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass and the project's gates pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
