---
id: SPEC-0511
title: "Slurm job classes: campaign > gatejob > persona > bulk, as class partitions now and a QOS ladder once slurmdbd runs"
status: done
owner: user
created: 2026-11-09
updated: 2026-12-23
milestone: "M9: agentic workflow"
parent: SPEC-0501
tags: [agentic, workers, slurm, priority]
depends_on: [SPEC-0510]
source_idea: none
---

## Context

nw orders work today with its own mechanisms: campaigns win over standalone gate jobs
(`gate_jobs.campaign_waiting`, SPEC-0500), FIFO tokens per requester and a box share cap
(SPEC-0500), persona slots per worker (`remote_personas.acquire_slot`), heavy tiers on a cadence
(SPEC-0489..0493). The human wants Slurm to own priorities and to reprioritize jobs. The
research proposed a QOS ladder (`nw-campaign` 1000 > `nw-gatejob` 500 > `nw-persona` 300 >
`nw-bulk` 100, bulk REQUEUE-preemptible by campaign; `GrpTRES` caps for gatejob and persona).

QOS needs the accounting database (`slurmdbd`). The current box starts with
`AccountingStorageType=accounting_storage/none` (SPEC-0510 Context), and `slurmdbd` + MariaDB
is a later root step of the human. Partition `PriorityTier` and `preempt/partition_prio` work
without a database.

## Goals / Non-goals

**Goals**
- Every nw Slurm job carries a class; Slurm orders and caps classes.
- The class -> Slurm mapping is configuration, so moving from partitions to QOS is a config
  change, not code.

**Non-goals**
- Human-tenant policy (SPEC-0518). Governance verbs (SPEC-0512).

## Decision

The coordinator stamps `payload.job_class` in every job header; the worker maps class ->
`{partition, qos}` from `agentic.slurm.classes`. Phase 1 default: class partitions on the one
node, ordered by `PriorityTier`, bulk preemptible by REQUEUE. When `slurmdbd` runs (Phase 2 at
the latest), the mapping switches to one `nw` partition + the QOS ladder.

## Design

**Class assignment** (coordinator; `remote_gates._header`, `remote_personas._header`):

| class | jobs |
|---|---|
| `campaign` | campaign loop and close gates (SPEC-0338) |
| `gatejob` | `nw gate run` standalone jobs (SPEC-0381), cadence jobs (SPEC-0491/0493) except heavy tiers |
| `persona` | remote persona runs (SPEC-0344) |
| `bulk` | sentinel / full-suite runs (SPEC-0379), heavy-tier cadence jobs (SPEC-0489) |

A header without `job_class` (old coordinator) is `gatejob`.

As shipped, `remote_gates.job_class(state)` decides from the campaign-shaped state every gate
caller already builds (no caller changed): an explicit `job_class` wins, else `GATEJOB-NNNN` is
`gatejob`, `sentinel-<project>` (full suite) and `sentinel-<project>-<job>` (cadence) are `bulk`
(every cadence job is a SPEC-0489 heavy tier, so no cadence job is `gatejob` today), anything
else is a campaign. `remote_personas._header` stamps `persona`. An unknown class from a newer
coordinator is submitted as `gatejob` with a warning (never refused).

**Worker mapping** (`executor_slurm.py`), defaults:

```yaml
agentic:
  slurm:
    classes:                       # Phase 1: no slurmdbd
      campaign: {partition: nw-campaign}
      gatejob:  {partition: nw-gatejob}
      persona:  {partition: nw-persona}
      bulk:     {partition: nw-bulk}
    # Phase 2 / once slurmdbd runs:
    # classes: {campaign: {partition: nw, qos: nw-campaign}, gatejob: {partition: nw, qos: nw-gatejob}, ...}
```

`sbatch` gets `-p <partition>` and, when set, `--qos=<qos>`; the request is clamped to the class
partition's limits (SPEC-0510's `limits`, per partition). A partition or QOS that Slurm rejects
at submit (`Invalid partition name`, `Invalid qos`, ...) falls back once to
`agentic.slurm.partition` (null: Slurm's default partition, nw-gatejob on the box; the box has
no `nw` partition) without `--qos`, so a config mistake never stops gating. The warning goes to
stderr and `job.json` `slurm_warnings` (as SPEC-0510's clamp warnings), not a new frame type:
every deployed coordinator fails a job on an unknown frame type (`worker.FRAME_TYPES`). Any
other sbatch error never falls back. `job.json` records `job_class`, `slurm_partition`,
`slurm_qos`. A class mapped to `partition: null` uses the fallback partition.

**Root config for the human (Phase 1, appended to `/etc/slurm-llnl/slurm.conf`, then
`scontrol reconfigure`)**:

```
PreemptType=preempt/partition_prio
PreemptMode=REQUEUE
PartitionName=nw-campaign Nodes=morais-Desktop PriorityTier=4 MaxTime=04:00:00 PreemptMode=OFF State=UP
PartitionName=nw-gatejob  Nodes=morais-Desktop PriorityTier=3 MaxTime=04:00:00 PreemptMode=OFF MaxCPUsPerNode=8 State=UP
PartitionName=nw-persona  Nodes=morais-Desktop PriorityTier=2 MaxTime=04:00:00 PreemptMode=OFF MaxCPUsPerNode=4 State=UP
PartitionName=nw-bulk     Nodes=morais-Desktop PriorityTier=1 MaxTime=04:00:00 PreemptMode=REQUEUE State=UP
```

(`nw` stays the default partition.) Inside a tier, order is submit time (FIFO), which is
SPEC-0500's first-come-first-served.

**QOS mode (once slurmdbd runs)**, the research ladder, created by the human with `sacctmgr`:

```
sacctmgr -i add qos nw-campaign Priority=1000 Preempt=nw-bulk PreemptMode=requeue MaxTRESPerUser=cpu=60,mem=60G
sacctmgr -i add qos nw-gatejob  Priority=500  GrpTRES=cpu=40,mem=40G
sacctmgr -i add qos nw-persona  Priority=300  GrpTRES=cpu=8,mem=16G
sacctmgr -i add qos nw-bulk     Priority=100
sacctmgr -i add account nw ; sacctmgr -i add user nw Account=nw QOS=nw-campaign,nw-gatejob,nw-persona,nw-bulk DefaultQOS=nw-gatejob
```

with `PriorityWeightQOS=100000`, `PriorityWeightAge=100`, `PreemptType=preempt/qos` (limits are
for the 112-thread box; on the 12-thread box they are halved by the human). SPEC-0516 owns the
switch.

`nw worker slurm-check` (SPEC-0510) reports which partitions/QOS of the mapping exist. As
shipped: a `classes` check (`{class: {partition, partition_exists, qos, qos_exists}}`, from
`scontrol show partition --json`; QOS names from `sacctmgr`, so a QOS mapping without slurmdbd
fails it). Seen on the box: without slurmdbd `sbatch --qos=<anything>` is accepted, not
rejected, so the fallback never fires for a QOS until slurmdbd enforces it.

## Alternatives considered

- **`--nice` offsets without a database.** With all priority weights at 0 every job's priority
  is 1 and positive nice cannot order them; class partitions order strictly with no weights.
- **Waiting for slurmdbd.** Leaves Phase 1 without priorities, which is the human's main ask.

## Acceptance criteria

- [x] Every remote job header carries `job_class` per the table.
- [x] The worker submits with the mapped partition (and QOS when configured); a rejected
      mapping falls back to `agentic.slurm.partition` (not `-p nw`, which the box lacks) with a
      warning (stderr + `job.json`, not a frame).
- [x] On the server, with a campaign gate and a gatejob both pending for cpus, the campaign gate
      starts first; a `bulk` job running when a campaign gate needs its cpus is requeued.

## Test plan

- **Automated tests:** `tests/test_slurm_job_classes.py`: class assignment per caller (campaign
  gate, gate run, cadence heavy tier, sentinel, persona, old header); mapping -> sbatch argv for
  partition and QOS modes; rejection fallback with the fake shim.
- **Manual verification (real binary):** on the box after the human adds the partitions: submit
  (via `nw gate run` and a campaign gate) enough jobs to fill the 10 schedulable cpus with a
  `bulk` job running; `squeue -u nw -o '%i %j %P %T %r %Q'` as bruno shows the campaign job
  started first and the bulk job `REQUEUED`/`PENDING (BeginTime)`. Record in As shipped.
- **Regression guard:** affected tests of `remote_gates.py`, `remote_personas.py`,
  `executor_slurm.py`.

## As shipped

**Code.** `executor_slurm.py`: `CLASSES`, `DEFAULT_CLASSES`, `settings()["classes"]`,
`job_class(h)`, `target(sett, cls, fallback=)`, `sbatch_argv(..., tgt)`, the one-shot
fallback in `SlurmExecutor.start` (`_REJECTED_RE`), `_classes_check` in `slurm_check`.
`remote_gates.job_class` + `payload.job_class` in `_header`; `remote_personas._header`:
`persona`. Tests: `tests/test_slurm_job_classes.py` (new: class per caller, header stamping
for gates and personas, settings, argv per class in partition and QOS modes, per-class clamp,
partition/QOS rejection fallback, a failing fallback unclaims, other errors never fall back,
the `classes` check); `tests/slurm_fake.py` gained `reject(partition|qos, name)`, `qos`,
`user`; `test_executor_slurm.py` / `test_worker_slurm_check.py` follow the class default
(an old header now goes to `nw-gatejob` explicitly; the `classes` check exists).

**Real-binary run (box, 2026-11-10, as bruno; this branch's tree in `/tmp/nw0511-e2e`, a temp
data dir with `executor: slurm`, jobs sent through `nw worker submit` with real bundles; never
the `nw` user's install or the live worker config; removed afterwards):**
- B1 `bulk` 10 cpus running (Slurm 30). G1 `gatejob` 8 cpus submitted at 00:52:06 started at
  once by preempting B1 (B1 `PENDING BeginTime`, later rerun as attempt 2). G2 `gatejob`
  (32, submitted 00:52:08) and C1 `campaign` (33, submitted 00:52:09) then both pended:
  `squeue` C1 `Resources`, G2 `Nodes ... reserved for jobs in higher priority partitions`.
  When G1 ended (00:52:52) C1 started (00:52:53) before the earlier G2 (00:53:40); B1 reran
  at 00:54:28 (`attempt` frame 2). Partitions in `squeue`: nw-bulk / nw-gatejob / nw-campaign.
- A pending `bulk` job (57) re-classed to `campaign` with `nw queue jobs class` (SPEC-0512)
  started at once and requeued the running `bulk` job 56.
- Seen: a preempted (or requeued) running job gets TERM, which SPEC-0510's run-job treats as a
  cancel: it ends `done` interrupted (result.json) while Slurm queues it again (BeginTime
  ~2 min). What a requeued attempt means to the coordinator is SPEC-0515's.

**Deployed run (2026-12-23).** Run on `morais-server` as the `nw` user through the deployed worker (build `b1:4f1fa600be8`, Slurm
26.05.5), 112 cpus. The campaigns came from an isolated coordinator (own `NW_CONFIG_DIR` / `NW_DATA_DIR`,
throwaway git repo) driven with `nw queue tick`. The implementer was the built-in fake runner; the
gates, the SSH protocol, the worker and Slurm were real.
The other jobs were `nw gate run` jobs that only slept, to hold cpus:

| Time | Event |
|---|---|
| 15:40:54 | running: bulk job 1376 (32 cpus, `nw-bulk`) and filler 1377 (72 cpus, `nw-gatejob`) |
| 15:40:59 | `nw gate run` job 1378 (60 cpus) PENDING (Resources) |
| 15:41:04 | campaign gate 1379 (32 cpus, `nw-campaign`) submitted, PENDING |
| 15:41:06 | bulk 1376 preempted and requeued (restarts 1) |
| 15:41:35 | campaign gate 1379 RUNNING; 1378, submitted earlier, still PENDING |
| 15:42:05 | gate run job 1378 starts |
| 15:44:00 | bulk 1376 starts again (Slurm's BeginTime delay), passes at 15:44:45 |

Also seen: an `nw gate run` job preempts a `bulk` job too (partition tiers), and the final gate of an
`nw queue merge` runs on the coordinator, not on the server.

**Audit 2026-12-22 (`/nw-verify`): not closed; the third acceptance criterion is open and its
box is unticked.** The first two hold: `tests/test_slurm_job_classes.py` passes on 9fcd8b55, and
the deployed workers place jobs in the class partitions (sentinel job 1288 in `nw-bulk` on
`morais-server`, 2026-12-22).

- *Seen live through the deployed worker:* bulk yields to gatejob. Sentinel job 496 was reported
  `PENDING` in `nw-bulk` for about 2 h behind `nw-gatejob` jobs, and started at once when moved to
  class `campaign` (conductor decision 2026-11-11 00:45, IDEA-1216). Job 780 was reported pending
  in `nw-bulk` behind higher partitions the same way on 2026-11-11.
- *Not seen there:* a campaign gate starting before an earlier pending gatejob, and a running
  `bulk` job requeued for a campaign gate. Job 496 was the waiting job, not a preempted one; the
  records do not say whether a gatejob was pending when it started. A search of nw's campaign,
  decision and mailbox records found no deployed preemption.
- *Why the run as `bruno` is not enough.* It does show that Slurm orders and preempts these
  partitions with this code, and preemption is by partition, so the submitting user should not
  matter. But the Test plan asks for the `nw` user, `nw gate run` and a real campaign gate, which
  that run bypassed. What happens after the preemption also changed since: SPEC-0515 replaced the
  TERM handling recorded above, and was itself only exercised as `bruno`. And gates now also run
  on `morais-server`, whose preemption settings this spec has no record of.
- *To close:* on a deployed Slurm worker, with a `bulk` job running and the cpus full, queue an
  `nw gate run` and then a campaign gate. Record the `squeue -u nw` output showing the campaign
  gate starting first and the bulk job requeued, then its second attempt finishing. Also record
  `nw workers check <worker> --slurm` with the `classes` check. At the audit `box` refused the
  `nw` SSH login, so `morais-server` was the only reachable worker.

IDEA-1216 (a red-episode sentinel starves as `bulk`) is a separate change to the class table, not
part of this criterion.

## Rollout / migration

Human adds the partitions; deploy worker, then coordinator (an old coordinator yields `gatejob`).
Supersedes nothing now; SPEC-0519 supersedes SPEC-0500's ordering when nw's tokens go.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual step performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Risks

- A REQUEUE'd bulk job restarts from scratch (SPEC-0503 restart safety); sentinel runs are
  idempotent re-runs of a tree, so only time is lost.
- Partition caps (`MaxCPUsPerNode`) are coarser than `GrpTRES`; acceptable on one node.

## Open questions

- None.
