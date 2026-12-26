---
id: SPEC-0663
title: "Dashboard: rebuild in the background, show loading after a restart, faster roadmap"
short_title: "Dashboard loading and faster roadmap"
status: done
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, dashboard, performance]
depends_on: [SPEC-0656, SPEC-0659]
source_idea: IDEA-1646
parent: none
---

## Context

[SPEC-0656](./0656-dashboard-stall-one-org-load-per-snapshot.md) fixed the outage of 2026-12-25.
[SPEC-0659](./0659-dashboard-requests-never-wait-for-a-refresh.md) then moved refreshes to a
background thread: once a snapshot or roadmap exists, a request waits at most 1 s
(`SnapshotCache.peek`). That covers the first item of IDEA-1646. Three problems remain.

1. **After a restart.** Nothing is built until the first request, and that request waits for the
   whole build (20.8 s measured). The page's read times out after 10 s and it shows "offline". The
   dashboard restarts after every merge.
2. **A slow roadmap build.** Measured on the real data at load 12 (2026-12-25, `roadmap_view.build`):
   34.3 s for the first build in a process and 5.3 s for the next. A profile of a later build
   (10.1 s under the profiler) shows two main costs:
   - about 5.0 s in `queue._read_frontmatter_text`: 649 spec files are read and their YAML parsed
     again on every build, because the `read_once` memo ends with the build;
   - about 2.5 s in `queue.after_met`, which lists every campaign again for each wait (8,778
     state copies in one build).
3. **CLI views.** `nw queue status`, `nw queue backlog` and the other callers of `backlog_view`
   still load the org ideas once per queued idea.

## Goals / Non-goals

**Goals**
- The server starts building both documents as soon as it starts, and until the first one exists
  it says it is loading instead of leaving the request waiting.
- A later roadmap build does not parse unchanged dependency spec files again through
  `queue._read_frontmatter_text`, or list the campaigns once per waiting row.
- A queue view loads the org ideas once.

**Non-goals**
- Changing the 1 s wait of `peek()`, `refresh_s` or `max_stale_s`.
- Rebuilding on a timer while nobody asks.
- Speeding up the first org parse (SPEC-0652 covers org loading).
- A saved snapshot on disk that survives a restart.

## Decision

- Keep the background refresh of SPEC-0659 and prove it for both documents.
- `nw serve --dashboard` warms the snapshot, then the roadmap, on one background thread. While a
  cache is warming and has no document, its requests are answered at once with `503` and
  `"loading": true`, and the page shows "loading".
- Dashboard views keep parsed spec front matter between builds while the file is unchanged, and
  list the campaigns once per view.
- The queue views run inside `read_once()`.

## Design

### Warm-up (`dashboard/snapshot.py`)

- New exception `Loading`.
- `SnapshotCache.warm()` marks this cache and, when there is one, its `roadmap` cache as warming,
  before it returns. It then starts one daemon thread that calls `get()` on the snapshot cache and
  then on the roadmap cache, so the two first builds do not compete. Each cache stops warming when
  its own attempt ends. A failure is logged to stderr and does not stop the next attempt.
- `peek()` raises `Loading` at once when there is no document and the cache is warming. Otherwise
  it behaves as today: a cache that was never warmed, or whose warm-up failed, builds in `get()`
  and reports the builder's error.
- The `serve --dashboard` command (`cli_worker.py`) calls `srv.cache.warm()` once, after
  `make_server` succeeds. The tailnet listener shares that cache. `make_server` itself starts no
  build.

### Server (`dashboard/server.py`)

`/api/snapshot`, `/api/roadmap` and `/api/stream` answer `Loading` with status `503`, header
`Retry-After: 2` and body `{"loading": true, "error": "building the first document"}`. The stream's
slot is released, as for any failed subscribe.

### Page (`dashboard/static/app.js`)

- A `503` snapshot answer with `loading: true` sets `st.conn = "loading"`. `assess()` returns grey
  "loading" for it, with or without an older snapshot on screen; an older one stays on screen. It
  is not "offline" and not "stale". The next poll comes after 2 s instead of `POLL_MS`. A `200` or
  `304` ends the state.
- A `503` roadmap answer with `loading: true` shows "Loading the roadmap…" instead of the error
  message, keeps a list already on screen, and retries after 2 s.
- A refused stream already falls back to polling and retries; it must not set "offline".
- Any other `503`, and a server that cannot be reached, behave as today.

### Roadmap build (`queue.py`)

- **Front matter.** Inside `read_once(reuse_parsed=True)` only, `_read_frontmatter_text` keeps each
  result in a process-wide map keyed by path, with the file's `(mtime_ns, size, inode)` taken
  before the read. An unchanged signature returns a deep copy of the stored result; a changed one
  reads the file again. A missing file is not stored. The direct parses in
  `roadmap_view._read_specs` and `queue.plan_add` are unchanged.
- **Campaigns.** A helper returns all campaigns, terminal ones included, loaded once per
  `read_once(reuse_parsed=True)` view, and applies the `project` and `spec_id` filters of
  `store.list_campaigns` in memory, in the same order. The per-row lookups reached from
  `backlog_readiness`, `row_view` and the roadmap's `_unmet` use it (`after_met`, its spec lookup
  and `_dep_campaign`). Callers only read the returned states.
- Outside a `reuse_parsed` view nothing is kept between views, and the process-wide map is
  neither read nor written. A plain `read_once()` view still reads each file once, as in SPEC-0632.
  The runner changes only in that `_refresh_backlog` now shares one memo across its readiness loop.

### CLI views (`queue.py`, `events.py`)

`backlog_view`, `queue_payload` and `graph_view`, the readiness loop of `_refresh_backlog` and the
ready count of the `runner_draining` condition in `events.py` run inside `read_once()`. A nested
call keeps the outer memo.

## Alternatives considered

- **Always return at once from `peek()`** — SPEC-0659 rejected it: a page that just sent an answer
  would read the old state even when the refresh takes milliseconds.
- **A timer that rebuilds both documents** — uses CPU on a loaded machine while nobody looks.
- **Answer `200` with an empty placeholder document** — every reader of the schema would have to
  tell an empty queue from a loading one.
- **libyaml's `CSafeLoader`** — changes parsing for every caller, is not available in the
  development environment (`yaml.__with_libyaml__` is false there), and still reads and parses
  every file on every build.

## Acceptance criteria

- [x] While a rebuild of the snapshot is blocked, several concurrent `peek()` calls all return the
      previous document and one build runs. The same holds for the roadmap.
- [x] After `warm()` with a blocked builder, `/api/snapshot`, `/api/roadmap` and `/api/stream`
      answer `503` with `loading: true` without waiting for the build; after it ends the first two
      answer `200`.
- [x] `warm()` builds the snapshot before the roadmap, without any request.
- [x] `nw serve --dashboard` calls `warm()` once; `make_server` alone starts no build.
- [x] A failed warm-up leaves the next request to report the builder's error, and does not stop
      the roadmap warm-up.
- [x] Before the first snapshot the page shows "loading" for a loading answer, never "offline",
      polls again after 2 s, and shows the snapshot once it arrives.
- [x] The roadmap page shows "Loading the roadmap…" for a loading answer, not an error, and
      retries.
- [x] On a second roadmap build with no file changed, `queue._load_frontmatter_text` is not called
      for any spec file; after one dependency spec is edited, the next build calls it for that file
      and shows the change.
- [x] No parsed front matter or campaign list outlives a view that is not `reuse_parsed`: outside
      any view every read parses the file, and a later `read_once()` view parses it again.
- [x] A roadmap build calls `store.list_campaigns` the same number of times with 1 and with 10
      queued campaigns that wait `after` a spec, and its rows are unchanged.
- [x] `backlog_view`, `queue_payload` and `graph_view` each call `load_tasks` once with 1 and with
      15 queued ideas.
- [x] On the live data, a second `roadmap_view.build` in one process takes at most half as long as
      before the change at a similar load.

## Test plan

- **Automated tests** (extending existing modules, which keep their speed-tier marker):
  - `tests/test_dashboard_cache.py`: concurrent `peek()` during a blocked rebuild, for both caches;
    `warm()` order, `Loading`, and a failing warm-up; one `load_tasks` call for the three queue
    views. Builders block on a `threading.Event` and waits use `tests/waits.py`.
  - `tests/test_dashboard_server.py`: the three loading answers, then `200`; `make_server` starts no
    build.
  - `tests/test_dashboard_serve_cli.py`: `serve --dashboard` calls `warm()` once.
  - `tests/test_dashboard_roadmap.py`: the `_load_frontmatter_text` call counts, the edited file,
    the reads outside a view and in a later `read_once()` view, and the `list_campaigns` count.
  - `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`): the snapshot and
    roadmap loading states, the 2 s retry and the recovery.
- **Regression guard:** the dashboard test files (`tests/test_dashboard_*.py`), the roadmap test
  files (`tests/test_*roadmap*.py`) and `tests/test_agentic_queue.py`.
- **Manual verification:** before the merge, time two `roadmap_view.build` calls in one process on
  the live config, on the base and on the branch, and note both under *As shipped*. After the
  merge, open the page during the restart: it shows "loading", then the queue. Time
  `/api/roadmap` and `nw queue status`.

### Test record (2026-12-25)

- `uv run pytest` on `tests/test_dashboard_*.py`, `tests/test_*roadmap*.py` and
  `tests/test_agentic_queue.py`: 1078 passed, 3 skipped, 3 failed. The three failures were tests
  that read `/api/snapshot` or `/api/stream` right after starting a server and now got the loading
  answer. After they were changed to wait for the first snapshot, their files and
  `test_dashboard_serve_cli.py` passed (49 passed, 1 skipped).
- `tests/test_dashboard_page_logic.py` and `tests/test_dashboard_live.py`, with the new page
  tests: 17 passed.
- `python3 tools/test_tiers.py --check`: clean.
- The affected-test selection was left to gating (SPEC-0645).
- Manual, before the merge: see *As shipped*. The after-merge check (the page during the restart,
  timing `/api/roadmap` and `nw queue status`) has not been done.

### Test record (2026-12-25, after the first gate)

- The gate failed `test_rich_output_guard.py::test_no_unlisted_raw_writes`: the warm-up printed
  to stderr itself. It now uses `render.warn`, with the same message.
  `tests/test_rich_output_guard.py`, `tests/test_dashboard_cache.py` and
  `tests/test_dashboard_imports.py`: 42 passed. The gate stopped at its first failure, so the
  rest of the affected selection is left to the next gate run.

### Test record (2026-12-25, after the review)

- Added: a failed read that is not kept; a kept parse against a missing, deleted, replaced and
  same-size-edited file; a warm-up whose warning cannot be written; a `503` with an unreadable
  body; a loading answer under a live stream. The `warm()` once test now runs the whole command.
- `tests/test_dashboard_cache.py`, `test_dashboard_roadmap.py`, `test_dashboard_serve_cli.py`,
  `test_dashboard_page_logic.py`, `test_dashboard_live.py` and `test_rich_output_guard.py`
  passed. `python3 tools/test_tiers.py --check`: clean.

### As shipped (2026-12-25)

- Built to the Design. The page retries a loading answer after `LOADING_MS` (2 s). An older
  snapshot shown as "loading" is greyed like any other one that is not current.
- Differs from the Design's "keeps each result": only a successful parse is kept. A read can fail
  for a passing reason that moves no part of the signature, and a kept failure would hide the
  spec until it was edited. A spec file that does not parse is therefore read again on each build.
- A warm-up warning that cannot be written (a dead stderr) is dropped, and the warm-up goes on.
- `queue.plan_add`, reached from `action_blocker` for accepted unqueued rows, still lists the
  campaigns itself. It is shared with the writers and is unchanged.
- Existing tests that start a real server now wait for the first snapshot
  (`test_dashboard_serve_cli.wait_loaded`). Any other client that reads right after a restart
  gets the `503` loading answer too.
- The `load_tasks` test also covers `_refresh_backlog` and the `runner_draining` ready count.
- `roadmap_view.build` three times in one process on the live config, base (`30395f12`) and branch
  back to back on the same host, both with this worktree's `docs/specs` as `specs_dir`, in seconds:

  | run | base | branch | load average (1 min) |
  |---|---|---|---|
  | 1 | 25.06, 7.24, 7.43 | 16.23, 1.81, 1.94 | 10.8, 9.5 |
  | 2 | 8.03, 5.74, 5.49 | 16.00, 1.94, 1.89 | 9.9, 10.2 |

  The second build takes 1.81–1.94 s against 5.74–7.24 s, under half. The first build in a
  process is not a goal of this spec and varied too much between runs to compare.

## Rollout / migration

No data moves. The dashboard restarts itself on the merge. A page loaded before the merge treats a
loading answer as a failed poll until it is reloaded.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the affected tests pass at the close gate; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

### Test record (Definition of done: one manual step still owed)

The tick on "manual steps performed" covers only the step that can run before the merge, the
`roadmap_view.build` timing. **The after-merge check has not been run and is still owed:** open
the page during the restart, and time `/api/roadmap` and `nw queue status`.

## Open questions

None.
