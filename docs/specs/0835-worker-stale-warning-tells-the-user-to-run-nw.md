---
id: SPEC-0835
title: "Stale-worker messages say `nw workers update`, not `nw workers bootstrap --reinstall`"
short_title: "Stale worker: advise update"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-810
parent: none
kind: feature
tags: [agentic, remote, workers, ops]
---

## Context

When a worker runs another build than the coordinator, `nw workers check` (seen with
`nw workers check box --auth`) warns `worker stale: …; run nw workers bootstrap NAME --ssh DEST
--reinstall` (`src/nightwright/agentic/workers.py:887-890`). Bootstrap is the install path. It can
need sudo (`--admin`), and it does not work against a worker whose key is restricted to the forced
command. The upgrade path is `nw workers update NAME`
([SPEC-0385](./0385-nw-workers-update-coordinator.md)), with `--when-idle` to let the queue do it
once the worker is idle ([SPEC-0386](./0386-queue-scheduled-worker-update.md)).

Two more messages give the same outdated advice when a worker rejects a remote gate job, both in
`src/nightwright/agentic/remote_gates.py`: the stderr line of `rejection_notice` ("The worker is
probably stale: …") and the detail of the `worker-rejected` finding written by
`_record_rejection`.

## Goals / Non-goals

**Goals**
- Every message that tells the user how to bring a stale worker up to date names
  `nw workers update NAME [--when-idle]`.

**Non-goals**
- Changing what `nw workers update` or `nw workers bootstrap` do.
- Changing when a worker counts as stale or rejected, or the check's exit code.
- The first-install instructions for `nw workers bootstrap` (help text, product guide).
- The "upgrade nightwright on the worker" warning for a missing `async` feature, which names no
  command.

## Decision

The three stale-worker messages print `nw workers update NAME [--when-idle]`, with the worker's
name in place of `NAME`. None of them mentions `bootstrap`, `--ssh` or `--reinstall`. A worker too
old to have the update verb is already covered: `nw workers update` then prints "bootstrap it
once".

## Design

- `src/nightwright/agentic/workers.py`, `check`: the warning becomes
  `worker stale: build <theirs> differs from the coordinator's <mine>; run nw workers update <name>
  [--when-idle]`. The prefix `worker stale:` stays, because `auto_update` matches on it
  (`cli_workers.py:353`).
- `src/nightwright/agentic/remote_gates.py`:
  - `rejection_notice`: the line ends `The worker is probably stale: nw workers update <name>
    [--when-idle]`.
  - `_record_rejection`: the detail's second line becomes `run nw workers check <name>, then nw
    workers update <name> [--when-idle]`. The title is unchanged, so the one-finding-per-campaign
    and worker rule still holds.
  - `_worker_ssh` only served these two messages; remove it.
- The check prints warnings through `_say`, which wraps them in `Text`, so `[--when-idle]` is not
  read as Rich markup.

```nw-picture
part: Tests
picture: none
```

## Alternatives considered

- **Print `--when-idle` only when the worker has live jobs.** It adds a job lookup to a message,
  and the bracketed form is what the idea asks for.
- **Change only the `check` warning.** The two rejection messages would keep sending the user to
  the bootstrap path for the same problem.

## Acceptance criteria

- [x] For a registered worker with a different or missing build id, `nw workers check NAME` warns
      with a text that starts `worker stale:` and contains `nw workers update NAME [--when-idle]`,
      in both `--json` and plain output, and contains neither `bootstrap` nor `--reinstall`.
- [x] The stderr line for a rejected remote gate job contains
      `nw workers update NAME [--when-idle]` and contains neither `bootstrap` nor `--reinstall`.
- [x] The `worker-rejected` finding detail contains `nw workers check NAME` and
      `nw workers update NAME [--when-idle]`, and no `bootstrap`.
- [x] With `agentic.workers.auto_update: true`, `nw workers check` still schedules an update for a
      stale worker.

## Test plan

- **Automated tests** (extend existing modules; each keeps its one tier marker):
  - `tests/test_workers_registry.py`: in
    `test_check_warns_worker_stale_for_a_different_or_missing_build_id`, assert the new command
    and the absence of `bootstrap` and `--reinstall`; for the plain output, assert the command
    after collapsing whitespace (the line may wrap).
  - `tests/test_remote_gates.py`: update the stderr assertions in
    `test_a_validate_rejection_is_loud_and_deduplicated` and
    `test_a_missing_echoed_build_id_is_a_build_mismatch`, and the finding-detail assertion in the
    former.
- **Manual verification:** none.
- **Regression guard:** `tests/test_workers_update_schedule.py` passes unchanged (auto update on
  the `worker stale:` prefix). `python3 tools/test_tiers.py --check` exits 0.

### Test record (2026-12-28)

`uv run pytest -q tests/test_workers_registry.py tests/test_remote_gates.py
tests/test_workers_update_schedule.py`: 217 passed. `python3 tools/test_tiers.py --check` exits 0.
The affected tests and the other suites were left to gating.

- AC1: `tests/test_workers_registry.py::test_check_warns_worker_stale_for_a_different_or_missing_build_id`
- AC2: `tests/test_remote_gates.py::test_a_validate_rejection_is_loud_and_deduplicated`,
  `tests/test_remote_gates.py::test_a_missing_echoed_build_id_is_a_build_mismatch`
- AC3: `tests/test_remote_gates.py::test_a_validate_rejection_is_loud_and_deduplicated`
- AC4: `tests/test_workers_update_schedule.py::test_auto_update_schedules_a_stale_worker_on_check`

### As shipped (2026-12-28)

As designed. With `_worker_ssh` gone, `rejection_notice` no longer needs `cfg`: it is now
`rejection_notice(name, f)`, and its one caller in `gates.py` changed with it.

## Rollout / migration

None. Message text only.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass (`uv run pytest` on the named files).
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
