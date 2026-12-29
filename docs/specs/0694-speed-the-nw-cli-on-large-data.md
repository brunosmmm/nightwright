---
id: SPEC-0694
title: "Speed the nw CLI on large data"
short_title: "nw CLI speed"
status: done
owner: user
created: 2026-12-26
source_idea: none
tags: [performance, cli]
kind: epic
depends_on: [SPEC-0687]
---

## Context

On the real data set (93 MB of events, 476 campaigns, 88 MB of ledgers, about 700 spec files, 87
org files) common `nw` commands cost seconds of CPU: startup about 1 s, `hub` 42.7 s,
`ideas` 23 s, an event append 3 s, `spec_lint` 25 s. [SPEC-0687](./0687-fast-cli-and-watchers.md)
removed part of it and left targets unmet. The rest spans several independent areas, so it is one
epic with six children, built directly rather than through the queue.

## Goals / Non-goals

**Goals**
- Each command costs what it needs: no repeated parses, no full reads for new data.
- Same output as before.

**Non-goals**
- SQLite or any cache as the source of truth; a daemon; moving queue data.
- Compacting or pruning real data.

**Narrowing earlier non-goals.** [SPEC-0652](./0652-nw-idea-commands-take-about-20-s-each-every-call.md)
ruled out replacing or patching orgparse, any database or index, and work on import and startup
time. It was right for that change (fast named-idea commands). Measurements show that what remains
is exactly there: orgparse's heading pattern backtracks, every command pays startup, and even the
fixed file path loads hub data in 646 ms against 53 ms from an index. This epic therefore narrows
those three non-goals: startup (SPEC-0698), a derived, disposable index (SPEC-0700) and in-place
wrapping of orgparse functions with identical results (SPEC-0696; SPEC-0687 already began it). It
also narrows SPEC-0687's non-goal of no cache on disk between commands (SPEC-0697, SPEC-0700), with
stale data ruled out by validation on read. SPEC-0652 and SPEC-0687 are left unchanged.

## Decision

Keep the file formats as the source of truth. Read only what is new or changed, parse once, import
on demand, and finally index ideas and specs.

## Architecture / cross-cutting design

- `nightwright.yamlio.safe_load`: `CSafeLoader` when available and safe (bounded nesting, no tabs),
  `SafeLoader` otherwise; same results and `yaml.YAMLError` messages. `specmeta.load_yaml` is it.
- `nightwright.jsonl_tail`: `last_record(path, accept=)` backwards from the end, tolerating a
  truncated or malformed tail; `read_from(path, offset)` yielding `(record, end_offset)` for
  complete lines; `checkpoint(path, offset)` / `unchanged(path, mark)` detecting replacement,
  truncation and rewrite of an append-only file. Records are JSON objects.
- Caches and indexes are disposable: corrupt, missing, locked or old-version ones fall back to the
  source files and never fail a command; writes are atomic; the schema or parser version is in the
  file name so different installs coexist.
- Long-lived processes revalidate by stat. Python 3.12 keeps working.

Both helpers and their tests (`tests/test_yamlio.py`, `tests/test_jsonl_tail.py`) ship with these
specs, before the children.

## Breakdown / sub-specs

- [x] SPEC-0695 - event log, followers and conductor pings
- [x] SPEC-0696 - ideas and specs reads
- [x] SPEC-0697 - queue side reads
- [x] SPEC-0698 - startup
- [x] SPEC-0699 - spec lint and numbering
- [x] SPEC-0700 - derived SQLite index (after the other five are merged)

Sequencing: the first five own separate files and go in parallel; SPEC-0700 follows their merge.

## Acceptance criteria

- [x] Every child is done.
- [x] JSON output of the measured commands equals the previous code's on the same data, times that
      move by nature aside.
- [x] CPU time per measured command, before and after, is recorded in this spec.

## Test plan

- **Integration/e2e tests:** on one data set, capture JSON of `hub`, `next`, `ideas`, idea search,
  `queue status`, forecast, roadmap and gate stats before and after; they must be equal, timestamps
  and ages aside.
- **Manual verification:** measure CPU per command (also `--help`, an event append and an idle poll
  on a synthetic copy, `spec_lint`, `spec reserve` scan) before and after, alternating, and record
  the table here. Never run state-writing commands on the live data dir.

**CPU seconds on the real data, 2026-12-26.** Before: the installed `nw` that day; after: the installed
`nw` once this landed on main, best of two runs. The data grew a little in between.

| Command | Before | After |
|---|---|---|
| `nw --help` | 0.97 | 0.19 |
| `nw idea --help` | 0.52 | 0.16 |
| `nw hub --json` | 6.73 | 0.90 |
| `nw next` | 7.24 | 2.45 |
| `nw ideas` | 8.46 | 2.49 |
| `nw queue status` | 2.33 | 1.10 |
| `nw queue forecast` | 7.67 | 1.21 |
| `nw queue roadmap` | 8.97 | 2.01 |
| `nw spec check-numbers` | 2.81 | 1.44 |
| `spec_lint` | 22 to 30 | 8.0 (measured before the last merges) |
| event append | 3.28 | under 0.001 |
| digest per `herdr watch` refresh | about 14 | 0.06 |

**2026-12-29.** Before: main that day, where queue commands had grown to about 44 campaign scans
each; after: with SPEC-0696 and SPEC-0697 finished. CPU seconds, best of two or three runs:

| Command | Before | After |
|---|---|---|
| `nw hub --json` | 0.47 | 0.44 |
| `nw next` | 1.84 | 1.17 |
| `nw ideas` | 1.44 | 0.79 |
| `nw queue status` | 1.49 | 0.79 |
| `nw queue forecast` | 2.70 | 1.08 |
| `nw queue roadmap` | 2.73 | 1.62 |

JSON of `hub`, `next`, `ideas`, idea search, `queue status`, forecast, roadmap and gate stats was
compared between that main and the new code on the live data. All are equal, times aside; forecast
was compared at a fixed clock, and roadmap between two runs of the old code, because the queue moves.

## Rollout / sequencing

Helpers, then SPEC-0695 to SPEC-0699 merged, then SPEC-0700. Each child is useful alone.

## Split remainders

None.

## Definition of done

- [x] All child specs `done`, `superseded` or `rejected`, not all rejected.
- [x] Integration test plan executed.
- [x] Acceptance criteria met; epic body reflects what shipped.
- [x] `docs/LEDGER.md` regenerated.

## Open questions

None.
