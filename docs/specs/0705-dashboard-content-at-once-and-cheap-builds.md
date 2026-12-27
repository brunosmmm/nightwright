---
id: SPEC-0705
title: "Dashboard: content at once after a restart, and a cheap snapshot build"
short_title: "Fast dashboard restart and build"
status: done
owner: user
created: 2026-12-26
source_idea: IDEA-1715
parent: none
tags: [performance, dashboard]
---

## Context

The dashboard server restarts on every merge to main (84 times so far). Until its first build
ended, `/api/snapshot` and `/api/roadmap` answered 503 and the page was blank under "loading".
Measured on 2026-12-26 with about 490 campaigns and load 24, two builds in one process under
cProfile took 37.5 s and 18.9 s: a profile was resolved for every campaign, closed ones too; the
campaigns were listed 12 times; and every change parsed the whole `runner.jsonl` (16 MB) and
`events.jsonl` (93 MB) again.

## Goals / Non-goals

**Goals**
- Content on screen within 1 s of the server listening again, plainly marked as old.
- Cpu time of a snapshot build: cold under 5 s, warm under 1.5 s, after one changed campaign
  under 1 s. The JSON is the same for the same data, and every cache notices a changed file.

**Non-goals**
- A faster watermark, page or stream; fewer restarts.
- A cheap roadmap build. It gets what it shares with the snapshot and two small savings.

## Decision

The server keeps its last good snapshot and roadmap on disk and serves them, marked, while the
first build runs. A build reads each thing once, reads nothing but the state of a closed campaign
that is not shown, and reads only the new lines of the two logs.

## Design

**Warm start** (`dashboard/lastdoc.py`)
- `agentic/dashboard/last-snapshot.json` and `last-roadmap.json`: `nw.dashboard.last.v1`, mode
  0600, replaced atomically. Written after a build, at most every 30 s, and when the server stops.
  Only the server's cache (`snapshot.serving_cache`) writes them.
- A file is ignored when it cannot be read, is of another schema (its own or the document's), is
  over a day old or is from the future.
- `SnapshotCache.warm()` loads them. Until the first build ends `peek()` returns the loaded
  document in place of raising `Loading`; the stream sends it too, then the new one. A first
  build that fails is an error, as before, not the old document.
- A served one carries `restored: true`, `saved_at` and `rev: "last-<rev>"`. No build produces
  such a `rev`, so an ETag never confirms it as current. This is the one exception to the
  hold limit of SPEC-0673, whose aim (never pass old data off as current) the mark keeps.
- The page uses its stale look (grey dot, greyed cards) with the words "The dashboard restarted.
  Data from HH:MM, updating." and asks again after 2 s. The roadmap says "Data from HH:MM,
  updating".
- Actions do not depend on it: every plan and apply route (answers, parked campaigns, roadmap)
  reads the live files, and a plan token is bound to the live record, so an old button is refused
  or previews the present state.

**Build**
- `queue.read_once(reuse_parsed=True)` now spans the whole snapshot build. Inside it
  `store.one_listing` scans the campaigns once, and `queue.view_profile` resolves a profile once
  per name and project. The next build resolves again, so a changed profile file is seen.
- `queue_payload(brief_terminal=True)`, used by the dashboard payload, gives a closed campaign only
  the fields a delivered row shows: no profile, ledger or spec file is read for it.
- `store.shared_ledger`: a ledger's events, parsed again only when its size, mtime or inode moves.
  At most 256 are kept.
- `waits._Log`: each log is folded as it grows. A file that was replaced, did not grow, or lost the
  last line read at its offset is folded again from the start. Event lines without `red_main`, and
  all but the last of several `tick` lines in a row, are not parsed.
- `waits.row_fields` keeps the fields of a closed campaign until its files, or the drains, stops,
  admissions or red mains, change.
- `identity`: a spec file is parsed again only when its signature moves; the epics each spec and
  idea names are worked out once for all epics; a day stamp is parsed once.

## Alternatives considered

- **Restart less often** - does not help the restarts that remain.
- **Keep the build caches on disk** - faster cold builds, but more state that can be wrong.
- **Serve the old document unmarked** - old data would pass for current.

## Acceptance criteria

- [x] After a restart both documents are served before the first build ends, marked with their
      time, and replaced when it ends.
- [x] An unusable, foreign or over-a-day-old file is ignored; files are mode 0600 and replaced
      atomically; the server writes nowhere else.
- [x] The page says the data's time and that it is updating, and clears it with the first new
      document.
- [x] One build scans the campaigns once and resolves each profile once; a closed campaign outside
      the window costs only its state.
- [x] Unchanged ledgers and logs are not parsed again; changed, rewritten or replaced ones are.
- [x] The JSON equals the old code's on a copy of the live data.
- [x] The cpu targets hold on a copy of the live data when campaigns and logs change (table below).

## Test plan

- **Automated tests:** `tests/test_dashboard_warm_start.py` (file rules, a second server, the
  stream, a failed build, a real restarted process), `tests/test_dashboard_build_cost.py` (counted
  reads, invalidation, logs read as they grow against read whole), `tests/js/page_logic.test.js`
  (the page's words), `tests/test_dashboard_http_readonly.py` and
  `tests/test_dashboard_server_assets.py` (allowed files), `tests/test_dashboard_home_data.py`
  (a delivered ledger is read once, then not again).
- **Manual verification:** old and new code on a copy of the live data: `time.process_time` per
  build and the documents compared; a server on another port, stopped and started again.
- **Regression guard:** the affected tests with guards, and the dashboard integration tests, on the
  worker box.

## As shipped

Cpu seconds (`time.process_time`) in the installed interpreter, old (main at aed86ebd) and new code
alternating on the same copy of the live data (488 campaigns), load 15 to 34, three to five runs:

| Build | Old | New |
| --- | --- | --- |
| snapshot, cold | 9.4 to 11.6 (first run 17.6) | 3.7 to 4.7 |
| snapshot, nothing changed | 2.7 to 3.3 | 0.8 to 0.95 |
| snapshot, one campaign changed | 2.8 to 3.6 | 0.7 to 0.86 |
| snapshot, one campaign and both logs grew | 6.7 to 10.5 | 0.75 |
| snapshot, a spec or org file changed (link map rebuilt) | 5.1 | 1.7 |
| roadmap, cold (after a snapshot) | 3.7 to 4.4 | 3.2 to 3.5 |
| roadmap, again | 3.7 to 4.7 | 2.3 to 2.7 |

A server started on the copy, stopped and started again answered `/api/snapshot` 0.04 to 0.10 s and
`/api/roadmap` 0.07 to 0.14 s after it listened; the new documents followed after 8 to 11 s and 12
to 17 s. The interpreter needs 1.2 to 1.5 s before it listens. The documents of old and new code
were equal, apart from the clock-derived keys that `rev` ignores too.

`tests/test_dashboard_lifecycle.py::test_server_run_writes_only_under_the_dashboard_dir` stopped the
server before its first build ended, and failed once builds were quick enough to finish. It now waits
for the build and allows what SPEC-0692 lets one write: the link cache and new color slots.

The cold history index had no room left under its 30 s budget on the worker (28.8 s alone): whether a
finding was raised again scanned every finding for each finding. It is now counted; that step takes
2.0 s instead of 5.4 s on 60 campaigns, with the same output.

Limits:
- A spec, org or idea file that changed costs 1.7 to 2.2 cpu-s for that one build, over the
  targets: the link map of SPEC-0682 is rebuilt whole. An incremental map is a change of its own.
- The roadmap build stays above 2 cpu-s; it reads every spec and idea.
- A `tick` line with a malformed time that another tick follows, and an event line that is not
  valid JSON but starts with `{` and ends with `}`, are no longer listed as gaps by `nw campaign
  waits`. Neither changes a cause.

## Rollout / migration

None. The first restart onto this code still shows "loading": there is no saved document yet.

### Live check (2026-12-26)

After the 19:04:37 restart the page showed the saved documents at once, under `The dashboard restarted.
Data from 19:04, updating.`, and the roadmap `Data from 19:04, updating…`; fresh data replaced them.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated.
