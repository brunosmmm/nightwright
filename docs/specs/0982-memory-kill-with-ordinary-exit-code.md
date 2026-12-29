---
id: SPEC-0982
title: A gate memory kill counts whatever the gate's exit code
short_title: "Memory kills behind exit code 1"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2389
parent: none
milestone: "M9: agentic workflow"
tags: [queue, gates, workers]
depends_on: [SPEC-0515, SPEC-0721]
---

## Context

The kernel kills one process when a memory limit is reached. When that process is a child of the gate, the
gate's own command sees a failed child and exits with an ordinary code, such as 1.
[SPEC-0515](./0515-slurm-infra-outcomes-oom-timeout-preemption.md) counts a kill only when the gate itself ends with -9 or 137, so
such a gate is read as an ordinary failure: it is not retried with more memory, it costs a fix loop, and its log
does not mention memory.

Evidence:

- `GATEJOB-5762`, gate `compare`: limit 1024 MB, peak 1024 MB, `oom_kills` 1, exit 1, no `infra`. The log holds
  only "boardwright: socket hang up".
- `GATEJOB-5790`, a probe made for this spec: a 512 MB job whose child outgrows it and whose command exits 1.
  The result is a plain red with `oom_kills` 1.
- `GATEJOB-5792`, the same probe printing the job's cgroup files. The job directory's `memory.events.local` went
  from `oom 0` to `oom 2`; the kill itself was counted in the task directory. So the job tree shows both that a
  process was killed and that the job's own limit was the one reached.

## Goals / Non-goals

**Goals**
- A failed gate with a memory kill of its own says so in its log, with the limit, and is handled as a memory
  kill whatever its exit code, on this machine and on workers.
- An ordinary test failure in a suite that causes memory kills on purpose is neither hidden nor retried forever.
- A gate that ran beside others is not blamed for another gate's kill.

**Non-goals**
- A passing gate changes in no way.
- No new setting.
- The close step still does not retry for memory. Its log now names the kill.

## Decision

`run_gate` compares the job's memory counters before and after each attempt and decides from three facts: a
process was killed, the job's own limit was reached, and whether the gate ran alone. When the kill is the
gate's, the result gets `infra: oom` and the log gets a line with the limit. When it cannot be attributed, the
log says that and the result stays an ordinary failure. The queue grants one retry with more memory as before;
after that, a gate that names failing tests goes to triage instead of parking.

## Design

**Counters** (`agentic/cgroup_oom.py`). `counts()` reads, from the process's cgroup up to the job's directory,
`oom_kill` of `memory.events` (the largest) and `oom` of `memory.events.local` (the sum). The second counts only
times that directory's own limit was reached. `None` outside a Slurm job.

**Verdict on workers under Slurm**, for a failed gate that was not interrupted and during which `oom_kill` rose:

| Case | Result | Log line |
|---|---|---|
| The gate itself was killed (-9 or 137, not nw's own timeout kill) | `oom`, as today | names the limit, or says the machine ran out when the limit was not reached |
| It ran beside other gates of the job | ordinary failure | a kill happened in the shared job, the gate cannot be named |
| The job's own limit was not reached | ordinary failure | the kill came from a smaller limit set inside the gate, or the machine ran out |
| Otherwise, any exit code | `oom` | names the limit and the exit code |

If `memory.events.local` cannot be read, the third row does not apply: a kill in a job with a limit is the
job's far more often than not, and the cost of being wrong is one retry.

The timeout rule in the first row also corrects a wrong blame: nw's own timeout kill ends a gate with -9, which
read as a memory kill if a neighbor was killed at the time.

**Per attempt.** The counters were compared across the whole retry ladder, so a kill in one attempt could be
blamed on a later one. They are now compared inside `run_gate`. A worker's ladder still goes on after a memory
kill, since a retry may pass. When the rerun of only the failing tests fails again without a kill, the failure
is an ordinary one and `infra` is cleared. A gate with a local limit still stops its ladder (SPEC-0721).

**This machine** (`gates.py`, `local_memory.py`). A gate with a local limit is asked about for any failed exit
code, not only -9 and 137. systemd normally kills the whole gate there, so this covers a command that exits
first. A worker gate that is only measured, without a limit, gets a log line when its scope counted a kill, and
stays an ordinary failure: no limit of its own can have been reached.

**Log.** The line is appended to the gate's log after the test results were parsed, so parsers never see it. It
is also the last line of `tail` and the sidecar's `error` when the result is `oom`. Lines of a kill that counts
start with `out of memory:`, which the existing readers look for; the others start with `memory kill:`.

**Queue** (`decide_gate_infra`). The first `oom` re-gates once with 1.5 times the memory. Once that retry is
used:

- a gate that names failing tests sends the campaign to triage. A test that fails because its child was killed
  and a test that fails for its own reason look the same, so the retry is what separates them, and there is only
  one per campaign.
- otherwise it parks `gate_oom`, and for an ordinary exit code the detail says to check the log for a failure
  that is not about memory.

## Alternatives considered

- **Treat every rise of `oom_kill` as the gate's** — it blames parallel gates for each other and counts kills a
  test causes in a limit of its own.
- **Compare the peak with the limit** — page cache fills a job to its limit without any kill, so a full job is
  no evidence.
- **Give each parallel gate its own cgroup** — a job's process has no right to create one under Slurm.
- **Never set `infra` when tests are named** — a suite whose only problem is memory would then spend fix loops,
  which is the bug.

## Acceptance criteria

- [x] Under Slurm, a gate that ran alone, exits 1 and had a process killed at the job's limit has `infra: oom`,
      and its log ends with a line that names the limit in MB and the exit code.
- [x] A gate that ran beside others and exits 1 while a kill was counted has no `infra`, and its log says the
      kill cannot be attributed. So does one that nw killed for its timeout.
- [x] A kill that did not reach the job's own limit leaves a gate that exits 1 an ordinary failure, and its log
      says so.
- [x] A passing gate's result and log are the same with and without a kill.
- [x] A kill in an earlier attempt is not blamed on a later attempt, and a failure reproduced without a kill has
      no `infra`.
- [x] A gate with a local limit that systemd reports as killed for memory has `infra: oom` for any failed exit
      code, and its log holds the reason.
- [x] The queue re-gates once with 1.5 times the memory for such a gate. A second time it goes to triage when
      failing tests are named, and parks `gate_oom` when none are.

## Test plan

- **Automated tests:** `tests/test_gate_infra_outcomes.py` (the verdict table on a fake job cgroup tree, attempts,
  the log line, `run-job` end to end, the queue's decisions) and `tests/test_local_memory.py` (an ordinary exit
  code under a local limit).
- **Manual verification:** one ad-hoc `nw gate run --mem 512M` whose child outgrows the limit while the command
  exits 1. The worker runs its installed build, so before it is updated the job shows the old result; the new
  code is then checked against the real cgroup files by running this worktree's `run_gate` inside such a job.
- **Regression guard:** the affected tests on the worker box.

**Executed 2026-12-29.** The changed test files and `tests/test_remote_worker_metering.py` pass (160 tests).
`GATEJOB-5790` (512 MB, installed worker build) shows the old result: exit 1, `oom_kills` 1, no `infra`.
`GATEJOB-5798` ran this change's `run_gate` in a 512 MB job against the real counters: a failure before the
kill and one after it had no `infra`; the gate whose child was killed (137) and that exited 1 had `infra: oom`
and the log line "out of memory: the kernel killed a process of this gate at its job's memory limit (512 MB);
exit code 1"; a gate that passed despite a kill stayed passing with an unchanged log. Parallel gates, a smaller
limit inside a gate and a local systemd limit were checked with stand-ins only. The affected tests passed on
the worker (`GATEJOB-5799`).

## Rollout / migration

Workers classify with their installed build, so they need `nw workers update` after the merge. An older worker
keeps sending ordinary failures, which the queue handles as before.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass (`uv run pytest`); manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
