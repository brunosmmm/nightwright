---
id: SPEC-0773
title: Every close that changes code runs the remote-worker tests before it merges
short_title: "Remote tests run at every code close"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1852
parent: SPEC-0651
kind: feature
tags: [agentic, queue, gates, testing]
depends_on: [SPEC-0714]
---

## Context

Tests marked `remote` run in no gate. They run only as the cadence job `remote`: every 24 hours, or
after a merge that matches its `on_paths` (`remote_*.py`, `worker*.py`, `pull_*.py`,
`gate_jobs.py`). A change elsewhere can break them and still pass every gate.

SPEC-0740 (merged 2026-12-27 04:13) made the runner write a new `forecast` event. Six cases in
`tests/test_remote_workers_integration.py` compare the exact event list and broke. The scheduled run
found it at about 07:55, many merges later, and opened red episode 37, which held all merges.

The close already runs `docs-tests` and the fast, tui and integration suites at once in one worker
job ([SPEC-0714](./0714-all-test-suites-in-parallel-at-every-close.md)). The group requests 63 cpus
and 33G.

### Measurements (2026-12-27)

The scheduled `remote` job uses `-n 2`: its last run took 594 s of pytest time for 570 tests. One-off
jobs on the worker box, each suite alone in its own job:

| Suite | xdist workers / job cpus | Time | Peak memory | Job |
|---|---|---|---|---|
| remote | 19 / 20 | 158 s | 6.0 GB | GATEJOB-5236 |
| remote | 11 / 12 | 203 s | 3.8 GB | GATEJOB-5237 |
| fast | 15 / 16 | 203 s | 5.8 GB | GATEJOB-5238 |
| tui | 11 / 12 | 138 s | 3.6 GB | GATEJOB-5239 |
| integration | 19 / 20 | 205 s | not measured alone | SPEC-0714 test record |

All of these runs were green. SPEC-0714 measured the fast suite at 144 s and tui at 109 s with 20
cpus each, so both have room to give cpus away before they pass integration, the longest.

## Goals / Non-goals

**Goals**
- A change that breaks a `remote` test is stopped at its own close, before it merges.
- A close does not take noticeably longer, and its worker job requests no more than today.

**Non-goals**
- Running the `remote` suite in the fix loop. The loop gate still excludes the tier.
- Running `perf` in a gate. **Decided: `perf` stays schedule-only.** Its tests assert time budgets
  and run serially, so beside four suites on a shared job they would measure the load. Every `perf`
  run in the runner journal since 2026-11-10 was green.
- What holds merges while main is red (SPEC-0708, IDEA-1851).

## Decision

Add a close gate `pytest-remote` to the group `suites`. It runs the whole `remote` tier for every
change that runs the other suites (the same `paths` list), so there is no second list of runner and
queue files to keep current.

The four suites share the group's present 63 cpus and 33G: the fast and tui suites request less, and
the remote suite takes what they give up.

## Design

All changes are in this repository's `.nw/project.yaml`, plus its tests and one `AGENTS.md`
sentence. No nightwright source changes, and no new config keys.

- **New gate**, directly after `pytest-integration` (group members must be neighbors):

  ```yaml
  - name: pytest-remote
    when: close
    parallel: suites
    paths: *code-paths
    cmd: &remote-cmd >-
      uv run pytest -q -n $(( ${NW_GATE_CPUS:-5} > 5 ? ${NW_GATE_CPUS:-5} - 1 : 4 )) -m remote
    retry_cmd: &remote-retry uv run pytest -q -n 0 -m remote {failing}
    results: {format: pytest}
    timeout_s: 2400
    resources: {cpus: 12, mem: 6G}
    required: true
    rerun_failing: true
  ```

- **Close gate requests.**

  | Gate | Before | After |
  |---|---|---|
  | `docs-tests` | 3 / 3G | 3 / 3G |
  | `pytest` | 20 / 10G | 16 / 8G |
  | `pytest-tui` | 20 / 10G | 12 / 6G |
  | `pytest-integration` | 20 / 10G | 20 / 10G |
  | `pytest-remote` | none | 12 / 6G |
  | **group** | **63 / 33G** | **63 / 33G** |

- **Cadence.** The job `remote` uses `cmd: *remote-cmd`, `retry_cmd: *remote-retry` and
  `resources: {cpus: 12, mem: 6G}`; `every_hours`, `on_paths`, `timeout_s` and `retries` stay. With
  the same command, a close that was green at the merged commit counts as the job's run (SPEC-0714,
  `close._count_close_gates`), and a fix for a red `remote` job does not run the suite twice. The job
  still runs for merges whose close skipped the gate, when its schedule says so. The other cadence
  jobs keep their requests.
- **Docs.** `AGENTS.md`, Definition of Done: the fast, tui, integration and remote suites pass at
  the close gate (SPEC-0714, SPEC-0773); `perf` runs on the cadence (SPEC-0493). The comments in
  `.nw/project.yaml` that say "three suites" are updated.

**Consequences**
- The margin is small: the fast and remote suites (203 s alone) sit just under integration (205 s).
  In one shared job under load, a close can take somewhat longer than today. The post-merge check
  measures it; change the split of the cpus if it does.
- A close that falls back to the coordinator runs the gates one after another, so it now also waits
  for the remote suite. A trial on the coordinator while it was heavily loaded (load 19 on 8 cpus)
  did not finish within 9 minutes and showed one failing test that the worker runs did not. The
  gate's targeted rerun and its 2400 s timeout apply there too.
- A flaky `remote` test can now turn a close red, if it also fails the one rerun.

## Alternatives considered

- **A `paths` list of runner and queue code** (`runner.py`, `queue.py`, `events.py`, `close.py` and
  the present `on_paths`) — the tests drive whole campaigns, so most of `src/` can break them, and a
  short list goes stale. It saves no time when the suite runs beside longer ones.
- **Selection by `tools/affected_tests.py`** — for a change to `events.py`, `queue.py` and
  `forecast_log.py` it selects 276 test files, all ten `remote` modules among them; for
  `dashboard/roadmap.py` it selects none of them. It rests on the static import graph, and SPEC-0714
  stopped relying on it at close because it missed breaks.
- **Add 16 to 20 cpus to the group for the new suite** — no change to the other suites, but a group
  of 79 to 83 cpus no longer fits beside two loop gates of 24 on the 112 cpu worker, so closes would
  wait in Slurm.
- **Widen the cadence `on_paths`** — finds a break sooner, but still after the merge.

## Acceptance criteria

- [x] `.nw/project.yaml` has a required close gate `pytest-remote` in the group `suites` with
      `rerun_failing: true`, the same `paths` as `pytest`, and `cmd` and `retry_cmd` equal to those
      of the cadence job `remote`.
- [x] For a change under `src/` the close runs `pytest-remote` in the same group as the other
      suites; for a change to specs and `docs/LEDGER.md` only, it does not run it.
- [x] The close group's job request is 63 cpus and 33G, and the largest single request is 20 cpus.
- [x] The cadence job `remote` requests 12 cpus and 6G and keeps its `every_hours` and `on_paths`.
- [x] No close gate runs `-m perf`, the cadence job `perf` is unchanged, and the loop gate still
      excludes `remote`.
- [x] `AGENTS.md` names `remote` among the suites that pass at the close gate, and only `perf` as
      cadence-only.
- [x] (post-merge) The first close of a code change after this merges runs `pytest-remote` green in
      the worker job, and no suite in that job takes more than 260 s. Check: read that campaign's
      close `gate` event and compare the `duration_s` of each suite.

## Test plan

- **Automated tests**, extending existing modules (no new test file, so no new tier marker):
  - `tests/test_agentic_dogfood_config.py`: add `pytest-remote` / `remote` to the suite-to-job
    mapping (equal commands, `required`, `rerun_failing`, shared `paths`), to the group members and
    to the gates sized from `NW_GATE_CPUS`; assert the `remote` job's resources, `every_hours` and
    `on_paths`, and that no close gate runs `-m perf`.
  - `tests/test_agentic_gate_paths.py`: add `pytest-remote` to `SUITES`.
  - `tests/test_gate_groups.py`: the expected group for a `src/` change includes `pytest-remote`.
  - `tests/test_gate_resources.py`: `pytest` requests 16 cpus and 8G, `pytest-tui` and
    `pytest-remote` 12 cpus and 6G; the group sum stays 63 cpus and 33G.
  - `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- **Manual verification:** none before merge. The suite timings are under Measurements, and the gate
  list a close uses comes from main, so the new gate first runs after this merges (the post-merge
  criterion).
- **Regression guard:** the assertions above on the loop gate, the docs-only path set and the other
  cadence jobs.

### Test record (2026-12-27)

- `uv run pytest -q -n 4 tests/test_agentic_dogfood_config.py tests/test_agentic_gate_paths.py
  tests/test_gate_groups.py tests/test_gate_resources.py`: 67 passed.
- After review, `tests/test_gate_docs.py` also checks the `AGENTS.md` sentence on the close gate
  suites and `perf`: `uv run pytest -q tests/test_gate_docs.py`, 7 passed.
- `python3 tools/test_tiers.py --check`: exit 0. `python3 tools/spec_lint.py`: exit 0.
- The affected tests and the full suites were left to gating (SPEC-0645). No manual step runs
  before merge; the post-merge check is pending.

## Rollout / migration

One step: the config needs no runner or worker upgrade, since it uses only keys they already read.

## Split remainders

None.

## Post-merge checks

- AC7 — passed 2026-12-28 — IDEA-1852-20261227-f983 — read that campaign's close `gate` event and compare the `duration_s` of each suite. — evidence: The spec's own campaign (IDEA-1852-20261227-f983) merged at 2026-12-27T09:51:15 and its close gate did not run pytest-remote. That gate was built from the pre-merge config, and its pytest-integration suite took 470 s. So the criterion points at the first later close of a code change. The first close after the merge is IDEA-1859-20261227-f9d7 (ledger seq 126, 2026-12-27T10:03:13). No other campaign closed between 09:51:15 and 10:03:13. Its close event has gates_seq 3 and target_sha b657c1937e4a90092a79189a2ccc3f8bc542ced4, which is this spec's merge commit. The code change is under src/ (src/nightwright/agentic/dashboard/static/theme.js). Gate event seq 125 (gate_seq 3, ok: true, started 09:59:39, after the merge) has these suite durations: - spec-lint: 2.3 s - docs-tests: 14.2 s - pytest: 174.2 s - pytest-tui: 150.2 s - pytest-integration: 204.8 s - pytest-remote: 185.9 s, ok: true, exit_code 0 The longest suite is 204.8 s, under 260 s, and pytest-remote passed.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
