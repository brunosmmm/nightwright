---
id: SPEC-0833
title: "nw workers gc: clean a worker box from the coordinator, show its free disk, and clean up before refusing a job"
short_title: "Clean a worker box from the coordinator"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
kind: feature
tags: [workers, remote-gates, disk]
depends_on: [SPEC-0387, SPEC-0388]
source_idea: IDEA-1372
parent: none
---

## Context

IDEA-1372. A worker box fell to 4.9 GiB free under its data dir, below
`agentic.workers.min_free_gb` (default 5), and refused every gate job (GATEJOB-3033) until a human
ran the cleanup on the box.

What exists:

- `nw worker gc [--keep-days N]` (`worker.gc`) runs on the box. The forced SSH command already
  allows it (`worker.check_ssh_command`), but `nw workers` on the coordinator has no verb that
  calls it.
- The box starts a gc only after a job ends (`worker._start_gc`). A box that refuses every job
  ends none, so nothing cleans it again.
- `nw worker info` already reports `free_bytes`, but `nw workers list` and `check` do not show it.

## Goals / Non-goals

**Goals**

- The coordinator can clean a worker box with one `nw` command over the restricted key.
- The free disk of each worker is visible in `nw workers list` and `check`.
- A box short of disk cleans up by itself before it refuses a job.

**Non-goals**

- Changing what `gc` deletes, its `--keep-days` meaning or its default (2).
- Deleting build, uv or cargo caches (SPEC-0388).
- A new forced-command verb or a protocol change.
- Changing `min_free_gb`, `abort_free_gb` or the in-run disk watch.

## Decision

1. `nw workers gc NAME [--keep-days N] [--json]` runs `nw worker gc` on the worker over its
   registered SSH command, prints what was removed and the free disk afterwards.
2. `nw workers check` prints each worker's free disk. `nw workers list` shows the last known value
   and its age, without probing.
3. Before a worker refuses a job for low disk, it runs `gc` once with the default `--keep-days`
   and measures again. It refuses only if it is still below the floor. There is no timed gc.

```nw-picture
part: Tests
picture: none
```

## Design

### Coordinator: `nw workers gc`

`agentic/workers.py` gains `gc(cfg, rec, keep_days)`; `agentic/cli_workers.py` gains the `gc`
command of `workers_group` (and its line in the group's help text).

- Remote argv, built as `_check` builds its own: `w["ssh_argv"] + [w["ssh"], w["nw"], "worker",
  "gc"]`, plus `"--keep-days", str(N)` only when the option is given. The record's `identity` is
  honored, stdin is `/dev/null`, the timeout is 600 s (`GC_TIMEOUT_S`).
- `--keep-days` is an integer >= 0. Its help says that 0 removes every finished job dir, so a
  result the coordinator has not yet fetched is lost.
- The command runs for a disabled, draining or cooling worker too, and changes none of those
  states.
- The answer is the JSON record `nw worker gc` prints (`jobs_removed`, `refs_removed`, `pruned`,
  `errors`, and when present `jobs_reaped`, `deps_removed`).
- After an answer, `WK.check(cfg, rec)` (not `record=True`) reads `free_bytes` and refreshes the
  cached `info`. If that probe fails, the gc result is still reported and the free disk is
  `unknown`.
- Text output: the counts of removed job dirs, refs, dependency entries and pruned repo caches,
  each entry of `errors`, and `N GiB free`.
- `--json`: one object `{schema: "nw.workers.gc.v1", name, ok, record, free_bytes, error}`;
  `record` and `free_bytes` are null when unknown.
- Exit 0 on a record with empty `errors`. Exit 1 on an unknown worker, an SSH failure or refusal,
  a timeout, no parsable record, or a record with `errors` (which is still printed).

`workers_update._preflight`'s error names `nw workers gc NAME` instead of `nw worker gc`.

### Free disk

- `workers._cache_info` also writes `info_at` (ISO time) on the registry record.
- `nw workers list`: the combined capacity column becomes `cpus load mem free`. The free cell is
  the cached `info.free_bytes` in GiB with the age of `info_at` (for example `4.9G 3h`), the value
  alone when the record has no `info_at`, and `-` without a value. JSON rows gain `free_bytes`
  (int or null) and `info_at` (string or null).
- `nw workers check`: a line `disk: N GiB free` for each worker whose `info` has `free_bytes`.

### Worker: clean up before refusing

`agentic/worker.py` gains `make_room(cfg)`. When `admission_refusal(cfg)` is None it does nothing.
Otherwise it runs `gc(cfg)` once and returns the number of bytes freed. It is called just before
the jobs lock is taken at both claim sites (`worker.gate_job` and `worker_job.submit`), because
`gc` takes that lock itself. `admission_refusal` is then evaluated under the lock as today.

- A `gc` that raises is reported on stderr and the claim goes on to the check. `make_room` writes
  nothing to stdout, which carries the frames.
- When the job is still refused after a cleanup, the message keeps its text and adds how much gc
  freed and that `nw workers gc NAME --keep-days 0` removes every finished job dir.
- The cleanup runs inside the submit call, so it counts against the coordinator's upload timeout.
  A gc with nothing to prune takes little time.

The `workers` row of `docs/product/reference/index.md` documents the command, the free-disk
display and the cleanup before a refusal.

## Alternatives considered

- **A timed gc from the queue runner** - the idea asks for a schedule or a cleanup before
  refusing. The cleanup before refusing acts exactly when disk is short, needs no SSH call from
  the queue and works when no coordinator is running.
- **Escalating to `--keep-days 0` automatically** - it can delete a finished job's result before
  the coordinator fetched it. That stays an explicit choice of whoever runs `nw workers gc`.
- **`nw workers list` probing live** - `list` is offline and fast today; `check` is the live probe.
- **A separate `df` verb** - `info` already carries the free disk.

## Acceptance criteria

- [x] `nw workers gc NAME` sends `nw worker gc` through the worker's registered SSH command, with
      `--keep-days N` only when given, and the forced-command grammar accepts both shapes.
- [x] It prints what was removed and the free disk afterwards, refreshes the cached `info`, and
      `--json` prints one `nw.workers.gc.v1` object.
- [x] It exits 1 for an unknown worker, an SSH failure, a timeout, an unparsable answer and a
      record with `errors` (printed), and 0 otherwise. A failed probe afterwards shows the free
      disk as unknown and does not change the exit code.
- [x] It leaves `enabled`, `draining` and `cooldown_until` unchanged.
- [x] `nw workers check` prints each worker's free disk.
- [x] `nw workers list` shows the cached free disk with its age, `-` when unknown, and its JSON
      rows carry `free_bytes` and `info_at`.
- [x] A worker below `min_free_gb` whose gc frees enough accepts the job, on both `submit` and
      `gate-job`.
- [x] A worker still below the floor after gc refuses with stage `admission`, and the message
      says how much gc freed and names `nw workers gc NAME --keep-days 0`.
- [x] A worker above the floor runs no gc at claim time, and a gc that raises still ends in the
      normal check.
- [x] The reference documentation and the update preflight message name `nw workers gc`.

## Test plan

- **Automated:** new `tests/test_workers_gc.py`, with the one marker
  `pytestmark = pytest.mark.fast`, a temporary data dir and a stub `ssh`. The stub runs the real
  forced command (`nw worker ssh-command` with `SSH_ORIGINAL_COMMAND`) against a temporary worker
  data dir for the success case, so the real grammar and `gc` answer it. It covers the argv with
  and without `--keep-days`, the text and `--json` output, the refreshed `info` and `info_at`,
  each exit 1 case, the failed probe, the unchanged worker states, the free disk in `list` (table,
  JSON, no info, no `info_at`) and in `check`, and the update preflight message.
- **Automated:** extend `tests/test_worker_disk_guard.py` (monkeypatched free space): `submit` and
  `gate-job` accept after gc frees enough, refuse with the longer message when it does not, call
  no gc above the floor, and survive a gc that raises.
- **Regression guard:** `tests/test_worker_infra_error.py`, `tests/test_workers_update_cmd.py`,
  `tests/test_worker_ssh_command.py`, `tests/test_workers_registry.py`,
  `tests/test_worker_capacity.py`; `python3 tools/test_tiers.py --check` exits 0; the project's
  gates pass.

### Test record (2026-12-28)

`uv run pytest -q` on `tests/test_workers_gc.py`, `test_worker_disk_guard.py`,
`test_worker_infra_error.py`, `test_workers_update_cmd.py`, `test_worker_ssh_command.py`,
`test_workers_registry.py`, `test_worker_capacity.py`, `test_workers_bootstrap.py`,
`test_workers_update_schedule.py`, `test_worker_host_config.py` and
`test_docs_product_reference.py`: all passed. `python3 tools/test_tiers.py --check` exits 0.
The affected tests were left to gating.

After the first gate, `make_room`'s stderr print got its entry in the raw-output allowlist of
`tests/test_rich_output_guard.py`; that file, `test_worker_disk_guard.py` and
`test_workers_gc.py` passed.

- AC1: `tests/test_workers_gc.py::test_argv_honors_identity_and_both_shapes_pass_the_grammar`,
  `::test_real_forced_command_runs_gc_and_refreshes_info`
- AC2: `::test_real_forced_command_takes_keep_days_and_json`, `::test_text_output_counts`,
  `::test_real_forced_command_runs_gc_and_refreshes_info`
- AC3: `::test_no_record_exits_1`, `::test_record_with_errors_is_printed_and_exits_1`,
  `::test_unknown_worker_and_negative_keep_days`,
  `::test_failed_probe_shows_unknown_and_keeps_exit_0`,
  `::test_clean_record_with_a_failed_ssh_exit_exits_1`,
  `::test_ssh_that_cannot_start_and_unusable_socket_dir`
- AC4: `::test_worker_states_are_unchanged`
- AC5: `::test_check_prints_free_disk_and_stamps_info_at`
- AC6: `::test_list_shows_cached_free_disk_and_age_without_probing`,
  `::test_list_free_disk_without_age_or_value`
- AC7: `tests/test_worker_disk_guard.py::test_claim_accepts_after_gc_frees_enough`
- AC8: `tests/test_worker_disk_guard.py::test_claim_refuses_when_gc_frees_too_little`
- AC9: `tests/test_worker_disk_guard.py::test_claim_runs_no_gc_above_the_floor`,
  `::test_claim_checks_as_usual_when_gc_raises`
- AC10: `tests/test_workers_gc.py::test_reference_documents_the_command`,
  `::test_update_preflight_names_the_coordinator_command`

### As shipped

As designed, with one addition: `nw workers add` and `bootstrap`, which store a new record's
`info` themselves, also write `info_at`, so a newly registered worker shows an age.

## Rollout / migration

`nw workers gc` and the free-disk display work against workers as installed today. The cleanup
before a refusal reaches a box with `nw workers update NAME`. No data migration; records without
`info_at` show the value without an age until the next check.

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
