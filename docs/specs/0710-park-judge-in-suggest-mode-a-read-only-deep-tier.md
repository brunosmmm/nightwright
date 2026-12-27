---
id: SPEC-0710
title: "Park judge in suggest mode: a read-only judge recommends the next step for a spec_status park"
short_title: "Park judge, suggest mode"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
kind: feature
source_idea: IDEA-1682
parent: none
depends_on: [SPEC-0675]
tags: [agentic, queue, close]
---

## Context

A campaign parks `spec_status` when only the `spec-dod` gate fails at close (SPEC-0468,
`src/nightwright/agentic/queue.py:4890`). The park then waits for a person, who reads the spec,
the reviews and the gate output to choose what happens next.

[SPEC-0675](./0675-optional-configurable-automatic-decisions-for.md) added
`agentic.auto_decisions.accept_postmerge`, which avoids the park only when every open criterion
is already marked `(post-merge)`. Every other `spec_status` park still waits. This spec is the
second of the three parts listed there: a judge that recommends and applies nothing.

## Goals / Non-goals

**Goals**
- With nothing configured, behavior is what it is today.
- Optionally, each `spec_status` park cause gets one recommendation (`defer`, `implement`,
  `rework` or `escalate`) with a reason, checked by code and recorded on the campaign.
- Scope and product choices reach the human as an open escalation.

**Non-goals**
- Applying a recommendation: `auto` mode, apply and undo (see *Split remainders*).
- Judging any other park reason.
- Ticking a box, attesting a check, editing or dropping a criterion, or changing spec status.
  No configuration enables these.
- Verifying that a criterion cannot be observed before merge. Code cannot tell; in a `defer`
  suggestion this is the judge's assertion, and every surface labels it so.

## Decision

Add `agentic.auto_decisions.mode` (`off` by default, or `suggest`). In `suggest` mode the queue
runs a read-only `park_judge` persona once per `spec_status` park cause. Code checks the verdict
and records it on the campaign as a suggestion or a refusal. The only other effect is an open,
human-only escalation when the verdict raises a scope or product choice.

## Design

### Settings

```yaml
agentic:
  auto_decisions:
    accept_postmerge: false
    mode: off            # off | suggest
    tier: deep           # marshal | judge | deep
    model: null          # null: the model of `tier` in the tier map
    budget_usd: 2.0      # cap of one judge run
  project_auto_decisions: {}   # {Meta-Tools: {mode: suggest}}, key by key
```

`auto_decisions.effective` (`agentic/auto_decisions.py`) keeps the SPEC-0675 rules: host
default, then the project's keys; only the user config is read; read live, so the SPEC-0226
reload needs no restart. Each key is validated on its own, and a bad value is a listed problem:

| Key | Accepted | A bad value becomes |
|---|---|---|
| `accept_postmerge` | a literal boolean | `false` |
| `mode` | `off`, `suggest`, or YAML `false` (an unquoted `off` loads as `false`) | `off` |
| `tier` | a name in `tiers.TIERS` | `deep` |
| `model` | `null` or a non-empty string | `null` |
| `budget_usd` | a finite number above 0, not a boolean | `2.0` |

A bad project value falls back to the value in the last column, not to the host's value, as
`accept_postmerge` does today.

With `model` unset, the model and effort come from the `tier` row of the tier map (SPEC-0553,
`agentic/tiers.py`), whether or not `agentic.lean.tiers` is on. A set `model` wins. `budget_usd`
is the run's `max_budget_usd`. These settings win over `personas.park_judge` in a profile.

### Persona

`agentic/persona_defs/park_judge.yaml` and `agentic/personas/park_judge.md`: role `system`,
`read_only: true`, tier `deep`, output schema `park_judge`, adopt step `judge`. It runs in the
campaign worktree. Its input holds:

- the spec text;
- the unticked Acceptance criteria, as `AC<n>` (`postmerge.criteria` numbering), with their
  `(post-merge)` marker;
- the latest review verdicts and their findings;
- the gate output: the failing `spec-dod` lines and the `last_gate` results.

The park detail keeps only 500 characters, so the park now also stores the full `spec-dod` tail
as `park.dod_tail`.

The template says: the judge recommends and applies nothing; never propose ticking or attesting
a check that was not run; never propose dropping or deferring a criterion that could be met
before merge; a choice that changes what gets built is `scope` or `product`.

| `choice` | Meaning |
|---|---|
| `defer` | every open criterion can only be observed after merge |
| `implement` | what is open can be met before merge by more work or by running a check |
| `rework` | the spec or a criterion is wrong as written and needs a governing change |
| `escalate` | a person has to choose |

Verdict shape:

```json
{"choice": "defer|implement|rework|escalate", "reason": "…",
 "acs": [{"ac": "AC3", "how_to_check": "…", "why_not_before_merge": "…"}],
 "human": {"topic": "scope|product", "question": "…", "options": ["…", "…"],
           "recommend": 1}}
```

`human` is `null` when there is no scope or product choice. `how_to_check` and
`why_not_before_merge` are required only for `defer`.

### When it runs

A new module `agentic/park_judge.py` holds the eligibility, the cause key, the verdict check and
the record handling. The tick considers each PARKED campaign and starts a `judge` step when all
of these hold:

- the effective `mode` is `suggest`;
- `park.reason` is exactly `spec_status`;
- there is no hold, no open escalation, no `park.red_main`, and no run of it in flight;
- no judgement exists for the current cause;
- the tick is admitting work, and the capacity, rate-limit and cost-cap checks that apply to any
  persona run allow it.

A blocked check writes nothing, so a later tick tries again. The judge never parks a campaign
for its cost cap.

The **cause key** is the sha256 of: the worktree spec file, `park.dod_tail` (or `park.detail`
for a park made before this change), the review loop and verdict run ids, and
`last_gate.gate_seq`. A resume that parks again with none of these changed is not judged again.

Before the run starts, a record is appended to `state.judgements`:
`{cause, park_key, run_id, at, status, choice, reason, acs, topic, human, problems,
escalation_id, escalation_error}`, with `status: "running"`. `human` is the verdict's `human`
block as returned (`{topic, question, options, recommend}` or `null`). Filing and every retry
build the escalation from the record alone. `park_key` is `_park_key` (`queue.py:13184`). The run
uses the ordinary persona path (`run.start`, `run.end`, cost charged to the campaign, adoption after a
runner restart through the adopt registry).

Applying the result never changes `state`, `park` or the loop counters. An error while applying
a `judge` step marks the record `failed` and does not re-park the campaign with `apply_error`.
A failed, timed-out, lost or malformed run also marks it `failed`, and the cause is not retried.
A run that was interrupted or rate-limited removes the record, so it runs again. A campaign
resumed while its judge is in flight starts no other run until the judge ends (at most the
persona timeout).

### Verdict check

`check_verdict` is pure and returns problem codes. Any problem makes the record `refused`: it is
shown with its problems, and not as a suggestion.

| Code | Refused when |
|---|---|
| `schema` | not the shape above, or an empty `reason` |
| `unknown_ac` | a named `AC<n>` does not exist or is ticked |
| `defer_nothing_open` | `defer` and no Acceptance criterion is unticked (a status-only park) |
| `defer_incomplete` | `defer` and `acs` is not exactly the unticked set, or an entry lacks `how_to_check` or `why_not_before_merge` |
| `defer_open_finding` | `defer` and the latest reviews have a `must_fix` or `major` finding, or `last_gate.ok` is false |
| `implement_no_ac` | `implement`, criteria are open and `acs` names none |
| `escalate_no_question` | `escalate` without a `human` block with topic `scope` or `product`, a question and at least two options |

"Open boxes" means unticked Acceptance criteria only; Definition of done boxes do not count.
The latest reviews are the current loop's verdicts, without findings the collator scoped out
(`_scoped_verdicts`, `queue.py:261`).

The record's status is `refused` with problems, `stale` when `_park_key` no longer matches when
the result is applied, else `suggested`.

### Escalation

When a result is not stale and has a valid `human` block (topic `scope` or `product`, a question,
two or more options), the queue files it with `plan_escalate` / `apply_escalate`, whatever the
`choice` and even if another check refused the verdict. The question and options come from the
record's `human`. It passes no `recommend`, so the record is human-only and never applies by
timeout. The record's `human.recommend` option, `choice` and `reason` go in the escalation's
facts. It is filed outside the item lock, only while the park is unchanged
and no escalation is open, with a queue decision record (kind `escalate`, rule
`park_judge.escalate`).

As with any escalation, the campaign then shows park reason `human_decision` with
`escalated_from: spec_status`, and keeps its `resume_to`. A filing error is stored in
`escalation_error` and retried by later ticks while the park is unchanged. A retry uses the
stored `human` (question, options and recommended option), `choice` and `reason`, so it needs no
new run and works after a runner restart. Once
`escalation_id` is set, the queue never files that judgement again, a withdrawn one included.

### Surfaces

- Event `park_judged`: `{cause, run_id, choice, status, reason, problems, topic,
  escalation_id}`, emitted when a record leaves `running`. It is registered with the event
  schemas (`schemas.py`) and the public stream (`events.py`).
- `nw campaign show`: the effective mode, tier, model and budget, config problems, and the latest
  judgement. `--json` carries `auto_decisions` and `judgements`.
- Campaign page (`dashboard/campaign.py` and its static page): the latest judgement with status,
  choice, reason, per-AC text and escalation id.
- `nw queue auto-decisions [--project P] [--all] [--json]`: the effective settings of the host
  and of each project with overrides, then the judgements of live campaigns (`--all` adds
  terminal ones). It writes nothing. It registers shell completion like other queue commands.

A `defer` suggestion is always shown with the words "judge's assertion: not observable before
merge".

## Alternatives considered

- **Ask the conductor to judge** — depends on a live session and leaves no checked record.
- **Run once per park** — each resume and re-park of the same situation would be paid again.
- **File a recommended `judgment` escalation for every verdict** — it can apply by timeout
  (SPEC-0425), which is applying, the third part.
- **Let code decide without a model** — code cannot tell whether work remains or whether a
  criterion is observable before merge.

## Acceptance criteria

- [x] With no config, or `mode: off` written quoted or unquoted, a `spec_status` park starts no
      run, writes no judgement and emits no `park_judged`.
- [x] The new keys follow the *Settings* table: project values override key by key, each bad
      value is a listed problem with the stated fallback, `.nw/project.yaml` is ignored, and a
      change applies without a restart.
- [x] The run uses `tier`'s tier-map model (with `lean.tiers` off too) unless `model` is set, its
      cap is `budget_usd`, and it is read-only; its input holds the spec, the open criteria, the
      review findings and the full `spec-dod` tail.
- [x] One cause is judged once, across ticks, a resume with nothing changed and a runner
      restart; a changed spec, gate or review gets a new judgement.
- [x] No run starts for another park reason, under a hold, with an open escalation, for a
      red-base fix, when the tick is not admitting, or when the cost cap blocks it.
- [x] Each row of the *Verdict check* table refuses a verdict with its code.
- [x] For every outcome, the spec file, the worktree, the loop counters and `resume_to` are
      unchanged, and `state` stays PARKED with `reason: spec_status` unless an escalation is filed.
- [x] A scope or product `human` block opens exactly one human-only escalation with no
      auto-apply; a filing error is retried, after a runner restart too, with the question,
      options and recommended option stored in the record; a stale result files none; a
      withdrawn escalation is not filed again.
- [x] A failed or malformed run records `failed` without retry or `apply_error` park; an
      interrupted or rate-limited run is run again.
- [x] `park_judged`, `nw campaign show`, the campaign page and `nw queue auto-decisions` show the
      records as described, and a `defer` carries the "judge's assertion" words.

## Test plan

- **Automated tests:**
  - New `tests/test_park_judge.py` (`pytestmark = pytest.mark.fast`), with a temporary repo, data
    dir and the fake runner: the settings table and live reload; defaults-off parity; model, tier
    and budget on the built request; eligibility, one case per excluding condition; cause key and
    once-per-cause, including a runner restart; one case per verdict-check code; no mutation per
    outcome; escalation filing, retry, stale and withdrawn; failed and interrupted runs; the
    `park_judged` payload; `campaign show` and `nw queue auto-decisions` in text and `--json`.
  - Extend the existing persona, event-schema, completion and dashboard campaign tests for the
    new persona, event, command and page field.
  - `python3 tools/test_tiers.py --check` exits 0 (when `tools/test_tiers.py` exists).
  - `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** on a scratch config, data dir and repo, set `mode: suggest`, park a
  campaign `spec_status` with one open criterion, and run one tick with the real model backend.
  Confirm that the judge returns a verdict the schema accepts, that `nw campaign show`,
  `nw queue auto-decisions` and the campaign page show it, and that the worktree is unchanged.
  Record the model, cost and result here.
- **Regression guard:** `tests/test_postmerge_checks.py`, `tests/test_agentic_close.py` and
  `tests/test_agentic_config_reload.py` pass.

### Test record (2026-12-26)

- `tests/test_park_judge.py` (new, `fast`): 58 passed. It adds cases for a restarted runner
  adopting an open judge run and for a `"null"` string in `human`.
- Extended: the persona registry, persona CLI, persona, tier, lean opt-in, event
  (`test_agentic_events.py`), completion, dashboard campaign and post-merge settings tests.
- Passed: `test_postmerge_checks.py`, `test_agentic_close.py`,
  `test_agentic_config_reload.py`, `test_flow.py`, `test_agentic_quiet.py`.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0.
- After the first loop gate: `test_agentic_effort_ceiling.py` now expects `park_judge`'s model
  and effort from the `deep` tier row on every backend, and `test_work_names.py` expects the
  `judgements` key of `nw campaign show --json`. The test files that enumerate personas,
  profiles, event types or these settings were run: one failure (that key), since fixed.
- After review: `test_park_judge.py` (76 passed) now also drives a real close with a long
  `spec-dod` tail, the `park.detail` fallback, the open-finding and failed-gate refusals at tick
  level, the dispatch gate, a judge in flight (no slot, no second run), filing retries after
  the park moved or with an escalation open, the settings against a profile's
  `personas.park_judge`, and set models on pi. Mutating each guard failed at least one test.
  `tests/js/parked.test.js` renders the judgement on the card and the plain block (18 passed,
  through `test_dashboard_parked.py`).
- The affected-test selection and the full suite were left to gating.
- Manual, scratch config, data dir and repo, `uv run nw queue tick`, real backend
  (`claude-opus-5-5`, effort high, budget $0.60):
  - Run 1 ($0.15): `defer`, but `human` came back as the string `"null"`, so it was `refused`
    (`schema`). The output schema now types `human`, and the string is read as no question.
  - Run 2 ($0.15, after a spec file change): `suggested`, `defer` of AC2, `human` null. The
    campaign stayed `spec_status` and the worktree was clean.
  - `nw campaign show` and `nw queue auto-decisions` showed the records. The campaign page's
    document carried the judgement (checked on run 1). Its render function was run against a
    stub DOM; the page was not viewed in a browser.

### As shipped (2026-12-26)

- **Open findings** (`defer_open_finding`) also leave out findings waived by
  `state.human_overrides.waive` or listed in `last_review.waived`.
- **No hold** means neither `park.park_request` nor a pending `state.park_requested`.
- **`park_judged`** is emitted once, after the first filing attempt. `escalation_id` is null when
  none was filed, and a later successful retry does not emit again. The record has one extra
  key, `announced`.
- **Side effects of `suggest` mode:** the record; an escalation for a scope or product choice;
  the run's cost, counted against the campaign's cost cap; and a delayed next run for a campaign
  resumed while its judge is in flight. A judge counts against `max_personas` but takes no
  campaign slot.
- A restart drain or a temp-pressure pause starts no judge. Filing is retried only while `mode`
  is `suggest`. An escalation is filed as `conductor`.
- The run records its `tier` only on a campaign with `lean.tiers` on, so other requests stay as
  before.
- **Escalation facts.** The verdict line says "suggests" only for a `suggested` record; a
  `refused` one reads "answered … (refused: codes)". A `defer` line carries the assertion words.
- On the pi backend a set model without a provider takes `anthropic/` (a `claude-` id) or the
  pi map's row for the alias; any other bare name is an error and starts no run.
- `judge` is in `persona_registry.ADOPT_STEPS`. Profiles need not list `park_judge`
  (`DEFAULTED_PERSONAS`), it sits off the flow chart (`flow.OFF_FLOW_PERSONAS`), and
  `park_judged` is held by the conductor's quiet stream.

## Rollout / migration

Ship with `mode: off`. No state migration: `state.judgements` and `park.dod_tail` are new and
optional, and a park made before this change is judged from `park.detail`. The human turns
`suggest` on per project and compares the suggestions with their own choices before the third
part is built.

## Split remainders

- IDEA-1752 — Applying park judgements — `auto` mode, the `apply` list, the defer, implement and rework actions, stale check, `apply-judgement`, `undo-judgement`, decision records and the conductor row. Every choice, `defer` included, applies at most once per campaign; an undone judgement stops all further auto-apply on that campaign; list the states undo accepts, `HANDED_OFF` included; say whether unmarked criteria may be auto-deferred and how the listing shows the judge's reason. (needs: this)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
