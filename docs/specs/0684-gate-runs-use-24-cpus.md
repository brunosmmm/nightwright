---
id: SPEC-0684
title: "Gate test runs use 24 cpus"
short_title: "Gates on 24 cpus"
status: in-progress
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

- [ ] The loop and close test gates request 24 cpus and 16G.
- [ ] A gate run with that request passes on the worker, faster than the 3 cpu runs.

## Test plan

- `tests/test_agentic_dogfood_config.py` and `tests/test_agentic_project.py` pass.
- **Manual verification:** run the loop gate on the worker with 24 cpus and record its time here.

## Definition of done

- [ ] Acceptance criteria met and the test plan executed.
- [ ] `docs/LEDGER.md` regenerated and `python3 tools/spec_lint.py` passes.
