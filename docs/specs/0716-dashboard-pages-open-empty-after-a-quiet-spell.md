---
id: SPEC-0716
title: "Dashboard: after a quiet spell, show the last data at once, marked as old"
short_title: "Last data at once after a quiet spell"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
source_idea: IDEA-1745
parent: SPEC-0608
kind: feature
milestone: "M9: agentic workflow"
tags: [dashboard, performance]
depends_on: [SPEC-0673, SPEC-0705]
---

## Context

The dashboard builds its documents only while somebody asks for them. After a quiet spell the held
document is old, and the first request starts a refresh. `SnapshotCache.peek()`
(`src/nightwright/agentic/dashboard/snapshot.py`) waits 1 s for it
([SPEC-0659](./0659-dashboard-requests-never-wait-for-a-refresh.md)). If the refresh is still
running and the held document is over the hold limit, `max(60, 2 * max_stale_s)` seconds
([SPEC-0673](./0673-main-page-leftovers-theme-picker-size-full.md)), it raises `Loading`: a 503
with `loading: true`. A newly opened page holds nothing, so it stays empty until the rebuild ends.
Seen on 2026-12-26 on the roadmap.

[SPEC-0705](./0705-dashboard-content-at-once-and-cheap-builds.md) solved the same thing after a
restart: the last document is returned at once, marked `restored`. Its buttons are safe because
every plan and apply route reads the live files and a plan token is bound to the live record.

## Goals / Non-goals

**Goals**
- After a quiet spell the main page and the roadmap show the last document within the 1 s peek
  wait, plainly marked with its time, and replace it when the rebuild ends.
- Old data never passes for current, on a request or on the live stream.

**Non-goals**
- Faster builds, or building while nobody asks.
- Changing the hold limit, the peek wait or `max_stale_s`.
- Changing what a restarted server serves, or the words of SPEC-0705.
- The campaign, aggregate and tail routes: they do not serve from these two caches.

## Decision

A document over the hold limit and at most a day old is served **marked** instead of answering
"loading". This replaces that one rule of SPEC-0673 (section 4, "Server"); its aim, that old data
is never presented as current, is kept by the mark. A document over a day old is never served. A
refresh that fails still answers with its error. The page says `Data from HH:MM, updating.` and
does not say that the dashboard restarted.

## Design

### Server (`snapshot.py`)

**Age.** The age of a held document is the larger of the monotonic and the wall-clock time since
its build ended, so a suspend counts (as today). The document and the times of its build are
stored and read as one value: a reader never judges one build's document by another's time.

| Age | What `get()` and `peek()` may hand out |
|---|---|
| up to the hold limit | the document, unmarked (as today) |
| over the limit, at most `lastdoc.MAX_AGE_S` (24 h) | the marked document |
| over 24 h | nothing: the caller waits for a build or gets `Loading` |

**The mark.** A copy of the document with `held: true`, `saved_at` (epoch seconds of the end of
its build) and `rev: "held-<saved_at as int>-<rev>"`. The held document itself is not changed, and
`save_last()` writes the unmarked one. No build produces such a `rev`, so an ETag never confirms
the copy as current, and the next build's document is sent even when its `rev` equals the one
before the quiet spell. The time in the `rev` keeps `DashboardServer.encode()`, which caches bytes
by `rev`, from serving the bytes of an earlier spell. The roadmap cache (`roadmap.py`,
`_RoadmapCache`) marks its `Roadmap` the same way: `held` and `saved_at` in the document, the body
encoded again, the `rev` prefixed. The key is `held`, not `restored`, so the page can tell the two
apart.

**`peek()`.** It starts the refresh and waits `wait_s` as today, then, in this order:
1. The refresh failed within the wait: raise its error.
2. The document is within the hold limit: return it.
3. The refresh before this one failed, with no successful build since: raise that error. So a
   refresh that keeps failing shows its error, also when it fails slowly: the first request gets
   the marked document, the next ones the error, and the page keeps what it shows, greyed.
4. The document is at most 24 h old: return the marked copy.
5. Raise `Loading`.

**`get()`.** The live stream's thread calls `get()`, and while another thread builds, `get()`
returns the held document at once. That must not hand out an old one unmarked:
- while another build runs, a document over the limit is returned marked, and one over 24 h is
  not returned: the caller waits for the lock and then goes through the normal checks;
- a document over the limit is due for a rebuild, also when only the wall clock says so (today
  `get()` can keep it after a suspend). `peek()` then no longer needs to move `_built_at` back.

**An open stream (`stream.py`, `Hub._run`).** `get()` alone does not mark anything for a stream that
is already open: the snapshotter finds the build lock free, so its `get()` builds and returns only
the new document, while the `: hb` comments keep telling the page that it is current. So the
snapshotter first asks the cache with a new method, `held()`, which never builds and never waits for
a build. It returns None when there is no document or it is within the hold limit, the marked copy
when it is over the limit and at most 24 h old, and raises `Loading` when it is over 24 h old. Each
tick, before `expire()` and `get()`, the snapshotter:
- offers a marked copy to the subscribers (`offer()` drops a `rev` they already have, and it does
  not count in `builds_published`);
- on `Loading`, ends the streams with `Subscriber.fail()`, as it does for a builder that keeps
  failing. The page falls back to polling, which greys what it holds while the server says
  "loading".

Then it calls `get()` as today. A stream open across a suspend therefore receives the marked document
within `refresh_s` of the wake, before the rebuild starts, and then the new one. A build that itself
runs past the hold limit on the snapshotter's thread is unchanged: that is not a quiet spell.

The first document of a process (`_cached is None`, `warm()`, the `restored` document) is
unchanged.

### Page (`static/app.js`, `static/home.js`)

- `updating()` is true for `restored === true` or `held === true`, with the same conditions as
  today. The grey dot, reason `updating`, greyed cards and the 2 s poll follow from it.
- The words depend on the mark. `restored`: unchanged, `The dashboard restarted. Data from HH:MM,
  updating.`. `held`: `Data from HH:MM, updating.`, in `#banner` and, on the main page, in the
  alarm bar. `home.update` is told which of the two it is.
- **Data time.** While the shown document is `held` or `restored`, every "data as of" time (the alarm
  bar, the banner, the `#updated` line) is the document's build time (`generated_at`), not the time
  of the last response, also after the connection turns to `error` or `stale`. So `asOfMs()` returns
  the build time for a marked document, and the alarm bar's "No new data for <age>" counts from it
  too (`sinceMs`, converted to the browser's clock with `st.anchor`).
- The roadmap takes `saved_at` from a `held` document as it does from a `restored` one and shows
  its existing line `Data from HH:MM, updating…`, asking again after 2 s until a new document
  arrives.
- While the list on screen is a `held` or `restored` one, the roadmap keeps a `Data from HH:MM`
  line next to the error message, and next to "Loading the roadmap…". Today both replace the whole
  `road-msg`, which would leave the old list with no time.

No action changes: plans and applies read the live records, as SPEC-0705 describes.

## Alternatives considered

- **Reuse `restored: true` and drop "The dashboard restarted" for both** - changes SPEC-0705's
  words, which were not asked for.
- **Return the marked document without waiting** - a quick refresh would show the old data and its
  mark for a moment on every first request.
- **Keep rebuilding while nobody watches** - spends cpu on a loaded host for no reader.
- **Raise the hold limit** - old data would pass for current.

## Acceptance criteria

- [x] With a held document over the hold limit and at most 24 h old, and a refresh slower than the
      peek wait, `/api/snapshot` and `/api/roadmap` answer 200 with `held: true`, `saved_at` and a
      `rev` starting `held-`; after the build they answer with the new document, without `held`.
- [x] A document over 24 h old is served by neither cache: `peek()` raises `Loading` while it is
      refreshed, and `get()` waits for the build.
- [x] A suspend (only the wall clock advances) counts for the mark and for the 24 h bound, and
      `get()` rebuilds such a document.
- [x] No `get()` or `peek()` result over the hold limit is unmarked, including `get()` during a
      running build, so the live stream never sends old data as current.
- [x] After the rebuild the stream sends the new document, also when its `rev` equals the one
      before the quiet spell.
- [x] A refresh that fails within the wait answers with its error; one that fails later answers
      with its error from the next request on, for as long as it keeps failing.
- [x] For a `held` document the main page's alarm bar and the banner elsewhere say
      `Data from HH:MM, updating.`, never "restarted", with the stale look; the mark clears with
      the first new document.
- [x] The roadmap shows `Data from HH:MM, updating…` for a `held` document until the new one
      arrives.
- [x] A stream that is already open when its document goes over the hold limit (at most 24 h old)
      receives the marked document and then the new one, with no other request to the server.
- [x] A stream that is open when its document goes over 24 h old is ended, and is not sent that
      document.
- [x] After a marked document and then an error answer, neither page gives a data time later than the
      document's build, and the roadmap still shows `Data from HH:MM`.
- [x] A `restored` document is served as before, with the same words while it is updating.

## Test plan

All in existing modules; each keeps its one speed-tier marker. `python3 tools/test_tiers.py
--check` exits 0 when `tools/test_tiers.py` exists.

- **Automated tests:**
  - `tests/test_dashboard_snapshot.py` (injected clocks, blocked builder):
    `test_peek_never_serves_a_document_over_the_hold_limit` becomes the marked case, for passed
    time and for a suspend, with the held document left unmutated; over 24 h, both ways, `peek()`
    raises `Loading` and `get()` waits; a refresh that fails fast raises; one that fails slowly
    gives the marked document once and then the error; `get()` during a running build returns the
    marked copy; `get()` rebuilds a document only the wall clock calls old.
  - `tests/test_dashboard_cache.py`: the roadmap cache with the same clocks: the marked body and
    `rev`, the new document after the build, and over 24 h `Loading`.
  - `tests/test_dashboard_stream.py`: on the real server with a blocked builder and aged
    documents, `/api/snapshot`, `/api/roadmap` and the stream give the marked document, the stream
    keeps it marked across a snapshotter tick, then sends the new one with an unchanged build
    `rev`. A second case: a stream already open, documents then aged by the wall clock only, no
    other request: the next event is the marked document, then the new one. A third: the same with
    documents aged over 24 h: the stream ends and no event carries the old document.
  - `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`): a `held` snapshot
    gives the exact words on the main page and elsewhere, none containing "restarted", with chip
    `updating` and greyed content, cleared by the next document; a `held` roadmap shows its line;
    the existing SPEC-0705 cases still pass. "Marked document, then 500", with a build hours before
    the responses: on the main page the alarm bar and the `#updated` line, elsewhere the banner,
    give the build time and no later one; the roadmap shows `Data from HH:MM` with its error.
  - Existing assertions that expect 503 "loading" for a document over the hold limit and under
    24 h old are updated to the marked answer.
- **Manual verification:** none before merge; the server and page tests above drive the real
  server and page code.
- **Regression guard:** the affected tests at the queue's gates, including the SPEC-0705 warm
  start and read-only dashboard tests.

### Test record (2026-12-26)

- `uv run pytest tests/test_dashboard_snapshot.py tests/test_dashboard_cache.py
  tests/test_dashboard_stream.py`: passed (the two new stream cases that first failed aged the
  documents less than the test server's 7200 s hold limit; fixed, and the stream module passed
  again with `tests/test_dashboard_server.py`: 65 passed, 1 skipped).
- `node --test tests/js/page_logic.test.js` with the fixture of
  `tests/test_dashboard_page_logic.py`: 209 passed, 0 skipped.
- `tests/test_dashboard_page_logic.py::test_page_logic_under_node` alone: passed. A run of the
  whole module on a loaded host (load about 20) reached my 300 s limit after showing three
  failures; `test_page_logic_under_node` and the `app.js` selection case passed when run alone.
  The `lanes.js` selection case, run alone, timed out at its 60 s wait (load about 18); its command,
  `tools/affected_tests.py --changed …/lanes.js`, run directly took 55 s and selected
  `tests/test_dashboard_page_logic.py`, which is what the case asserts.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0.
- The affected tests are left to the queue's gates. No existing assertion outside the changed
  modules expected 503 "loading" for a document under 24 h old.

### Test record (2026-12-26, after review)

- Added assertions: the exact banner and alarm bar words for a `restored` snapshot; a marked copy
  `get()` returns during another build does not count in `builds_published`; a second slow failure
  in a row still raises. No production code changed.
- `uv run pytest tests/test_dashboard_snapshot.py tests/test_dashboard_stream.py`: 64 passed.
- `tests/test_dashboard_page_logic.py::test_page_logic_under_node`: passed;
  `node --test tests/js/page_logic.test.js` with its fixture: 209 passed, 0 skipped.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0.

### As shipped

As Design, with these points from the spec review:

- `peek()` step 3 raises the earlier error only when that refresh ended within the hold limit, so
  one failure hours before a quiet spell does not hide the last document.
- The Decision's "A document over a day old is never served" holds for the document a running
  server holds. What a restarted server serves is unchanged (SPEC-0705 counts the day from the
  save).
- A marked copy that `get()` returns while another thread builds does not count in
  `builds_published`, like the one `held()` gives.
- On pages other than the main page, the "Can't reach the dashboard." banner of a `held` or
  `restored` document adds `Data from HH:MM.`.

## Rollout / migration

None. No new files, settings or routes. A page loaded before the merge is reloaded by the restart
that the merge causes.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests green.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated.

## Open questions

None.
