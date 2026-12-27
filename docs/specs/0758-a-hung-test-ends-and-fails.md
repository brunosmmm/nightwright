---
id: SPEC-0758
title: "A hung test ends after five minutes and fails by name"
short_title: "A hung test fails by name"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1828
parent: none
kind: feature
---

## Context

On 2026-12-27 IDEA-1796 / SPEC-0739 had a test that hung every time. SPEC-0528 made pytest dump the
stacks after 5 minutes (`faulthandler_timeout = 300`), but the run went on until the gate's own limit
of 2400 s. The queue takes a gate timeout for machine load (SPEC-0311) and runs the gate again, up to
twice. One hang cost two hours, and the item would then have parked, with the stuck test named in the
log all along.

## Goals / Non-goals

**Goals**
- A test stuck for 5 minutes ends the run and is reported as failed, so the item goes to triage and
  its implementer with the test's name and stack.

**Non-goals**
- Other projects' test settings, and the queue's rule for a gate that is slow without a stuck test.

## Decision

Set pytest's own `faulthandler_exit_on_timeout = true`.

## Design

`pyproject.toml` `[tool.pytest.ini_options]`. Under xdist the stuck worker process ends after the dump
and xdist reports `worker 'gw0' crashed while running '<test id>'` as a failure of that test; `-x` then
stops the run. Without xdist (`-n 0`) pytest itself ends with exit code 1 after the dump.

## Alternatives considered

- **Read the stuck test's name out of a timed-out gate's log in the queue** - still waits for the
  gate's limit, and needs a parser for what pytest can report itself.
- **pytest-timeout** - a new dependency for the same effect.

## Acceptance criteria

- [x] With the project's settings and a short timeout, a test that never returns ends its run with exit
      code 1, is named as failed, and its stack is in the output.

## Test plan

- **Automated tests:** `tests/test_hung_tests.py`.
- **Manual verification:** the same with `-n 0`: exit after the dump.

### Test record (2026-12-27)

- `tests/test_hung_tests.py`: passed. By hand with a 3 s timeout: `-n 2 -x` failed naming the test after
  10 s, `-n 0` ended after 4 s with the stack.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
