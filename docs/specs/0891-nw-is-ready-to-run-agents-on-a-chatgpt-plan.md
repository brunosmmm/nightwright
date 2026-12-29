---
id: SPEC-0891
title: "nw is ready to run agents on a ChatGPT plan through Pi"
short_title: "Agents on a ChatGPT plan"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2196
parent: SPEC-0865
kind: feature
depends_on: [SPEC-0884]
---

## Context

The test under ESC-0146 (IDEA-2183) ran reviews with a GPT model through nw's Pi backend on a ChatGPT plan. It worked, and
showed gaps that stop a trial from being safe:

- The `gpt` model set (`agentic/model_set_defs/gpt.yaml`, SPEC-0466) names `gpt-5.6-sol`, which the plan refuses
  (`model_not_in_accessible_catalog`). On 2026-12-28 `gpt-5.6-luna`, `gpt-6.1-terra`, `gpt-6.1-sol`, `gpt-6.2-sol` and the
  astra models answered.
- Pinning an item to Pi maps it to Claude models (`agentic/pi_map.yaml`). Anthropic's terms do not allow that with a
  subscription.
- `pi auth check` says ready with an expired sign-in. nw's preflight (`agentic/backend_preflight.py`) only looks for a
  non-empty row in Pi's `auth.json`.
- Nothing asks whether a project's code may go to another provider.
- A model set is one host setting (`agentic.model_set`), so a trial changes the user's settings.
- A run records its backend (SPEC-0867), not how it was billed or how much of the plan is used.

## Goals / Non-goals

**Goals**
- A project's code goes to a new provider only after a permission for that project. The permission is off by default.
- A refused model, a dead sign-in and a disallowed sign-in are faults that hold the step and spend no retry.
- One item can be tried on a model set without changing the user's settings.
- Each Pi run says which provider and billing it used, and the plan's usage when the sign-in sends it.

**Non-goals**
- Turning the permission on for any project. That is the human's setting. The idea's trial is for nw's own project only.
- Moving work to another provider when a limit nears, or reading a ChatGPT limit as its own cause (IDEA-2182, IDEA-2183).
- A permission for the Claude or Cursor backends, whose behavior stays as it is.
- A dashboard page or column for plan usage.

## Decision

Keep Pi as it is and put checks in front of it. A host-only, per-project permission decides whether a Pi provider may be
used at all; without it the run stays on Claude. Before a Pi run starts, nw resolves the sign-in (refreshing it) and asks
the account whether the set's models answer. Pi never uses the `anthropic` provider with an account sign-in. A model set can
be pinned on one item. Each Pi run records provider, billing, plan and usage.

## Design

```nw-picture
part: Agent runs
picture: none
```

### Model set

`agentic/model_set_defs/gpt.yaml`: the three reviewers that name `openai/gpt-5.6-sol` (`spec_reviewer`,
`conformance_reviewer`, `adversarial_reviewer`) name `openai/gpt-6.2-sol`, the model of the same-work review test. The
others stay. This amends the model list of SPEC-0466.

`agentic/tier_map.yaml`: the `pi.judge` row names `openai/gpt-6.2-sol` instead of `openai/gpt-5.6-sol`. The park judge and
every tiered run on a plain Pi runner take these rows.

A run bound to Pi by a model set keeps the set's providers. A tier row (`agentic/tiers.py` `tier_model`, also used by the
park judge) whose provider the set does not name is ignored, and the persona's set model is used.

### Permission

New host setting, default empty:

```yaml
agentic:
  pi_consent:
    Meta-Tools: [openai]
```

It is read from the merged host config only, never from a project's `.nw/` files, which an agent can edit in its worktree. A
bad shape is a config error like the other `agentic` checks.

One routing function decides the backend of a run, used by `personas.build_request`, `backend_preflight.spawn_backend` and
`spec_review.run_spec_review` (`nw spec review`, also when the queue's runner runs it as a review job). For a spec review the
project is the registered project of the spec's root (a campaign worktree counts as its repository's project; for an outbox
spec, its `target_project`); if none is found, the run has no project.
When the result is Pi with a provider other than `anthropic`, and `pi_consent[<project>]` does not list that provider, the
run is built for `claude` instead: the profile's alias, or the Claude tier row where tiers are on. A run with no project is
treated the same. A run that belongs to an item gets one step in its ledger: `pi_not_permitted`, once per item and provider, naming the setting to add. The
run is an ordinary Claude run, not a fault.

As a backstop, every place that launches a `PiRunner` request (the coordinator, the worker dispatch, `run_spec_review`)
refuses one whose provider is not `anthropic` and not permitted for its project; a request with no known project is refused.

### Sign-in

`pi_exec.mjs` resolves the credential with the SDK's `getAuth`, which refreshes an expired sign-in, instead of relying on
`checkAuth`. A failed resolution, and an authentication refusal from the provider during a run, end with the fault text
`sign in to <provider> again`. `--probe` uses the same resolution.

`anthropic` through Pi is allowed only with an API credential. It is refused with `anthropic in Pi needs an API key` when
the resolved sign-in is an account (`oauth`), comes from `ANTHROPIC_OAUTH_TOKEN`, or is a token starting `sk-ant-oat`
(from any variable). An API key and workload identity federation pass. `pi_exec.mjs` enforces this, so it also holds on a
worker; the coordinator's preflight reports it before the launch. The text of the fault's question offers a permitted model
set or the `claude` backend.

### Model check

New `pi_exec.mjs --ask <provider/id>...`: for each model one minimal request with no tools, no project files and nothing
from the item. It prints one JSON object with a result per model: `answered`, `refused` (the account does not offer it),
`signin`, or `unknown` (network, rate limit, timeout).

The preflight of a Pi spawn asks for every distinct model of the resolved set whose provider passed the permission and
sign-in checks (without a set, the spawn's own model). The call is limited to 30 s. The runner keeps the answers in memory,
keyed by provider, model and the modification time of Pi's `auth.json`: `answered` for 24 h, `refused` and `signin` for
1 h, `unknown` not at all (the run goes ahead). `refused` holds the step with `model <provider/id> refused by the account`.
The same text is produced when a run itself fails with `model_not_in_accessible_catalog`.

### Faults

The three texts join `backend_preflight`'s environment fault patterns and `fault_kind` (kind `pi`). They follow SPEC-0484:
the step is held, no triage or review retry is spent, one escalation names the fix.

### A model set per item

`nw queue add --model-set NAME` stores `model_set` in the item's state. `nw queue backend <campaign> --model-set NAME`
sets it on a live item, and `--model-set default` clears it. Both refuse an unknown or invalid set, and `--model-set`
together with a runner. Setting a runner pin clears the item's set, and the reverse. Both print a warning when the set
names a provider the project has no permission for.

`resolve_model_set` takes the item's state: the item's set wins over `agentic.model_set`. Every reader of the set uses it
(`build_request`, `spawn_backend`, `spec_review.run_spec_review`, `pi_map.probe_providers`, `runner.pi_needed`,
`runner.cursor_needed`). A spec review uses the set pinned on the live item of that project and spec, also in the queue's
review job; with no such item it uses `agentic.model_set`.
`NW_AGENTIC_RUNNER` behaves as before.

### Record

The `result` line of `pi_exec.mjs`, and then the run record (`agentic/runner.py`), gain for Pi runs:

| key | value |
|---|---|
| `provider` | the Pi provider |
| `billing` | `account` or `api_key` |
| `plan` | the plan's name when the sign-in or a response states it, else null |
| `plan_usage` | `{primary_pct, primary_reset, secondary_pct, secondary_reset}` from the last response that sent them, else null |

`pi_exec.mjs` reads the response headers through the SDK's `after_provider_response` event (the `x-codex-primary-*` and
`x-codex-secondary-*` headers of the `openai-codex` sign-in; the implementer checks the names against the installed SDK). A
sign-in or transport that sends none leaves null. No token or other credential value is written. Backend, model and token
usage are recorded as today. A run on another backend has none of the four keys.

### Map changes

- `_records.yaml`, record `Agent run`: add the field `provider, billing and plan use`.

## Alternatives considered

- **Refuse the item without permission** — the idea says it stays on Claude, and a refusal would stop work.
- **Permission in the project's `.nw/project.yaml`** — an agent in a campaign worktree could grant it to itself.
- **A fixed list of allowed models** — it goes stale; only the account knows what it answers.
- **Rely on the first failing run** — a refused reviewer model would show only after the implementer had spent its run.

## Acceptance criteria

- [x] The `gpt` set loads and names no `gpt-5.6-sol`; its three strong reviewers name `openai/gpt-6.2-sol`.
- [x] With tiers on, a deep-tier or park-judge run under the `gpt` set uses an `openai` model other than `gpt-5.6-sol`, and
      no `pi` row of the built-in tier map names `gpt-5.6-sol`.
- [x] With `pi_consent` empty, an item on the `gpt` set builds `claude` requests only and its ledger has one
      `pi_not_permitted` step; with `openai` listed for its project the same item builds `pi` requests.
- [x] With `pi_consent` empty, `nw spec review` and the queue's review job under the `gpt` set run on `claude` and launch
      no `pi_exec.mjs`.
- [x] A `pi_consent` in a project's `.nw/` files grants nothing.
- [x] A Pi request for a provider that is neither `anthropic` nor permitted is not launched.
- [x] An `anthropic` run in Pi with an account sign-in, `ANTHROPIC_OAUTH_TOKEN` or an `sk-ant-oat` token is refused before
      any model request; with an API key it runs.
- [x] A sign-in whose refresh is refused holds the step with `sign in to <provider> again`, at preflight, in `--probe` and in
      a run.
- [x] A model the account refuses holds the step with a text naming the model, from the model check and from a run; no retry
      is spent and the item is not failed.
- [x] An `unknown` model check result holds nothing, and a cached `answered` result causes no second request within 24 h.
- [x] `nw queue add --model-set gpt` and `nw queue backend <campaign> --model-set gpt` pin the set on that item only, leave
      `config.yaml` unchanged, and refuse an unknown name or a runner given with it. A spec review of that item's spec, by
      `nw spec review` or the queue's review job, uses the pinned set.
- [x] A Pi run record holds `provider`, `billing`, `plan` and `plan_usage`, with percentages when the response sends them and
      null when it does not; it holds no credential value.

## Test plan

- **Automated tests:**
  - `tests/test_model_sets.py`: the new `gpt` models; the item's set over the host set; tier rows of another provider ignored.
  - `tests/test_agentic_tiers.py`: the new `pi.judge` row.
  - `tests/test_pi_providers.py` (new, `pytestmark = pytest.mark.fast`): permission routing with and without consent, a
    project-file consent ignored, the launch backstop, the ledger step written once, `--model-set` on `add` and `backend`,
    the model check's cache and each result, with a fake `--ask`; `run_spec_review`, direct and through
    `runner_jobs.run_job`: `claude` and no `pi_exec.mjs` without consent, the backstop, and the item's pinned set.
  - `tests/test_backend_preflight_extend.py`: the three fault texts are environment faults of kind `pi`; the `anthropic`
    credential cases; no retry spent.
  - `tests/test_pi_exec_js.py`: with a fake SDK, `getAuth` failure, the `anthropic` refusals with no model request, `--ask`
    results including `model_not_in_accessible_catalog`, usage headers present and absent, no credential in the output.
  - `tests/test_pi_runner.py`: the four keys reach the run record.
- **Manual verification:** if Pi has a working `openai` sign-in, run
  `node src/nightwright/agentic/pi_exec.mjs --ask openai/gpt-5.6-luna openai/gpt-6.1-terra openai/gpt-6.2-sol` (it sends no
  project content) and record the answers under `### Test record`. Without one, record that the real call was not made.
- **Regression guard:** the existing tests of the files above pass. `python3 tools/test_tiers.py --check` exits 0 when
  `tools/test_tiers.py` exists. The project's gates pass.

### Test record (2026-12-29)

Ran `uv run pytest -q` on `tests/test_pi_providers.py`, `test_model_sets.py`, `test_agentic_tiers.py`,
`test_agentic_personas.py`, `test_backend_preflight_extend.py`, `test_pi_runner.py` and `test_pi_exec_js.py`: all pass
(`node --test tests/js/pi_exec.test.js`: 72 pass). `python3 tools/test_tiers.py --check` exits 0. The affected tests and the suites were left to gating.

- AC1: `tests/test_model_sets.py::test_gpt_set_names_no_refused_model`
- AC2: `tests/test_agentic_tiers.py::test_deep_and_park_judge_under_gpt_use_an_accepted_openai_model`,
  `::test_builtin_pi_rows_name_no_refused_model`, `::test_a_tier_row_of_a_provider_the_set_does_not_name_is_ignored`
- AC3: `tests/test_pi_providers.py::test_without_consent_the_set_builds_claude_and_one_ledger_step`
  Also `::test_a_refused_set_run_with_tiers_on_takes_the_claude_row` and
  `tests/test_park_judge.py::test_an_unpermitted_set_model_on_pi_takes_the_claude_row`.
- AC4: `tests/test_pi_providers.py::test_spec_review_without_consent_runs_on_claude`
- AC5: `tests/test_pi_providers.py::test_a_project_file_grants_nothing`
- AC6: `tests/test_pi_providers.py::test_the_backstop_refuses_at_every_launch`, `::test_spec_review_backstop`,
  `::test_a_remote_run_falling_back_locally_is_held`
- AC7: `tests/test_backend_preflight_extend.py::test_anthropic_in_pi_takes_an_api_credential_only`;
  `tests/js/pi_exec.test.js` "anthropic account credentials are refused with no model request"
- AC8: `tests/js/pi_exec.test.js` "a refused refresh is a sign-in fault before any prompt", "--probe: a refused refresh
  names the sign-in", "--ask: one result per model"; `tests/test_pi_providers.py::test_model_check_results_and_cache`,
  `::test_a_run_fault_holds_the_next_gate`
- AC9: `tests/test_pi_providers.py::test_the_spawn_asks_set_models_and_its_own`;
  `tests/test_backend_preflight_extend.py::test_do_persona_converts_pi_startup_fault`; `tests/js/pi_exec.test.js` "a
  refused model and a 401 during a run are named faults"
- AC10: `tests/test_pi_providers.py::test_model_check_results_and_cache`
- AC11: `tests/test_pi_providers.py::test_add_and_backend_pin_the_set_on_one_item`,
  `::test_a_batch_add_pins_the_set_on_every_item`, `::test_spec_review_uses_the_live_items_pinned_set`
  Also `::test_the_pin_warnings_stay_out_of_json` and
  `tests/test_completion.py::test_model_set_options_complete_the_known_sets`.
  After the review, in `tests/test_pi_providers.py`: `::test_an_idea_add_pins_the_set` (an idea, alone and in a batch),
  `::test_a_finished_item_refuses_a_model_set` (the plan and the re-check under the lock),
  `::test_an_empty_set_name_is_refused`; the review job and a finished item's pin are in
  `::test_spec_review_uses_the_live_items_pinned_set`
- AC12: `tests/test_pi_runner.py::test_provider_billing_and_usage_reach_the_run_record`; `tests/js/pi_exec.test.js`
  "usage headers reach the result, without the credential"

Changed existing tests, and why: `gpt-5.6-sol` expectations became `gpt-6.2-sol` (Model set); tests that build or launch
an `openai` request now list `pi_consent` and a project (Permission); in `pi_exec.test.js` the fakes whose `getAuth`
always threw now answer the sign-in call and throw afterwards (sign-in resolves with `getAuth`), and the `--probe`
missing-credential test counts `completeSimple` calls instead of `getAuth` calls for "no model request".

After the first gate (same day): `test_agentic_effort_ceiling.py` failed because its `park_judge` request on `pi` had no
permission. Its `_req` helper now grants `openai`, for every backend, so the `gpt` row of its ceiling matrix also stays on
Pi. For the same reason `test_park_judge.py::test_a_set_model_without_a_provider_on_pi` and
`test_agentic_tiers.py::test_flag_off_is_byte_identical` (it passed, but on `claude`) grant it; no assertion changed.
`tests/conftest.py` now clears the model check's cached answers before each test. The same pass added shell completion for
`--model-set` and moved the pin warnings to the console (SPEC-0185 guard). Run after that: the files above with
`test_agentic_effort_ceiling.py`, `test_park_judge.py`, `test_completion.py`, `test_rich_output_guard.py`,
`test_daily_main_check.py`, `test_system_timeline.py` and the `tree_guard` tests: all pass. The affected selection was not
run here (SPEC-0645).

After the second gate: `test_system_map.py::test_the_repositorys_own_list_of_records` expected the old `Agent run`
fields; it now also lists `provider, billing and plan use` (Map changes). All of `tests/test_system_map.py` passes.

Manual verification with a working `openai` account sign-in (no project content sent):

- `pi_exec.mjs --ask`: `gpt-5.6-luna` answered, `gpt-6.1-terra` answered, `gpt-6.2-sol` answered, `gpt-5.6-sol` refused.
- One run in an empty directory (`gpt-5.6-luna`, prompt "Reply with {}"): success, `provider` `openai`, `billing`
  `account`, `plan` and `plan_usage` null; the `after_provider_response` hook fired with status 200.

After the review (same day), more tests in `tests/test_pi_providers.py`:
`test_only_a_local_runs_sign_in_fault_is_remembered`, `test_a_worker_may_take_a_step_whose_model_this_host_cannot_use`,
`test_another_backends_text_is_not_a_pi_fault`, `test_model_check_answers_survive_a_token_refresh_during_the_ask`,
`test_the_cache_is_readable_while_the_account_is_asked`; the backstop test now shows that a refused request never looks
for a worker. `test_pi_runner.py::test_provider_billing_and_usage_reach_the_run_record` now covers a killed run, and
takes its "another backend" case from a request with no Pi provider (it used a Pi request with no result keys).
`test_the_other_run_steps_remember_only_a_local_sign_in_fault` covers the worker case at the spec review, spec
writing and conflict resolver steps; `test_only_a_local_runs_sign_in_fault_is_remembered` covers the persona step.

### As shipped (2026-12-29)

- The `openai` ChatGPT sign-in sends no `x-codex-primary-*` / `x-codex-secondary-*` headers (seen in a real response), so
  its runs record `plan` and `plan_usage` as null. The SDK names none of these headers; the names read
  (`-used-percent`, `-reset-at`, `-reset-after-seconds`, `x-codex-plan-type`) are not verified against a sign-in that
  sends them. Reset times are epoch seconds.
- `pi_consent.route` is the routing function; `pi_consent.refusal` is the backstop, at the coordinator's preflight hold,
  the remote dispatch and its local fallback, and `run_spec_review`.
- The model check is `agentic/pi_ask.py`. A sign-in or refused-model fault reported by a run is cached for 1 h too, so the
  gate holds the step without another request. A model the SDK does not list is `unknown`.
- `nw spec review` makes no separate model check: its run fails with the fault text.
- `ANTHROPIC_OAUTH_TOKEN` counts as a credential in the preflight, so the fault names the missing API key.
- `NW_AGENTIC_RUNNER=pi` sends no run that resolved to `claude` to Pi: one kept there for lack of permission, or one a
  set binds there (its request names no Pi provider).
- A fault from a worker's run is journaled and escalated but not cached: it says nothing about this host's sign-in.
- A fault cached on this host does not hold a step a persona worker can take.
- The three Pi fault texts count only on a Pi run (or a result that names no backend).
- A Pi run that ends without a result line (killed, timed out) records its `provider`; the other three keys are null.
- `--model-set` with an empty name is refused.
- The runner's start-up check and `nw doctor` still probe a host set's providers without looking at permissions; they warn
  and hold no item.

## Rollout / migration

Nothing changes until the human adds `agentic.pi_consent` and chooses a set. A host that already uses the `gpt` set, or
another Pi provider than `anthropic`, stays on Claude until it lists the provider. A host that used Pi with an `anthropic`
account sign-in is now held with the fault.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual step performed or recorded as not made.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
