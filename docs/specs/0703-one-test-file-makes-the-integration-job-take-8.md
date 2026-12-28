---
id: SPEC-0703
title: "History perf clone: parse each fixture source once and build the 500-campaign data dir once per test run"
short_title: "Faster history perf clone"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
kind: feature
source_idea: IDEA-1711
tags: [testing, perf]
parent: none
---

## Context

`tests/test_history_perf.py` sets the length of the `integration` job (`.nw/project.yaml`), and
every merge waits for that job while main is red. Measured on 2026-12-26 with 31 processes: the
whole job took 7 min 42 s, three setups took 292 to 296 s each, and the next slowest test took
31 s.

There are two causes.

1. The module fixture `scaled_data` calls
   `history_scale.clone_fixture(campaigns=500, records=50_000)`. A module fixture is built once per
   xdist worker that receives one of the module's tests, so the same clone is built three times.
2. `clone_fixture` (`tests/history_scale.py:447`) repeats work for every clone. It re-reads,
   re-parses and re-shifts every file of the source campaign. `_pick_unit` re-reads source ledgers
   for every appended row. Each `_append_*` helper re-reads the file it appends to, to find the
   next sequence number, so the cost grows quadratically with `records`.

A profile on an 8-cpu machine: 20 campaigns with 0 records took 4 s, 20 campaigns with 500
records took 10 s, and 500 campaigns with 0 records took 155 s. The time goes to JSON decoding,
`shift_timestamps`, the id-rewrite walk and `open`.

## Goals / Non-goals

**Goals**

- Each committed fixture source is read, parsed and shifted once per `clone_fixture` call.
- The 500-campaign, 50 000-record clone builds in seconds.
- The clone is built once per pytest run, whatever the number of xdist workers.
- The same arguments give the same bytes as before this change.
- The `integration` job takes under 2 minutes on 24 cpus.

**Non-goals**

- Changing or removing any perf budget, test or xfail marker in `tests/test_history_perf.py`.
- Making the scale smaller (500 campaigns, 50 000 records).
- Changing anything under `src/`, the committed fixture, or `.nw/project.yaml`.
- Changing the warm-path staleness check that the SPEC-0412 xfail names.
- Caching the built clone across pytest runs.

## Decision

`clone_fixture` compiles each fixture source once into an in-memory template and renders every
clone and appended row from it, keeping sequence counters in memory. `scaled_data` builds the data
dir through a new helper that takes a file lock in a directory shared by all workers of one run,
so one worker builds and the others reuse the result. Each worker keeps its own cache dir.

## Design

All changes are in `tests/history_scale.py`, `tests/test_history_perf.py` and
`tests/test_history_scale.py`. `history_scale.py` still imports nothing from `nightwright`.

### Templates

- A template is the transformed text of one source file or one unit row, split into literal
  segments and holes. The holes are the clone id, the date part of a shifted timestamp, and, for
  appended rows, the values that differ per row (`seq`, `id`, `event_id`).
- Compile runs the existing transform once with a zero delta and marker characters in the hole
  positions (`_transform_json` for JSON and parsable JSONL lines; `_replace_cid` then
  `_shift_text_timestamps` for other files and unparsable lines). Compile raises `ValueError` if
  a source already holds a marker character.
- Every delta is a whole number of days, so rendering only replaces the `YYYY-MM-DD` part of each
  normalised timestamp; the time, fraction and offset text do not change. Rendered dates may be
  memoised per `(base date, days)`.
- Rendering is a string join. It does no JSON decoding and no reading of the source.
- Each output keeps its current serialisation, including the indented form of escalation files.
- The hardlink rule stays: a payload equal to the identity campaign's file is placed with
  `place_bytes`; otherwise it is written.

### Parsed sources and counters

- Unit rows are picked once per `(kind, source id)` from sources parsed once, with the same
  search order as `_pick_unit`. A cached unit is never mutated (`_append_mail` today pops
  `__mailbox__` from the dict it is given).
- The next ledger `seq` per clone, decision `seq`, event `id`, mailbox `seq` per file and
  escalation number are computed once from the parsed fixture and then incremented.
- The finding count used by the `records` top-up loop comes from the parsed sources and the number
  of appended rows, not from re-reading the clone ledgers.
- Templates, parsed rows and counters live for one `clone_fixture` call. There is no module-level
  cache.

The signature and errors of `clone_fixture` do not change. `copy_fixture`, `place_bytes`,
`retarget_record` and `shift_timestamps` keep their behaviour.

### One build per run

New helper in `tests/history_scale.py`:

```python
def shared_clone(root: Path, *, campaigns: int, records: int, seed: int = 0) -> Path:
    """Return the clone data dir under `root`, building it if no caller has finished one."""
```

- The data dir, lock file and done marker are under `root`, with names that include `campaigns`,
  `records` and `seed`.
- It holds `fcntl.flock(LOCK_EX)` on the lock file while it checks and builds. If the done marker
  exists, it returns the data dir. Otherwise it removes any partial data dir, calls
  `clone_fixture`, and writes the marker last. A failed or killed build therefore leaves no marker
  and the next caller rebuilds.

`scaled_data` in `tests/test_history_perf.py` picks `root` as
`tmp_path_factory.getbasetemp().parent` when `PYTEST_XDIST_WORKER` is set (the run's base temp,
shared by its workers), and `tmp_path_factory.getbasetemp()` otherwise. It never uses the parent
without xdist, because that directory outlives the run. The `cache` dir stays a per-worker
`mktemp`, because the tests delete and rebuild it.

The shared data dir is read-only for the perf tests. The history layer writes only under
`cache_dir`.

## Alternatives considered

- **`xdist_group` to keep the module on one worker**: needs `--dist loadgroup` for the whole gate
  command, and still leaves one setup of about 290 s, which is over the 2 minute target.
- **Commit or cache the built clone**: about 500 campaign directories to commit, or a cache with
  its own invalidation rule. A build of a few seconds needs neither.
- **Lower the scale**: the budgets are defined on 500 campaigns and 50 000 records.
- **Only share the build across workers**: still one setup of about 290 s.

## Acceptance criteria

- [x] For `campaigns=20, records=600`, with `seed=0` and with `seed=7`, `clone_fixture` produces a
  tree whose digest (every relative path and its bytes) equals the digest recorded from the code
  before this change.
- [x] At full scale (`campaigns=500, records=50_000, seed=0`) the tree digest before and after the
  change is equal.
- [x] The number of `json.loads` calls and of reads of files under `FIXTURE_DIR` made by
  `clone_fixture` is the same for `(campaigns=16, records=0)` and `(campaigns=32, records=3000)`.
- [x] The full-scale `clone_fixture` call takes under 30 s on the worker box.
- [x] Concurrent `shared_clone` calls on one `root` from separate processes call `clone_fixture`
  exactly once, and all return the same data dir.
- [x] After a build that raised, the next `shared_clone` call rebuilds a complete data dir.
- [x] `pytest -n 3 tests/test_history_perf.py` builds the clone once, leaves the shared data dir
  unchanged, and ends with no failure.
- [x] The tests, budget constants and xfail marker of `tests/test_history_perf.py` are unchanged;
  only the `scaled_data` fixture differs.
- [ ] (post-merge) The `integration` job takes under 120 s on 24 cpus. Check: read the duration of
  the first `integration` sentinel job on main that includes this change.

## Test plan

- **Record the reference first:** before editing `clone_fixture`, compute the two
  `campaigns=20, records=600` digests with the unchanged code and put them in
  `tests/test_history_scale.py` as constants. A comment states that they are regenerated only when
  the committed fixture changes. Also record the full-scale digest for the manual step.
- **Automated tests** (extend `tests/test_history_scale.py`, which already has its `fast` marker;
  no new test module):
  - `test_clone_fixture_matches_reference_digest`: parametrised over seeds 0 and 7.
  - `test_clone_fixture_reads_each_source_once`: counts `json.loads` and `Path.read_text` /
    `Path.read_bytes` calls on paths under `FIXTURE_DIR` at the two scales and asserts equality.
  - `test_shared_clone_builds_once_across_processes`: several processes call `shared_clone` at
    small scale on one `tmp_path`; each build appends a line to a counter file, which ends with
    one line. Waits use `tests/waits.py`.
  - `test_shared_clone_rebuilds_after_failed_build`: the first `clone_fixture` is patched to write
    a partial dir and raise; the second call returns a complete tree and writes the marker.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification** (on the worker box, results noted in this spec):
  - Build the full-scale clone, time it, and compare its digest with the recorded one.
  - `uv run pytest -q -n 3 tests/test_history_perf.py --durations=10 --basetemp=<new dir>`:
    one `clone-*` data dir exists in the base temp, one setup includes the build, no setup is
    near 290 s, and the data dir digest afterwards equals the recorded full-scale digest.
  - `uv run pytest -q -n 0 tests/test_history_perf.py`: passes without xdist.
- **Regression guard:** the existing tests in `tests/test_history_scale.py` and
  `tests/test_history_perf.py` pass without edits to their assertions.

### Test record (2026-12-26)

- Reference digests taken from the unchanged code (commit `159d6e7b`) before the edit:
  `campaigns=20, records=600` seeds 0 and 7, now constants in `tests/test_history_scale.py`.
- `uv run pytest -q tests/test_history_scale.py`: 20 passed. On the worker box (GATEJOB-5105,
  `-n 0`): 20 passed in 4.77 s.
- `python3 tools/test_tiers.py --check`: exit 0. `python3 tools/spec_lint.py`: OK.
- Manual verification on `morais-server`, 8 cpus (GATEJOB-5104):
  - Full-scale digest, old code and new code:
    `bf3ac3fcf854c639a60e1cdd5eed72ffd10cc080301e6123a062f4847e2b8786` for both.
    `clone_fixture` took 312.9 s with the old code and 3.1 s with the new.
  - `-n 3 tests/test_history_perf.py`: 3 passed, 1 xpassed in 52.69 s. The base temp held one
    `clone-500-50000-0` data dir (plus its `.lock` and `.done`), the three setups took 3.8 s
    each, and the data dir digest afterwards equalled the full-scale digest.
  - `-n 0 tests/test_history_perf.py`: 3 passed, 1 xpassed in 46.01 s.
- The affected tests were left to gating.

### As shipped (2026-12-26)

Built to the Design, with these details:

- The three `assert` prefix checks of `clone_fixture` (decisions, events, mailbox) are removed.
  They read those sources a second time right after copying them. The reference digests cover the
  bytes.
- Appended ledger, decision, event and mail lines are buffered and written once per file at the
  end of the call.
- Escalation files are ASCII-only JSON, so their markers are unescaped before the split. Compile
  also raises `ValueError` for an escalation unit holding a literal `\ue00`.
- After review: `scaled_data` picks `root` through `history_scale.shared_root`, which tells an
  xdist worker by `config.workerinput`, not by `PYTEST_XDIST_WORKER` as the Design says. A child
  pytest inherits that variable without being a worker, and would then use the parent directory
  that outlives the run.
- After review: `scaled_data` also compares `history_scale.tree_state` (size and mtime of every
  path) of the shared data dir before and after its tests, and fails at teardown on a write.

### Test record (2026-12-26, review fixes)

- Added tests for `shared_root` (both branches), the data dir naming by `campaigns`, `records`
  and `seed`, `tree_state`, and the marker `ValueError` paths.
- On the worker box, 8 cpus (GATEJOB-5106): `tests/test_history_scale.py` 30 passed in 4.95 s.
  `tests/test_history_perf.py` 3 passed, 1 xpassed with `-n 3` (47.16 s) and with `-n 0`
  (47.91 s); each base temp held one `clone-500-50000-0` data dir.

## Rollout / migration

Test support only, no data migration. Record the digests, change `history_scale.py`, then change
the `scaled_data` fixture.

## Split remainders

None.

## Post-merge checks

- AC9 — failed 2026-12-28 — IDEA-1711-20261226-8dc3 — read the duration of the first `integration` sentinel job on main that includes this change. — evidence: I read the queue event stream, `/home/bruno/.local/share/nightwright/agentic/events.jsonl`. SPEC-0703 merged as 73ec793b at 2026-12-26T17:48:44-05:00. I took the `cadence` events for job `integration` after that, and used `git merge-base --is-ancestor` to find the first run whose sha includes 73ec793b. - 17:59:36, sha 663d8c83: not a descendant of 73ec793b. It was committed at 17:39, before the merge, so it doesn't count. It took 859 s. - **18:33:17, sha fe7718c1: includes 73ec793b. This is the first `integration` run that includes the change. It took `duration_s` 613 and `ok` was false, with test_agentic_queue failures.** - Later runs that include the change: - 18:44:40, sha 24f01fd1: 667 s, `ok` false. - 18:47:44, sha 5f529dfc, forced: 180 s, `ok` true. - 2026-12-26 19:30: 371 s. - 2026-12-26 19:38: 192 s. - 2026-12-26 23:31: 463 s. - 2026-12-27 00:58: 140 s. - 2026-12-27 01:03: 157 s. - Even the fastest green run (140 s) is above 120 s. The event stream doesn't say how many CPUs eac

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
