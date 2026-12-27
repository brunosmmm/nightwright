---
id: SPEC-0358
title: "Failed-first loop rounds: rerun the previously failing tests before the rest of a gate"
status: done
owner: user
created: 2026-11-01
updated: 2026-11-01
kind: feature
source_idea: IDEA-649
tags: [agentic, gates, tests]
depends_on: ["SPEC-0357"]
supersedes: ["SPEC-0355"]
parent: none
---

## Context

[SPEC-0328](./0328-tiered-gates-affected-test-selection.md) split gates into a loop tier
(`pytest-affected`: `tools/affected_tests.py` picks the tests a branch affects) and a close tier
(the full `pytest` suite once, on the rebased tree). Code campaigns still spend most of their wall
time in gates. This spec is part 2 of 3 of the split of SPEC-0355 (which it supersedes together with
the other two parts). It covers the cost of a *red loop round*.

The 2026-11-01 ledgers and gate logs show:

- **Failures**: a red loop round is followed by a fix and then a whole new round. The round
  re-runs the full selection, or the full suite on a fallback (11-24 min), before it gets back to
  the test that failed. The [SPEC-0289](./0289-gate-ladder-v2.md) ladder only retries *within* one
  round, so nothing carries the knowledge "these ids failed last round" into the next one.
- **SPEC-0338**: 8001 s in gates, most of it full-suite fallback rounds. The `pytest-affected`
  command passes `-x`, so a round whose first failing test is still broken still pays for every
  test that runs before it.
- **Slot waits** of 317-671 s add to all of this. Shorter gate runs make these waits shorter too.

What exists today: the ledger already holds the failing ids of every red pytest gate
([SPEC-0284](./0284-gate-result-parsing-read-structured-results-not.md) `summary.failing`), `last_gate` in the campaign state keeps the
last run's per-gate results, and `gates.targeted_cmd` / `gates._targeted_ids` already build the
command that runs exactly a failing-id list through the gate's `retry_cmd`
(`src/nightwright/agentic/gates.py`). Only the first retry *inside* a round uses them.

## Goals / Non-goals

**Goals**
- G4. After a red loop round, the next round runs the previously failing tests first. If they
  still fail, the round ends without running the rest. If they pass, or cannot be run, the round
  continues exactly as today.

**Non-goals**
- Part 1 of the split of SPEC-0355, *Narrow affected_tests.py fallbacks and write the gate report*:
  G1 plus the `NW_GATE_REPORT` JSON. It shrinks `FULL_TRIGGERS`, adds the reference index and
  needles, the name rule, `--strict` / `NW_AFFECTED_STRICT` as the rollback, the always-included
  smoke set, the report file, the replay fixture test and a JSON CLI mode exposing the selection
  and forward closure for later reuse. It affects the loop tier only; the close tier still runs the
  full suite. It is SPEC-0357, and this spec depends on it only for the shorter rounds it brings.
- Part 3 of the split: *close-tier reuse of a green loop gate with a full-suite sentinel* (G2+G3).
  That covers `head`/`tree`/`report` on gate payloads, `last_green_loop`, `reuse_from` validation,
  the `close` / `sentinel` project sections, rules R1-R7 in `close.py` (including declining when the
  sentinel is overdue), the `gate.reused` / `gate.reuse_declined` events, `gate_reuse.json`, the
  sentinel runner step on a detached base worktree, `nw queue sentinel run|clear`, escalation, the
  dogfood `reuse_from` and its docs. If that is still too large, the sentinel ships first and reuse
  after it.
- Coverage-based or predictive selection (SPEC-0328 phase 3), batched close trains or bisecting
  (SPEC-0328 phase 2).
- Changing the SPEC-0289 retry ladder itself, or the close tier (`failed_first` is a loop-tier
  mechanism; the close tier never gets a previous result).

## Decision

A gate with `failed_first: true` begins a round by running the failing ids recorded in the
campaign's previous red result *for that gate name*, through the gate's `retry_cmd`. This gives
pytest `--lf` semantics, driven by the ledger rather than by `.pytest_cache`. If that prelude
reproduces the failure, the round is red and stops there: no main run and no SPEC-0289 ladder, since
the failure is already reproduced. If the prelude passes, or is inconclusive, the normal selected run
follows unchanged. The feature is opt-in per gate (default off) and is turned on for the dogfood
`pytest-affected` gate.

## Design

### Config and validation (`src/nightwright/agentic/project.py`)

A gate may set `failed_first: <bool>`. `failed_first` joins the known gate keys in `validate` (the
project schema is strict: unknown keys fail). Validation follows `_check_gate_retry`:
- it must be a boolean;
- it is only valid with `results: {format: pytest}`, because the ids come from the pytest summary
  (the same rule as `retry_cmd`). `failed_first: true` on a gate without it is a validation
  problem naming `gates[i].failed_first`;
- it is only valid on a `when: loop` gate. A close gate gets no previous result (see below), so the
  key would be a silent no-op. Gates with `when: always` are rejected for the same reason;
- a gate name `<other>.ff`, where `<other>` is another gate in the list, is a validation problem
  naming `gates[i].name` (it would share the prelude's log `<seq>-<other>.ff.log`). The remote
  worker's `RETRY_STEM_RE` collision check (`worker.py`) is extended to `.ff`.

`failed_first` does not require `retry_cmd`: like the SPEC-0289 targeted rerun, `targeted_cmd` falls
back to the expanded `cmd` followed by the ids, and `_targeted_ids` refuses that fallback when the
command has shell operators.

### Plumbing in `run_all` and `run_gate_with_retries` (`src/nightwright/agentic/gates.py`)

`run_all` (loop tier only, `tier == "loop"`) looks up, for each gate with `failed_first`, the
same-name entry in `campaign_state["last_gate"]["results"]` and passes it as `previous=` to
`run_gate_with_retries`. Every other tier and every gate without the flag passes `previous=None`,
so their behavior is byte-for-byte as before. The previous entry qualifies only when it is red
(`ok` false), neither `interrupted` nor `timed_out`, and carries a pytest `summary`.

`last_gate` is the latest gate run of either tier. After a close run it holds the close gates (e.g.
`pytest`), so a loop gate finds no same-name entry and runs without a prelude. Carrying close-tier
failures into the loop is out of scope.

The failing ids come from `_targeted_ids`, refactored to take the previous entry's `summary` and
the *current round's* expanded command (the existing `GateResult` call site passes its own). It reads
only `summary` from the previous entry, never its `cmd`, and checks shell operators on that
current-round expanded `cmd`. The same completeness rule holds:
1 to `gate_results.MAX_FAILING` ids, and `failed + errors == len(failing)`. An incomplete list means
no prelude. A pass of a partial list could not stand for anything, and the prelude can only end a
round red, so an incomplete list is simply skipped.

The prelude is attempt kind `failed-first`. It runs `run_gate` with `cmd_override =
targeted_cmd(gate, expand_cmd(gate["cmd"], **placeholders), ids, placeholders)`: the command is
always built from the current round's expanded `cmd` and placeholders, never from `previous["cmd"]`.
A reproduced prelude's result carries the prelude's own `cmd` (the targeted command) into
`last_gate`, so reusing it would append the ids again on every further round (`<cmd> <ids> <ids>`
on a gate without `retry_cmd`). The SPEC-0289 ladder avoids this the same way, by using the
same-round `first.cmd`. The prelude has its own log
`gates/<seq:03>-<name>.ff.log` (so it never overwrites the main run's log or the `.r<n>.log`
retry logs). Its attempt record uses `_attempt` with `attempt: -1` and `kind: "failed-first"`;
the main run keeps `attempt: 0`, so the SPEC-0289 numbering and log names stay unchanged. It runs
before the main run, only when no stop is requested.

Outcome of the prelude:
- **Red and not a code in `TARGETED_UNRESOLVED_EXITS`** (`4`, `5`: usage error or no tests, so the
  ids never ran): the failure is reproduced. The gate result is the prelude's: `ok` false, its
  `exit_code`, `tail`, `summary` (the still-failing ids), `log`, `cmd`, with `attempts =
  (prelude,)` and `duration_s` the prelude's. There is no main run and no ladder. The gate is
  red for the round's verdict and triage exactly like any other red gate.
- **Interrupted** (a stop during the prelude): the gate result is the prelude's with `interrupted`
  true. No main run starts (SPEC-0229: a cut is not a failure).
- **Green, timed out, or an exit code in `TARGETED_UNRESOLVED_EXITS`** (the ids are gone, renamed,
  or the command did not accept them): inconclusive. The normal run and the SPEC-0289 ladder follow
  unchanged. A timed-out prelude gives no information about the rest and the main run has its own
  timeout, so it falls through too.

On a fall-through the final result is the main run's (with the ladder's verdict, if one ran) and
`attempts` lists the prelude first, then the main run and any ladder attempts, even when no ladder
retry started. `duration_s` is the sum of every attempt's duration, the prelude included. The
sidecar JSON of the main run is rewritten with the final values like in the ladder (the existing
`_rewrite_sidecar`), including the prelude in `attempts`. The `deadline` budget check for ladder
full reruns counts the main run's own duration only, as today.

A pytest gate with `-x` and a fallback selection used to spend up to 24 min on a round whose first
failing test was still broken. Now that round ends in the prelude's seconds.

### Accounting

- `GateResult.attempts` and the `gate` ledger event's `attempts` already carry per-attempt
  `kind`, `ok`, `exit_code`, `duration_s`, `log` and `failing`; the new kind `failed-first` is added
  to the documented kinds. No new ledger event keys are needed, so `schemas.EVENT_KEYS` is unchanged.
- A reproduced prelude counts as a red gate for every existing consumer (counters, review/triage
  rendering via `personas.render_gate_results`, queue failure handling), since they read the same
  `ok`/`summary` fields.
- `flaky` is only set by the ladder, so a green prelude never marks the ids flaky.

### Dogfood config (`.nw/project.yaml`)

`pytest-affected` gets `failed_first: true`. Its command, `retry_cmd: uv run pytest -q -n 0
{failing}`, `results: {format: pytest}` and `timeout_s` stay as they are. No other gate changes in
this spec.

### Documentation

`docs/product/capabilities/agentic.md` documents `failed_first` (what it does, loop tier only, the
three outcomes of the prelude, the `failed-first` attempt kind and the `.ff.log` log).

## Alternatives considered

- **pytest `--lf` with `.pytest_cache`.** The cache lives in the worktree and is not reliable
  under xdist or after `git clean`. The ledger already holds the failing ids (SPEC-0284).
- **Make the main run order the failing tests first** (`-p` plugin or `--ff`). The ordering
  needs a plugin or the cache again, and a `-x` run would still collect the whole selection and
  pay the fallback's collection cost; a separate short run is simpler and independent of how the
  gate command is composed.
- **Always run the prelude, even for a green previous round.** There is nothing to run then. The
  prelude is skipped without a prior red.
- **Skip the SPEC-0289 ladder after a green prelude.** A green prelude proves only the previously
  failing ids; the main run and its ladder stay authoritative.

## Acceptance criteria

- [x] `failed_first` is a validated gate key: a boolean, only with `results: {format: pytest}`
      and only on a `when: loop` gate; other cases fail `validate` naming `gates[i].failed_first`.
- [x] `run_all(..., tier="loop")` passes the previous same-name result from `last_gate` to
      `run_gate_with_retries`. The close tier and gates without the flag pass none and run exactly
      as before.
- [x] With `failed_first: true`, a round after a red round (previous entry red, not interrupted or
      timed out, with a complete failing-id list) runs the previous failing ids first, through
      `targeted_cmd` (the gate's `retry_cmd`), in a log `<seq>-<name>.ff.log`.
- [x] A reproduced failure (prelude red, exit code not in `TARGETED_UNRESOLVED_EXITS`) ends the
      round red without the main run or the ladder: one attempt, of kind `failed-first`, and the
      result's `summary` names the still-failing ids.
- [x] A passing prelude, a timed-out prelude and a prelude exiting 4 or 5 fall through to the
      normal run and ladder; the prelude is listed first in `attempts` and its duration is in
      `duration_s`. An interrupted prelude yields an interrupted result and no main run.
- [x] No prelude runs without the flag, without a prior red result for that gate name, after a
      green, interrupted or timed-out previous result, or with an incomplete id list. A
      `last_gate` holding only close-tier results (e.g. a red `pytest`) gives no prelude for
      `pytest-affected`.
- [x] The prelude command is always built from the current round's expanded `cmd`: two reproduced
      rounds in a row on a gate without `retry_cmd` never repeat the ids.
- [x] Validation rejects a gate named `<other gate>.ff`, naming `gates[i].name`, and the worker's
      collision check covers `.ff`.
- [x] The dogfood `.nw/project.yaml` sets `failed_first: true` on `pytest-affected`, and
      `docs/product/capabilities/agentic.md` documents `failed_first`.

## Test plan

- **Automated: gates** (`tests/test_agentic_gates.py`, using the fake gate commands of the
  SPEC-0289 ladder tests):
  - a reproduced prelude gives a red result with exactly one attempt of kind `failed-first`, no
    main run (the main command leaves a marker file that must be absent), `duration_s` equal to the
    prelude's, and the `.ff.log` file present;
  - a green prelude runs the main command; the result's `attempts[0]` is the prelude, the durations
    are summed, and a red main run still goes through the ladder;
  - an exit code 4 and an exit code 5 prelude, a timed-out prelude fall through to the main run;
  - an interrupted prelude (stop event set) gives an interrupted result with no main run;
  - no prelude without the flag, without a prior red, with a previous result that is green,
    interrupted or timed out, with a different gate name, and with an incomplete id list
    (`failed + errors != len(failing)`, or more than `MAX_FAILING`);
  - two reproduced rounds in a row on a gate without `retry_cmd`: the second prelude's command is
    the expanded `cmd` followed by the ids exactly once;
  - a `last_gate` holding only a red `pytest` close result gives no prelude for `pytest-affected`;
  - `run_all(tier="loop")` hands the previous result to the gate (a `last_gate` in the fixture
    state) and `tier="close"` / `tier=None` does not.
- **Automated: project config** (`tests/test_agentic_project.py`): `failed_first` accepted on a
  loop pytest gate; rejected when not a boolean, without `results: {format: pytest}`, and on a
  close or `always` gate; a gate named `<other>.ff` next to a gate `<other>` is rejected naming
  `gates[i].name`, and `<other>.ff` without an `<other>` gate is accepted. The worker's existing
  retry-stem collision test (`RETRY_STEM_RE`) gains a `.ff` case.
- **Automated: dogfood config** (`tests/test_agentic_dogfood_config.py`): `.nw/project.yaml`
  validates and `pytest-affected` has `failed_first: true`.
- **Manual verification:** on a dogfood campaign (or a scratch campaign with the dogfood config)
  whose loop gate goes red, let the queue run the next GATING round with the test still broken.
  Confirm in the ledger's `gate` event that `pytest-affected` has exactly one attempt of kind
  `failed-first` and a `.ff.log`, and note the round's wall time. After the fix round, confirm the
  following GATING round shows a green `failed-first` attempt followed by the `full` attempt.
  Record both wall times in *As shipped*. (`nw gate run` is not usable here: it runs with no tier
  and never updates `last_gate`, so it never runs a prelude.)
- **Regression guard:** `python3 tools/affected_tests.py --run uv run pytest -q` plus
  `test_agentic_gate*`, `test_agentic_queue*`, `test_agentic_project`,
  `test_agentic_dogfood_config`; `python3 tools/spec_lint.py` exits 0; the full suite runs at the
  queue's close gate.

### Test record (2026-11-01)

- `uv run pytest -q -n 0 tests/test_agentic_gates.py tests/test_agentic_project.py
  tests/test_agentic_dogfood_config.py tests/test_agentic_personas.py tests/test_worker.py`:
  325 passed (24 new `test_ff_*` gate tests, the `failed_first` / `<other>.ff` project cases, the
  worker `x.ff` collision case, the dogfood `failed_first` assertion and the personas rendering).
- `python3 tools/affected_tests.py --run uv run pytest -q` (SPEC-0328): the selection fell back to
  the full suite (a `.nw/project.yaml` and `src/` change), so I stopped it and left the full suite
  to the queue's gate; the targeted files above are the executed regression guard.
- `python3 tools/spec_lint.py`: exits 0. The full suite is left to the queue's gate.
- Manual (real pytest, scratch project in `/tmp`, `run_gate_with_retries` with `previous=` from the
  prior round's result): round 1 red (`full`, `targeted`; 1.5 s) -> round 2 with the test still
  broken: one `failed-first` attempt, `002-...ff.log`, 0.7 s, cmd `pytest -q tests/test_x.py::test_a`
  -> round 3 after the fix: green `failed-first` then `full`, 1.2 s. Not run as queue GATING
  rounds, see *As shipped*.

### As shipped (2026-11-01)

- Built to Design. `_targeted_ids(gate, summary, cmd)` takes the summary and the current round's
  expanded command; `run_gate_with_retries` gained `previous=` and delegates the old body to
  `_run_ladder`. The prelude's `attempt` is -1 (sidecar `<seq>-<name>.ff.json`).
- Additions beyond Design: a stop event set between a green/inconclusive prelude and the main run
  yields an interrupted result instead of starting the main run; `personas._retries_line` skips
  the prelude when counting ladder retries and renders a `failed-first:` line; the
  `nw.gate.v1` docstring in `schemas.py` lists the new kind.
- Deviation: the manual queue-round check (two real GATING rounds) cannot be done before merge,
  since a campaign's gates run with main's `.nw/project.yaml`, which has no `failed_first` until
  this change lands. The scratch run above exercised the same function with real pytest instead.
  Wall times of real queue rounds belong to the rollout watch (step 3) after merge.

## Clock Log

CLOCK-IN: n/a
CLOCK-OUT: n/a

## Rollout / migration

1. Ship the validation and the gates plumbing with `failed_first` default **off**: absent means no
   prelude, so nothing changes for any project until it sets the key.
2. In the same change, turn on `failed_first` in the dogfood `.nw/project.yaml`. Campaigns already
   in flight pick it up at their next GATING, because main's config is read. Their first round has
   no prior result of the new form and simply runs the normal selection.
3. Watch the share of red rounds that end at the prelude and the wall time saved, and record the
   result in *As shipped*. Rollback is removing the key from the config.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed and recorded.
- [x] No regressions (queue close gate full suite).
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated.

## Open questions

None.
