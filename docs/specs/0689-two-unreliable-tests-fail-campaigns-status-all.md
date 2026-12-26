---
id: SPEC-0689
title: "Two unreliable tests fail campaigns: status all hosts, stale server.json"
short_title: "Two flaky tests: status, server.json"
status: done
owner: user
kind: feature
parent: none
source_idea: IDEA-1691
created: 2026-12-26
updated: 2026-12-26
tags: [tests, dashboard, federation]
---

## Context

Two tests fail now and then and cost campaigns whole gate rounds.

**`tests/test_federation_relay.py::test_status_all_hosts_filters`** (red in the gates of
IDEA-1546, 1583, 1635, 1636, 1669, 1685 and one cadence run). It compares `nw.queue.v1` payloads
built at different moments, for example the output of `nw queue status --json` against a later
`Q.queue_payload(hub)`. Each item carries `age_s` and `updated_age_s`, whole seconds computed from
the wall clock by `_age` in `src/nightwright/agentic/queue.py`. When a second boundary falls
between the two builds the payloads differ. This is a test defect: the product is right to report
the current age.

The same test seeds a host cache 590 s old, 10 s short of `federation.STALE_S` (600), and then
asserts over several CLI calls that the rows are not stale. A loaded box can use up those 10 s.

**`tests/test_dashboard_serve_cli.py::test_stale_server_json_is_replaced_and_foreign_one_is_kept`**
(red in IDEA-1641 and 1647, `FileNotFoundError` on the final read of `server.json`). This is a
product race. `_serve_dashboard` in `src/nightwright/agentic/cli_worker.py` writes `server.json`
twice at startup when the code watch is on: `DS.write_server_json(...)`, then
`LC.write_server_record(cfg, {**rec, "code_root": ...})`. The test waits for the first write (its
pid appears), writes a foreign record, and the second write overwrites it with the server's own.
Shutdown then finds its own pid and deletes the file.

`RecordRefresher` is not the cause here: with a loopback bind and no client it never rewrites.
But `RecordRefresher._write_locked` and `remove_server_record` in
`src/nightwright/agentic/dashboard/lifecycle.py` both read the pid and then replace or delete the
file with nothing held between the two steps. Its `threading.Lock` covers one process only. A
second server on the same data dir (a manual `nw serve --dashboard` beside the service) that
writes its record in that window loses it.

## Goals / Non-goals

**Goals**
- A record written by another server process is never overwritten or deleted by a running or
  stopping server, apart from the one deliberate takeover write that a starting server makes.
- Both tests give the same result however slow or loaded the box is.

**Non-goals**
- No retry, rerun marker, added sleep or quarantine for either test.
- No change to the `server.json` schema or keys, to the `nw.queue.v1` payload, or to how ages or
  host staleness are computed.
- No single-instance guard: a starting server still takes over the record.
- No sweep of other tests for the same kind of flakiness.

## Decision

The server writes `server.json` once at startup, with `code_root` already in the record. Every
write and every check-then-write or check-then-delete of `server.json` runs under an exclusive
`flock` on `agentic/dashboard/server.lock`. The status test freezes the clock that computes ages,
so the comparisons stay whole, and seeds its fresh host cache far from the staleness limit.

## Design

### One startup write

- `lifecycle.build_record` takes a new keyword `code_root=None`. When it is not None the record
  gets `"code_root": str(code_root)`; when it is None the record has no `code_root` key, as today
  with the code watch off.
- `server.write_server_json` takes the same keyword and passes it to `build_record`.
- `cli_worker._serve_dashboard` passes `code_root=None if watch is None else watch.root` to
  `DS.write_server_json` and drops the following `LC.write_server_record` call. `rec` (used for
  the startup line and `RecordRefresher`) is the value returned by that single write.

### Lock

In `lifecycle`, one helper returns
`store._flocked(server_json_path(cfg).with_name("server.lock"))`. It is reentrant within a
process and released by the kernel when a process dies. It is held:

- in `write_server_record`, around the temp file write and `os.replace`;
- in `RecordRefresher._write_locked`, from `read_server_record` through `write_server_record`;
- in `remove_server_record`, from `read_server_record` through `unlink`.

`RecordRefresher` keeps its `threading.Lock`, always taken before the file lock. Readers
(`read_server_record` as used by `nw dashboard status`) take no lock: the atomic rename already
gives them a whole file. The critical sections are a few file operations, so a blocking lock
needs no timeout.

`server.lock` is a new, empty, permanent file in the dashboard directory. Add it to
`ALLOWED_DASH_FILES` in `tests/test_dashboard_server_assets.py` and name it in the `lifecycle`
module docstring, which today says the module writes only `server.json`.

### Status test

In `test_status_all_hosts_filters`, after the local campaign is created:

```python
frozen = dt.datetime.now().astimezone() + dt.timedelta(seconds=120)
real_age = Q._age
monkeypatch.setattr(Q, "_age", lambda ts, now=None: real_age(ts, now or frozen))
```

Then assert that the local item's `age_s` is at least 120, which fails if the freeze stops taking
effect. All existing payload comparisons stay as they are. The two `_seed_cache(..., 590, ...)`
calls become 300; the 640 s stale case is unchanged, since it can only get staler. The 600 / 601
boundary stays pinned by the view test.

## Alternatives considered

- **Drop `age_s` and `updated_age_s` from the comparisons** - compares less, and the next
  time-derived field would bring the failure back unnoticed.
- **Only merge the two startup writes** - fixes the observed failure but leaves the two
  check-then-act races between server processes.
- **Make the test wait for the record to contain `code_root`** - hides the product race: a real
  second server can still be overwritten by the late write.
- **Retry or rerun the tests** - excluded by the idea.

## Acceptance criteria

- [x] With the code watch on, `_serve_dashboard` writes `server.json` exactly once before it
      starts serving, and that record has `code_root`; with the watch off it also writes once and
      the record has no `code_root` key.
- [x] `write_server_record`, the `RecordRefresher` writes (`tick`, `update`, `set_listener`) and
      `remove_server_record` hold an exclusive `flock` on `agentic/dashboard/server.lock` when
      they replace or delete `server.json`, and the last two also while they read the pid.
- [x] `test_stale_server_json_is_replaced_and_foreign_one_is_kept` passes with its assertions
      unchanged.
- [x] `test_status_all_hosts_filters` computes queue item ages from a frozen clock, still compares
      the whole payloads including `age_s` and `updated_age_s`, and seeds its fresh host cache at
      least 300 s below `STALE_S`.
- [x] Neither test gained a retry, rerun marker, added sleep or weakened assertion.
- [x] Both tests pass 50 runs in a row under CPU load on a worker box.

## Test plan

- **Automated tests** (all in existing modules, so no new speed-tier marker):
  - `tests/test_dashboard_lifecycle.py::test_startup_writes_server_json_once` - runs
    `CW._serve_dashboard(cfg, "127.0.0.1:0", None, None, code_root=repo)` in process with
    `LC.write_server_record` wrapped to record each call and `LC.RecordRefresher` replaced by a
    class that raises to end the run; restores the SIGTERM and SIGINT handlers afterwards. Asserts
    one write with `code_root == str(repo)`. A second case with `no_code_watch=True` asserts one
    write without `code_root`. The first case fails on today's code (two writes).
  - `tests/test_dashboard_lifecycle.py::test_server_record_changes_hold_the_lock` - wraps
    `LC.read_server_record`, `os.replace` and `Path.unlink` with a probe that opens
    `server.lock` anew and asserts `flock(LOCK_EX | LOCK_NB)` raises `BlockingIOError`, then
    drives `write_server_record`, `tick`, `update`, `set_listener` and `remove_server_record`.
    The probe filters on the `server.json` path and asserts it ran for each operation. After the
    calls it asserts the same non-blocking `flock` succeeds (the lock was released). No timing is
    involved.
  - `tests/test_dashboard_serve_cli.py::test_stale_server_json_is_replaced_and_foreign_one_is_kept`
    - unchanged.
  - `tests/test_federation_relay.py::test_status_all_hosts_filters` - changed as in Design.
  - `tests/test_dashboard_server_assets.py` - `ALLOWED_DASH_FILES` includes `server.lock`.
- **Manual verification** (50 runs under load on the worker, from the worktree):

  ```bash
  uv run nw gate run --project Meta-Tools --worktree . --timeout-s 1800 --cmd 'bash -c '\''
    for c in $(seq $((2 * $(nproc)))); do yes >/dev/null & done
    trap "kill \$(jobs -p)" EXIT
    for i in $(seq 50); do
      uv run pytest -q -n 0 \
        tests/test_federation_relay.py::test_status_all_hosts_filters \
        tests/test_dashboard_serve_cli.py::test_stale_server_json_is_replaced_and_foreign_one_is_kept \
        || { echo "failed on run $i"; exit 1; }
    done
    echo "50 of 50 green"'\'''
  ```

  Expected: exit 0 and `50 of 50 green`. Record the result under "As shipped". Exit 3 or 4 means
  no run happened: run it again later, and do not tick the criterion from a local run.
- **Regression guard:** run the changed test files plus `tests/test_dashboard_service.py`,
  `tests/test_dashboard_dual_listen.py`, `tests/test_dashboard_tailnet_server.py` and
  `tests/test_dashboard_server.py`, which write or read `server.json`. The queue's gates cover the
  rest of the affected tests.

### Test record (2026-12-26)

- `uv run pytest -q` on `tests/test_dashboard_lifecycle.py`, `test_dashboard_serve_cli.py`,
  `test_federation_relay.py`, `test_dashboard_server_assets.py`, `test_dashboard_http_readonly.py`,
  `test_dashboard_service.py`, `test_dashboard_dual_listen.py`, `test_dashboard_tailnet_server.py`
  and `test_dashboard_server.py`: 185 passed, 2 skipped.
- With the old `cli_worker.py` put back, `test_startup_writes_server_json_once[code_watch]` failed
  with two writes; it passes with the change.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0.
- The affected tests were left to gating.
- After review, `test_server_record_changes_hold_the_lock` also asserts that one hold of the lock
  spans the pid read and the replace or unlink. It failed with `_write_locked`, and then
  `remove_server_record`, changed to release the lock in between; `test_dashboard_lifecycle.py`
  passes on the shipped code.
- After a rebase, `test_status_all_hosts_filters` failed (`age_s` 0): the base had gained a
  `Q._age` patch returning 0 at the top of the test (`c872f11f`, SPEC-0682), which the frozen
  clock then wrapped. The patch was removed. GATEJOB-5100 then ran the two target tests 50 times
  in a row under CPU load on `morais-server`: `50 of 50 green`, exit 0.
- The test files listed above then gave 184 passed, 2 skipped, 1 failed:
  `test_server_writes_nothing_outside_its_directory` finds `project-colors.json` and its lock in
  the data dir. It fails the same way with this spec's product changes reverted to the base
  (`d1921480`), and is not fixed here.

### As shipped (2026-12-26)

- Built as designed. `server.lock` was also added to the allowed dashboard files in
  `tests/test_dashboard_http_readonly.py`, which lists the directory too.
- Manual verification: GATEJOB-5099 ran the two tests 50 times in a row under CPU load on the
  worker `morais-server`: `50 of 50 green`, exit 0.

## Rollout / migration

No data moves. A running dashboard service restarts onto the new code by itself and creates
`server.lock` on its first write. A server still on the old code takes no lock, which leaves only
today's behavior until it restarts.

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
