---
id: SPEC-0784
title: Stable key for a failed gate that names no tests
short_title: "Key for failed gates without test names"
status: accepted
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
source_idea: IDEA-1886
parent: none
tags: [agentic, queue, scheduling]
depends_on: [SPEC-0778]
---

## Context

[SPEC-0778](./0778-parks-with-one-cause-are-treated-as-different.md) gives parks that fail the same
gate on the same tests one key, so one question reaches the human and one answer covers them. The
test names come from the gate's parsed results (`summary.failing`, SPEC-0284). A gate without
`results:` in `.nw/project.yaml` has none, and neither has a gate killed by its timeout. Such a
park still gets the text hash of the park detail, which the triager words differently each time.

BOARDWRIGHT's `test` gate (`npm test`, vitest) has no `results:`. On 2026-12-26 the logs of
BOARDWRIGHT-0007, 0008 and 0019 each held the same line,
`FAIL  tests/pcb.test.ts > the pinned pcb has the flags and output shapes we use` (with color
codes), and the three parks got three keys. BOARDWRIGHT-0018 printed that line and a second failing
test. On 2026-12-27 the `test` gate of 0007 and of 0008 was killed by its timeout, with no failure
line in either log.

## Goals / Non-goals

**Goals**
- A failed gate without parsed test names gives a stable key when its log names what failed.
- Parks after a timeout of the same gates that name the same failures, or none, give a stable key.
- Projects need no configuration for either.

**Non-goals**
- Links the conductor records between parks and answers: part of the split of SPEC-0778.
- The wording of the steward question: part of the split of SPEC-0778.
- A new `results:` format, or any change to what a gate passes, retries or reruns.
- Parks that follow no gate run (`rebase_conflict`, a human decision): they keep the text hash.

## Decision

A gate run records, for each failed gate that names no tests, the **failure lines** of its log: the
lines of a closed list of forms that name a failed test, test file or compile error. The gate key
of SPEC-0778 uses them where it has no test names, and counts a timeout as a failure of its own.
A failed gate with no test names, no failure lines and no timeout still gives no gate key.

This replaces the sentence of SPEC-0778 §1 that a timeout, or a gate that names no tests, gives no
gate key. The rest of SPEC-0778 stands.

## Design

### 1. Failure lines

`agentic/gate_results.py` gains `failure_lines(log_path, root) -> list[str]`. It reads the whole
log line by line, removes ANSI escape sequences and surrounding whitespace, and takes a name from
a line only if the line has one of these forms:

| Form | Example | Name |
|---|---|---|
| `FAIL`, `FAILED` or `ERROR`, whitespace, then a first token that contains `/` or `::` or ends in a dot and 1 to 4 letters | vitest, jest, pytest, go package | the rest of the line |
| `FAIL:` or `--- FAIL:` and a name | unittest, go test | the rest of the line |
| `ERROR: <test> (<dotted.path>)` | unittest | the rest of the line |
| `test <name> ... FAILED` | cargo | `<name>` |
| `● <suite> › <test>` | jest | the rest of the line |
| `<file>(L,C): error TSn: <msg>` or `<file>:L:C - error TSn: <msg>` | tsc | `<file> error TSn: <msg>` |

From a name:

- a ` - <message>` suffix is cut when it follows the first token directly, or when the first token
  contains `::` (pytest's short summary);
- a trailing duration is cut (`0.12s`, `(5 ms)`, `(0.00s)`);
- the worktree root `root` followed by `/`, as given and resolved, is removed;
- runs of whitespace become one space, and the name is cut at 300 characters.

Other numbers stay, so `test_a1` and `test_a2` differ. The result is the sorted distinct names,
the first 50. An unreadable log gives an empty list. A line such as
`FAILED (failures=2)`, `Error: script failed` or `npm error code 1` has none of the forms.

### 2. Recording

`GateResult` (`agentic/gates.py`) gains `failure_lines: tuple = ()`. `run_gate` fills it for a
result that is not ok, not interrupted and has no non-empty `summary.failing`, a timed-out one
included. `as_payload` leaves the key out when it is empty, as it does for `attempts`. A remote
gate's lines are taken on the worker, against the worker's checkout, and travel with its result
(`remote_gates` builds `GateResult` from all its fields). A result from a worker that does not yet
send the field has none. Nothing reads the log after the run, so a key does not change when a log
is removed.

With retries (`_run_ladder`), the final result takes `failure_lines` from the verdict attempt, as it
does `summary`. A result that ends ok or interrupted has none, also when the ladder replaces attempt
0's result (a retry that passes, or a stop before or during a retry).

### 3. The gate key

`steward_questions._gate_key` still takes the newest gate run before the park, and every required
result that is not ok must contribute at least one `(gate name, item)` pair, else there is no gate
key. The items of one result are:

| Result | Items |
|---|---|
| `infra`, `infra_error` or interrupted | none: no gate key |
| timed out | `<timeout>`, plus its test names, else its failure lines |
| with `summary.failing` | the test names (as today) |
| else | its `failure_lines`; none means no gate key |

The hash is unchanged, `gate-<12 hex>` of the park reason and the sorted pairs, so a key built from
test names alone is the same as before this spec. The order of precedence (`--cause`, gate key,
text hash) is unchanged.

A timeout key with no names says only "these gates did not finish, for this park reason". Two parks
can share it although one branch hangs and another is slow. This is accepted: they are listed
together in one question, and SPEC-0778 §2 never applies an answer to a park newer than the answer.
Timed-out runs that name different failures get different keys, also when one of them only got
further than the other before it was killed.

## Alternatives considered

- **Require `results:` (junit) in each project.** It still works and gives the best names, but an
  unconfigured gate would keep splitting one fault into several questions.
- **Hash the normalized log tail.** Lost: the tail holds passing tests, counts and their order,
  which differ between two runs of one fault.
- **Key on the gate name when nothing is named.** Lost: every red `test` gate of a project would be
  one cause (as in SPEC-0778). A timeout is narrower, so it gets a key.
- **Read the log when the key is computed.** Lost: the tick would read logs again and again, and a
  removed log would change the key.
- **Put the lines in `summary.failing`.** Lost: targeted reruns (SPEC-0289) read that list as test
  ids.

## Acceptance criteria

- [ ] `failure_lines` returns a name for each form of §1, also with ANSI color codes, and returns
      nothing for passing-test lines, count lines and generic `Error:` or `npm error` lines.
- [ ] Two logs that differ only in worktree path, durations, color codes, line order or line and
      column of a tsc error give the same list; a different failing test gives a different list.
- [ ] `run_gate` records `failure_lines` on a failed gate without test names, also a timed-out one,
      and the `gate` payload has no such key for a passing gate or one with `summary.failing`. With
      retries, a gate that passes on a retry has no `failure_lines`, one that fails again has those
      of the verdict attempt, and an interrupted result has none.
- [ ] A remote result's `failure_lines` reach the coordinator's `GateResult`, and a result without
      the field is accepted.
- [ ] The vitest lines of BOARDWRIGHT-0007, 0008 and 0019 give three parks with differently worded
      details one gate key, one record, and no record after an answer about one of them; 0018's two
      failing tests give another key.
- [ ] Two parks with the same reason after a timeout of the same gate, whose logs name the same
      failures or none, share a key although their details differ; different named failures,
      another gate or another reason do not.
- [ ] A required failed result with no test names, no failure lines and no timeout, or with `infra`
      or `infra_error`, gives no gate key.
- [ ] A gate key built from test names alone equals the key SPEC-0778 built from the same input.

## Test plan

- **Automated tests:** extend existing modules, each keeping its one module-level speed-tier
  marker; no new module.
  - `tests/test_agentic_gate_results.py`: one case per form of §1 and per non-matching line, and
    the invariance cases, with log excerpts in `tmp_path`.
  - `tests/test_agentic_gates.py`: `run_gate` on a command that prints a failure line and exits 1,
    one that exits 0, one with `results:` that names the test, and one that times out; the
    `as_payload` output of each. With `retries` and no `results:`: a command that passes on the
    retry has no `failure_lines`, one that fails again with another line has the retry's line, and
    a stop that cuts the ladder leaves none.
  - `tests/test_remote_gates.py`: rebuilding a result with and without `failure_lines`.
  - `tests/test_steward_questions.py`: synthetic `gate` events for the BOARDWRIGHT replay, the
    timeout cases (also two timed-out runs that name different failures and get different keys),
    the no-key cases and one pinned literal key for a names-only run. The SPEC-0778
    assertions that a timeout gives no shared key are updated to §3.
- `python3 tools/test_tiers.py --check` exits 0; `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** none needed; every behavior is observable in the tests.
- **Regression guard:** the other tests of the four modules pass unchanged, and the project's gates
  pass.

## Rollout / migration

No data moves. Gate events recorded before this spec have no `failure_lines`, so their parks keep
the text hash, except after a timeout, which the old events already record. Open records keep their
stored `cause_key`; parks join them by membership (SPEC-0778 §3). Workers give failure lines once
`nw workers update` has upgraded them.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
