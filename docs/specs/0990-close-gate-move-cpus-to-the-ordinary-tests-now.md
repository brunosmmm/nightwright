---
id: SPEC-0990
title: "Close gate: keep the cpu split, more workers do not shorten the fast tier"
short_title: "Close gate cpu split stays"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2401
parent: none
kind: feature
---

## Context

The close gate runs its test suites side by side, so it takes as long as the slowest one. IDEA-2401
proposes to move cpus from `pytest-tui` (12) and `pytest-integration` (20) to `pytest`, the fast
tier (16), with the total unchanged, and to measure before changing `.nw/project.yaml`. It expects,
by simple scaling, 280 to 330 s for the fast tier on 20 cpus and about 280 s for tui on 8.

```nw-picture
part: Tests
picture: none
```

### Measured on 2026-12-29 (morais-server)

All runs below used commit `45efedb2`. Each was its own worker job, not the close gate's shared
job. Load from other queue jobs on the box was not controlled.

**Fast tier, 18,871 passing tests:**

| Round (runs started together) | Workers / job cpus / memory | pytest time | CPU-seconds | Peak memory | Job |
|---|---|---|---|---|---|
| 1 | 15 / 16 / 8G | 385 s, 1 test failed | 3,386 | 7,457 MB | GATEJOB-5832 |
| 1 | 19 / 16 / 8G | none: killed at the memory limit | 3,040 before the kill | 8,192 MB, the limit | GATEJOB-5831 |
| 2 | 15 / 16 / 12G | 461 s | 3,455 | 7,584 MB | GATEJOB-5838 |
| 2 | 19 / 20 / 12G | 457 s | 3,776 | 9,020 MB | GATEJOB-5839 |
| 3 | 15 / 16 / 12G | 363 s | 3,105 | 7,621 MB | GATEJOB-5843 |
| 3 | 19 / 20 / 12G | 428 s | 3,092 | 9,186 MB | GATEJOB-5842 |
| 3 | 23 / 24 / 12G | 428 s | 3,749 | 10,754 MB | GATEJOB-5841 |

**Tui tier, 714 tests, beside round 1:** 11 workers took 150 s (GATEJOB-5833) and 7 workers 225 s
(GATEJOB-5834), both green.

**Close gate records of the same day** (all suites side by side), median of green full runs: fast
tier 329 s (75 runs, from 245 to 462 s), tui 180 s, integration 292 s, remote 276 s.

### What the numbers say

- In no pair did more workers shorten the fast tier by more than 4 s (1%). In round 3 the runs with
  more workers were 65 s slower.
- The same 15-worker run took 363 to 461 s, so single runs vary by more than the gain the idea
  expects. A gain of about a minute from 4 more workers does not show in any of them.
- From 19 workers the fast tier needs more than 8G. At 15 workers it peaked at 7.5 to 7.6 GB.
- Tui would fit on 8 cpus, but the cpus it frees have no suite that is shown to use them.

Why the fast tier stops getting faster was not measured.

## Goals / Non-goals

**Goals**
- Decide from measurements whether to move cpus to the fast tier.
- Leave the result next to the setting, so the move is not tried again without a new measurement.

**Non-goals**
- Finding out why the fast tier does not get faster with more workers, or making its tests cheaper.
- Changing any gate, cadence job or `agent_tests` setting, including the fast tier's memory.
- Changing how any suite's tests are scheduled.

## Decision

The cpu split stays: `pytest` 16 cpus and 8G, `pytest-tui` 12 and 6G, `pytest-integration` 20 and
10G, `pytest-remote` 12 and 6G. No cpus move to the fast tier. `.nw/project.yaml` only gets a
comment with the measurement.

## Design

- **`.nw/project.yaml`:** in the `pytest` close gate, add comment lines directly above its
  `resources: {cpus: 16, mem: 8G}` line. The existing `# SPEC-0773` comment on that line stays.

  ```yaml
      # SPEC-0990: more workers did not shorten this suite. Measured 2026-12-29, runs started
      # together: 15 / 19 / 23 workers took 363 / 428 / 428 s, and 15 / 19 took 461 / 457 s.
      # 19 workers did not fit 8G. Measure again before moving cpus here.
  ```

No code, test or setting changes.

## Alternatives considered

- **Fast tier on 20 cpus and 10G, tui on 8 and 4G (the idea's example)** — 19 workers took 457 s
  against 461 s, and 428 s against 363 s. It would cost about 1.5 GB more memory in the fast tier.
- **Fast tier on 24 cpus, tui on 8, integration on 16 (the largest move the idea allows)** — 23
  workers took 428 s against 363 s for 15.
- **Only shrink tui to 8 cpus** — frees cpus that nothing is shown to use and makes tui slower by
  about 75 s in the measured pair.
- **`--maxschedchunk=1` for the fast tier** — already measured slower in the idea (575 s against
  515 s, GATEJOB-5817 and GATEJOB-5818).

## Acceptance criteria

- [x] `.nw/project.yaml` has the comment from *Design* directly above the `resources` line of the
      `pytest` close gate.
- [x] No setting in `.nw/project.yaml` changes: the diff of that file adds comment lines only.
- [x] The four suites keep the cpus and memory stated in *Decision*, and the close group's job
      request stays 63 cpus and 33G.

## Test plan

- **Automated tests:** no new test. These existing tests pass unchanged:
  - `tests/test_gate_resources.py::test_the_dogfood_config_declares_resources`: each gate's cpus
    and memory and the group's sum of 63 cpus and 33G.
  - `tests/test_agentic_dogfood_config.py`: the committed file loads and its gates, cadence jobs
    and `agent_tests` block are as before.
- **Manual verification:** `git diff .nw/project.yaml` shows added lines only, each starting with
  `#` after its indentation, directly above the `pytest` gate's `resources` line.
- **Regression guard:** the two test files above; the project's gates pass.
- **Measurement:** done while writing this spec (see *Context*). The implementer does not repeat
  it.

### Test record (2026-12-29)

- `uv run pytest -q tests/test_gate_resources.py tests/test_agentic_dogfood_config.py`: 39 passed.
- Manual: `git diff .nw/project.yaml` shows three added lines, each a comment, directly above the
  `pytest` close gate's `resources` line. The file parses to the same data as at the merge base.
- AC1: checked by reading that diff; the plan adds no test for a comment.
- AC2: the same diff and parse comparison;
  `tests/test_agentic_dogfood_config.py` also passes unchanged.
- AC3: `tests/test_gate_resources.py::test_the_dogfood_config_declares_resources` (the four
  suites' cpus and memory, and the group's 63 cpus and 33G).
- The affected tests and the other suites were left to the queue's gates.

## Rollout / migration

None. A comment has no effect on a running queue.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions: the project's gates pass.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status and date).
