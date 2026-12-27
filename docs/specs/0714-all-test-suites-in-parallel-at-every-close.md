---
id: SPEC-0714
title: Every close that changes code runs the fast, tui and integration suites in parallel, and reruns only failing tests once
short_title: "All test suites at every close"
status: done
owner: user
kind: feature
source_idea: IDEA-1728
parent: SPEC-0651
created: 2026-12-26
updated: 2026-12-27
milestone: "M9: agentic workflow"
tags: [agentic, gates, close, cadence]
depends_on: [SPEC-0289, SPEC-0350, SPEC-0504, SPEC-0600, SPEC-0686, SPEC-0708]
---

## Context

The close gate ran the fast tests the branch affects, with `-x`. `tui` and `integration` ran later, on
a cadence, so a merge could break main in a suite its close never ran, and since
[SPEC-0708](./0708-a-red-base-holds-merges-until-it-is-green.md) a red main holds every other merge.
Its section "Follow-up work" has the measurements: about 65 s more per close is the accepted price.

## Goals / Non-goals

**Goals**
- A close that changes code merges only when all three suites are green on the commit that merges.
- One flaky test does not make the gate red, and the record shows its rerun.
- A red close names the failures of every suite.

**Non-goals**
- Changing the loop gate, `remote` or `perf`.
- Parallel gates in a run on the coordinator.

## Decision

Two optional gate keys. `parallel: <group>`: neighboring gates with the same group run at the same
time **inside the one worker job** of the gate run. `rerun_failing: true`: a red pytest gate reruns
its failing ids once, and is green when they pass. This repository's close tier uses both.

One worker job, not one per suite: the job is already bound to the merging commit (SPEC-0600), is one
unit for cancel, timeout, lease, restart and Slurm requeue, and its frames already carry a result per
gate. None of that changes, and a group cannot deadlock on partly granted resources.

This changes one decision of [SPEC-0378](./0378-affected-only-close-gate.md) (this repository's close
runs only affected tests). Its selector, still used by the loop gate, stands, so it is not superseded.

## Design

- **Groups** (`agentic/gate_groups.py`). `steps(gates)` splits a gate list into its groups and single
  gates. `run()` runs one group in threads: each member takes its own request (cpus, memory) out of
  the job's allocation, in config order, and waits while it does not fit. A request larger than the
  allocation is cut to it, so the first in line always starts. Results are sent in config order. An
  error in one member ends the others.
- **Request.** `gate_resources.job_request` sums cpus, memory and licenses in a group and takes the
  largest step. When the worker has no room, the one job waits in Slurm. When the node is
  smaller than the group, Slurm's request is clamped (as before) and members take turns.
- **Sizing.** In a job with a group, `NW_GATE_CPUS` / `NW_GATE_MEM_MB` are the member's own request, and for
  a gate outside the group the largest single request. Other jobs keep the allocation. Members' usage
  is measured with `wait4`, because the job's cgroup would count the neighbors.
- **Coordinator runs** (no worker, or a fallback) run every gate one after another, sized for the
  largest one, as before.
- **Validation.** Members of a group must be neighbors in each tier they run in, and must not
  declare `writes` (a neighbor would see the tree change). `rerun_failing` needs `results: {format: pytest}`,
  excludes `retries`, and is refused with `-x`, `--exitfirst` or `--maxfail` in the command: only a
  run that did not stop early proves that the other tests passed.
- **`rerun_failing`** (`gates._run_ladder`). Only for exit code 1 with a complete list of at most 50
  failing ids. The rerun is attempt 1, kind `targeted`, with its own log; the ids that passed are the
  gate's `flaky` ids. These are SPEC-0289's fields, so the TUI and `nw campaign show` show them. A close
  now also writes them to the cross-campaign flaky record (SPEC-0293), as the loop gate does. SPEC-0289's own ladder needs a full green rerun, because `-x` hides later tests.
- **Stopping.** `terminate_all` ends the live gates at the same time, so three suites take no longer to
  stop than one.
- **Cadence.** After a merge, a cadence job whose exact command was green in the close gate at the
  merged commit counts as run there (`cadence.record_green`), unless an open red episode waits on it
  (then `redmain.record_merge` decides, SPEC-0686). A red-base fix no longer gets its job's gate
  appended when the close list already has that command.
- **`.nw/project.yaml`.** `docs-tests`, `pytest`, `pytest-tui` and `pytest-integration` form the group
  `suites`, 63 cpus and 33G together: 20 cpus and 10G per suite, the cpus of the
  timed run, so that a close fits beside two loop gates of 24 on the 112 cpu worker. The suites use the commands of the cadence jobs `fast-full`,
  `tui` and `integration` through YAML anchors, so they cannot drift apart, and share one `paths` list.
  `docs-tests` joins because it would otherwise add its time in front.
- **No `reuse_from` here.** The loop round it would reuse is an affected selection, which is what missed
  the breaks, and skipping one of three parallel suites saves no time. The key itself is unchanged and
  is decided per gate.

- **Landing in two steps.** The code first, then this repository's `.nw/project.yaml` once the runner and
  the worker run it. An older runner refuses the new keys, and an older worker would send closes to the
  coordinator.

## Alternatives considered

- **One worker job per suite** — three bindings, leases and adoptions to keep consistent, and one suite
  could hold its cpus while another waits.
- **One gate whose shell command starts three pytest processes** — no code, but one mixed log and no
  result, retry or timeout per suite.
- **Keep `retries: 2`** — a flake would cost a full rerun of its suite, about 4 minutes.

## Acceptance criteria

- [x] Neighboring gates of one group overlap in time in one worker job; a run without groups, and every
      coordinator run, executes one gate at a time.
- [x] All members finish when one fails, and the run's record lists the failures of each.
- [x] Members that do not fit in the allocation take turns; a cancel ends all of them.
- [x] A test that fails once and passes its rerun leaves the gate green with the rerun and the id on
      record; a failing rerun, or an incomplete list, leaves it red without a full rerun.
- [x] A docs-only change runs none of the three suites; a reused gate leaves the rest of its group running.
- [x] A merge resets the cadence of the jobs its close gate ran green at that commit, and no other.
- [x] This repository's close list, run by the worker code on the worker, is green, with its time below.
- [x] (post-merge) A code-changing close on the live queue runs `pytest`, `pytest-tui` and
      `pytest-integration` in one job. Check: the `gate` event of such a campaign lists the three, and its
      `duration_s` is near the longest of them.

## Test plan

- `tests/test_gate_groups.py`: steps, scheduling, request, validation, the rerun, reuse and paths.
- `tests/test_gate_groups_worker.py`: the worker job (overlap, failures, turns, cancel), a coordinator
  run, the fix job's gate.
- `tests/test_agentic_close.py`: the cadence after a merge, a flaky test at a close.
- `tests/test_agentic_dogfood_config.py`, `tests/test_gate_resources.py`: this repository's config.
- **Regression guard:** the fast, `tui` and `integration` tiers on the worker, at the final commit.
- **Manual verification:** the close list of this worktree run on the worker by this branch's worker
  code, with its wall time.

### Test record (2026-12-26, commit 41c0a3f1)

- Fast tier (GATEJOB-5196): 11005 passed, 174 s. `tui` (GATEJOB-5197): 701 passed, 117 s. `integration`
  (GATEJOB-5198): 2018 passed, 208 s. The three ran side by side.
- The close list, run by this branch's worker code inside a 64 cpu job (GATEJOB-5194), green in **207 s**:
  `spec-lint` 2 s, then together `docs-tests` 14 s, `pytest` 144 s, `pytest-tui` 109 s and
  `pytest-integration` 205 s. Peak memory of the whole job 17.4 GB. The suites had 20 cpus each, not 24,
  because ad-hoc jobs are capped at 64. Closes took 184 s at the median before, so a close gets about
  25 s longer, less than the 65 s estimated.
- Two earlier runs of the list took 181 s (GATEJOB-5187) and 244 s (GATEJOB-5189, on a full worker).
  Both were red for a real failure in `tests/test_guard_registry.py`, reproduced by the one rerun.
- `remote` tier (GATEJOB-5193): 9 failed, 561 passed. The same 9 fail on main without this change
  (GATEJOB-5195).

### Live check (2026-12-27)

The first code-changing close with this configuration, MERGE-20261227-1481, ran `docs-tests`, `pytest`,
`pytest-tui` and `pytest-integration` in one worker job. Its `gate` event took 199.5 s, and its longest gate
197.1 s. `pytest` was red: one test had a stale expectation, was rerun alone, and failed again. The other two
suites ran to the end.

### Known limits

- `tests/test_history_fixture.py` has a budget of 20 s of test time and took 26 s on the full worker
  (GATEJOB-5189). At a close the rerun, which runs it alone, decides.
- A cadence run already in flight for an older commit can still end red after a close proved the tip
  green. It is then confirmed at the tip first (SPEC-0708).
- A close that falls back to the coordinator runs the suites one after another there, which is slow.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
