---
id: SPEC-0697
title: "Queue reads: terminal campaign index and incremental evidence caches"
short_title: "Incremental queue reads"
status: done
owner: user
created: 2026-12-26
source_idea: none
tags: [performance, queue]
parent: SPEC-0694
---

## Context

Owned files: `src/nightwright/agentic/{store,queue}.py`, the backlog view code, `forecast`, the
roadmap modules, `waits` and `gate_stats`, their tests, and switching the remaining agentic YAML
reads to the shared helper (not `personas`, `persona_registry` or `events`). Findings:

1. `store.list_campaigns` (store.py:519) [:532] parses 476 `state.json` files (27 MB, 0.6 s) to
   find 4 live campaigns; `_STATE_CACHE` (:499) lives only in the process and pickles each state.
2. `queue_payload` lists campaigns twice (queue.py:10035 [:10038] and `backlog_view` :1816 [:1817]).
3. `_last_seq` (store.py:399 [:400]) reads the whole ledger.
4. `queue forecast` (8.8 s), `queue roadmap` (12.1 s), `campaign waits` (6.2 s) and `gate stats`
   (2.3 s, 5,965 opens) parse `events.jsonl`, `runner.jsonl` and every ledger or gate file each run.
5. YAML is still read with `yaml.safe_load` in `queue.py`, `model_sets`, `cursor_map`,
   `project`, `persona_defs`, `pi_map`, `tiers`, `spec_review` and `worker_host_config`.

[SPEC-0687](./0687-fast-cli-and-watchers.md) left `queue status` at about 1.6 CPU s and named the
on-disk index of terminal campaigns as what is missing. Prototype and profiler are in the session
scratch directory (`files/store_bench.py`, `var.py`, `prof.py`).

## Goals / Non-goals

**Goals**
- `queue status` work after imports near 0.1-0.2 CPU s (a target, not a test limit).
- The reporting commands fold in only new data.

**Non-goals**
- Moving or archiving campaign directories, or changing the store's file formats.
- Changing what the commands report.

## Decision

An on-disk index of terminal campaigns, one listing per payload, tail reads for `_last_seq`, and
evidence caches keyed by file identity and byte offset.

## Design

**Common rules** (from [SPEC-0694](./0694-speed-the-nw-cli-on-large-data.md)): output
unchanged unless stated; a corrupt, missing, locked or old-version cache falls back to the source
files and never fails the command; writes are atomic; the schema or parser version is in the cache
file name; Python 3.12 keeps working.

As shipped:

- **`agentic/readcache.py`** (new): every cache is a JSON file
  `<cache_dir>/reads/<name>-v<version>-<hash of the source path>.json`. A config without a
  `cache_dir` caches nothing. It also holds the incremental JSONL fold (lines and gaps counted as
  `history._jsonl` counts them, validity by `jsonl_tail.checkpoint`).
- **Terminal index:** `{campaign dir: [mtime_ns, size, inode, state, project, spec_id, idea_id]}`,
  terminal campaigns only. An entry whose signature matches lets `list_campaigns` reject the
  campaign without reading it; a campaign that passes the filters is read from its file. The
  inode is in the signature because `state.json` is replaced atomically.
- **Idea lookups:** `list_campaigns` takes `idea_id` (case ignored), and the `after: IDEA-n`
  readiness check uses it, so it no longer parses every terminal campaign of the project.
- **Copies:** `marshal` replaces the pickle round trip for the in-process copies.
- **One listing:** `queue_payload` lists once, filters `project` and `state` in memory and passes
  the listing to `backlog_view(campaigns=...)`. Dependency lookups by spec or idea id are still
  separate, filtered calls.
- **`_last_seq`:** the highest `seq` among the last 16 records that have one, read from the end.
  The last record alone would let a foreign last line send `seq` backwards.
- **Journals:** `runner.jsonl` keeps the lifecycle rows (and the time of the row before each
  `start`, which dates a silent restart) and the malformed-timestamp gaps; `events.jsonl` keeps
  the `red_main*` rows.
- **SPEC-0705's in-memory log reader** (`waits._Log`) landed on main while this was built and is
  replaced by the kept extract: a new process spends about 11 ms on the two journals instead of
  270 ms. What SPEC-0705 promises stays: only added lines are read, an equal value stays the same
  object, and builds on several threads take turns.
- **Campaign evidence** (`waits._read`, used by waits and forecast): one file per campaign with
  the ledger events cut to the keys that are read, and the run rows cut to `persona`,
  `started_at`, `duration_s`, `status` plus their gaps. Run rows are rebuilt for one campaign
  when its `state`, its run or transition events or the signature of a `run.json` or
  `result.json` changes. `forecast.build` removes the files of vanished campaigns.
- **Gate stats:** one file of rows keyed by gate file signature, with the `project` of each
  `state.json` and `job.json`; vanished files drop out.
- **Roadmap:** `queue roadmap` takes specs from `specmeta.read_spec` and idea headings from
  `identity.file_idea_heads`, both kept in the file index (SPEC-0700). Only a spec that does not
  parse is read again on each run.
- **One scan per command:** `store.one_listing` holds one campaign scan; states are parsed when a
  caller asks for them, and lookups by idea, spec or passed check use the filter keys. The queue
  commands had grown to about 44 scans each. A caller's own campaign list (SPEC-0744) is used as is.
- **Slim listing:** `list_campaigns(slim=True)` may leave the `BULKY` report fields out of finished
  campaigns, and takes those states from one cache file. Roadmap, forecast, waits and the identity
  index use it. Those fields are nine tenths of 50 MB of states.
- **What is still opened:** the states of live campaigns, and each needed ledger to check that its
  end has not moved.
- **YAML:** `yamlio.safe_load` in place of `yaml.safe_load`; same errors.

## Alternatives considered

- **Keep a daemon with the state in memory** - another process to supervise.
- **Move terminal campaigns to an archive** - a data move on a live system.

## Acceptance criteria

- [x] With an index present, a listing parses only live, new or changed `state.json` files.
- [x] A deleted, corrupt or other-version index gives the same listing and is rebuilt.
- [x] `queue_payload` calls `list_campaigns` once (filtered dependency lookups aside).
- [x] `_last_seq` reads a bounded tail of a well-formed ledger.
- [x] A second run of forecast, roadmap, waits and gate stats on unchanged data parses no source
      record again; after an append only the new lines are parsed.
- [x] JSON of `queue status`, forecast, roadmap and gate stats equals the previous code on the same
      data, apart from times that move by nature.
- [x] No `yaml.safe_load` is left under `agentic/` outside the excluded modules.

## Test plan

- **Automated tests:** counting tests (state parses, ledger bytes, records folded) over a synthetic
  store; index corruption, version and staleness; truncation and replacement of a log; old-versus-new
  equality of the four JSON outputs.
- **Manual verification:** on real data read-only (`uv run nw ...` with `NW_CACHE_DIR` under a
  scratch directory), one heavy command at a time, compare CPU time and JSON before and after.
- **Regression guard:** existing store, queue, forecast, roadmap, waits and gate-stats tests.

Executed: `tests/test_incremental_reads.py` (new). With the direct tests of the edited modules,
1523 passed and 3 failed only because `TMPDIR` was inside the repository (all 3 pass with it
outside). After the later idea filter, 145 passed in the files that reach it.

Manual, on real data read-only (a shadow data dir of links, its `forecast/` copied), installed
interpreter with libyaml, load average about 20, CPU user+sys seconds, previous code then new
code with filled caches:

| command | before | after |
| --- | --- | --- |
| `queue_payload` after imports | 1.34 | 0.15 |
| `queue status --json` | 2.7-3.6 | 1.2-2.3 |
| `queue forecast --json` | 8.1-10.2 | 2.2-3.0 |
| `queue roadmap --json` | 8.1 | 7.4 |
| `projects waits Meta-Tools --json` | 9.4-10.8 | 2.7-3.0 |
| `gate stats --json` | 2.9-3.2 | 1.2 |

Checked again on 2026-12-29, after the one-scan and slim listing changes, CPU seconds on the real
data (best of two or three runs, live queue):

| command | before | after |
| --- | --- | --- |
| `queue status` | 1.49 | 0.79 |
| `queue roadmap` | 2.73 | 1.62 |
| `queue forecast` | 2.70 | 1.08 |
| `projects waits Meta-Tools` | 1.80 | 1.14 |
| `gate stats` | 0.44 | 0.43 |

A repeated `queue roadmap` parses no spec and opens 37 `state.json` files instead of 808. With old
and new code on the same specs and the same clock, the forecast, waits and roadmap JSON are identical.

The first run with empty caches costs about what it did before (`queue forecast` 7.4,
`projects waits` 5.2, `gate stats` 4.1). Outputs match the previous code: waits of all 488
campaigns with a fixed `now` are identical, `gate stats` and `queue roadmap` JSON are identical,
`queue status` and `queue forecast` differ only in values that move with time.

## Rollout / migration

No data move.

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
