---
id: SPEC-0685
title: "A fix round tests only what changed since the last green round"
short_title: "Fix rounds test the delta"
status: done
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

### As built

- `src/nightwright/agentic/gate_selection.py` holds the decision. `gates.run_all` calls `offer` only for
  the loop tier, puts the base on its own copy of the campaign state (never saved), and records the
  result. `gates.run_gate` drops an inherited `NW_GREEN_BASE`, so a close, sentinel or cadence gate
  cannot be narrowed by a variable in the runner's environment.
- **When a base is offered.** `last_green_loop` is set (a red round clears it) and is still the
  `last_gate` (a close gate, or the synthetic result of a failed spec check, replaces that); the gate
  definitions hash the same; that round ran with no uncommitted or untracked file, since otherwise its
  head is not what it tested; its head is an ancestor of HEAD with no merge commit since and the same
  merge-base with the base branch; and neither `tools/affected_tests.py` nor another `tools/*.py` a
  loop gate runs changed since. A git error, or anything else unexpected, offers none.
- The variable reaches every gate of the loop run, `when: always` ones too. Those run again at the close
  without it.
- **On the event:** `selection`, `selection_base`, and `selection_detail` with `base` (what was
  offered), `why` (why the whole branch was used), `gates_sha` and `clean`. `selection` comes from the
  selector's own report, not from the offer. With an offer and no report it is left out, because
  nobody can say what ran.
- **Older builds.** A worker refuses a header with an env key it does not know, so `nw worker info`
  now lists the feature `green_base` and the key is sent only to a worker whose cached info has it;
  after a worker update, `nw workers check` refreshes that. An older `tools/affected_tests.py` in a
  worktree ignores the variable. Both cases select from the whole branch and the event says so. The
  bundle needs no change: the base is an ancestor of the commit under test.
- An adopted remote job keeps the offer stored in its job record.
- **Proving a chain (rule R2).** When the last green round's report says `delta`, the close walks the
  ledger's `gate` events back from that round. Each round must be green, clean, have the same
  `gates_sha`, and hold a green source result whose report names the round's head. A delta round's base
  must be the head of the gate event directly before it, so a red round, a close run or a missing event
  in between breaks the chain. The walk must end at a `branch` round, and the last head must descend
  from the first without merges. Otherwise reuse declines with R2 and the close gate runs.
- **R5 and R7 over a chain.** R5 compares the branch's selection with the union of the tests the chain
  ran: a test that later deltas did not select was not affected since, and a test no round ran declines.
  R7 takes the age of the oldest round, so a delta round does not make old results look new.
  `gate.reused` lists the rounds as `chain`.

## Acceptance criteria

- [x] A round after a green round selects from that round's head, locally and on a worker.
- [x] Each case listed above selects from the whole branch.
- [x] A delta round never stands for the close gate without a proven chain to a whole-branch round.
- [x] The gate event says which selection ran and from which base.

## Test plan

- Unit tests in `tests/test_affected_tests.py` for the new base: used, absent, not an ancestor,
  overridden by `--base`.
- Queue tests, one per case in the list, plus reuse with a proven and with a broken chain.
- **Manual verification:** a real gate on the worker with the variable set to `ef21d26f~1` at
  `ef21d26f`; record the file count and time.

### Test record

- `tests/test_gate_selection.py` (the listed cases, the other tiers, the chain, the worker key),
  `tests/test_affected_tests.py` (the base), `tests/test_agentic_close_reuse.py` (reuse with a proven
  and with a broken chain) and `tests/test_remote_gates.py` (a loopback worker that knows the key, and
  an older one).
- GATEJOB-5093: the affected fast tier and the guards passed on the worker in 162 s, whole-branch
  selection (the worker's build does not know the key yet).
- Live on the worker, 2026-12-26: eight campaigns recorded green rounds with `selection: delta`
  (IDEA-1693, 1694, 1695, 1696, 1697, 1699, 1703, 1711). Seven took 65 to 92 s including spec-lint; the one
  of IDEA-1697 took 159 s. These replace the planned check at `ef21d26f`, whose file count was not taken.
- Locally at `6816372d`: with `NW_GREEN_BASE` one commit back the selector took 43 of 455 test files plus
  14 guards and reported `delta`; from a base 12 commits back it took 409 and reported `branch`.

## Definition of done

- [x] Acceptance criteria met and the test plan executed.
- [x] `docs/LEDGER.md` regenerated and `python3 tools/spec_lint.py` passes.
