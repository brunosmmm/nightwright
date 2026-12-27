---
id: SPEC-0519
title: "Retire nw's gate-job tokens and line: Slurm orders waiting jobs; nw keeps one in-flight limit per worker"
short_title: Retire gate-job tokens
status: rejected
owner: user
created: 2026-11-09
updated: 2026-12-23
milestone: "M9: agentic workflow"
parent: SPEC-0501
tags: [agentic, workers, slurm, cleanup]
depends_on: [SPEC-0510, SPEC-0511, SPEC-0634]
source_idea: none
---

## Why this was rejected (2026-12-23)

The change costs more than it returns on one server:

- nw allows 16 jobs in flight there. The server's 62 GB fits about 20 of the usual 3 GB jobs, so nw's
  limit and Slurm's are nearly the same, and few jobs would wait in Slurm instead of in nw.
- Only about 135 lines can go. The slot files must stay, because safe worker updates depend on them.
  A new per-requester limit and a reserved share would replace what goes.
- The rollout is delicate: code from before the change reads a limit above 16 as 1.

SPEC-0500 stays in force. Reopen this if jobs often wait for an nw slot while the server has room. The
design that was considered follows.

## Context

All remote work runs on one server, `morais-server`: one node, 112 cpus, about 62 GB of memory
managed by Slurm. Slurm admits jobs by cpu and memory, and its partitions order them: campaign,
then gatejob, then persona, then bulk, first come first served within each (SPEC-0511). nw still
runs a second queue in front of it, so a job waiting there does not appear in `squeue` or
`nw queue jobs` and cannot be moved up.

What exists today, checked on 2026-12-23:

- **Worker slots.** `gate_slots.acquire` takes a lock file `gate-slots/w-<worker>/slot-<n>.lock` on
  the coordinator and holds it for the whole job. The limit is the registry's `slots`, which is 16 for
  `morais-server` and cannot go higher (`workers.MAX_SLOTS`). 62 GB fits about 20 `pytest-affected`
  jobs at 3 GB each, so nw can hold jobs back while Slurm has room.
- **Standalone gate jobs** (`nw gate run`, `gate_jobs.py`, SPEC-0381 and SPEC-0500) also wait for a
  requester token and a box-wide share token, each with its own line, and stand aside while any
  campaign waits for a slot.
- **On the server**, the Slurm executor's `host_slot` already admits every job.

The worker slot files do more than limit. They are the only sign of a job in flight that has no
`remote-jobs` record: every `nw gate run`, sentinel and cadence job, and a campaign gate still being
prepared. `workers._drained` reads them, so `nw workers drain` and `nw workers update --when-idle` are
safe only while they exist. The stuck and silent detectors, `nw queue gate-slots`, `nw workers list`
and the dashboard read them too.

The Phase 1 exit criterion of SPEC-0501 is treated as met: the 95th percentile of effective cpus is
2.61 of 3 requested for `pytest-affected` and 3.51 of 5 for `pytest`; the 95th percentile of memory is
1.36 GB and 0.85 GB.

## Goals / Non-goals

**Goals**
- In normal load every remote job is submitted at once, so Slurm orders it and `squeue` shows it.
- One simple limit on jobs in flight, which campaigns cannot be locked out of.
- `nw gate run --wait-s` still bounds the wait for a start, now including the time in Slurm's queue.

**Non-goals**
- The local pool (`agentic.gates.slots`) and the local fallback. Both stay as they are.
- Persona slots, and any change to drain or update.
- Slurm QOS, `sacctmgr`, or anything else that needs root or Operator rights on the server.

## Decision

1. Keep the worker slot files and change what `slots` means for a Slurm worker: the number of nw jobs
   that may be in flight there, waiting in Slurm's queue or running. The maximum rises from 16 to 64,
   and `morais-server` is set to 40.
2. Delete the requester tokens, the share tokens, both lines and the rule that standalone jobs stand
   aside while a campaign waits.
3. Standalone gate jobs may use only the first three quarters of a worker's slots, and one requester
   may hold at most `max_per_requester` of them (default 12).

| What the old code provided | What provides it now |
|---|---|
| Campaigns first | Slurm partition priority for submitted jobs. A quarter of the slots is out of reach of standalone jobs, so a campaign can always submit unless campaigns, sentinel and cadence jobs hold them. |
| First come, first served | Slurm, within the partition. |
| Fair shares between requesters | `max_per_requester`, counted from the slot files. Slurm cannot do this for us without QOS. |
| Limit on simultaneous uploads | The in-flight limit: a job holds its slot while it uploads. |
| Server disk | A job waiting in Slurm holds only its header and bundle. The checkout is made when the job starts (`worker_job.run_job`), so Slurm's cpu and memory limits bound the number of trees. The worker's own disk guards (`min_free_gb`, `abort_free_gb`) stay. |

This spec supersedes SPEC-0500. Two of its decisions carry over unchanged: the default requester is
`<user>@<project>`, and `agentic.gate_jobs.wait_s` (default 1800) is the default of `--wait-s`.

It changes parts of three other specs, which keep their status and get a one-line pointer to this one:

- SPEC-0381: the share cap and the campaign-first `skip`.
- SPEC-0390: the range of `--slots`.
- SPEC-0391: `host_slots` is no longer sent to a Slurm worker.

SPEC-0309, SPEC-0337 and SPEC-0379 are unaffected.

## Design

**`gate_jobs.py`** (about 135 of 651 lines go)

- Delete `max_slots`, `_take_token`, `_line_dir`, `_order`, `_line_scan`, `line`, `_leave_line`,
  `_wait_token`, `requester_tokens`, `share_tokens`, `campaign_waiting` and `campaign_active`, and the
  config key `agentic.gate_jobs.max_slots`. A leftover `max_slots` in a config file is ignored.
- `DEFAULTS["max_per_requester"]` changes from 2 to 12.
- `worker_pools(cfg)` returns `(name, n - n // 4)` for each worker pool. With 40 slots, standalone jobs
  try slots 0 to 29. With 1 to 3 slots nothing is reserved.
- `execute` drops the token loop. Its `acquire` call passes
  `skip=lambda pool: held_by(pool) >= settings(cfg)["max_per_requester"]`, where `held_by` counts the
  entries of `gate_slots.held(cfg, pool)` whose `by` is this requester. Two jobs of one requester that
  poll at the same moment can exceed the cap by one, which is harmless.
- The message for a wait that ends without a slot names the wait, the requester and its cap.
- `gc` also removes the leftover `gatejobs/tokens/` and `gatejobs/line/` directories.

**Waiting in Slurm's queue.** `remote_gates.run_detached` and `_run_standalone` gain
`pending_s: float | None = None`. For a Slurm worker the time allowed before `started` becomes
`min(max_pending_s, pending_s)`; without `pending_s` it stays `max_pending_s` (6 hours). `execute`
passes what is left of `wait_s` after the slot wait, and at least 300 s so that upload and checkout
fit. A job still pending then ends as it does today at `max_pending_s`: stage `slurm_pending`, the
Slurm job cancelled, status `unavailable`, exit 3. The message states the actual limit. The sentinel
and cadence callers pass nothing.

**`workers.py`, `remote_gates.py`**

- `workers.MAX_SLOTS` becomes 64. `gate_slots.MAX_SLOTS`, the limit of the local pool and of
  `host_slots`, stays 16. `nw workers add`, `set` and `bootstrap` take their range from
  `workers.MAX_SLOTS`; their help says "jobs in flight on the worker".
- `cut` sends `payload.host_slots` only to a worker that does not run Slurm (`workers.runs_slurm`),
  capped at 16. A Slurm worker does not use the value, and would refuse one above 16.

**Unchanged:** `gate_slots.py`, `remote_personas.py`, the callers in `gates.py`, `sentinel.py`,
`cadence.py` and `redmain.py`, `workers._drained`, `finish_drains`, `due_updates`, `nw queue gate-slots`
and the dashboard.

**Docs:** the `gate` and `workers` rows of `docs/product/reference/index.md`, the `nw gate run` bullet
in `skills/nw-orient/SKILL.md`, and the help of `nw gate run --wait-s`.

## Alternatives considered

- **Delete the worker slots as well**, as the first draft of this spec proposed. Rejected: a drain or
  an update would no longer see running `nw gate run`, sentinel and cadence jobs, so an update could
  replace the install under them. The limit also bounds uploads and SSH connections.
- **No limit per requester.** Slurm serves one partition in arrival order, so one project submitting
  30 jobs would delay every other project's.
- **Keep the line for the requester cap.** It was added when the caps were 2 to 5 and callers starved.
  With a cap of 12, only a requester with more than 12 jobs waits in nw, and only behind its own jobs.
- **Remove persona slots.** No worker accepts persona jobs and personas stay on the coordinator, so the
  code is idle. Its limit is about model-provider load, which Slurm knows nothing about, and it is
  tied into dispatch reservations. Removing it is a risk with no gain.
- **Lower the gate timeouts here.** They are project configuration and need their own measurement.

## Acceptance criteria

- [ ] None of the deleted names above appears in `src/`, and no code creates `gatejobs/tokens` or
      `gatejobs/line`.
- [ ] With a Slurm worker at 40 slots, 16 standalone jobs from two requesters are all submitted without
      waiting for one another.
- [ ] A requester holding `max_per_requester` slots gets no further slot, while another requester does.
- [ ] With every slot open to standalone jobs held, another standalone job waits and a campaign gate
      gets a slot at once.
- [ ] A job still pending in Slurm when `--wait-s` runs out ends `unavailable` (exit 3) and its Slurm job
      is cancelled.
- [ ] `workers._drained` is false while a standalone job holds a slot on the worker.
- [ ] `nw workers set NAME --slots 64` is accepted and 65 is refused. A job for a Slurm worker carries no
      `host_slots`; a job for a non-Slurm worker carries at most 16.
- [ ] The local pool still limits local gate runs to `agentic.gates.slots`.
- [ ] SPEC-0500 is `superseded` with `superseded_by: SPEC-0519`; SPEC-0381, SPEC-0390 and SPEC-0391 have
      their pointer; the ledger is regenerated.

## Test plan

- **Automated tests, `tests/test_gate_jobs.py`:**
  - Delete the tests of the share cap, the token lines and the campaign marker:
    `test_max_slots_full_box_without_campaigns_half_with_one`, `test_campaign_waiter_wins_slot_contention`,
    `test_live_campaign_marker_blocks_a_free_slot_until_wait_s`, `test_max_slots_cap_holds_a_job_over_it`,
    `test_share_line_is_first_come_first_served`, `test_dead_or_final_waiter_never_blocks_the_line` and
    `test_take_token_counts_holders_at_any_index`.
  - Adapt `test_settings_defaults_and_bad_values`, `test_per_requester_cap_holds_a_third_job`,
    `test_requester_cap_does_not_block_other_requesters` and `test_unavailable_message_names_line_and_cap`.
  - Add tests for the reserved quarter (a campaign gets a slot when standalone jobs have used theirs),
    for `worker_pools` at 1, 3, 4 and 40 slots, and for the removal of the leftover directories.
- **`tests/test_remote_gates_detached.py`, with `tests/slurm_fake.py`:** a job held PENDING past
  `pending_s` raises `slurm_pending` and is cancelled; without `pending_s` the limit is `max_pending_s`.
- **`tests/test_workers_drain.py`:** a worker with a slot held by a standalone job is not drained.
- **`tests/test_workers_set_slots.py`, `tests/test_remote_gates.py`:** the new range; `host_slots` absent
  for a Slurm worker and capped for another.
- **Regression guard:** affected tests of `gate_jobs.py`, `remote_gates.py`, `workers.py` and
  `gate_slots.py`; `tests/test_gate_slots.py` passes unmodified.
- **Manual check on the server (after merge):** set `--slots 40`, then start 16 `nw gate run --detach`
  jobs, 8 with `--by a` and 8 with `--by b`, each `--cmd 'sleep 120' --cpus 8`. All 16 appear in
  `nw queue jobs` within a minute. Then run `nw workers drain morais-server`: it stays draining until
  the last job ends. Finish with `nw workers on morais-server`.

## Rollout / migration

1. Merge. The runner restarts itself onto the new code. Restart any other long-running nw process,
   such as the dashboard.
2. `nw workers update morais-server --when-idle`.
3. `nw workers set morais-server --slots 40`.

Step 3 comes last because the old code reads a `slots` value above 16 as 1. To go back to today's
limit, set `--slots 16`.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed: the automated tests pass. The post-merge server check is recorded under
      As shipped as pending until it has been run.
- [ ] No regressions: affected tests pass.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` regenerated; `python3 tools/spec_lint.py` exits 0.

## Risks

- **More SSH connections.** Each job in flight keeps one `attach` stream open, so there can be 40 instead
  of 16. sshd's limits on the server are not known. The post-merge check would show refused
  connections; the remedy is a lower `--slots`.
- **A job can give up sooner.** A standalone job pending in Slurm for longer than its `--wait-s` now exits 3
  instead of waiting up to 6 hours. This includes time the laptop spent asleep, if the job is still
  pending on waking. Callers that can wait longer pass a larger `--wait-s`.

## Open questions

- None.
