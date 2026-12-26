---
id: SPEC-0697
title: "Queue reads: terminal campaign index and incremental evidence caches"
short_title: "Incremental queue reads"
status: accepted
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

- **Terminal index:** in the cache dir, version in the file name, keyed by campaign path with
  `(mtime_ns, size)` of `state.json`, holding what the listings need. Live campaigns are always
  parsed. Only TERMINAL ones are indexed; an entry whose signature differs is re-read. A caller
  that needs the whole state of a terminal campaign gets it from the file. Avoid the pickle
  round trip for copies.
- **One listing:** `queue_payload` passes its rows to `backlog_view`; when `project` or `state`
  filters are set the backlog still covers every queued campaign, so filter from one unfiltered
  listing.
- **`_last_seq`:** `jsonl_tail.last_record` with an `accept` for a usable `seq`; same answer as
  today on a truncated or foreign last line.
- **Evidence caches:** store the extracted rows (not the raw records) per source file with a
  `jsonl_tail.checkpoint`; read new lines with `read_from`; a failed `unchanged` rebuilds that
  file's entry. Whole-document files (gate results) are keyed by `(mtime_ns, size)`. Entries of
  vanished files are dropped. Rows that depend on the clock are computed after the cache.
- **YAML:** `yamlio.safe_load` in place of `yaml.safe_load`; same errors.

## Alternatives considered

- **Keep a daemon with the state in memory** - another process to supervise.
- **Move terminal campaigns to an archive** - a data move on a live system.

## Acceptance criteria

- [ ] With an index present, a listing parses only live, new or changed `state.json` files.
- [ ] A deleted, corrupt or other-version index gives the same listing and is rebuilt.
- [ ] `queue_payload` calls `list_campaigns` once.
- [ ] `_last_seq` reads a bounded tail of a well-formed ledger.
- [ ] A second run of forecast, roadmap, waits and gate stats on unchanged data parses no source
      record again; after an append only the new lines are parsed.
- [ ] JSON of `queue status`, forecast, roadmap and gate stats equals the previous code on the same
      data, apart from times that move by nature.
- [ ] No `yaml.safe_load` is left under `agentic/` outside the excluded modules.

## Test plan

- **Automated tests:** counting tests (state parses, ledger bytes, records folded) over a synthetic
  store; index corruption, version and staleness; truncation and replacement of a log; old-versus-new
  equality of the four JSON outputs.
- **Manual verification:** on real data read-only (`uv run nw ...` with `NW_CACHE_DIR` under a
  scratch directory), one heavy command at a time, compare CPU time and JSON before and after.
- **Regression guard:** existing store, queue, forecast, roadmap, waits and gate-stats tests.

## Rollout / migration

No data move.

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
