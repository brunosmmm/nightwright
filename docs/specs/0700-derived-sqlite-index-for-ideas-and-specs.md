---
id: SPEC-0700
title: "Derived SQLite index for ideas and specs, org and markdown stay the source"
short_title: "Derived idea and spec index"
status: done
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
- On read compare the stat signature `(mtime_ns, ctime_ns, size, inode)` of every source file;
  store changed and new files in one short transaction. The listing always comes from the disk, so
  a removed file is never asked for; its rows go at the daily pruning. A file written within one timestamp tick of the read is not stored (as
  SPEC-0652). Config that shapes a row (org keywords) is part of the key.
- Any `sqlite3` or decode error, or a lock held past a short busy timeout, falls back to the files;
  a corrupt database is deleted and rebuilt.
- One module, `nightwright/fileindex.py`, one table: `(kind, path, shape) -> signature, value`. It
  sits under the existing readers, so no command has a second code path.
- Search results match current semantics. Use full-text search only if it is equivalent (substring
  and case rules included); otherwise match in SQL or in Python over the indexed text.
- SPEC-0652 made a database or index a non-goal; this spec changes that on purpose.

## As shipped

- **Kinds of rows:** `spec` (front matter and body, under `specmeta.read_spec`), `enrichment` (an org
  file's Summary, questions and Log per idea, filled as ideas are read, under
  `explore.read_idea_enrichment`), `heads` (the idea scan of `identity.py`, keyed by the state
  keywords) and `links` (the SPEC-0682 link map per specs dir, so two checkouts no longer rebuild
  the one `identity-links.json` slot in turn).
- **Org tasks stay in the SPEC-0652 JSON entries**, which already are a per-file derived cache
  validated by stat and stamped with the parser. Moving them would only have duplicated that code.
  Id lookup (`org.find_tasks_by_id`) now answers from a current entry; a stale file is searched as
  text, as before, so a lookup after an edit does not wait for a full orgparse run.
- **Search** scores in Python over the indexed texts with the unchanged functions. FTS5 was not used:
  its tokens are not the substring, case and punctuation rules of `score_idea_match`.
- **Values** are JSON with tagged dates. A value JSON would change (non-string keys, tuples, lone
  surrogates) is not stored, and that file is parsed each time.
- **Version:** the file name has the schema and a hash of the extracting sources plus the orgparse and
  PyYAML versions. A commit that touches one of them starts a new database (18 MB here, not the
  estimated 8 MB); versions unused for 3 days are deleted. Rows older than 14 days, and rows of
  vanished files, go once a day.
- **Errors:** a busy database (100 ms) is left alone for 30 s in this process, a corrupt one or one
  without our table is deleted under a lock file. Writes are batched and stored at exit. A forked
  child opens its own connection.
- `config.load_config` turns the index on; code that builds its own config runs without it.
  `NW_INDEX=0` turns it off.
- An epic's children are found through the parent id kept with each cached spec
  (`specmeta.spec_parent`), which is the parent-to-children map SPEC-0696 left out.

- Reading orgparse's version through `importlib.metadata` cost about 60 ms per command; it now comes
  from the dist-info directory's name.

**CPU, user+sys seconds, real data, installed Python with libyaml, busy machine** (medians of 3
interleaved runs, warm caches; off and on are the same code; the columns come from two sessions, so
compare within a pair):

| command | project base | all lanes | index off | index on |
|---|---|---|---|---|
| `hub --json` | 6.12 | 1.66 | 2.01 | 1.77 |
| `next` | 8.50 | 4.37 | 5.86 | 4.28 |
| `ideas` | 8.29 | 4.50 | 6.28 | 4.69 |
| `idea search` | 3.68 | 2.19 | 3.91 | 2.34 |
| `queue status` | 4.23 | 2.07 | 3.66 | 2.21 |
| `idea show` (5 runs, after the version fix) | 0.59 | 0.57 | - | - |

The index's own share is smaller than the Context's 646 to 53 ms, which timed only the data load.
With it no source is parsed; what is left is imports, building the rows, and Rich drawing the
750-row table (about three quarters of a profiled `ideas`). `queue status` does not read much through
the index, so its off/on difference is mostly noise. `idea show` gains nothing.

Output with the index off, on and off again was byte-equal on the real data for `hub --json`, `next`,
`ideas`, `ideas --json --all`, `ideas --tree`, `idea search` and `idea show --json`.

## Alternatives considered

- **SQLite as the source of truth** - loses hand editing and git history of org and specs.
- **A daemon holding the data** - supervision and staleness for little gain over 38 ms.
- **The per-file JSON caches only** - every command still loads and scans all of them.

## Acceptance criteria

- [x] With a current index, `hub`, `next`, `ideas`, idea search and id lookup parse no org or spec
      file; after one edit only that file is parsed.
- [x] An edit, addition or removal is visible on the next command.
- [x] Two checkouts with different specs get their own rows.
- [x] A missing, corrupt, locked or other-version database gives the same output as the files.
- [x] Output, including search hits and their order, equals the file path's.

## Test plan

- **Automated tests:** parse counters; invalidation cases; two checkouts; corrupt, locked and
  version-bumped database; a search corpus compared with the file implementation (case, substring,
  punctuation, unicode).
- **Manual verification:** on real data read-only (`uv run nw ...` with `NW_CACHE_DIR` under a
  scratch directory), one heavy command at a time, compare CPU time and JSON before and after.
- **Regression guard:** the SPEC-0696 equality tests run with and without the index.

**Gates 2026-12-26** (worker box, no failure): on the merge with main the full regular, integration
and tui selections and `tests/test_history_perf.py` (GATEJOB-5177, 5175, 5176, 5178); after the
last SPEC-0695 change the affected, integration, tui and history tests (GATEJOB-5181, 5180, 5179,
5182).

## Rollout / migration

Built on first use; deleting the cache dir is a full rollback of the data.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated.

## Open questions

None.
