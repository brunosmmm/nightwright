---
id: SPEC-0645
title: "Campaign implementers leave the affected tests to the gate and run only the test files they touched"
short_title: "Leave affected tests to the gate"
status: done
owner: user
created: 2026-12-23
updated: 2026-12-23
kind: feature
source_idea: IDEA-1593
depends_on: [SPEC-0378]
parent: none
---

## Context

A campaign implementer run has a time limit (`run_timeout_s: 2700`, 45 minutes, in the
`thorough` profile). IDEA-1591 run 004 (2026-12-23) finished its code in about 12 minutes and
then spent 32 on two local runs of the affected tests: its own 10-minute command limit stopped
the first, and the second was at 92% when the run deadline hit. IDEA-1587 hit the same limit the
same day.

The queue runs that selection again anyway, minus the heavy tiers: the `pytest-affected` loop
gate after the implementer returns, and the close gate on the rebased tree (SPEC-0378). Two
texts send the implementer to do it locally as well:

- `AGENTS.md` (a context file the implementer is told to follow), Definition of Done: "While
  iterating, run only the **affected tests** (`python3 tools/affected_tests.py --run uv run
  pytest -q`, SPEC-0328) plus the files you touched". That command runs serially and includes
  every test tier, so it is slower than the gate, which uses xdist and excludes the
  `integration`, `tui`, `remote` and `perf` tiers.
- `src/nightwright/agentic/personas/implementer.md`, step 5: run the touched test files "plus
  the tests of directly related modules". Steps 5 and 7 also still say the gate runs the full
  suite, which SPEC-0378 ended.

## Goals / Non-goals

**Goals**
- A campaign implementer spends no run time on the affected-test selection, which the gates run
  again for the tiers they cover.
- The implementer prompt and `AGENTS.md` say the same thing.
- Touched test files still run locally, including heavy-tier ones that the gates exclude.

**Non-goals**
- Changing `run_timeout_s`, any profile, any gate command or `tools/affected_tests.py`.
- Enforcing the rule with tool permissions or hooks.
- Changing the rule for humans or direct-to-main work (affected tests plus `spec_lint` stay).
- Changing other personas or skills (`/nw-implement-spec`, `/nw-verify`).

## Decision

A campaign implementer never runs the affected-test selection or the full suite, however wide
or narrow the selection is. It runs only:

1. the test files it added or changed,
2. the test files the spec's Test plan names,
3. the tests that *Last gate results* lists as failing, and
4. in a red-base fix (no spec), the failing tests that *The spec* lists.

The project's gates run the affected tests of the tiers they cover, and their run satisfies any
context-file or Test plan step that asks for the affected tests or the full suite. When none of
the project's gate commands runs tests, the repo's own test rules apply unchanged.

The rule is unconditional rather than tied to a width threshold: the gate repeats the run,
minus the heavy tiers, at every width, so a threshold would only add a number to tune and a step
to compute it.

## Design

### `src/nightwright/agentic/personas/implementer.md`

Replace the first two sentences of procedure step 5 (from "While iterating" up to "The cheap
gates") with text that says, in this order:

- While iterating, run only the test files you added or changed, the test files the spec's Test
  plan names, the tests *Last gate results* lists as failing and, in a red-base fix, the failing
  tests the brief lists.
- Do not run the affected-test selection (for nightwright itself:
  `tools/affected_tests.py --run`) or the full suite, neither locally nor through `nw gate run`,
  even when the context files or the Test plan ask for it.
- The project's gates run the affected tests of the tiers they cover after you return, and the
  triager sends back any failures.
- When none of the project's gate commands runs tests, follow the context files' test rules
  instead.

The rest of step 5 (cheap gates, tier check) stays as it is.

In step 7, replace the sentence about the gate's full-suite run with one that says: the gate's
test run counts as the affected-tests and no-regressions check, so not running them yourself
does not block `status: done`; say in the `### Test record` that the affected tests were left to
gating.

The prompt stays project-neutral: nightwright's tool appears only as a "for nightwright itself"
example.

### `AGENTS.md`

In the Definition of Done, extend the Test plan item. The existing "While iterating" sentence
stays for work outside a campaign, and the item adds the exception:

- a nightwright campaign implementer does **not** run the affected selection (SPEC-0645);
- it runs the test files it added or changed, those the Test plan names, those the last gate
  listed as failing and, in a red-base fix, the failing tests the brief lists;
- the queue's gates run the affected tests of the tiers they cover, and that run satisfies this
  item.

The sentence that limits the "While iterating" rule must be explicit ("outside a campaign"), so
the two do not read as contradicting each other.

### Heavy tiers

Both `pytest` gates pass `--exclude-marks integration,tui,remote,perf`, which filters touched
test modules too. So the local run of touched files is the only run of a touched heavy-tier
module before merge (the SPEC-0493 cadence jobs run it afterwards). This is why rule 1 covers
every tier.

An affected heavy-tier module that the branch did not touch and the Test plan does not name no
longer runs before merge; the SPEC-0493 cadence jobs run it after merge, and a failure there
opens a red-base fix. This is accepted. Such a red-base fix skips steps 2, 4, 6 and 7 of the
prompt but not step 5, and it has no Test plan and normally does not change the failing test
files. Rule 4 is what lets it run them.

## Alternatives considered

- **Skip the selection only when it is wide** — needs a threshold and a selection step, and a
  narrow selection is still run again by the gate, minus the heavy tiers.
- **Send the selection to the worker box with `nw gate run`** — the agent still waits for it
  inside its 45 minutes, and the gate still runs it again, minus the heavy tiers.
- **Raise the implementer's time limit** — pays for the duplicate run instead of removing it.
- **Deny `tools/affected_tests.py` in the implementer's allowed tools** — `uv run pytest` can
  run the same tests, and the implementer may still list the selection or work on the tool.

## Acceptance criteria

- [x] The built implementer prompt tells the agent to run only the test files it added or
      changed, the test files the Test plan names, the tests the last gate listed as failing and,
      in a red-base fix, the failing tests the brief lists.
- [x] The prompt forbids running the affected-test selection and the full suite, locally or
      through `nw gate run`, even when context files or the Test plan ask for it.
- [x] The prompt says the context files' test rules apply when no gate command runs tests.
- [x] The prompt says the gate's test run counts as the affected-tests and no-regressions check,
      does not block `status: done`, and is recorded in the `### Test record`.
- [x] The prompt no longer contains "plus the tests of directly related modules", "Run the full
      test suite at most once" or "gating runs the full suite".
- [x] `AGENTS.md` says a campaign implementer does not run the affected selection, names what it
      runs instead, cites SPEC-0645 and limits the "While iterating, run only the affected
      tests" rule to work outside a campaign.

## Test plan

- **Automated tests** (existing modules, which keep their tier markers; no new test file):
  - `tests/test_agentic_personas.py`: rewrite `test_implementer_prompt_targeted_tests` to
    assert each new sentence of steps 5 and 7 on the unwrapped prompt, including that a red-base
    fix may run the failing tests the brief lists, and that the three old phrases are absent.
    Keep its cheap-gates assertions.
  - `tests/test_gate_docs.py`: add a test that reads `AGENTS.md`, unwraps the lines and asserts
    the SPEC-0645 campaign exception and the "outside a campaign" limit.
  - Run: `uv run pytest -q tests/test_agentic_personas.py tests/test_gate_docs.py
    tests/test_skills.py`.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
  - `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** read steps 5 and 7 of `implementer.md` against the `AGENTS.md` item
  and confirm that they do not contradict each other.
- **Regression guard:** the queue's gates run the affected tests of the tiers they cover; the
  implementer does not run the selection.

### Test record (2026-12-23)

- `uv run pytest -q tests/test_agentic_personas.py tests/test_gate_docs.py tests/test_skills.py`:
  170 passed.
- `python3 tools/test_tiers.py --check`: exit 0.
- `python3 tools/spec_lint.py --write-ledger` and `python3 tools/spec_lint.py`: exit 0.
- Manual verification: steps 5 and 7 of `implementer.md` were read against the `AGENTS.md`
  Definition of Done item; they name the same local runs and do not contradict each other.
- The affected tests were left to gating.

## Rollout / migration

No data or configuration changes. The new prompt applies to implementer runs started by an
installation that contains this change. To see the effect, look at `tests_run` in later
implementer verdicts; this observation is not a condition for `done`.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual step performed.
- [x] No regressions (the queue's gates).
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).
