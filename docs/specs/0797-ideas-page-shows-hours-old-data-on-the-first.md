---
id: SPEC-0797
title: "Ideas page: the server builds the ideas data once after it starts"
short_title: "Ideas data current after a restart"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1918
parent: SPEC-0711
kind: feature
milestone: "M9: agentic workflow"
tags: [dashboard, ideas]
depends_on: []
---

## Context

The ideas data is built only when a request asks for it (SPEC-0715,
`IdeasCache._maybe_start` in `agentic/dashboard/ideas.py`). After a restart the server serves the
file the previous server saved, marked `restored`, until a build ends. The dashboard restarts
after every merge, so the first visit usually shows old data. On 2026-12-27 at 15:21 the page
showed data from 13:00 although the server had been up since 14:48, and an idea in its final
tests was shown as waiting for a slot. The build then took under half a minute.

`nw serve --dashboard` already calls `SnapshotCache.warm()` once (SPEC-0663,
`agentic/cli_worker.py`), which builds the snapshot and then the roadmap on one thread. It does
not touch the ideas cache.

## Goals / Non-goals

**Goals**
- The server builds the ideas data once after it starts, without any request.
- That build does not compete with the first snapshot and runs at low priority.
- A first visit after that build ends shows the data of this server, without the restored warning.

**Non-goals**
- Further builds without a request (periodic builds). A visit long after the start still shows
  the data of the last build and starts a new one, as today.
- A change to `MIN_GAP_S`, `MAX_AGE_S`, the build timeout, the restored view or its warning.
- A change to the page, to the three documents or to the priority of builds that a request starts.

## Decision

The `serve --dashboard` command has the warm-up thread start one ideas build after the first
snapshot and the first roadmap have been attempted, whether or not they succeeded. The build
process runs with its niceness raised by 10. If a request already started a build, the server
starts none. Until the build ends the restored view and its warning are served as today.

```nw-picture
part: Dashboard
picture: none
```

## Design

### Warm-up (`agentic/dashboard/snapshot.py`)

`SnapshotCache.warm(after=None)`: the warm-up thread calls `after()`, when given, after the loop
over the snapshot and roadmap caches. An `Exception` or `SystemExit` from `after` is reported like
a failed warm-up of a cache (`warn`, itself guarded) and ends nothing else. `snapshot.py` imports
no ideas module: it only gets a callable.

### Serve command (`agentic/cli_worker.py`)

`srv.cache.warm()` becomes `srv.cache.warm(after=srv.ideas.warm)`. It stays one call for both
listeners of an `auto` bind, which share one ideas cache. `make_server` alone still starts no
build.

This replaces the sentence "`warm()` does not start a build" in the Design of SPEC-0715: the
serve command's warm-up does start one. Everything else in SPEC-0715 stands.

### Cache (`agentic/dashboard/ideas.py`)

- `STARTUP_NICE = 10`.
- `IdeasCache.warm()`, under the cache's lock: first looks at the saved file if that was not done
  yet (`_restore`), then starts a build through `_maybe_start` only when no build was ever started
  (`_last_start is None`). It returns without waiting for the build. The restore must come first:
  otherwise the first request after the startup build would read the file that build just wrote
  and replace the current view with one marked `restored`.
- `_maybe_start` and `_run` carry the niceness of the build. The builder is called as
  `builder(cfg, path)` as today, and as `builder(cfg, path, nice=STARTUP_NICE)` for the startup
  build.
- The startup build is a build like any other: it counts for `MIN_GAP_S`, one build runs at a
  time, and its failure keeps the previous document with `error`, so that a later request tries
  again at normal priority.
- `spawn_build(cfg, path, *, timeout_s=..., nice=0)` hands a non-zero `nice` to the build process
  as a fourth argument of `ideas_build.child`.

### Build process (`agentic/dashboard/ideas_build.py`)

`child(cfg, path, conn, nice=0)` calls `os.nice(nice)` before the build when `nice` is not zero.
An `OSError` from it is ignored and the build runs at the inherited priority. Only the build
process is affected, never the server.

### Why niceness 10

It gives way to the server and to other work, but is not the lowest level: at 19 a build that
takes half a minute could run into the 300 s limit on a loaded machine. A request that arrives
while the startup build runs waits for no build; it gets the restored view.

## Alternatives considered

- **Start the build from `DashboardServer.__init__` or `make_server`** — it would compete with the
  first snapshot, and every test server would start a build process.
- **A timer that starts the build some seconds after the start** — a fixed delay is either too
  short for a slow first snapshot or needlessly long.
- **Start it after the snapshot, beside the roadmap** — a few seconds sooner, at the cost of the
  first roadmap.
- **Build periodically** — keeps a later first visit current too, but parses the org files all day
  for a page nobody has open. The idea asks for one build.

## Acceptance criteria

- [x] `nw serve --dashboard` starts one ideas build without any request, after the first snapshot
      and roadmap builds ended or failed; `make_server` alone starts none.
- [x] The startup build's process runs with a niceness 10 above the server's (at most 19); a
      build that a request starts runs at the server's niceness.
- [x] While the startup build runs, a request is answered at once with the saved document marked
      `restored`.
- [x] After the startup build ended, the first request gets its document with `restored: false`,
      including a change made after the saved file was written.
- [x] When a request started a build before the warm-up reached the ideas cache, the warm-up
      starts no second one.
- [x] A request within `MIN_GAP_S` of the startup build's start starts no other build, unless a
      dashboard write expired the cache.
- [x] A failed startup build keeps the saved document, the list carries `error`, and a request
      after `MIN_GAP_S` starts a build at the server's niceness.
- [x] A failing `after` callable of `warm()` is reported and leaves no cache warming.
- [ ] (post-merge) On the live dashboard, the first visit to the Ideas page a few minutes after a
      restart shows no restored warning and data built after that restart. Check: after the next
      restart, wait two minutes without opening the page, then open it and compare `built_at` of
      `/api/ideas` with the server's start time.

## Test plan

- **Automated tests** (existing modules; each keeps its one tier marker):
  - `tests/test_dashboard_ideas_integration.py`, with the fixture store, fake builders and
    `tests/waits.py`:
    - `warm()` with a saved file and a blocked builder returns, calls the builder once with
      `nice=STARTUP_NICE`, and `get()` returns the restored view; after release, `get()` returns
      `restored: false` with an idea added after the saved file, and starts no further build;
    - a startup build that ends before the first `get()` is not replaced by a restored view;
    - `warm()` after a `get()` started a build, and a second `warm()`, start none;
    - a failed startup build keeps the restored document with `error`, and the retry after
      `MIN_GAP_S` calls the builder without `nice`;
    - a real `spawn_build` with `nice=10` whose child records its own priority: it is 10 above
      the test's (at most 19), and without `nice` it equals the test's;
    - a server from `make_server` has started no ideas build.
  - `tests/test_dashboard_cache.py`: `warm(after=...)` calls `after` once, after the snapshot and
    roadmap builds, also when the snapshot build failed; an `after` that raises is reported and no
    cache stays warming.
  - `tests/test_dashboard_serve_cli.py`: the warm-once test accepts `after` and asserts that it is
    the `warm` of the server's ideas cache.
- **Manual verification:** none before merge; the live check is the post-merge criterion.
- **Regression guard:** `uv run pytest -q tests/test_dashboard_ideas_integration.py
  tests/test_dashboard_cache.py tests/test_dashboard_serve_cli.py tests/test_dashboard_server.py
  tests/test_dashboard_warm_start.py` passes, including the existing checks that snapshot and
  roadmap builds import no ideas module; the project's gates pass.

### Test record (2026-12-27)

`uv run pytest -q tests/test_dashboard_ideas_integration.py tests/test_dashboard_cache.py
tests/test_dashboard_serve_cli.py tests/test_dashboard_server.py
tests/test_dashboard_warm_start.py`: 166 passed, 2 skipped. The affected tests of the gated tiers
were left to gating. No manual step before merge.

The integration gate then failed
tests/test_dashboard_http_readonly.py::test_server_writes_nothing_outside_its_directory: the
startup build writes `ideas-build.json` (SPEC-0715), which the test's list of allowed files did
not name. The test now allows it and waits for it, so its checks cover the startup build.
`uv run pytest -q tests/test_dashboard_http_readonly.py tests/test_dashboard_server_assets.py`:
13 passed.

- AC1: tests/test_dashboard_serve_cli.py::test_serve_dashboard_warms_the_cache_once,
  tests/test_dashboard_cache.py::test_warm_calls_after_once_when_the_snapshot_and_roadmap_were_attempted,
  tests/test_dashboard_ideas_integration.py::test_make_server_starts_no_ideas_build
- AC2: tests/test_dashboard_ideas_integration.py::test_only_a_build_asked_to_be_nice_runs_at_a_lower_priority,
  ::test_the_startup_build_runs_unasked_while_requests_get_the_saved_document,
  ::test_a_refused_niceness_does_not_stop_the_build
- AC3, AC4: tests/test_dashboard_ideas_integration.py::test_the_startup_build_runs_unasked_while_requests_get_the_saved_document,
  ::test_a_startup_build_that_ends_first_is_not_replaced_by_a_restored_view
- AC5: tests/test_dashboard_ideas_integration.py::test_warm_starts_no_build_after_a_request_started_one,
  ::test_a_second_warm_starts_no_build
- AC6: tests/test_dashboard_ideas_integration.py::test_the_startup_build_counts_for_the_spacing
- AC7: tests/test_dashboard_ideas_integration.py::test_a_failed_startup_build_keeps_the_saved_document_and_is_tried_again
- AC8: tests/test_dashboard_cache.py::test_a_failing_after_of_warm_is_reported_and_leaves_no_cache_warming

## Rollout / migration

No data moves and no setting. It takes effect when the dashboard restarts after the merge.

## Split remainders

None.

## Post-merge checks

- AC9 — pending — IDEA-1918-20261227-74cb — after the next restart, wait two minutes without opening the page, then open it and compare `built_at` of `/api/ideas` with the server's start time.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
