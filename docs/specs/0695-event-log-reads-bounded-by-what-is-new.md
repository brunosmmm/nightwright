---
id: SPEC-0695
title: "Event log: append, idle poll and followers read only what is new"
short_title: "Event log reads only new data"
status: done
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

- **Reading the log:** the SPEC-0687 per-process index now covers only the *end* of the log. It
  starts empty at the end and is extended backwards until it holds the id after the reader's
  cursor (ids rise by one), so an append and an idle poll parse one line in a fresh process. The
  newest event is parsed in full, so a damaged line never gives the last id; older lines are
  indexed from their fixed start (`{"schema", "id", "ts", "type"`) with a regex and parsed only
  when returned. A replaced or shrunk file starts the index again. The backwards read lives in
  `events.py`, not in `jsonl_tail.last_record`, because it has to stop at an id and keep rows.
- **`federation_rows`, typed reads, `read_id`, follower lag:** same index. `federation_rows` and
  typed reads from id 0 read the file's bytes but parse only the lines of those types
  (3.1 s -> 0.3-0.6 s CPU), so no disk cache of extracted rows was added. `read_since(last=N)` reads
  only the newest N (TUI event table, `queue events --tail`, conduct-status).
- **Append:** when the log does not end in a newline (a torn write), the new event starts on its
  own line instead of being glued to the fragment.
- **Projection:** the projector file stores per campaign `{sig, offset, tail, seq}` under
  `ledgers`, next to `seen`. An unchanged signature skips the ledger; a grown one is read from the
  offset; a changed identity, a shorter file or a failed tail hash reads from 0 and `seen`
  filters. `log_id` is the last event id at the last save: the first new entry of a sync reads the
  events after it and skips the `(campaign, source.ledger_seq)` pairs already there. A missing or
  corrupt projector file therefore no longer projects history a second time. The file is written
  only when it changed; otherwise its mtime is refreshed (the TUI shows it as "stream synced").
- **Watchdog:** `watchdog_checks` runs before the lock. Under the lock the look is dropped when
  another sync changed `conditions` since (`watch_gen` counts changes), and a new condition whose
  campaign files, or runner lease for runner conditions, moved after the look waits for the next
  sync. Its ledger reads are folded facts (open run, entry time per state, last `gate` /
  `run.end` / non-`wait` entry, last park and note), read from the saved offset and kept in
  `<cache dir>/ledger-facts-v1-<data dir hash>.json`; a broken cache file is ignored.
  `queue.park_view` uses the same facts.
  A crash between firing a *watchdog* event and the save can still repeat that one event, as
  before: such an event carries no ledger seq to recognize it by.
- **Ping:** the digest is also read before the lock. `ping_digest` keeps its full rows for callers
  in the process; `compact_ping` shapes what is stored: `revise_pending: {count, ids}` and
  `parked: {count, undecided, ids, parked_for_s}`, at most 50 ids each, plus `rest`, a hash of the
  ids left out. `parked.ids` are the undecided parks of the conductor, the only ones a consumer
  acts on. `quiet.py`, the TUI panel and `summary_line` normalize both shapes through it, so they
  answer alike; past 50 ids both show `+N more (hash)`, which changes when a hidden id changes.
  `herdr_watch` uses only `ping_digest(...)["counts"]`, so it asks for the digest without the review
  list (`reviews=False`): on real data (356 reviewed specs) 0.06 s of CPU per refresh instead of
  about 14 s. The list itself, still read for a ping and by `nw spec reviews`, asks git once per
  checkout (`specs.one_checkout_lookup`): 3.3 s instead of 13.4 s, same rows. The conductor skill
  names the new shape.
- **Lock:** `_locked` bounds the wait for `events.lock` only (`LOCK_DEADLINE_S` = 120 s, retries
  of 5 to 100 ms); the other lock files that use the helper wait as before. The holder writes
  `pid command` into the file and clears it on release. `EventsLocked` is a `TimeoutError`, thus
  an `OSError`. A follower prints one line on stderr and tries again at the next poll. Projected
  events lose nothing: the next sync catches up. `append` does not give up, because nothing would
  retry its event: past the deadline it names the holder on stderr once and goes on waiting.

## Alternatives considered

- **Compact the log** - moves bytes under readers that hold offsets; not needed with tail reads.
- **A database for events** - changes the source of truth and federation.

## Acceptance criteria

- [x] An append on a log of N events parses a bounded number of lines, independent of N.
- [x] An idle poll in a fresh process parses no more than a bounded number of event lines and
      reads zero unchanged ledgers; a poll after one ledger grew reads only that ledger's new bytes.
- [x] A truncated or malformed log tail does not repeat or lower an id.
- [x] Truncating or replacing the log or a ledger is detected and nothing is projected twice or
      lost, including a crash between append and state save.
- [x] A new `conductor_ping` has no full `revise_pending` / `parked` rows and a bounded id list;
      consumers give the same result for old and new shapes.
- [x] A held lock past the deadline makes `sync` raise an error naming the holder and a follower
      retry; a directly appended event warns with the holder, waits and is not lost.
- [x] No expensive watchdog read happens under the lock, or those reads are incremental, and each
      watchdog condition still fires once.

## Test plan

- **Automated tests:** counting tests (lines parsed, ledgers opened, bytes read) for append and
  idle poll; tail, truncation, replacement and crash-before-save cases; two concurrent syncs;
  old and new ping shapes in `quiet` and the TUI model; lock deadline with a holder process,
  waiting with `tests/waits.py`. Existing event tests and `tests/test_speed_caches.py` pass.
- **Manual verification:** on a synthetic copy of the agentic directory only (`nw queue events`
  writes state); compare CPU per append and per idle poll.
- **Regression guard:** the same event stream from the same ledgers, old code against new.

**Executed 2026-12-26.** `tests/test_events_incremental.py` holds the new cases; conftest gives each
test its own `NW_CACHE_DIR`. On a synthetic copy of 60 campaigns, old and new code produced the same
761 events (without `ts`). With an 81 MB synthetic log an append in a fresh process went from 1.378 s
to 0.001 s CPU, a fresh `sync` from 0.779 s to 0.455 s and a repeat from 0.078 s to 0.030 s.
Read-only on the real 93 MB log, fresh index: `_last_id` and an idle `read_since` 3.15 s to under
0.001 s.

**Gates 2026-12-26** (worker box, no failure): on the merge with main the full regular, integration
and tui selections and `tests/test_history_perf.py` (GATEJOB-5177, 5175, 5176, 5178); after the
last SPEC-0695 change the affected, integration, tui and history tests (GATEJOB-5181, 5180, 5179,
5182).

## Rollout / migration

Old projector files lack the new keys: the first sync reads every ledger once. Old pings stay in the log. Followers pick the code up through their code watch.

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
