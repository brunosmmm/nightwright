---
id: SPEC-0755
title: "The dashboard's run page and roadmap answer without waiting for a rebuild"
short_title: "Run page and roadmap answer at once"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1825
parent: none
kind: feature
---

## Context

Measured on the live dashboard on 2026-12-27 with little load:

- `GET /api/campaigns/<cid>` took 1.1 to 3.4 s, also for a finished campaign. About 90 % of it was
  `identity_doc.annotate`: `identity.records_for` builds a whole `identity.Index` (every spec, idea
  and campaign) for one row, and `identity.link_map` checks the signature of all those files.
- `GET /api/roadmap` took 1.0 s in four of six requests. `SnapshotCache.peek` waits up to
  `PEEK_WAIT_S` (1 s) for a refresh before it returns the document it already holds.

## Goals / Non-goals

**Goals**
- The run page's request never waits for the index or for the signature check of a known campaign.
- A request that finds a recent document returns it almost at once.
- After a write from the dashboard the page still shows the result of that write.

**Non-goals**
- A faster `identity.Index`. The snapshot and roadmap builds still use it, on their own threads.
- The snapshot's or roadmap's refresh intervals.

## Decision

The campaign request uses what the server already knows and refreshes it on a thread. `peek` waits
long only when the wait has a purpose.

## Design

- `identity_doc.annotate(cfg, doc, records=None)`. With `records` the document is a campaign's:
  - names come from `link_map(known=...)`, which returns the cached map without the signature check
    when it holds the campaign's spec or idea; a campaign with neither takes
    `identity.last_link_map`, the map this process used last. The snapshot's builds keep both
    current;
  - `epic`, `epic_project`, `waits` and `conflicts` come from `Records`.
- `Records` (one per `DashboardServer`) keeps the last answer per question (campaign, project, spec
  and idea), at most `KEEP` (200) of them. One older than `FRESH_S` (60 s) is returned and looked up
  again on a daemon thread, one per question. The first request for a campaign has no such keys, as
  when the resolver fails; the page reloads an open campaign every 10 s and gets them then.
- `SnapshotCache.peek()` without `wait_s` waits `PEEK_WAIT_S` for a refresh that a dashboard write
  asked for (`expire(wrote=True)`) or when the document is over the hold limit, and else `PEEK_SOON_S` (0.1 s).
- `campaign.build` without `records` (tests, other callers) works as before.

## Alternatives considered

- **Take the names from the snapshot's rows** - the snapshot holds only current campaigns, and the
  run page also opens old ones.
- **Keep one `Index` in memory for all requests** - it goes stale by any file change, and checking
  that is itself 0.4 s.

## Acceptance criteria

- [x] With `records`, the first document has the four names and a later one equals the document
      built without `records`.
- [x] A record is looked up again only when it is `FRESH_S` old, and a campaign that got a spec is a
      new question.
- [x] A resolver that fails leaves the names in place and fails no request.
- [x] `peek()` waits `PEEK_SOON_S` with a recent document, also after the stream's own expiry, and
      `PEEK_WAIT_S` after a dashboard write.
- [x] (post-merge) On the live dashboard, a repeated `GET /api/campaigns/<cid>` and
      `GET /api/roadmap` each take under 0.3 s. Check: time six requests of each with curl, 4 s apart.

## Test plan

- **Automated tests:** `tests/test_identity_documents.py` (criteria 1 to 3) and
  `tests/test_dashboard_cache.py` (criterion 4).
- **Affected existing tests:** the `test_dashboard_*` files, `tests/test_unmerged_spec_names.py`.
- **Manual verification:** time `campaign.build` on the real data, before and after.

### Test record (2026-12-27)

- `campaign.build` for a finished campaign on the real data: 1.0 s warm before, 0.07 to 0.09 s after.
- The ten related test files: 256 passed, 1 skipped, before the new tests were added; then the two
  changed test files: 50 passed.

- First live check: the run page took 0.13 to 0.18 s, the roadmap still 1.0 s in two of six requests.
  With a page open the stream calls `expire()` on every tick, which counted as a write. Now only the
  write route says `wrote`. All `test_dashboard_*` files: 1098 passed, 3 skipped, and one that marks a
  write was changed to say so (it passes).

- Second live check, on 102faaec with a page open: ten roadmap requests took 0.002 to 0.15 s, six run
  page requests 0.13 to 0.18 s. The first request after a server start is slower (1 to 4 s).

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
