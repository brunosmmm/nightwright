---
id: SPEC-0599
title: Gate jobs and nw Slurm jobs emit OpenTelemetry metrics
status: proposed
owner: user
created: 2026-11-16
kind: feature
tags: [observability, otel, gates, slurm]
depends_on: [SPEC-0309, SPEC-0337, SPEC-0381, SPEC-0571]
source_idea: IDEA-1450
---

## Context

The gate pool and the worker Slurm jobs are visible only to a person who runs a command:
`nw queue gate-slots` ([SPEC-0309](./0309-faster-gates-parallel-pytest-affected-tests-only.md),
`src/nightwright/agentic/cli_gate_slots.py`) prints holders and waiters at one instant,
`nw gate run` ([SPEC-0381](./0381-gate-run-standalone-remote-gating.md)) writes a
`nw.gatejob.record.v1` record with `status`, `exit`, `duration` and `waited_s`
(`gate_jobs.py:_finish`), and `nw worker jobs` lists worker job states. Nothing is exported to a
metrics backend, so there is no history of how long gates take, how often they are red or cannot
start, how long they wait for a slot, how full the pool runs, what ad-hoc gates ask for
([SPEC-0571](./0571-nw-gate-run-cmd-let-ad-hoc-gates-request-slurm.md)), or how many Slurm-backed jobs sit in each state.
The repo has no OpenTelemetry code and no OTel dependency today (`pyproject.toml`).

## Goals / Non-goals

**Goals**
- Export OTel metrics for gate jobs: a duration histogram and an outcome counter
  (green / red / cannot-start / box-unavailable / cancelled, with the exit code), labelled by
  project and tier.
- Export gate-slot wait time and pool occupancy (holders vs capacity, waiters), per pool.
- Export the resources each ad-hoc gate requests: cpus, memory, licenses.
- Export the count of nw worker (Slurm-backed) jobs per state.
- Cost nothing and change nothing when OTel is not configured or the SDK is not installed.

**Non-goals**
- No traces or logs; metrics only.
- No bundled collector, dashboard or alert rules; the operator brings an OTLP endpoint.
- No change to gate semantics, exit codes, records, events or any CLI output or JSON schema.
- No per-job or per-worktree labels (unbounded cardinality).

## Decision

Add one facade module, `src/nightwright/agentic/otel.py`, that creates the instruments through
the OpenTelemetry metrics API and exports OTLP/HTTP. The SDK is an optional extra (`otel`); with
it absent or telemetry not enabled, every call is a no-op. The gate-job runner, the slot pool and
the worker-job scanner call the facade at the points where they already know the value. Telemetry
failures are swallowed: a gate never fails, slows past the export timeout, or changes its exit
code because of metrics.

## Design

**Enablement and config.** `agentic.otel` in the host config: `enabled` (`null` = auto: on when
`OTEL_EXPORTER_OTLP_ENDPOINT` or `OTEL_EXPORTER_OTLP_METRICS_ENDPOINT` is set, `true`/`false`
force), `export_interval_s` (default 15), `service_name` (default `nightwright`). Endpoint,
headers and resource attributes come from the standard `OTEL_*` environment variables, never from
nw config, so no credential is written to a config file. `otel.start(cfg, role)` is idempotent
and returns without effect when disabled, when `opentelemetry-sdk` /
`opentelemetry-exporter-otlp-proto-http` cannot be imported, or on any error. `pyproject.toml`
gains `otel = ["opentelemetry-sdk>=1.27", "opentelemetry-exporter-otlp-proto-http>=1.27"]` and the
dev group gains `opentelemetry-sdk` for tests. The facade imports only `opentelemetry-api` lazily
inside `start`, so importing `nightwright` never needs the extra.

**Processes.** `nw gate run` is short-lived: it calls `otel.start(cfg, "gate")` and
`otel.flush(timeout_s=5)` once at exit (success or failure). The runner and `nw worker serve`
are long-lived and call `otel.start(cfg, "runner")` / `"worker"`; their periodic reader exports
every `export_interval_s`. The occupancy and job-state gauges are observable gauges registered
only for `runner` and `worker` roles (a one-shot CLI would export a single stale sample).

**Instruments** (meter `nightwright`; units in the name per OTel convention):

| Name | Kind | Attributes | Source |
|---|---|---|---|
| `nw.gate.job.duration` | histogram, `s` | `project`, `tier`, `outcome` | `gate_jobs._finish`, from `duration` |
| `nw.gate.job.outcomes` | counter | `project`, `tier`, `outcome`, `exit_code` | `gate_jobs._finish`, and `JobError` before a record exists |
| `nw.gate.slot.wait` | histogram, `s` | `project`, `tier`, `pool` | `gate_slots.acquire`, from `waited_s` |
| `nw.gate.slot.holders` | observable gauge | `pool` | `gate_slots.occupancy()["held"]` and `["workers"][W]["held"]` |
| `nw.gate.slot.capacity` | observable gauge | `pool` | `occupancy()["slots"]` and `["workers"][W]["slots"]` |
| `nw.gate.slot.waiting` | observable gauge | `pool` | `occupancy()["waiting"]` (local pool) |
| `nw.gate.adhoc.cpus` | histogram | `project`, `tier` | `gate_jobs.adhoc_resources` result |
| `nw.gate.adhoc.mem` | histogram, `MiBy` | `project`, `tier` | same, via `gate_resources.mem_mb` |
| `nw.gate.adhoc.licenses` | counter | `project`, `tier`, `license` | same, one add per requested license name |
| `nw.worker.jobs` | observable gauge | `state`, `class`, `project` | `worker_job.jobs(cfg)` |

`pool` is `local` or the registered worker name. `class` is the SPEC-0511 job class (campaign,
gatejob, persona, bulk). `project` and `tier` are `-` where the record does not carry them
(campaign gate slots, jobs from an older coordinator). `nw.worker.jobs` emits a point for every
state in `worker_job.STATES` including zero, so a drained state is visible.

**Outcome mapping** (`otel.outcome(status)`), from `gate_jobs.EXIT`:
`passed`/0 -> `green`; `failed`/1 -> `red`; `error`/2 and any `JobError` (2) raised before a job
record exists -> `cannot-start`; `unavailable`/3, `transport_error`/4 and `lost`/4 ->
`box-unavailable`; `cancelled`/130 -> `cancelled`. `exit_code` keeps the numeric code, so 3 and 4
stay distinguishable. A `JobError` is counted with `project` when the target resolved and `-`
otherwise, and `tier` as requested (`adhoc` when `--cmd` gates were given).

**Record change.** `gate_jobs.create` stores `tier` in the `nw.gatejob.record.v1` record (additive
key; readers that ignore it are unaffected) so `_finish` can label without re-resolving.

**Cardinality.** Attributes are limited to the bounded set above (projects, three-plus-adhoc tiers,
five outcomes, a handful of exit codes, pools, states, classes, allowed licenses). No job id,
branch, requester or path is ever an attribute.

## Alternatives considered

- **A Prometheus text endpoint on `nw queue dashboard`** — only covers a running dashboard, not
  short-lived `nw gate run` processes, and adds a second scrape path to secure.
- **Derive metrics from the `gate_job` events ledger offline** — loses wait time and live pool
  occupancy and needs a separate exporter process.
- **Hard dependency on the OTel SDK** — the worker boxes run `uv sync` trees and the wheel stays
  small without it; an optional extra with a no-op fallback keeps every host working.

## Acceptance criteria

- [ ] With telemetry disabled (no `OTEL_*` endpoint, `agentic.otel.enabled` unset) or the SDK not
      importable, `otel.start` returns without error and every facade call is a no-op; no
      `opentelemetry` module is imported by `import nightwright`.
- [ ] A finished gate job records one `nw.gate.job.duration` sample and one `nw.gate.job.outcomes`
      increment labelled `project`, `tier`, `outcome`, `exit_code`; the five outcomes map as
      `passed`->`green`, `failed`->`red`, `error`->`cannot-start`,
      `unavailable`/`transport_error`/`lost`->`box-unavailable`, `cancelled`->`cancelled`, with
      `exit_code` 0, 1, 2, 3, 4, 130 as in `gate_jobs.EXIT`.
- [ ] A `JobError` raised before a record exists (for example an over-cap `--cpus`) increments
      `nw.gate.job.outcomes` with `outcome=cannot-start`, `exit_code=2`.
- [ ] `gate_slots.acquire` records `nw.gate.slot.wait` with the `waited_s` it already computes,
      labelled `project`, `tier`, `pool`.
- [ ] `nw.gate.slot.holders`, `nw.gate.slot.capacity` and `nw.gate.slot.waiting` observed values
      equal what `gate_slots.occupancy(cfg)` returns, per pool (`local` and each registered
      worker).
- [ ] An ad-hoc gate run with `--cpus 4 --mem 8G --licenses matlab:1` records `nw.gate.adhoc.cpus`
      = 4, `nw.gate.adhoc.mem` = 8192 MiBy and `nw.gate.adhoc.licenses` +1 with `license=matlab`;
      a run without `--cpus/--mem/--licenses` records none of them.
- [ ] `nw.worker.jobs` reports a count for every state in `worker_job.STATES` (zero included),
      labelled `state`, `class`, `project`, matching `worker_job.jobs(cfg)`.
- [ ] No metric attribute value is a job id, branch, requester or filesystem path.
- [ ] An exception raised inside the facade (exporter down, bad instrument call) does not change
      a gate job's final status, exit code, record or `gate_job` event, and `otel.flush` returns
      within its timeout when the endpoint is unreachable.
- [ ] `gate_jobs.create` stores `tier` in the record; existing record readers and the
      `nw.gatejob.*` and `nw.queue.gate_slots.v1` JSON outputs are otherwise unchanged.
- [ ] `pyproject.toml` declares the `otel` extra and `opentelemetry-sdk` in the dev group;
      `python3 tools/spec_lint.py` exits 0.

## Test plan

- **Automated tests:** new `tests/test_otel_metrics.py` with exactly one module-level marker,
  `pytestmark = pytest.mark.fast` (SPEC-0490 taxonomy: not tui, remote, or an `_e2e`/
  `_integration`/`_race` name). It uses the SDK's `InMemoryMetricReader` (injected through
  `otel.start(..., reader=...)`, the seam tests use instead of a network exporter) and asserts:
  the outcome mapping table for all six statuses; duration and outcome labels for a fake finished
  job; the pre-record `JobError` increment; `nw.gate.slot.wait` from an `acquire` with a stubbed
  `waited_s`; gauge values against a fixture `occupancy()` with a local pool and two workers;
  ad-hoc cpus/mem/license recording and its absence without flags; `nw.worker.jobs` zero-filled
  states against a fixture `worker_job.jobs`; that no attribute value matches `GATEJOB-` or a
  path; that a reader/exporter that raises leaves `gate_jobs._finish` results unchanged; and that
  with the SDK import blocked (`sys.modules` poisoned) `otel.start` is a no-op and
  `import nightwright` loads no `opentelemetry` module.
  Extend `tests/test_gate_jobs.py` (record stores `tier`; `_finish` calls the facade once) and
  `tests/test_gate_slots.py` (`acquire` calls the facade with `waited_s`) — these modules already
  carry their one marker, so no second tier is added.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0 (the new module has exactly one
  `pytestmark` tier).
- **Affected tests:** `python3 tools/affected_tests.py --run uv run pytest -q` plus
  `tests/test_otel_metrics.py`, `tests/test_gate_jobs.py`, `tests/test_gate_slots.py`,
  `tests/test_cli_gate_slots.py`.
- **Manual verification:** on a host with an OTLP collector (or `otel-cli`/a local
  `opentelemetry-collector` with a debug exporter), `uv sync --extra otel`, set
  `OTEL_EXPORTER_OTLP_ENDPOINT`, run `nw gate run --project <P> --cmd "true"` and confirm the
  collector shows `nw.gate.job.duration` and `nw.gate.job.outcomes{outcome="green"}`; run with a
  failing `--cmd` and see `red`; run with an unreachable endpoint and confirm the command still
  exits with its normal code within about 5 s of finishing. With the runner up, confirm
  `nw.gate.slot.*` and `nw.worker.jobs` arrive and agree with `nw queue gate-slots --json` and
  `nw worker jobs --json`.
- **Regression guard:** with no `OTEL_*` variable set, `tests/test_gate_jobs.py`,
  `tests/test_gate_slots.py` and `tests/test_cli_gate_slots.py` pass unchanged apart from the new
  `tier` assertion, and the `nw.gatejob.*` / `nw.queue.gate_slots.v1` JSON golden outputs are
  byte-identical.

## Rollout / migration

1. Land the facade, instrumentation, `tier` record key and the `otel` extra; metrics stay off
   everywhere by default.
2. On a host that wants metrics: `uv sync --extra otel`, export `OTEL_EXPORTER_OTLP_ENDPOINT`
   (and headers, if the backend needs them) in the unit environment of the runner and worker;
   restart them through their supervisors.
3. Verify with the manual steps above. Rollback is unsetting the endpoint; no data is migrated.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected automated tests pass; manual steps performed and noted.
- [ ] `python3 tools/test_tiers.py --check` exits 0.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` regenerated (`python3 tools/spec_lint.py --write-ledger`) and
      `python3 tools/spec_lint.py` exits 0.

## Open questions

- None; instrument names and attribute sets above are the decision and may be tuned from
  collector evidence after shipping.
