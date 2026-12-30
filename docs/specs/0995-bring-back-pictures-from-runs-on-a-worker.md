---
id: SPEC-0995
title: Bring back the pictures of agent runs on a worker
short_title: "Bring back pictures from worker runs"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-30
kind: feature
source_idea: IDEA-2454
parent: none
depends_on: [SPEC-0993]
---

## Context

[SPEC-0993](./0993-agents-attach-pictures-to-review-findings-and.md) keeps the pictures that
reviewers and implementers attach, for runs on the coordinator's machine. A persona run on a
worker (`agentic/remote_personas.py`) stores none: `attachments._store` reads no named path when
`RunResult.worker` is set and notes that the pictures were not brought back. The files are under
`.nw-attach/` in the worker's job tree, which ignores itself, so the result bundle does not carry
them either.

What the code does today:

- `remote_personas.run_job` sends one `done` frame with the `RunResult` fields, the run-dir files
  and, for a writing persona, the bundle. `_finish` receives it.
- A refusal of the `.nw-attach/` setup is left in the worker's run folder (`attach-setup.txt`) and
  never reaches the coordinator.
- `runner.collect` returns a `RunResult` without `worker`, so a caller that used it on a worker's
  run folder would read the coordinator's worktree. The rule in *Recording* guards against that.

## Goals / Non-goals

**Goals**
- Pictures of a run on a worker are stored and indexed like those of a local run.
- What a worker sends is untrusted, and a bad or missing picture never fails or parks a campaign.
- A run that another runner adopts while its job record exists does not lose its pictures.

**Non-goals**
- Showing the pictures and listing them as JSON: part of the split of SPEC-0993.
- The listing on idea and spec pages, references in fix briefs, escalations and follow-up ideas,
  the attach options of commands, and plan and remote gate pictures: part of the split of
  SPEC-0993.
- Sending pictures to a worker, so that a reviewer there can attach an implementer's pictures from
  another machine.
- Changes to the answer shape, the prompt paragraph, the limits, the store or the index record.

## Decision

The worker reads and validates the files its run's answer names and sends the accepted bytes and
its notes in the `done` frame. The coordinator writes them to the run folder, and when it records
the answer it checks them again, applies the limits against its index and stores them. For a run on
a worker it never reads a named path from its own worktree.

## Design

```nw-picture
part: Agent runs
pictures:
  - type: design change
    title: Pictures from runs on a worker are sent back and stored
    parts:
      - {name: Queue, mark: changed, says: "Drops held pictures of answers it never records"}
      - {name: Remote runs, mark: changed, says: "Brings picture bytes and notes back", file: remote_personas.py}
      - {name: Attachments, mark: changed, says: "Packs, holds and checks them again", file: attachments.py}
    links:
      - [Queue, Remote runs, starts]
      - [Remote runs, Attachments, packs and holds]
      - [Queue, Attachments, saves pictures]
  - type: order of events
    title: The coordinator checks the sent bytes again before storing them
    actors: [Worker, Coordinator, Picture store]
    steps:
      - {at: Worker, says: checks the files the answer names, mark: new}
      - {from: Worker, to: Coordinator, says: "sends answer, pictures and notes", mark: changed}
      - {at: Coordinator, says: holds the bytes in the run folder, mark: new}
      - {from: Coordinator, to: Picture store, says: checks again and stores, mark: changed}
      - {at: Coordinator, says: "removes held bytes once stored, or if never recorded", mark: new}
```

The new logic is in `agentic/attachments.py`. `remote_personas.py` calls it on both sides, and
`queue._record_run` has the held bytes of an answer it does not record removed.

### Worker: pack

After the run, `run_job` calls `attachments.pack(tree, answer, run_dir)` when the answer is an
object, for read-only personas too, while the job tree exists. The result is the `done` frame's
new key `attachments`:

```json
{"paths": {"<path as named>": {"sha256": "…"}, "<path>": {"refused": "<reason>"}},
 "blobs": {"<sha256>": "<base64>"},
 "notes": ["<setup refusal or packing error>"]}
```

- It sanitizes the answer, walks the same owners in the same order as recording, and reads each
  file with `read_picture`, so the path, symlink, type and size rules are those of a local run.
- It sends no more than recording could accept: 3 files per finding or decision, 12 per run,
  20 MiB of distinct files. Equal files are sent once. A file over the first two limits gets no
  `paths` entry (the coordinator applies the same limit itself); one over 20 MiB is `refused`.
- `notes` holds the text of `attach-setup.txt`.
- A new worker always sends the key, empty when there is nothing to send. An error while packing
  becomes a note in it and never changes the job's result.

### Coordinator: hold

`_finish` calls `attachments.hold(run_dir, frame.get("attachments"))` before it writes the run
files and before the write-back. It writes:

- `runs/<run_id>/worker-attachments.json`: `{"sent": bool, "paths": …, "notes": …}`, written
  atomically. It is written for every collected worker run, with `sent: false` when the frame has
  no `attachments` key (an old worker).
- `runs/<run_id>/worker-attachments/<sha256>`: the bytes. The name is the checksum the
  coordinator computed from them, never a string of the worker. At most 12 files and 20 MiB are
  written, each at most 2 MiB; the rest is noted. A value of the wrong type or bad base64 is
  dropped with a note.

A failure here is a note and never changes the run's result. Attaching to the job again rewrites
the same files. A runner that collects a run already applied (`_applied`) finds them in the run
folder.

### Recording

A run is a worker run when `RunResult.worker` is set **or** its run folder holds
`worker-attachments.json`. The second case guards a direct `runner.collect` call on a worker's run folder. For a worker run,
`attachments.record`:

- never reads a named path from the campaign worktree, also when a file of the same name is there;
- takes each named file from the held bytes, found through `paths`, and reads it with
  `read_picture` from the held folder. So type and size are checked again, and the content's
  checksum must equal the one in `paths`. The stored type comes from this check;
- applies the per-finding, per-run and per-campaign limits against the coordinator's index, as for
  a local run;
- uses the files of an index record that already exists for `(campaign, run_id, owner, index)`
  without reading or noting anything for that owner. These files count towards the per-run limit;
- adds to the run's one `attachment refused` note: the worker's `notes`, each worker refusal with
  its path, a named file that was not sent, and a checksum mismatch.

When the answer names files and the worker sent no `attachments` key (`sent: false`, or a worker
result with no held file), the note says that the pictures were not brought back from the worker
because it runs an older version. When the answer names none, an old worker adds no note.

### Held bytes

The bytes stay in the run folder until recorded. `record` removes the `worker-attachments/` folder
after the index records are appended. If storing a file or appending a record fails, the folder is
kept and the note says where it is. A run whose answer is not recorded (no parsed answer, a failed
write-back, which re-runs under a new run id) has the folder removed when `_record_run` handles it.
The JSON file stays, except in the local case below.

A runner that stops after the job record is removed and before recording loses the whole answer, as
today; the adopting runner records a result with no answer and removes the held folder.

A run that is lost or never taken can run locally in the same run folder. A runner that stopped
after holding may have left files there, so `_local` removes `worker-attachments.json` and the held
folder before it starts a local run. That run is recorded as a local one.

### Map changes

- `Remote runs`: does unchanged; uses Attachments: packs and holds.
- `Attachments` and `Queue`: unchanged.
- `_records.yaml` is unchanged: the held bytes are temporary, and the pictures are already listed
  under `Agent run`.

## Alternatives considered

- **Commit the pictures into the result bundle** — they would enter the campaign's history.
- **Fetch the files with a second request after `done`** — the job tree may be gone, and an adopted
  run would need another step that can fail.
- **Store into the index at `done`** — records need the answer's recording step (`head`, idea,
  idempotence), and a run whose answer is rejected would leave records.

## Acceptance criteria

- [x] With a new worker, pictures named by a reviewer's findings and an implementer's decisions are
      in the coordinator's store and index with the fields of a local run, and `agent_decisions`
      lists them. This holds for read-only and writing personas.
- [x] The worker sends only files `read_picture` accepts, within 3 per owner, 12 per run and 20 MiB
      of distinct bytes, each distinct file once, with its refusals and its `.nw-attach/` setup
      note; both appear in the coordinator's info note.
- [x] The coordinator refuses held content that is not PNG or JPEG, is over 2 MiB or does not match
      its checksum, applies all three limits against its own index, and uses no string from the
      worker as a file name.
- [x] For a worker run no named path is read from the coordinator's worktree, also when the result
      was re-read with `runner.collect` and has no `worker`.
- [x] A runner that stops after a `done` frame's pictures were held and before the job record is
      removed: the runner that adopts the job (by attaching again, or through `_applied`) stores the
      pictures, and recording a run twice adds no record and no note about missing bytes.
- [x] A local run started in a run folder that already has held files stores the pictures of its
      own worktree and none of the held ones.
- [x] The held bytes are removed after they are recorded or when the answer is not recorded, and
      kept when storing fails.
- [x] For a frame without `attachments`, an answer that names files gives one note that they were
      not brought back because the worker is older, and an answer that names none gives no note.
- [x] A malformed `attachments` value, a packing error or a failed write of the held files changes
      no run result and neither fails nor parks the campaign.
- [x] The system map has the use of *Map changes* and `python3 tools/system_map.py` exits 0.

## Test plan

**Automated tests**

- `tests/test_remote_attachments.py` (new, `pytestmark = pytest.mark.remote`):
  - with the loopback worker (`tests/remote_loopback.py`): an implementer run and a read-only
    reviewer run attach pictures, which are stored and indexed; the worktree of the coordinator
    holds a different file of the same name, which is not stored;
  - `pack`: each refusal, the three limits, equal files sent once, the setup note, a packing error;
  - `hold` and `record`: wrong types, bad base64, a key that is not a checksum, a path-like key,
    wrong content, an oversize blob, a checksum mismatch, limits against an existing index, a
    write error when holding and when storing, removal and keeping of the held folder;
  - adoption after a stop between holding and removing the job record, once by attaching again and
    once through `_applied`, and recording twice;
  - a lost job with held files that runs locally in the same run folder;
  - a direct `runner.collect` call on a worker's run folder with held files, then recording its
    result (`worker` unset): no local file is read;
  - a frame without the key, with and without named files.
- `tests/test_attachments.py`: update the worker case to the new rules.
- `tests/test_remote_personas.py` passes.
- `tests/test_system_map.py` and `tests/test_dashboard_layout.py` pass (the map gains a use).
- `python3 tools/test_tiers.py --check` exits 0.
- `python3 tools/system_map.py` exits 0.

**Manual verification:** none.

**Regression guard:** `tests/test_attachments_e2e.py` passes, and the project's gates pass.

### Test record (2026-12-30)

Run on this computer: `uv run pytest -q tests/test_remote_attachments.py tests/test_attachments.py
tests/test_remote_personas.py tests/test_attachments_e2e.py tests/test_system_map.py` (349 passed
and one failure, `test_own_map_has_the_mockups_places_and_quiet_arrows`, from a map layout tried on
the way; `tests/test_system_map.py` passes, 173, with the final layout), `tools/test_tiers.py
--check` and `tools/system_map.py` (both exit 0). On a worker: `tests/test_dashboard_layout.py`
passed with the final layout (`GATEJOB-5954`). The affected tests are left to gating.

`remote` below is `tests/test_remote_attachments.py`.

- AC1: `remote::test_pictures_of_a_worker_run_are_stored_and_indexed`
- AC2: `remote::test_pack_refusals`, `remote::test_pack_limits_and_equal_files_once`,
  `remote::test_the_workers_setup_note_reaches_the_coordinator`
- AC3: `remote::test_record_checks_the_held_content_again`,
  `remote::test_held_names_are_computed_checksums`,
  `remote::test_limits_apply_against_the_coordinators_index`,
  `remote::test_per_owner_and_per_run_limits_of_held_files`
- AC4: `remote::test_a_named_file_is_never_read_from_the_worktree`,
  `remote::test_a_result_reread_with_collect_reads_no_local_file`,
  `tests/test_attachments.py::test_worker_run_reads_no_local_file`
- AC5: `remote::test_the_adopting_runner_stores_the_pictures`
- AC6: `remote::test_a_lost_job_run_locally_in_the_same_folder_ignores_held_files`
- AC7: `remote::test_an_unrecorded_answer_drops_the_held_bytes`,
  `remote::test_the_held_folder_is_kept_when_storing_fails`,
  `remote::test_record_checks_the_held_content_again`
- AC8: `remote::test_an_old_workers_frame`,
  `remote::test_a_fault_on_the_coordinator_changes_no_run_result`
- AC9: `remote::test_a_malformed_value_is_a_note`,
  `remote::test_a_packing_error_does_not_change_the_job_result`,
  `remote::test_a_write_error_when_holding_is_a_note`,
  `remote::test_a_fault_on_the_coordinator_changes_no_run_result`
- AC10: `tools/system_map.py`, `tests/test_system_map.py`

### As shipped

Built as designed, with these details:

- A file from the worker whose key is not the checksum of its bytes is also noted by `hold`
  (`checksum mismatch`). The key is only compared.
- Only a worker run skips the files of an owner that already has an index record; a local run
  reads its files again, as before.
- The note that says where the held pictures are kept comes first in the run's note, so the
  note's length cut does not lose it.
- Map: besides the new use, `Attachments` moved to its own bottom row of the `Agent runs` view.
  From its old place the new arrow's label fell outside the drawing.

## Rollout / migration

No migration. The frame key is new and optional: an old coordinator ignores it, and an old worker
is noted as above until it is updated the usual way.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
