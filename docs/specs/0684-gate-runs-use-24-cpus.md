---
id: SPEC-0684
title: "Gate test runs use 24 cpus"
short_title: "Gates on 24 cpus"
status: done
owner: user
created: 2026-12-26
kind: feature
source_idea: IDEA-1686
parent: none
tags: [agentic, gates]
---

## Context

IDEA-1673 took 1 h 41 min on 2026-12-26, 45 min of it in the fix rounds' gates. The loop gate asked
for 3 cpus and the close gate for 5 (SPEC-0504's low-load estimate) while the worker has 112 and was
about 3% busy.

## Decision

Both affected-test gates of this repository ask for 24 cpus and 16G. Four campaigns run at once, so
the most they ask for together is 96. The commands already size xdist from `NW_GATE_CPUS` (SPEC-0509).
`docs-tests` and the cadence tiers keep their requests.

Measured on the worker on 2026-12-26: about 400 s with the 3 cpu request; the same selection 266 s
on 16 cpus and 208 s on 32 with both jobs running side by side; the whole fast suite, 10036 tests,
112 s of pytest time on 32 cpus.

## Acceptance criteria

- [x] The loop and close test gates request 24 cpus and 16G.
- [x] A gate run with that request passes on the worker, faster than the 3 cpu runs.

## Test plan

- `tests/test_agentic_dogfood_config.py` and `tests/test_agentic_project.py` pass.
- **Manual verification:** run the loop gate on the worker with 24 cpus and record its time here.

## As shipped

GATEJOB-5091, 24 cpus and 16G on the worker, 2026-12-26: 4687 passed, 3 skipped, 25 warnings in 110.49s (0:01:50); 144.8s for the whole job. The selection was this
branch's own, so it is smaller than IDEA-1673's; the 16 and 32 cpu figures above are the like for like
comparison. `tests/test_gate_resources.py` now expects the new request.

Corrected the same day: the memory request is 12G, not 16G. The worker has 62G, so four gates at 16G
did not fit and the fourth would wait. Measured use at 24 cpus is about 4G.

`integration`, the job every merge waits for when it is red, took 10 minutes with 4 processes inside a
close job that already held 24 cpus. It now uses that allocation. Measured on 32 cpus (GATEJOB-5101,
1875 passed): 7 min 42 s and 9.6G, so a few long tests set its length, not the cpu count. A cadence job
may declare `resources` like a gate, and `fast-full`, `integration` and `tui` ask for the gates' 24
cpus and 12G. At the default 3 cpus and 3G the scheduled `integration` run took 22 minutes and two
`test_history_perf.py` workers crashed at 2.75G (red episode 34, 2026-12-26).

## Definition of done

- [x] Acceptance criteria met and the test plan executed.
- [x] `docs/LEDGER.md` regenerated and `python3 tools/spec_lint.py` passes.
