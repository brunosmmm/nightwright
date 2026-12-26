---
id: SPEC-0641
title: "nw gate run shows the infra label (oom) for an infra-killed gate"
short_title: "Gate jobs show oom, not just failed"
status: done
owner: user
kind: feature
created: 2026-12-23
updated: 2026-12-23
source_idea: IDEA-1592
tags: [gates, cli]
parent: none
---

## Context

A live check of `nw gate run` (IDEA-1592) showed that an OOM kill is hidden. A gate that Slurm
or the cgroup kills for memory carries `GateResult.infra = "oom"` (SPEC-0515). `_rows` in
`src/nightwright/agentic/gate_jobs.py:510` builds the gate job's result rows without that field.
`_report` in `src/nightwright/agentic/cli_gate.py:49` then prints `name: FAIL` under a `failed`
header, the same as a red test.

## Goals / Non-goals

**Goals**
- A standalone gate job says `oom` (or the other SPEC-0515 infra label) where an infra outcome
  happened, in the printed output and in `nw.gatejob.v1` JSON.

**Non-goals**
- No change to gate job statuses or exit codes: a job whose required gate is OOM-killed is
  still `failed`, exit 1.
- No change to how an infra outcome is detected, or to `nw gate list` and `nw gate stats`.
- No rewrite of records of gate jobs that already ran.
- `nw projects remove`, the other half of IDEA-1592. It shares no code or tests with this
  change and needs its own spec. Two points from review apply to that spec: its apply step must
  keep the `--force` of its plan, and it must tell open ideas from closed ones by
  `org_idea_keywords`, not `Task.is_done`.

## Decision

Carry `infra` through the gate job's result rows. Print its label in place of the row's failure
mark, and beside the job status on the header line when a required gate has one.

## Design

`gate_jobs._rows` adds `"infra": r.infra` to every row (`null` when there is none). The key is
additive, so the schema stays `nw.gatejob.v1`, and `payload()` passes it through as it does the
other row keys.

`cli_gate._report` imports `INFRA_LABELS` from `agentic/journey.py` (one table for campaign and
standalone output). A label is `INFRA_LABELS.get(infra, infra)`. Readers use `g.get("infra")`,
so records written before this change print as they do today.

| Row | Mark today | Mark with `infra` set |
|---|---|---|
| passing | `ok` | `ok` (infra is ignored) |
| required, not ok | `FAIL` | label, e.g. `oom` |
| optional, not ok | `fail (optional)` | `<label> (optional)` |

The header line adds the distinct labels of the required, not-ok rows after the status, in row
order and comma separated: `GATEJOB-0001: failed (oom) on box in 3.1s`. With no such row the
header is unchanged.

## Alternatives considered

- **A new gate job status `oom`** — changes the `EXIT` map and every reader of `status`; the
  label is enough to tell an OOM kill from a red test.

## Acceptance criteria

- [x] Every row in the `gates` list of a new gate job's JSON has an `infra` key: `"oom"` for an
      OOM-killed gate, `null` for a gate with no infra outcome.
- [x] For a required OOM-killed gate, the printed row reads `<name>: oom` and the header reads
      `failed (oom)`; the exit code is 1.
- [x] For an optional OOM-killed gate, the row reads `oom (optional)` and the header has no
      `(oom)` suffix.
- [x] Another infra code prints its `INFRA_LABELS` text (`slurm_timeout` reads
      `slurm timeout`), and the header lists each distinct label of the required rows once, in
      row order.
- [x] A red gate without `infra`, and a stored record whose rows lack the key, print as before.

## Test plan

- **Automated tests:** extend `tests/test_gate_jobs.py` (it already has its module-level
  marker). Let the fake `run_detached` set `infra` and `required` per `GateResult`. Cover:
  - a required `oom` gate: JSON `infra`, row mark, header suffix, exit 1;
  - an optional `oom` gate beside a passing required gate: row mark, no header suffix;
  - two required `oom` gates and one `slurm_timeout` gate: header `failed (oom, slurm timeout)`;
  - a red gate with no infra: `infra` is `null`, output still says `FAIL`;
  - `_report` on a record whose rows have no `infra` key.
- `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** from a clean nightwright worktree (`Meta-Tools` is already
  registered, so nothing needs cleanup), run
  `uv run nw gate run --project Meta-Tools --worktree . --mem 256M --cmd
  'python3 -c "x = bytes([1]) * (2 * 10**9)"'`. The output shows `failed (oom)` and a row
  marked `oom`. If it exits 3 (no placeable worker), record that in this spec; the automated
  tests then stand as the proof of the label.
- **Regression guard:** `python3 tools/affected_tests.py --run uv run pytest -q` and
  `python3 tools/spec_lint.py`.

### Test record (2026-12-23)

- `uv run pytest -q tests/test_gate_jobs.py`: 93 passed.
- `python3 tools/test_tiers.py --check`: exit 0.
- `python3 tools/affected_tests.py --run uv run pytest -q -n 6`: 2521 passed (55 of 418 test
  files). The first serial run of the same selection was stopped at the shell's 10-minute limit.
  The full suite was left to gating.
- `python3 tools/spec_lint.py`: exit 0.
- Manual: the Test plan's `nw gate run --mem 256M` command ran as GATEJOB-5049 on `morais-server`:
  header `failed (oom)`, row `cmd-1: oom`, exit 1, and `"infra": "oom"` in
  `nw gate status GATEJOB-5049 --json`. The worktree was not clean (the change was not yet
  committed), so the job gated a stash commit of it.

## Rollout / migration

No data migration. Old gate job records have no `infra` key and print as before.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual step performed or the skip recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated (status + date).

## Open questions

None.
