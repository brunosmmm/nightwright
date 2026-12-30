---
id: SPEC-0996
title: The dashboard page test no longer fails when the clock's second turns over
status: done
owner: user
kind: feature
created: 2026-12-30
updated: 2026-12-30
source_idea: IDEA-2466
parent: none
---

## Context

`tests/test_dashboard_page_logic.py::test_page_logic_under_node` failed or flaked in the gates
of many campaigns. It builds a fixture and runs `node --test tests/js/page_logic.test.js` on it.

In the gate logs that IDEA-2466 lists, and the second run of IDEA-2396's first gate, one node
test is the failure in every campaign but IDEA-2024:
`SPEC-0650 boxes: spec review, gate triage, triage, divergence, closing and the review's boxes`.
It fails on its first assertion: the Closing box's pane has no "What happened". IDEA-2024's first
gate failed on roadmap tests instead, a failure the gate did not classify as flaky.

The cause is in the test, not in the page:

- The test appends a Closing visit of zero length, `start = end = ` the end of the fixture's last
  visit. That end is the clock time, to the second, at which the campaign document was built.
- The pane lists under "What happened" only the story steps whose time is inside the visit
  (`steps` and `inside` in `src/nightwright/agentic/dashboard/static/runitems.js`). With no step,
  the block is left out.
- Every fixture event is minutes old except `open`, which `store.create_campaign` stamps with the
  real clock while `seed_drill` runs (`tests/fixtures/dashboard_data.py`).
- So the test passes only when `open` and the document build fall in the same clock second. A
  loaded gate machine crosses the second boundary more often.

This was reproduced on a kept fixture: with `open` in the same second as the last visit's end the
test passes; one second apart, it fails and the other 348 node tests pass.

## Goals / Non-goals

**Goals**
- The result of the node test does not depend on how long the fixture took to build.
- The test still proves that the Closing box's pane lists what happened.

**Non-goals**
- Changing what the dashboard shows. Leaving out an empty "What happened" block stays.
- Giving the shared fixtures a fixed clock, or changing how `create_campaign` stamps `open`.

## Decision

The test supplies the story step it asserts on. It removes the fixture's steps that are not
earlier than the Closing visit it appends, adds one step of its own inside that visit, and checks
that the pane shows that step's text. Only `tests/js/page_logic.test.js` changes.

```nw-picture
part: Dashboard
picture: none
```

## Design

In `tests/js/page_logic.test.js`, in the test named above, where `end` is taken from the last
visit and the `close` visit is pushed:

1. Keep in `d.facts.steps` only the steps with `Date.parse(s.ts) < Date.parse(end)`. This drops
   an `open` step that shares the second, so both timings take the same path.
2. Append one step `{ seq, ts: end, kind: "close", text }`, with a `seq` no fixture step uses
   and a `text` that appears nowhere else in the fixture.
3. Extend the Closing assertion: the pane's text includes `Closing`, `What happened` and the added
   step's text.

A short comment at step 1 says why: the fixture's `open` event carries the real clock.

The other assertions of the test (gate triage, divergence, review triage, packet, collator, spec
review) stay as they are.

## Alternatives considered

- **Fix the time of `open` in the fixture** — the appended visit would then hold no step in any
  run, so the test would still need its own step. It also changes a fixture many tests share,
  while only one of the 349 node tests depended on this timing.
- **Drop the "What happened" assertion** — the test would no longer prove that the Closing pane
  lists the visit's steps.
- **Retry or widen a timeout** — the failure is not a timeout; the outcome is fixed once the
  fixture is built.

## Acceptance criteria

- [x] In the SPEC-0650 boxes test named in Context, the only story step inside the appended
      Closing visit is the one the test adds, whether or not the fixture's `open` step shares the
      second of the last visit's end.
- [x] That test asserts that the Closing pane includes `Closing`, `What happened` and the added
      step's text.
- [x] `node --test tests/js/page_logic.test.js` reports no failure on a kept fixture whose `open`
      step is in the same second as the last visit's end, and on one where it is one second
      earlier.
- [x] `uv run pytest -q tests/test_dashboard_page_logic.py::test_page_logic_under_node` passes.
- [x] No file under `src/` changes.

## Test plan

- **Automated tests:** `uv run pytest -q tests/test_dashboard_page_logic.py::test_page_logic_under_node`
  passes. It runs the changed `tests/js/page_logic.test.js`. No new test file.
- **Manual verification** (both timings, recorded under `### Test record`):
  1. In a new scratch directory, keep a fixture:
     `NW_DASH_KEEP=<dir>/keep.json uv run pytest -q tests/test_dashboard_page_logic.py::test_page_logic_under_node`.
  2. Write two copies. In each, take `E` = `drill.facts.visits[-1].end` and find the entry of
     `drill.facts.steps` with `kind` `open`. Set its `ts` to `E` in the first copy and to `E`
     minus one second in the second.
  3. For each copy run `NW_DASH_FIXTURE=<copy> node --test tests/js/page_logic.test.js`. Both
     report no failed and no skipped test.
- **Regression guard:** the other node tests in the same run stay green, and the project's gates
  pass.

### Test record (2026-12-30)

- `uv run pytest -q tests/test_dashboard_page_logic.py::test_page_logic_under_node`: 1 passed.
- Manual, both timings, on a fixture kept with `NW_DASH_KEEP`: `open` in the same second as the
  last visit's end, and one second earlier. `node --test tests/js/page_logic.test.js` reported 349
  passed, 0 failed, 0 skipped on each. The test as it was before this change failed on the
  one-second-earlier copy (348 passed, 1 failed).
- With the step filter removed (same-second copy), and with the added step removed, the SPEC-0650
  boxes test fails.
- The affected tests were left to gating.

Tests per criterion, all in `tests/js/page_logic.test.js`, "SPEC-0650 boxes: spec review, gate
triage, …" unless named:

- AC1: the one-row assertion on the Closing pane's step list.
- AC2: the `Closing` / `What happened` / added text assertion.
- AC3: the two manual runs above.
- AC4: `tests/test_dashboard_page_logic.py::test_page_logic_under_node`.
- AC5: no test; `git diff --stat` shows only the node test and this spec (and the ledger).

### As shipped

As designed, plus one assertion: the Closing pane's step list has exactly one row, so the test
fails if a fixture step is inside the appended visit.

## Rollout / migration

None: a test-only change.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named test passes; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
