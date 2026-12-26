---
id: SPEC-0599
title: Gate jobs emit OpenTelemetry metrics (facade, duration, outcome, ad-hoc resources)
status: done
owner: user
created: 2026-11-16
updated: 2026-11-16
kind: feature
tags: [observability, otel, gates]
depends_on: [SPEC-0381, SPEC-0571]
source_idea: IDEA-1450
parent: none
---

## Context

IDEA-1450 asks for OTel metrics over the
gate pool and nw's Slurm jobs. That is three separable pieces; this spec is the first and the
foundation of the other two. Today a standalone gate job
([SPEC-0381](./0381-gate-run-standalone-remote-gating.md), `src/nightwright/agentic/gate_jobs.py`)
leaves a `nw.gatejob.record.v1` record with `status`, `exit` and `duration` (`_finish`), and a
`gate_job` ledger event, but nothing a metrics backend can scrape or receive: there is no history
of how long gates take, how often they are red, cannot start or hit an unavailable box, or what
ad-hoc `--cmd` gates ask Slurm for ([SPEC-0571](./0571-nw-gate-run-cmd-let-ad-hoc-gates-request-slurm.md)).
The repo has no OpenTelemetry code and no OTel dependency (`pyproject.toml`).

Facts about the code this spec relies on: `gate_jobs.create` already copies `tier` from the
resolved target into the record (`gate_jobs.py` `create`); `gate_jobs.resolve` leaves `tier` at its
default `loop` for `--cmd` gates and marks nothing as ad-hoc; a `JobError` is caught in
`cli_gate.gate_run` (`except J.JobError`), not in `gate_jobs`; `gate_run` exits 3 when
`J.worker_pools(cfg)` is empty before any record exists; a reused job (`J.create` returned
`reused=True`) only `follow`s another process's job; `nw gate run --detach` spawns the hidden
`nw gate _exec <id>` child, which is the process that runs `J.execute` and `_finish`.

## Goals / Non-goals

**Goals**
- A small OTel facade (`src/nightwright/agentic/otel.py`): config, enablement, no-op fallback,
  `start`, `flush`, and a reader seam for tests.
- Gate-job metrics labelled by project and tier: a duration histogram and an outcome counter
  (green / red / cannot-start / box-unavailable / cancelled, with the exit code).
- Requested cpus, memory and licenses of each ad-hoc `--cmd` gate job.
- No cost and no behavior change when OTel is not configured or the SDK is absent.

**Non-goals** (each is a follow-up spec that depends on this one)
- Gate-slot wait time and pool occupancy (holders vs capacity, waiters from
  `nw queue gate-slots`): a separate spec on `gate_slots.acquire` / `occupancy()`.
- nw Slurm job states (`nw queue jobs`, `queue_jobs.listing`, SPEC-0512, fetched over SSH): a
  separate spec with its own cached, non-blocking collection strategy.
- Traces and logs; a bundled collector, dashboards or alert rules.
- Any change to gate semantics, exit codes, ledger events, the `nw.gatejob.*` JSON or
  `nw.queue.gate_slots.v1`.
- Counting `lost` jobs (a state derived by `status_of` for a dead pid, never passed to `_finish`).

## Decision

Add one facade module that creates instruments through the OpenTelemetry metrics API and exports
OTLP/HTTP when enabled. The SDK is an optional `otel` extra; with it absent or telemetry not
enabled every facade call is a no-op. Gate jobs call the facade where they already know the value:
`_finish` for finished jobs, `execute` for ad-hoc resources, and `cli_gate.gate_run` for the
paths that end before a job record exists. Telemetry failures are swallowed: they never change a
gate's status, exit code, record or event.

## Design

**Enablement and config.** `agentic.otel` in the host config, read like `gate_jobs.settings`
(a bad value falls back to its default): `enabled` (`null` = auto: on when
`OTEL_EXPORTER_OTLP_ENDPOINT` or `OTEL_EXPORTER_OTLP_METRICS_ENDPOINT` is set; `true`/`false`
force), `export_interval_s` (default 15), `service_name` (default `nightwright`). Endpoint,
headers and resource attributes come only from the standard `OTEL_*` environment variables, so no
credential is written to nw config. `otel.start(cfg, role, reader=None)` is idempotent and returns
without effect when disabled, when `opentelemetry-sdk` / `opentelemetry-exporter-otlp-proto-http`
cannot be imported, or on any error; `reader` is the seam tests use to inject an
`InMemoryMetricReader`. The facade imports OpenTelemetry lazily inside `start`, so
`import nightwright` never needs the extra. `pyproject.toml` gains
`otel = ["opentelemetry-sdk>=1.27", "opentelemetry-exporter-otlp-proto-http>=1.27"]` and the dev
group gains `opentelemetry-sdk`.

**Entry points and the exit hook.** Both `nw gate run` (`cli_gate.gate_run`) and the hidden
`nw gate _exec` (`cli_gate.gate_exec`, the `--detach` child) run their body inside
`with otel.session(cfg, "gate"):`, a context manager that calls `otel.start(cfg, "gate")` on
entry and `otel.flush(timeout_s=5)` in a `finally`. Both commands end in `sys.exit(...)`, which
raises `SystemExit` through the `with`, so the flush runs on every exit path. With telemetry
disabled the session does nothing and adds no latency; with an unreachable endpoint the flush is
bounded by its 5 s timeout. The detaching parent of `--detach` records nothing about the job's
outcome (it exits before the job finishes); the `_exec` child records it.

**Instruments** (meter `nightwright`):

| Name | Kind | Attributes | Recorded at |
|---|---|---|---|
| `nw.gate.job.duration` | histogram, `s` | `project`, `tier`, `outcome` | `gate_jobs._finish`, from the `duration` it computes |
| `nw.gate.job.outcomes` | counter | `project`, `tier`, `outcome`, `exit_code` | `gate_jobs._finish`; and the pre-record paths below |
| `nw.gate.adhoc.cpus` | histogram | `project`, `tier` | `gate_jobs.execute`, once per ad-hoc job |
| `nw.gate.adhoc.mem` | histogram, `MiBy` | `project`, `tier` | same, via `gate_resources.mem_mb` |
| `nw.gate.adhoc.licenses` | counter | `project`, `tier`, `license` | same, adds N per `name[:N]` (N defaults to 1) |

**Outcome mapping** (`otel.outcome(status)`), with the call site that reaches each:

| Status / path | outcome | exit_code | Call site |
|---|---|---|---|
| `passed` | `green` | 0 | `_finish` |
| `failed` | `red` | 1 | `_finish` |
| `error` | `cannot-start` | 2 | `_finish` |
| `unavailable` (no worker, no slot, busy box) | `box-unavailable` | 3 | `_finish` (all `execute` paths, including empty `worker_pools`) |
| `transport_error` | `box-unavailable` | 4 | `_finish` (`RemoteFailure`) |
| `cancelled` | `cancelled` | 130 | `_finish` |
| `JobError` from `J.resolve` | `cannot-start` for code 2, `box-unavailable` for code 3 | `e.code` | `gate_run`'s `except J.JobError` |
| gate jobs disabled (`agentic.gate_jobs.enabled: false`) | `cannot-start` | 2 | `gate_run`, before `J.gc` |
| no placeable worker (`not J.worker_pools(cfg)`) | `box-unavailable` | 3 | `gate_run`, before `J.create` |

`exit_code` is the numeric code so 3 and 4 stay distinguishable though both map to
`box-unavailable`. A job that `J.create` returns with `reused=True` is not counted in this process
(the process that runs it counts it once). `lost` is not counted (Non-goals). Pre-record paths use
the target's `project` and requested `tier` when `resolve` got that far, else `project="-"`.

**Tier label.** `tier` is the record's `tier` (`loop`, `close`, `all`), except `adhoc` for a job
whose gates are `--cmd` gates. `gate_jobs.resolve` adds an additive `adhoc: true` key to the target
when `cmds` is non-empty (`false` otherwise), and `create` copies it into the record as `adhoc`.
The label helper is `otel.tier_label(rec)` = `"adhoc"` if `rec.get("adhoc")` else
`rec.get("tier") or "-"`, so records written before this spec keep their stored tier. Pre-record
paths use `adhoc` when `--cmd` was given. The record's `tier` key itself is unchanged.

**Ad-hoc resources.** `execute` reads the requested `resources` from `rec["gate_cfg"][0]` (all
`--cmd` gates of a job share one mapping, `resolve`) and records only the keys present, so a
`--cmd` job without `--cpus/--mem/--licenses` records none of them and defaults the worker applies
are not reported as requests.

**Cardinality.** Attributes are limited to registered project names, four tier values, five
outcomes, a handful of exit codes and the licenses allowed by `agentic.gate_jobs.adhoc.licenses`.
No job id, branch, requester, worker name or path is ever an attribute.

## Alternatives considered

- **A Prometheus text endpoint on `nw queue dashboard`** — misses short-lived `nw gate run`
  processes and adds a second scrape path to secure.
- **Derive metrics from the `gate_job` events ledger offline** — loses ad-hoc requests and needs a
  separate exporter process.
- **Hard dependency on the OTel SDK** — worker boxes run `uv sync` trees; an optional extra with a
  no-op fallback keeps every host working.
- **Derive `adhoc` from the `cmd-N` gate names** — couples telemetry to a naming convention; an
  explicit additive record key is clearer and testable.

## Acceptance criteria

- [x] With telemetry disabled (no `OTEL_*` endpoint, `agentic.otel.enabled` unset) or the SDK not
      importable, `otel.start` returns without error and every facade call is a no-op;
      `import nightwright` loads no `opentelemetry` module.
- [x] `gate_jobs._finish` records one `nw.gate.job.duration` sample and one
      `nw.gate.job.outcomes` increment for each of `passed`, `failed`, `error`, `unavailable`,
      `transport_error`, `cancelled`, labelled `project`, `tier`, `outcome`, `exit_code` per the
      mapping table (0, 1, 2, 3, 4, 130).
- [x] The pre-record paths in `cli_gate.gate_run` are counted once each in
      `nw.gate.job.outcomes` and record no duration: a `JobError` (outcome by `e.code`), gate jobs
      disabled (`cannot-start`, 2) and no placeable worker (`box-unavailable`, 3). A reused job
      and the `--detach` parent record nothing; the `_exec` child records the job's outcome.
- [x] `gate_jobs.resolve` sets `adhoc: true` for `--cmd` targets and `create` stores it in the
      record; the telemetry `tier` is `adhoc` for such a job and the record's `tier` otherwise
      (including for records without an `adhoc` key).
- [x] An ad-hoc job with `--cpus 4 --mem 8G --licenses matlab:2` records `nw.gate.adhoc.cpus` = 4,
      `nw.gate.adhoc.mem` = 8192 MiBy and `nw.gate.adhoc.licenses` +2 with `license=matlab`; a
      `--cmd` job without those flags and any non-ad-hoc job record none of them.
- [x] `nw gate run` and `nw gate _exec` both start telemetry and call `otel.flush(timeout_s=5)`
      from a `finally`, including on every `sys.exit` path; with an unreachable endpoint the
      process still exits with its normal code within the 5 s flush bound.
- [x] An exception raised inside the facade (bad instrument call, exporter down) does not change a
      gate job's final status, exit code, record or `gate_job` event, and no attribute value is a
      job id, branch, requester, worker name or filesystem path.
- [x] `pyproject.toml` declares the `otel` extra and `opentelemetry-sdk` in the dev group; the
      `nw.gatejob.v1` payload is unchanged (the record gains only the additive `adhoc` key);
      `python3 tools/spec_lint.py` reports no problem in this spec (the generated ledger is
      regenerated by nightwright).

## Test plan

- **Automated tests:** new `tests/test_otel_metrics.py` with exactly one module-level marker,
  `pytestmark = pytest.mark.fast` (SPEC-0490 taxonomy: not `tui`, `remote`, or an
  `_e2e`/`_integration`/`_race` name). It uses the SDK's `InMemoryMetricReader` through
  `otel.start(..., reader=...)` and asserts: `otel.outcome` for all six statuses and the three
  pre-record paths (parametrised); duration and outcome labels from a fake finished record;
  `otel.tier_label` for `adhoc: true`, for `loop`/`close`/`all`, and for a record with no `adhoc`
  key; ad-hoc cpus/mem/license recording and its absence without flags and for project gates; that
  no attribute value matches `GATEJOB-`, a path or a requester; that a failing reader/exporter
  leaves `_finish`'s record and return value unchanged; that `session` calls `flush` once on a
  normal return and on `SystemExit`; and that with the SDK import blocked (`sys.modules`
  poisoned) `start` is a no-op and `import nightwright` loads no `opentelemetry` module.
  Extend `tests/test_gate_jobs.py` (it already carries its one marker, so no second tier is
  added): `resolve` sets `adhoc` for `--cmd` and not for project gates, `create` stores it,
  `execute`/`_finish` call the facade once per finished job, a reused job (`create` returns
  `reused=True`) records nothing, and the CLI runner tests for `gate run` (JobError, disabled,
  no-worker exits) and `gate _exec` each record exactly one outcome and flush.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0.
- **Affected tests:** `python3 tools/affected_tests.py --run uv run pytest -q`, plus
  `tests/test_otel_metrics.py` and `tests/test_gate_jobs.py`.
- **Manual verification:** on a host with an OTLP collector (a local `opentelemetry-collector` with
  a debug exporter), `uv sync --extra otel`, set `OTEL_EXPORTER_OTLP_ENDPOINT`, run
  `nw gate run --project <P> --cmd "true" --cpus 2 --mem 1G` and confirm the collector shows
  `nw.gate.job.duration`, `nw.gate.job.outcomes{outcome="green",tier="adhoc"}` and the
  `nw.gate.adhoc.*` samples; repeat with `--cmd false` (`red`) and with `--detach` (the sample
  comes from the `_exec` child); point the endpoint at an unreachable address and confirm the
  command still exits with its normal code about 5 s after finishing.
- **Regression guard:** with no `OTEL_*` variable set, `tests/test_gate_jobs.py` and
  `tests/test_cli_gate_slots.py` pass unchanged apart from the new assertions, and the
  `nw.gatejob.v1` payload is byte-identical.

## Rollout / migration

1. Land the facade, the call sites, the additive `adhoc` record key and the `otel` extra; metrics
   stay off everywhere by default.
2. On a host that wants metrics: `uv sync --extra otel`, export `OTEL_EXPORTER_OTLP_ENDPOINT` (and
   headers if the backend needs them) where `nw gate run` is invoked.
3. Verify with the manual steps. Rollback is unsetting the endpoint; no data is migrated.
4. File the two follow-up specs (slot wait and occupancy; nw Slurm job states) once this is
   accepted; both build on `otel.start` and `otel.session`.

### Test record (2026-11-16)

- `uv run pytest -q tests/test_otel_metrics.py tests/test_gate_jobs.py tests/test_cli_gate_slots.py`:
  115 passed (33 new in `test_otel_metrics.py`, 10 new in `test_gate_jobs.py`).
- `python3 tools/test_tiers.py --check`: exit 0.
- `python3 tools/affected_tests.py --exclude-marks=integration,tui,remote,perf --run uv run pytest -q
  -n 2`: 8516 passed, 10 failed. All 10 failures need `node`, which is not on PATH on this host
  (`test_dashboard_*_under_node`, `test_dashboard_page`, `test_pi_*`, `test_backend_preflight_extend`);
  none touches this change. The full suite is left to gating.
- Manual (no collector on this host): with `uv run --isolated --extra otel`, a local HTTP receiver
  as `OTEL_EXPORTER_OTLP_ENDPOINT` got one `POST /v1/metrics` carrying `nw.gate.job.outcomes` after
  `otel.session` exited. With the endpoint at an unreachable address, `session` returned 5.6 s after
  entry and the process ended with no second export wait.

### As shipped (2026-11-16)

- `otel.session` is a context manager as designed; `cli_gate` applies it to `gate run` and
  `gate _exec` through a small `_in_session("gate")` decorator, so the command bodies are unchanged.
- The OTLP exporter is built with `timeout=5` and the provider with `shutdown_on_exit=False`:
  without them an unreachable endpoint cost 10 s in `flush` and the SDK's atexit shutdown re-exported
  for another timeout. `flush` is now the one bounded export of a short-lived gate process.
- Pre-record outcomes go through `otel.record_exit(project, tier, code)`, which maps the exit code
  with `otel.outcome_for_exit`; `resolve` sets `adhoc` in the target, `create` copies it with
  `bool(target.get("adhoc"))`, so targets built before this spec create a non-ad-hoc record.
- `service.instance.id` is `<role>@<hostname>`; histograms use views with explicit buckets
  (duration 1..3600 s, mem 512..16384 MiBy, cpus 1..16).
- Review loop 2 (resource identity, flush, lazy start). `service.instance.id` is now
  `<role>@<host>:<pid>-<random>`, unique per process, not `<role>@<hostname>` as designed: gate
  processes are short-lived and export cumulative sums from zero, so a shared identity made a
  backend read them as one resetting series and undercount outcomes. Unique identity was chosen over
  delta temporality because every OTLP backend accepts cumulative data. `OTEL_SERVICE_NAME` and an
  `OTEL_RESOURCE_ATTRIBUTES` `service.instance.id` win over these defaults.
- `otel.session` no longer calls `start` on entry: it opens the session and the first `record_*`
  inside it starts telemetry (once), so the `--detach` parent and a reused-job `--wait` process,
  which record nothing, never build an exporter. Pre-record exits record, so they start it. The
  `finally` still flushes (a no-op when nothing started), and `flush` also swallows
  `KeyboardInterrupt` so a Ctrl-C cannot replace the gate's exit code.
- A `start` that fails after building the provider shuts it down; `record_adhoc` computes cpus, mem
  and licenses before recording any, so a bad value records none.
- Gate round 1 failed `tests/test_federation_mail.py::test_outbox_batches_are_capped_by_count_and_bytes`
  on the worker box. Not caused by this branch: no federation file imports or reads `otel`, and the
  test passes here alone and in three runs of the whole file. `relay_mail` waits `POOL_WAIT_S` (2.5 s)
  for each host's GET+POST and drops a host still running, "neither acked nor moved"; on a loaded box
  the signed 200-message POST overran that bound, the outbox was not acked, and the second pass re-sent
  from uid 0. The test now sets `F.POOL_WAIT_S` to 60 s (monkeypatched, restored by pytest) so it no
  longer races the wall clock; `federation.py` is unchanged. Confirmed by forcing a tiny bound, which
  reproduces the dropped first batch.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected automated tests pass; manual steps performed and noted.
- [x] `python3 tools/test_tiers.py --check` exits 0.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated (`python3 tools/spec_lint.py --write-ledger`) and
      `python3 tools/spec_lint.py` exits 0.

## Open questions

- None; instrument names and attribute sets above are the decision and may be tuned from
  collector evidence after shipping.
