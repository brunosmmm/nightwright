---
id: SPEC-0700
title: "Derived SQLite index for ideas and specs, org and markdown stay the source"
short_title: "Derived idea and spec index"
status: accepted
owner: user
created: 2026-12-26
source_idea: none
tags: [performance, specs, org]
parent: SPEC-0694
depends_on: [SPEC-0695, SPEC-0696, SPEC-0697, SPEC-0698, SPEC-0699]
---

## Context

After the other five children, `hub`, `next`, `ideas`, idea search and id lookup still parse the
files in every process. Org and markdown files stay the source of truth. Benchmarks: hub data load
53 ms from an index versus 646 ms from files with the fixes; id lookup 1.1 ms; full-text search
1.8 ms; validating all files by stat 38 ms; database 8 MB.

## Goals / Non-goals

**Goals**
- Serve `hub`, `next`, `ideas`, idea search and id lookup from a derived index.
- Never show data older than the files.

**Non-goals**
- SQLite as the source of truth; moving queue data; a daemon.
- Splitting `ideas-archive.org` by month.

## Decision

A disposable SQLite database in the cache dir, validated against the files on every read, with a
fallback to the files on any error.

## Design

**Common rules** (from [SPEC-0694](./0694-speed-the-nw-cli-on-large-data.md)): output
unchanged unless stated; a corrupt, missing, locked or old-version cache falls back to the source
files and never fails the command; writes are atomic; the schema or parser version is in the cache
file name; Python 3.12 keeps working.

- Built after [SPEC-0695](./0695-event-log-reads-bounded-by-what-is-new.md) to
  [SPEC-0699](./0699-spec-lint-and-spec-numbering-run-fast.md) are merged, on top of the SPEC-0696
  repository.
- Stdlib `sqlite3`, WAL, schema and parser version in the file name, rows keyed by checkout path so
  worktrees do not mix.
- On read compare `(mtime_ns, size)` of every source file; update changed, new and removed files in
  one short transaction. A file written within one timestamp tick of the read is not stored (as
  SPEC-0652). Config that shapes a row (org keywords) is part of the key.
- Any `sqlite3` or decode error, or a lock held past a short busy timeout, falls back to the files;
  a corrupt database is deleted and rebuilt.
- Search results match current semantics. Use full-text search only if it is equivalent (substring
  and case rules included); otherwise match in SQL or in Python over the indexed text.
- SPEC-0652 made a database or index a non-goal; this spec changes that on purpose.

## Alternatives considered

- **SQLite as the source of truth** - loses hand editing and git history of org and specs.
- **A daemon holding the data** - supervision and staleness for little gain over 38 ms.
- **The per-file JSON caches only** - every command still loads and scans all of them.

## Acceptance criteria

- [ ] With a current index, `hub`, `next`, `ideas`, idea search and id lookup parse no org or spec
      file; after one edit only that file is parsed.
- [ ] An edit, addition or removal is visible on the next command.
- [ ] Two checkouts with different specs get their own rows.
- [ ] A missing, corrupt, locked or other-version database gives the same output as the files.
- [ ] Output, including search hits and their order, equals the file path's.

## Test plan

- **Automated tests:** parse counters; invalidation cases; two checkouts; corrupt, locked and
  version-bumped database; a search corpus compared with the file implementation (case, substring,
  punctuation, unicode).
- **Manual verification:** on real data read-only (`uv run nw ...` with `NW_CACHE_DIR` under a
  scratch directory), one heavy command at a time, compare CPU time and JSON before and after.
- **Regression guard:** the SPEC-0696 equality tests run with and without the index.

## Rollout / migration

Built on first use; deleting the cache dir is a full rollback of the data.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated.

## Open questions

None.
