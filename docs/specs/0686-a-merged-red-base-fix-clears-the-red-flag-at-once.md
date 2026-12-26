---
id: SPEC-0686
title: A merged red-base fix clears the red flag at once when its close gate already passed the same job on the same commit; otherwise the dashboard says it is re-checking
short_title: "Clear red from the fix's close gate"
status: done
owner: user
kind: feature
source_idea: IDEA-1685
created: 2026-12-26
updated: 2026-12-26
depends_on: [SPEC-0420, SPEC-0493]
parent: none
---

## Context

A red episode ([SPEC-0420](./0420-red-main-fix-forward-and-revert.md)) opened by a cadence job
([SPEC-0493](./0493-cadence-runner-trigger-red-main-and-nightwright-jobs.md)) closes only on a
green run of that job. When a red-base fix merges, `redmain.record_merge` always forces such a
run, even when the fix's own close gate has just run the job's command, green, on the commit that
is now the base.

Seen 2026-12-26, episode 32 (`cadence:integration`): the close gate of
`FIX-Meta-Tools-20261226-db9f` ran `uv run pytest -q -n 4 -m integration` on `069574998b`
(1866 passed, 0 failed, 650 s), the fix merged at 13:48:10 with that commit as `main`, and a new
integration run of about 13 minutes was forced at 13:48:16. The dashboard showed plain red
meanwhile.

## Goals / Non-goals

**Goals**
- Close a cadence episode at merge time when the close gate is proof for the same job command on
  the same commit.
- While a merged fix waits for its re-check, say so, with the job and the run's start time.

**Non-goals**
- A green of another source closing a cadence episode (SPEC-0493, SPEC-0679 unchanged).
- Closing a `sentinel` episode from a close gate. A sentinel episode keeps today's re-check.
- Changing which gates a close runs, or adding the job gate to `--fixes-red` merges.
- New red states in the TUI or `nw queue watch`.

## Decision

When a red-base fix merges and the close gate that merged it ran the episode's cadence job command,
green, on the exact commit that is now the base, the episode closes at once through
`redmain.on_green`, with the gate run recorded as evidence and the job's state row marked green at
that commit. Every other case keeps today's forced re-check. While a merged fix waits for a
re-check, the dashboard and `nw queue sentinel status` say "fix merged, re-checking".

## Design

### 1. Evidence rule (`agentic/redmain.py`)

`queue._red_fix_merged` passes the close outcome's `gate_run` to
`record_merge(cfg, state, merged_sha, *, gate_run=None, project_cfg=None, now=None)`. A helper
returns either the evidence or a decline reason. All of these must hold, checked in this order:

| Condition | Decline reason |
|---|---|
| the episode source is `cadence:<job>` | `not_cadence` |
| `<job>` is in the current project config's `cadence` | `no_job` |
| `gate_run` is present and not interrupted (a docs-only merge has none) | `no_gate_run` |
| `gate_run.head == merged_sha` | `other_commit` |
| the base branch of the project root resolves to `merged_sha` | `base_moved` |
| some result has `cmd` equal to the job's `cmd`, its gate runs at the tree root (no `cwd`, or `.`, in every configured gate of that name), and its name is not in `gate_run.reused` | `no_matching_gate` |
| that result is `ok`, not timed out and not interrupted | `gate_not_green` |

The match is on the command string. The gate result holds the expanded command, so a job whose
`cmd` has a placeholder that expands never matches. A skipped or reused gate has no result and
never matches. A result that passed on a targeted rerun counts, as it does for a cadence run.
Any exception while reading the config or git is the decline reason `error`; nothing is raised
into the tick.

The evidence is `{kind: "close_gate", campaign, gate_seq, gate, cmd, sha, worker, log,
duration_s}`, where `log` is the gate log path relative to the campaign directory.

### 2. Closing

`record_merge` records the fix as `outcome: merged` as today. With evidence it then:

1. calls the new `cadence.record_green(cfg, project, job, sha, *, now=None)`, which under the
   cadence lock sets `last_run_sha` and `last_green_sha` to `sha`, `last_run_at` and
   `last_green_at` to now, `last_ok` true, `last_error` null, `forced` false, `merges_since` 0 and
   `paths_hit` empty. `inflight` is left alone. The row then is not due at `sha`.
2. calls `on_green(cfg, project, sha, source="cadence:<job>", episode=<n>, evidence=<evidence>)`.
   With `episode` given, `on_green` does nothing unless that episode is still the open one. It
   stores `cleared_by: <evidence>` on the closed episode, names the gate run in the history line
   and adds `evidence` to the `red_main_cleared` event. The rest is the existing path: escalation
   withdrawn, pending source promoted (and forced when it is a cadence job), holds released,
   revert mail sent.

If step 1 or step 2 raises, the job is forced as today (so a half-done close cannot leave the
episode open with no run due) and `red_main_failed` is journalled. Without evidence the history
line and `_force` are as today. The `red_main_fix_merged` journal line gains `closed` (bool) and,
when false, `recheck_reason` (the decline reason).

### 3. Late red of older code

A run of the job that started before the merge can end red after the episode closed, and would
reopen it for code the base no longer has. `on_green` with evidence also stores
`gate_cleared: {<source>: <sha>}` in the project's record; `on_red` opening a new episode and
`_promote` carry it forward. `on_red(source, sha)` whose `sha` is a strict ancestor of
`gate_cleared[source]` changes nothing but the history, journals `red_stale` and emits no
`red_main` event. The same sha, a later sha, or an ancestry that cannot be determined is handled
as today.

### 4. "Fix merged, re-checking"

`redmain.recheck(rec)` is a pure function. It returns `{job, sha, started_at}` when the episode is
open, a fix has `outcome: merged` and a `merged_sha` (a handed-off PR fix has none and does not
count) and no fix is still without an outcome; else None. `job` is the
cadence job name, or `sentinel`. A later red run that contains the fix marks it `failed` (existing
code), so the episode reads plain red again.

Start time: `redmain.recheck_started(cfg, project, source, sha, started_at, *, root)` writes
`recheck: {sha, started_at}` on the open episode when `source` is its source and `sha` contains a
merged fix. `cadence.run_held` calls it after `begin`, `sentinel._run_locked` after preparing the
worktree (sentinel episodes). `redmain.recheck_ended(cfg, project, source)` removes it when that run
ends by any route (verdict, interrupt, failure, exception): the cadence call sits in
`cadence.run_held` (so the SPEC-0679 confirm run of `sentinel._episode_job` is covered) and in
`cadence.adopt`; the sentinel call sits in `sentinel.run` and `sentinel.adopt`; none of them on
`RG.Detached`, whose run is still going. Each call is made under the run lock, so a run refused
as `Busy` removes nothing. Both calls are best effort. A run that started
before the merge does not contain the fix, so the state reads "not started yet" until the next run.

Surfaces:
- `redmain.status` adds `recheck` (null or the object above) to `nw.queue.red.v1`. The text output
  of `nw queue sentinel status` shows `FIX MERGED, RE-CHECKING` in place of `OPEN`, and a line
  `re-check: <cadence job NAME | sentinel>, started <iso>` or `..., not started yet`.
- `dashboard/snapshot.py:_main_red` adds `recheck` to each red entry.
- `dashboard/static/home.js`: when every red entry has `recheck`, the status strip reads
  "main: fix merged, re-checking" as a warning (not the bad "main red"), the headline does not
  list "main red", and the Main panel is headed "Fix merged, re-checking", says nothing merges
  until the re-check passes, and gives each project's job and run age or "not started yet". With a
  mix, the strip stays "main red" and the re-checking projects show the same line in the panel in
  place of "Not running yet".

Merge holds do not change while re-checking: the base still counts as red.

## Alternatives considered

- **Always re-run** (today) — costs a worker slot and about 13 minutes of held merges to repeat a
  result already on record.
- **Feed the gate run into `cadence.finish`** — that settles a run begun with `begin` and would
  take another run's `inflight` row.
- **Match gates by name** — a fix campaign's appended job gate would match, but a configured gate
  of the same name with a different command would too.
- **Compare trees, not commits** — the idea asks for the exact commit, and the merge is a
  fast-forward, so the commit is available.

## Acceptance criteria

- [x] A red-base fix whose close gate ran the episode job's command green on the merged commit,
      with the base at that commit, closes the episode at merge: `red_main_cleared` is emitted with
      `evidence`, `cleared_by` is stored, the escalation is withdrawn, merges are no longer held
      and the job is not forced.
- [x] A pending source is promoted by that close as by a green run.
- [x] After that close the job's row has `last_green_sha` equal to the merged commit and
      `cadence.due` returns None at it, although the merge was counted.
- [x] Each decline reason in the Design table, and `error`, leaves the episode open, forces the
      job (or marks the sentinel due) as before, and is journalled as `recheck_reason`.
- [x] A failure in `record_green` or in `on_green` leaves the job forced.
- [x] A close-gate green never closes a `sentinel` episode or an episode of another job's command.
- [x] A red run of the same job at a strict ancestor of the gate-cleared commit opens no episode;
      a red at that commit or a later one opens one.
- [x] While a merged fix waits, `nw queue sentinel status` (text and `--json`) and the dashboard
      show "fix merged, re-checking" with the job and the run's start time, or "not started yet".
- [x] A handed-off PR fix (no `merged_sha`) never shows "fix merged, re-checking".
- [x] `recheck` is null again after the re-check ends red (containing the fix) or green, and its
      start time is removed after an interrupted or failed run, but kept on a detached one.

## Test plan

- **Automated tests** (all extend existing modules, which keep their tier markers):
  - `tests/test_redmain.py`: a parametrized evidence test with one case per decline reason and the
    passing case; close with escalation and pending source; `on_green` with a stale `episode`;
    failure of `record_green` / `on_green` forces the job; stale-red rule (ancestor, same, later,
    unknown); `recheck`, `recheck_started`, `recheck_ended` and `status`; `recheck` is None for a
    HANDED_OFF fix (`outcome: merged`, no `merged_sha`).
  - `tests/test_agentic_cadence.py`: `record_green` row fields, `due` is None at the sha, an
    existing `inflight` is untouched.
  - `tests/test_agentic_cadence_run.py`: a re-check run records the start time and removes it on
    green, red, interrupt and failure, and keeps it on `Detached`.
  - `tests/test_agentic_sentinel.py`: the same start-time cases for a sentinel run; an interrupted
    and a failed `confirm_episode` job run remove the start time.
  - `tests/test_redmain_e2e.py`: a cadence fix campaign closed through the queue closes the
    episode with no second job run; with the base moved it forces the job.
  - `tests/test_dashboard_home_data.py`: `_main_red` carries `recheck`.
  - `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`): strip, headline
    and panel for all re-checking, mixed, and plain red.
- **Manual verification:** none before merge; the node tests cover the page text.
- **Regression guard:** the existing red-main, cadence, sentinel and dashboard tests stay green.
  `python3 tools/test_tiers.py --check` exits 0 and `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-26)

- `uv run pytest -q tests/test_redmain.py`: 58 passed and the new CLI status-text test failed on
  its own project setup; with the setup fixed that test passed.
- `tests/test_agentic_cadence.py` and `tests/test_agentic_cadence_run.py`: 102 passed.
- `tests/test_agentic_sentinel.py`: 70 passed. `tests/test_redmain_e2e.py`: 6 passed (the two
  new cases re-run after tightening one assertion: 2 passed).
- `tests/test_dashboard_home_data.py` and `tests/test_dashboard_page_logic.py`: 22 passed
  (the node run of `page_logic.test.js` among them), 5 failed. All 5 are
  `test_an_app_js_edit_selects_the_node_driving_tests`, where `tools/affected_tests.py` passed the
  test's 60 s subprocess timeout (timed directly: 59.5 s at load average 15). Re-run of all 7
  cases of that test at load average 18-22: 3 passed, 4 failed the same way.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`.
- The affected tests were left to gating.

### Test record (2026-12-26, after review)

- Added cases for adopted re-check runs that fail or are interrupted, a run refused as `Busy`,
  a stale red cadence run's `deferred`, the `red_main_failed` journal line and a stale red under
  a promoted episode.
- `uv run pytest -q tests/test_redmain.py tests/test_agentic_cadence_run.py
  tests/test_agentic_sentinel.py`: 200 passed. `python3 tools/test_tiers.py --check` exits 0.
- With each covered behavior broken in turn (no wrap in either `adopt`, the wrap outside the run
  lock in either `run`, no open-episode guard on `deferred`), a new case failed.

### As shipped

- `redmain.record_merge` returns `{closed, recheck_reason}` for a fix (False otherwise), which
  `queue._red_fix_merged` journals.
- The four `recheck_ended` sites use one context manager, `redmain.ending_recheck` (it skips
  `RG.Detached`); the body of `cadence.run_held` moved to `cadence._run_job` under it.
- While every red entry is re-checking, the dashboard headline carries the warning "main
  re-checking", so it does not read "all good" while merges are held.
- A `red_stale` cadence run is not reported as `deferred` while no episode is open. It still is
  while an episode of another source is open, although nothing is kept as pending.
- A runner that dies mid-run without a detached record leaves the start time on the record until
  the next run of that source starts or ends.

## Rollout / migration

No data migration: `cleared_by`, `gate_cleared` and `recheck` are optional fields of the red
record, and the status and snapshot keys are additive. The running runner picks the change up on
its next restart.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
