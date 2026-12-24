---
id: SPEC-0521
title: "Retire pull workers: remove the coordinator job API, pull_jobs, pull_worker and nw serve --jobs"
short_title: Retire pull workers
status: done
owner: user
created: 2026-11-09
updated: 2026-12-23
milestone: "M9: agentic workflow"
parent: SPEC-0501
tags: [agentic, workers, cleanup]
depends_on: [SPEC-0529, SPEC-0530, SPEC-0532, SPEC-0533]
supersedes: [SPEC-0334]
---

## Context

SPEC-0334 added pull workers for machines the coordinator cannot reach over SSH. The coordinator serves a
job API (`nw serve --jobs`, `pull_jobs.py`, 1,176 lines) and the worker polls it (`nw worker serve`,
`pull_worker.py`, 501 lines). Two test files cover them (1,906 lines).

Nobody uses it. The only server is reached over SSH, the coordinator is a laptop that sleeps and so
cannot serve jobs reliably, and the registry holds no pull worker (checked 2026-12-23).

The federation code does use a few helpers from `pull_jobs.py`:

| Module | Uses |
|---|---|
| `federation.py` | `MAX_FRAMES_BYTES` |
| `federation_host.py` | `HANDLER_TIMEOUT_S`, `MAX_FRAMES_BYTES`, `split_bind`, `check_bind` |
| `cli_hosts.py` | `token_hash` |

## Goals / Non-goals

**Goals**
- Remove pull workers: code, commands, configuration, tests and docs.
- Federation behaves exactly as before.

**Non-goals**
- Any other support for workers behind NAT.
- `nw serve --dashboard` and `nw serve --federate`.

## Decision

Move the shared helpers to a small neutral module, then delete everything specific to pull workers. This
supersedes SPEC-0334 as a whole.

## Design

**First commit: move the helpers.** A new module `src/nightwright/agentic/serve_common.py` holds
`HANDLER_TIMEOUT_S`, `MAX_BODY_BYTES` (today's `MAX_FRAMES_BYTES`), `TAILSCALE_NETS`, `token_hash`,
`split_bind` and `check_bind`, with unchanged code and values. The three federation modules and
`tests/test_federation_channel.py` import from it. The module imports nothing from nightwright.

**Second commit: delete.**

- `pull_jobs.py` and `pull_worker.py`.
- `cli_worker.py`: `nw worker serve`, `nw serve --jobs` and `--client-ca`, which only `--jobs` accepted.
  `nw serve` then requires exactly one of `--dashboard` and `--federate`. The entry `worker serve:kinds`
  in `completion.py` goes too. `federation_host.make_federate_server` keeps its `client_ca` refusal
  unchanged.
- `cli_workers.py`: `nw workers add --pull` and `--url`, `_add_pull`, `nw workers token`, and the pull
  branches of `rm`, `update` and `config`, and the `(pull)` fallback in `nw workers list`. `--ssh`
  becomes required for `add`.
- `workers.py`: `MODES` becomes `("ssh",)`, and the pull branches of `_check_record`, `check` and
  `reconcile_draining` go.
- `remote_gates.py`: the pull branches of `cut`, `run`, `run_detached`, `_call`, `_submit`, `_follow`,
  `_cancel_job` and `_give_up`. `_cancel_job` then only calls `_cancel`, so its callers use `_cancel`
  directly. `UNCHARGED` and the `rotated` loss reason go, here and in `remote_personas._lost`, and so
  does the comment about it in `gates._retry`.
- `remote_personas._lost_event` loses its `charged` parameter. `persona_gate.lost_since` keeps reading
  `charged: false`, because older ledgers may hold it.
- `remote_personas._follow`, `remote_jobs.has_async`, `remote_jobs.prune`, `queue_jobs.py`,
  `workers_update.py` (`PULL_MSG`) and the text in `data_usage.py`: their pull branches.
- The config key `agentic.workers.coordinator_url`.

**A leftover registry entry.** The registry marks a pull worker with `mode: "pull"`. `_check_record` raises
"worker NAME: pull workers were retired (SPEC-0521); delete its entry from workers.json". The
check comes before the `MODES` check, whose generic message would otherwise win. Like any other invalid
entry, this makes the whole registry unreadable until it is fixed: strict readers such as
`nw workers list` show the message and exit non-zero, while `workers.load()` returns no workers.

**Docs:** the "Pull workers" section of `docs/WORKFLOW.md`, the `serve`, `worker` and `workers` rows of
`docs/product/reference/index.md`, `docs/product/loop/closing-and-queue.md`, and the "Remote workers"
paragraph of `README.md`.

In total about 1,800 source lines and 1,900 test lines go.

## Alternatives considered

- **Keep it, unused.** Every change to the remote-gate code has to carry its branches, and it is a network
  service that accepts jobs.
- **Copy the helpers into the federation modules.** Three modules need them, and `check_bind` decides which
  addresses may be served without TLS. It should exist once.
- **Skip a pull entry silently.** A configured worker would then be missing without explanation.

## Acceptance criteria

- [x] `pull_jobs.py` and `pull_worker.py` are gone, and nothing in `src/` or `tests/` imports them.
- [x] `nw serve --jobs`, `nw worker serve`, `nw workers token` and `nw workers add --pull` are rejected as
      unknown options or commands.
- [x] `nw serve --federate` and `nw serve --dashboard` work as before, with the same bind rules.
- [x] `nw workers list` with a `mode: "pull"` entry in the registry exits non-zero and prints the message
      above.
- [x] `rg -n '"pull"|\(pull\)|UNCHARGED' src/nightwright/agentic` finds nothing except the refusal in `workers.py`.
- [x] `rg -n -i 'pull.worker|nw worker serve|serve --jobs|workers token|add .*--pull' README.md
      docs/WORKFLOW.md docs/product` finds nothing.
- [x] SPEC-0334 is `superseded` with `superseded_by: SPEC-0521`; the ledger is regenerated.

## Test plan

- **Delete** `tests/test_pull_workers.py` and `tests/test_pull_workers_security.py`. First move any test of
  `check_bind`, `split_bind` or `token_hash` to a new `tests/test_serve_common.py`, which must cover a
  loopback, a Tailscale, a wildcard and a public address, each with and without TLS.
- **Adapt:**
  - `tests/test_federation_channel.py`: the import comes from `serve_common`. `_lease_checker_threads` and
    the two assertions that no pull server is running go. In `test_bind_and_serve_flags` the
    `PJ.make_server` patch goes, and the mode combinations become `[]` and `["--dashboard", "--federate"]`.
  - `tests/test_dashboard_serve_cli.py`: the `--jobs` and `--client-ca` tests go; the "exactly one mode"
    test uses the remaining two.
  - `tests/test_dashboard_imports.py`: `serve_common` replaces `pull_jobs` in `SERVE_SIDE`.
  - `tests/test_rich_output_guard.py`: the `pull_worker.py` entry goes.
  - `tests/test_remote_gates_detached.py`: the pull case goes.
  - `tests/test_remote_persona_limits.py`: `test_an_uncharged_loss_restarts_the_cap_clock_of_the_local_rerun`
    goes. `test_a_local_rerun_after_a_late_loss_keeps_its_cap_slot` still covers the clock restart.
  - `tests/test_worker_host_config.py`: in `test_pull_and_unknown`, the pull record and its cases go. The
    unknown-name and `box` cases stay.
  - `tests/test_worker_job_reconcile.py`: in `test_attached_campaign_and_pull_skipped`, the pull record and
    its cases go. The attached-campaign and persona cases stay.
- **New test:** the refusal of a `mode: "pull"` entry.
- **Leave alone:** the `test_pull_worker*` file-name rule in `tools/test_tiers.py`. The persona prompts quote
  it, and it is harmless.
- **Regression guard:** all `tests/test_federation_*.py`, plus the affected tests of `workers.py`,
  `remote_gates.py`, `remote_personas.py` and the CLI.
- **Manual check (after merge):** `nw workers list` and `nw workers check morais-server` succeed, and one
  `nw gate run` passes on the server.

## Rollout / migration

Goes before SPEC-0520, which depends on it: both edit `remote_gates.py` and `gates.py`. Implement as the two
commits in Design. No data needs migrating.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed: the automated tests pass. The post-merge server check is recorded under
      As shipped as pending until it has been run.
- [x] No regressions: affected tests pass.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated; `python3 tools/spec_lint.py` exits 0.

### As shipped

The automated tests and the review (score 83) passed; every acceptance criterion is met. The manual check
after merge (`nw workers list` and `nw workers check morais-server` succeed, and one `nw gate run` passes on
the server) is **pending**: it needs the merged code on the worker, so the steward runs it after
`nw workers update` and records the result here or files a fix idea if it fails.

## Risks

- **Federation regressions**, since it shares the moved helpers. The first commit moves them without any change
  in behaviour, and the federation tests run against it before anything is deleted.

## Open questions

- None.
