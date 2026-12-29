---
id: SPEC-0868
title: "Dashboard server tests wait for a due refresh, so a slow build no longer fails them with 304"
short_title: Dashboard tests survive slow builds
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2165
parent: SPEC-0400
kind: feature
tags: [dashboard, tests, flaky]
---

## Context

`tests/test_dashboard_server.py::test_snapshot_serves_full_inbox` sometimes gets `304` where it
expects `200`, and can then fail the close gate of a campaign that has nothing to do with the
dashboard.

The server is behaving as designed. When a refresh is due, `SnapshotCache.peek()`
(`src/nightwright/agentic/dashboard/snapshot.py`) builds on its own thread, and a request waits for
it only `PEEK_SOON_S` (0.1 s, SPEC-0755), then gets the previous document. The test moves the fake
clock and expects the new document in the very next answer, which holds only if the build ends
within 0.1 s. This cause comes from reading the code; it was not reproduced when the idea was
filed.

`test_ledger_only_change_gives_a_new_etag_after_refresh` in the same file has the same shape: it
moves the clock and expects a new ETag at once. No other HTTP test in that file does.

`tests/test_dashboard_roadmap.py` had the same fault and is already fixed on the base branch by its
`full_wait` fixture, which sets `PEEK_SOON_S` and `PEEK_WAIT_S` to `WAIT_S`.

## Goals / Non-goals

**Goals**
- The two tests in `tests/test_dashboard_server.py` give the same result however long the build
  takes.
- A later change that drops the wait makes them fail every time, not only on a busy machine.

**Non-goals**
- Changing `PEEK_SOON_S`, `PEEK_WAIT_S` or anything else under `src/`.
- Changing `tests/test_dashboard_roadmap.py`, whose fault is already fixed.
- Skipping, deselecting or retrying tests.

## Decision

The two tests use the same approach as the roadmap tests: a `full_wait` fixture that makes a
request wait for a due refresh to end. They also make their own snapshot builds slower than 0.1 s,
so that the slow case is exercised on every run. The change is test-only.

## Design

All in `tests/test_dashboard_server.py`:

- A `full_wait` fixture that monkeypatches `SN.PEEK_SOON_S` and `SN.PEEK_WAIT_S` to
  `waits.WAIT_S`, with the same effect as the one in `tests/test_dashboard_roadmap.py`.
- A module constant for the slow build, evaluated at import and so before any monkeypatch, for
  example `SLOW_BUILD_S = 3 * SN.PEEK_SOON_S`.
- A helper that wraps `cache.builder` so that each build first sleeps `SLOW_BUILD_S` and then calls
  the real builder. The sleep stands for a slow build; it is not a wait before an assertion
  (SPEC-0269).
- `test_snapshot_serves_full_inbox` and `test_ledger_only_change_gives_a_new_etag_after_refresh`
  take `full_wait` and wrap their server's cache with the helper before the first request. Their
  assertions stay as they are.

```nw-picture
part: Dashboard
picture: none
```

## Alternatives considered

- **Raise `PEEK_SOON_S` in the server.** It changes how long a real request waits (SPEC-0755) to
  suit a test, and a busy enough machine would still exceed it.
- **Poll until the new document arrives.** It works, but differs from the fix already used for the
  roadmap tests and would no longer assert that the first answer after a finished refresh is new.
- **Move `full_wait` to a shared place.** Two copies of a three-line fixture are cheaper than
  editing the already fixed roadmap tests.

## Acceptance criteria

- [x] `test_snapshot_serves_full_inbox` and
      `test_ledger_only_change_gives_a_new_etag_after_refresh` use `full_wait`, and each makes its
      snapshot builds take longer than the unpatched `PEEK_SOON_S`.
- [x] `uv run pytest tests/test_dashboard_server.py` passes with those slow builds.
- [x] With `full_wait` temporarily removed from the two tests and the slow builds kept, both tests
      fail: the inbox test gets `304` for `200`, and the ledger test gets the old answer. The
      observed failures are recorded under `### Test record`.
- [x] The change adds no skip, xfail or retry, and touches no file under `src/`.

## Test plan

- **Automated tests:** `uv run pytest tests/test_dashboard_server.py`. The module keeps its one
  `pytestmark = pytest.mark.fast`; no new test module is added.
  `python3 tools/test_tiers.py --check` exits 0.
- **Proof that the old tests fail on a slow build:** first add the helper and apply it to the two
  tests without `full_wait`, and run
  `uv run pytest tests/test_dashboard_server.py -k "full_inbox or ledger_only_change"`: both fail.
  Then add `full_wait` and run the same command: both pass. Record both results under
  `### Test record`.
- **Regression guard:** the whole of `tests/test_dashboard_server.py` passes, and `git status`
  shows no change under `src/`.

### Test record (2026-12-28)

`uv run pytest tests/test_dashboard_server.py`, run on this computer.

- Slow builds added, without `full_wait` (`-k "full_inbox or ledger_only_change"`): 2 failed.
  `test_snapshot_serves_full_inbox` failed with `assert (304 == 200)`, and so did
  `test_ledger_only_change_gives_a_new_etag_after_refresh`: it got the old answer.
- With `full_wait`, same command: 2 passed.
- Whole module: 42 passed, 1 skipped. No skip was added by this change.
- `tests/test_dashboard_roadmap.py` (imports `Srv` from the changed module) and
  `tests/test_test_waits.py`: 25 passed.
- `python3 tools/test_tiers.py --check`: exit 0.
- `git status`: nothing under `src/`.
- Affected tests and the no-regressions suites were left to gating.

By criterion:

- AC1: `tests/test_dashboard_server.py::test_snapshot_serves_full_inbox` and
  `::test_ledger_only_change_gives_a_new_etag_after_refresh` take `full_wait` and call
  `slow_builds` (`3 * PEEK_SOON_S`) before the first request.
- AC2: the whole-module run above.
- AC3: the run without `full_wait` above.
- AC4: the diff of the module adds no skip, xfail or retry; `git status` shows no `src/` change.

## Rollout / migration

None. Test-only change.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; `tests/test_dashboard_server.py` passes.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
