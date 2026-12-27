---
id: SPEC-0721
title: "A runaway child process dies alone: a memory limit on local gates and persona runs, and a runner unit that survives an out-of-memory kill"
short_title: Runaway child dies alone
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
milestone: "M9: agentic workflow"
parent: SPEC-0169
tags: [agentic, queue, runner, systemd, gates, reliability]
depends_on: [SPEC-0483, SPEC-0515]
source_idea: IDEA-1754
---

## Context

On 2026-12-27 a `node-22` child of a campaign whose gates run on the laptop (15 GB of RAM, 40 GB
of swap) grew to 41 GB. It filled RAM and swap, and the kernel's out-of-memory (OOM) killer ended
it. The process was in the cgroup of `nw-runner.service` (SPEC-0483), whose `OOMPolicy` was the
default `stop`, so systemd stopped the whole runner too (`Result=oom-kill`). The runner came back
after about 40 s. The same thing happened on 2026-12-22 with 53 GB.

The escalation it filed (ESC-0094) was false. It said the runner had crashed 5 times within 15
minutes and that nothing would run until somebody started it. systemd fires `OnFailure=` on every
failed attempt, also while a restart is pending, and `escalate_failed` never looked at the state.

No local work has a memory limit. On a worker, Slurm sets one.

## Goals / Non-goals

**Goals**
- An OOM kill of a child does not stop the runner.
- A gate or persona run on this machine cannot take more than a set share of its memory, swap
  included, and only the runaway pays for going over.
- A gate killed this way reads as out of memory and names the limit.
- The runner-failed escalation is filed only when systemd has given up.

**Non-goals**
- Worker jobs: Slurm limits them already.
- A limit on the sum of all local runs.
- Machines without a systemd user manager: work runs there without a limit, as before.

## Decision

1. `nw-runner.service` gets `OOMPolicy=continue`.
2. Each local gate and each local persona agent runs in its own transient systemd scope with
   `MemoryMax` and `MemorySwapMax`.
3. An OOM kill of a gate's scope gives the gate `infra: "oom"` (SPEC-0515).
4. `nw queue unit-failed` waits to see whether the runner comes back. If it does, it writes a
   journal record only. If the unit is `failed`, it escalates with the real cause.

## Design

**The limit.** `agentic.local_memory_max`, default `50%` of the machine's RAM. It also takes a
size (`8G`, `6000M`) or `off`; anything else means the default. Swap on top of it is a quarter of
that. On the 15 GB laptop this is about 7.7 GB of RAM plus 1.9 GB of swap. A zero swap limit would
pin the pages of idle agents in RAM on a machine that already swaps; a quarter lets them go and
still ends a runaway long before the 40 GB of swap fill.

**The scope** (`local_memory.py`). The command is started as `systemd-run --user --scope … --
<command>`. With `--scope`, systemd-run moves itself into the scope and then *execs* the command,
so pid, session, process group, environment and `wait4` usage are what they were: group kills,
adoption after a runner restart and usage metering are untouched. `--expand-environment=no` is
required, or systemd-run rewrites `$VAR` and `$$` in the gate's command. A fixed description keeps
the command out of the journal.

Before the first use a probe runs `cat` in such a scope and checks that `memory.max` really is the
limit. If that fails (no systemd, no user bus, an old version, no memory controller) the work runs
without a limit. A success is remembered for the life of the process; a failure is retried after
a minute.

**Gates** use `OOMPolicy=kill`: the kernel kills the whole scope at once. A gate that lost one
process would otherwise go on and end as an ordinary test failure. After a SIGKILL `run_gate` asks
systemd for the scope's `Result`; `oom-kill` sets `infra: "oom"`. The sidecar's `error` and the
end of the gate's `tail` name the limit, or say that the machine ran out if the scope's peak was
below it. `resources.limit` records the limit. The retry ladder does not repeat an OOM. The
callers that run gates here (`run_all`, cadence, sentinel) put the limit on the gate dict; the
worker does not, so its gates are unchanged.

**The queue** re-gates once, as for a worker OOM, without asking for a bigger worker job. The
second time it parks `gate_oom`, naming the local limit and `agentic.local_memory_max`.

**Persona runs** use `OOMPolicy=continue`: the kernel kills the largest process, normally the
runaway command, and the agent sees a killed command and goes on. Only the agent is in the scope,
not the wrapper (`runproc`), so `exit.json` is always written. The runner puts the limit in
`launch.json`; a persona on a worker gets none.

**The escalation.** `escalate_failed` polls the unit until it is `active` again or `failed`, for
at most 60 s (`RestartSec` is 10 s). It has to wait: under load the hook of the last attempt could
otherwise be merged into a hook that is still running. `failed` escalates: `start-limit-hit` keeps
the text about 5 starts in 15 minutes, any other result names that result. Everything else writes
`runner_unit_restarted` to `runner.jsonl`. When systemd cannot be asked, it escalates and says
that the state is unknown.

## Alternatives considered

- **`RLIMIT_AS`.** Limits address space, not memory: node, java and chrome reserve far more than
  they use and would not start.
- **A watchdog that sums RSS over the process group.** Polls, misses processes that leave the
  group, does not see swap, and competes for CPU with the runaway it should catch.
- **`MemoryMax` on the runner unit.** All local work would share one limit, and the runner itself
  could be the one that is killed.
- **`RestartMode=direct`** (no `OnFailure=` until the last attempt). Loses the record of the
  restarts in between.

## Acceptance criteria

- [x] The rendered runner unit has `OOMPolicy=continue`, and a service with that policy stays
      active when a child is OOM-killed.
- [x] A local gate over its limit is killed alone and reported `infra: "oom"`, naming the limit;
      a worker's gate is not wrapped.
- [x] A persona agent survives the OOM kill of a command it started.
- [x] Without a usable systemd user manager, gates and persona runs work as before.
- [x] A group kill, a timeout and `$VAR` in the command behave the same inside a scope.
- [x] `nw queue unit-failed` files no escalation when the runner comes back, and a true one when
      systemd gave up.

## Test plan

- **Automated tests:** `tests/test_local_memory.py`: parsing of the setting; the argv; fallback
  without systemd; who gets a limit (local yes, Slurm and worker no); gate classification and
  queue decisions with a fake scope. With a real user manager (skipped elsewhere): a gate over a
  100 MB limit, a persona child that survives, a timeout kill, `$VAR`.
  `tests/test_runner_unit.py`: the unit line, and `unit-failed` for a pending restart, a restart
  that ends in failure, and an unreachable systemd.
- **Manual verification:** a throwaway transient service with `OOMPolicy=continue` and one with
  `stop`, each with a child over a 100 MB limit; a throwaway unit with `OnFailure=` and a start
  limit, logging the state each time the hook fires.
- **Regression guard:** the fast, integration, tui and remote tiers on the worker.

## As shipped

Built as designed. Evidence, 2026-12-27, systemd 262, nothing allocated above 300 MB:

- Service, child over a 100 MB limit: with `OOMPolicy=stop` the unit ended `failed`, `oom-kill`;
  with `continue` it stayed `active` and its shell reported child exit 137. A `daemon-reload`
  changes the policy of a running unit.
- Throwaway unit with `StartLimitBurst=3`: `OnFailure=` fired four times, three with
  `activating` / `auto-restart` and the last with `failed` / `start-limit-hit`.
- `tests/test_local_memory.py` and `tests/test_runner_unit.py`: 42 passed on the laptop, the
  real-systemd tests included.
- Worker: fast tier green (GATEJOB-5204), tui green (GATEJOB-5206). Integration (GATEJOB-5205) had
  10 failures and remote (GATEJOB-5207) 9. The six files involved, run again on the base
  `147f0447` (GATEJOB-5211) and on this branch (GATEJOB-5212), fail in the same 17 tests on both.
  The other two, `test_history_perf` (a time budget, 34.9 s of 30 s) and
  `test_dashboard_http_readonly` (a temp file that vanished), passed in both reruns.

Known limits: when the kernel picks the persona agent itself rather than its command, the run ends
as an ordinary external kill, not as out of memory. A close gate that runs out of memory still goes
to triage, as one on a worker does (SPEC-0515); its tail names the limit.

## Rollout / migration

After the merge run `nw queue install` once. It rewrites both unit files, reloads systemd and
restarts the runner; persona runs survive that (`KillMode=process`), a local gate in progress is
run again. Nothing detects an installed unit with old text, so this step is manual. The memory
limit needs no install: the runner picks it up with the merged code.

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
