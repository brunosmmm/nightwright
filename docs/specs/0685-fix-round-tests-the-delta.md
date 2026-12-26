---
id: SPEC-0685
title: "A fix round tests only what changed since the last green round"
short_title: "Fix rounds test the delta"
status: accepted
owner: user
created: 2026-12-26
kind: feature
source_idea: IDEA-1687
parent: none
tags: [agentic, gates]
---

## Context

`pytest-affected` selects from the whole branch on every round. For IDEA-1673 / SPEC-0677 that was 364
of 433 test files each time, although its last fix changed two test files and its spec, which select 8
plus the tree guards. Seven rounds repeated almost the same tests.

## Decision

After a green loop round, the next loop round of the same campaign selects from the changes since the
head that round passed. The close gate is unchanged: it tests everything the whole branch affects, on
the rebased tree.

## Design

- The queue passes `NW_GREEN_BASE=<sha>` to `when: loop` gates, locally and on a worker (add it to the
  worker's `ENV_ALLOWLIST` and make the commit reachable there). It is the gated head of the latest
  loop round in which every required gate passed.
- `tools/affected_tests.py` uses it as the base of the diff when it is set, is an ancestor of HEAD and
  no `--base` was given. Otherwise it behaves as today and prints why.
- It is not passed when: no loop round has passed yet; the last round was red; the round follows a red
  close gate; the branch was rebased or main was merged into it since; the campaign has `full_suite`;
  or a gate definition changed since that round. Those rounds select from the whole branch.
- The smoke files and the tree guards always run.
- **Close reuse (SPEC-0359).** `reuse_from: pytest-affected` lets a green loop round stand for the
  close gate. A delta round alone must never do that. It may stand only as the end of an unbroken
  chain of green rounds that starts with a whole-branch round; if the chain cannot be proven from
  the ledger, the close gate runs. A change can break a test through code from an earlier delta, and
  the selector covers this because it follows importers of every changed file, not only changed tests.
- The gate event records `selection: branch|delta` and the base sha.

## Acceptance criteria

- [ ] A round after a green round selects from that round's head, locally and on a worker.
- [ ] Each case listed above selects from the whole branch.
- [ ] A delta round never stands for the close gate without a proven chain to a whole-branch round.
- [ ] The gate event says which selection ran and from which base.

## Test plan

- Unit tests in `tests/test_affected_tests.py` for the new base: used, absent, not an ancestor,
  overridden by `--base`.
- Queue tests, one per case in the list, plus reuse with a proven and with a broken chain.
- **Manual verification:** a real gate on the worker with the variable set to `ef21d26f~1` at
  `ef21d26f`; record the file count and time.

## Definition of done

- [ ] Acceptance criteria met and the test plan executed.
- [ ] `docs/LEDGER.md` regenerated and `python3 tools/spec_lint.py` passes.
