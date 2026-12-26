---
id: SPEC-0695
title: "Event log: append, idle poll and followers read only what is new"
short_title: "Event log reads only new data"
status: accepted
owner: user
created: 2026-12-26
source_idea: none
tags: [performance, events]
parent: SPEC-0694
---

## Context

`events.jsonl` is 93 MB / 22,096 events. Owned files: `src/nightwright/agentic/events.py`, the
event followers, the conductor ping consumers (`agentic/quiet.py`, `tui/agentic_model.py`, and
`herdr_watch.py:145`) and their tests. Measured (line numbers from before SPEC-0687; current ones
in brackets):

1. `_last_id` (events.py:256) [:314] parses the whole file on every append under `events.lock`
   (3.1-3.3 s CPU).
2. `read_since` (:356) [:420] parses everything (3.5 s) even when nothing is new;
   `federation_rows` (:793) [:872] likewise. `read_id` [:380] scans from the start.
3. `sync` / `_project` (:1135, :471) [:1206, :543] parse all 476 ledgers (88 MB) every 2 s poll
   while holding the lock.
4. `watchdog_checks` (:989) [:1060] takes 1-3 s and runs under the lock.
5. `conductor_ping` (:774, `ping_digest` :829 [:900], :878 [:949]) is 93% of the bytes: it embeds
   `revise_pending` and `parked` in full every 10 minutes.
6. The `events.lock` wait (:243) [:244] is unbounded.

[SPEC-0687](./0687-fast-cli-and-watchers.md) added a per-process line index (`_index_rows`) and an
in-process ledger signature map (`_LEDGER_READ`). Both help a follower after its first poll; a
one-shot process, and a restarted follower, still pay the full parse.

## Goals / Non-goals

**Goals**
- An append and an idle poll cost what is new, in a fresh process too.
- Exactly-once projection is kept across crashes, truncation and replacement.

**Non-goals**
- Compacting or rewriting the existing log (`federation_host.py:50` reads by byte offset, and with
  tail reads the old size no longer matters).
- Changing event types, ids or the follower CLI.

## Decision

Read the log from the end or from a byte offset through `nightwright.jsonl_tail`, persist
per-ledger positions with the projector state, move expensive reading out of the lock, shrink new
pings and bound the lock wait.

## Design

**Common rules** (from [SPEC-0694](./0694-speed-the-nw-cli-on-large-data.md)): output
unchanged unless stated; a corrupt, missing, locked or old-version cache falls back to the source
files and never fails the command; writes are atomic; the schema or parser version is in the cache
file name; Python 3.12 keeps working.

- **Last id:** `jsonl_tail.last_record` with an `accept` for an integer `id`; a truncated or
  malformed last line is skipped and the backwards read degrades to a full scan.
- **`read_since`:** ids are monotonic, so seek backwards until an id at or below `after_id`, or
  resume from a saved byte offset (`read_from`). `checkpoint` / `unchanged` detect a replaced or
  truncated file and restart from 0. The SPEC-0687 index may be replaced or kept for repeat
  reads, but must not force a full parse on first use. `federation_rows` and `read_id` likewise:
  a fresh process must not parse the whole log to answer them (cache the extracted rows by file
  checkpoint in the cache dir if the backwards read cannot bound it).
- **Projection:** the projector state stores, per campaign, the ledger's signature, size and
  offset next to `seen`. Only grown ledgers are read, from the offset. A changed identity or a
  shrunk file reads from 0 and `seen` (ledger `seq`) filters. State is saved after the appends;
  a crash in between must not append a second event, so on recovery events already in the log
  tail with the same `(campaign, source.ledger_seq)` are skipped.
- **Watchdog:** do the expensive reads before taking the lock, then re-check under the lock what
  exactly-once needs (`conditions`, and any state that a concurrent sync may have moved). If that
  cannot be made safe, keep it under the lock and make its reads incremental.
- **Ping:** `data` stores counts and ids for `revise_pending` and `parked`, with a bounded id list
  and the true count. `quiet.py`, the TUI panel and `herdr_watch` accept old and new shapes (the
  log holds both).
- **Lock:** non-blocking retry with a deadline long enough never to trip in normal use (default
  120 s), then a clear error naming the holder where known (the holder writes pid and command
  into the lock file). The runner and followers catch it and retry; they do not exit.

## Alternatives considered

- **Compact the log** - moves bytes under readers that hold offsets; not needed with tail reads.
- **A database for events** - changes the source of truth and federation.

## Acceptance criteria

- [ ] An append on a log of N events parses a bounded number of lines, independent of N.
- [ ] An idle poll in a fresh process parses no more than a bounded number of event lines and
      reads zero unchanged ledgers; a poll after one ledger grew reads only that ledger's new bytes.
- [ ] A truncated or malformed log tail does not repeat or lower an id.
- [ ] Truncating or replacing the log or a ledger is detected and nothing is projected twice or
      lost, including a crash between append and state save.
- [ ] A new `conductor_ping` has no full `revise_pending` / `parked` rows and a bounded id list;
      consumers give the same result for old and new shapes.
- [ ] A held lock past the deadline raises an error naming the holder; a follower and the runner
      retry and survive.
- [ ] No expensive watchdog read happens under the lock, or those reads are incremental, and each
      watchdog condition still fires once.

## Test plan

- **Automated tests:** counting tests (lines parsed, ledgers opened, bytes read) for append and
  idle poll; tail, truncation, replacement and crash-before-save cases; two concurrent syncs;
  old and new ping shapes in `quiet` and the TUI model; lock deadline with a holder process,
  waiting with `tests/waits.py`. Existing event tests and `tests/test_speed_caches.py` pass.
- **Manual verification:** on a synthetic copy of the agentic directory only (`nw queue events`
  writes state); compare CPU per append and per idle poll.
- **Regression guard:** the same event stream from the same ledgers, old code against new.

## Rollout / migration

Old projector files lack the new keys: the first sync reads every ledger once. Old pings stay in the log. Followers pick the code up through their code watch.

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
