---
id: SPEC-0675
title: "Optional automatic decisions for spec_status parks (off / suggest / auto) and tracked post-merge checks"
short_title: "Auto decisions for spec_status parks"
status: proposed
owner: user
created: 2026-12-26
kind: feature
source_idea: IDEA-1670
tags: [agentic, queue, close]
---

## Context

A campaign whose only open item can be checked only after merge cannot close by itself.
SPEC-0655 (IDEA-1630) sat parked `spec_status` for more than 17 hours with 12 of 13 criteria
met: the last one needed a real merge during a real cadence job.

Today:

- The close step runs `spec_dod` (`src/nightwright/agentic/close.py:120`), which needs
  `status: done` and every Acceptance criteria box ticked.
- When only that fails, the queue parks `spec_status` (SPEC-0468, `agentic/queue.py`); no gate
  triager runs, and the only resume target is `CLOSING` (`RESUME_ALLOWLIST`).
- The conductor's `parked.spec_status` row only offers "mark done or waive", a steward may not
  waive, and a `manual_ac` escalation never times out.

The human wants this resolved automatically, but cautiously, through an optional and
configurable system.

## Goals / Non-goals

**Goals**
- With nothing configured, behavior is what it is today.
- Optionally, a judge run picks the next step for a `spec_status` park: recorded only
  (`suggest`) or applied by the queue (`auto`).
- Optionally, a criterion marked as a post-merge check no longer blocks close; it becomes a
  tracked follow-up and is shown as pending, never as passed.
- Every automatic decision is listed with how to undo it.

**Non-goals**
- Other park reasons.
- Ticking, attesting or running a post-merge check automatically.
- Post-merge entries for outbound (`PROJ-NNNN`) specs; the judge may run on them, but `defer`
  is not offered.
- Changing how dependents, epics or the roadmap treat a `done` spec that has pending checks.
- IDEA-1207 (human-waived AC marker), IDEA-1211 (amending a running campaign's spec),
  IDEA-603 (idle-queue escalation alarm).

## Decision

Add two independent, default-off switches to the user config: a `mode` (`off`, `suggest`,
`auto`) for a new read-only `park_judge` persona that decides `spec_status` parks, and
`accept_postmerge` for criteria marked `(post-merge)`. An unticked criterion passes the close
gate only when the queue holds a deferral record for it. The queue writes it into the spec as
pending, sets up one follow-up idea at merge, and never ticks it. Mechanical checks in code,
which no configuration turns off, bound what a judge verdict can do.

## Design

### Configuration

In `DEFAULT_CONFIG["agentic"]` (`src/nightwright/config.py`):

```yaml
agentic:
  auto_decisions:
    mode: off                  # off | suggest | auto
    apply: [defer, implement]  # choices auto may apply: defer, implement, rework
    tier: deep                 # marshal | judge | deep
    model: null                # an explicit model id or alias wins over tier
    max_budget_usd: 1.5        # per judge run
    accept_postmerge: false
  project_auto_decisions: {}   # {Meta-Tools: {mode: suggest}}, key-by-key over the above
```

- New module `agentic/auto_decisions.py`: `effective(cfg, project)` returns the merged settings
  and a list of problems. A missing key takes the default. An invalid value fails closed:
  `mode` becomes `off`, `accept_postmerge` `false`, `apply` `[]`, `tier` `deep`, `model`
  `null`, `max_budget_usd` the default.
- Only the user config is read. A repo's `.nw/project.yaml` cannot turn this on, because
  campaign agents can edit it.
- Settings are read live, not pinned on the campaign. The SPEC-0226 config reload applies a
  change without a runner restart.
- `rework` is left out of the default `apply` because it reopens accepted governing text.
- The `model`/`tier` is resolved through the tier map (`agentic/tiers.py`) whether or not
  `lean.tiers` is on.

### Post-merge criteria

**Marker.** In Acceptance criteria:
`- [ ] (post-merge) <criterion>. Check: <how to check it>` (the `Check:` text may be on an
indented continuation line). `tools/spec_lint.py` rejects a `(post-merge)` bullet without
non-empty `Check:` text. The marker is governing text, so adding it after acceptance trips the
spec-change guard. The `spec_writer` and `spec_reviewer` prompts gain the rule: mark only what
cannot be observed before merge. The implementer prompt says: when the effective settings have
`accept_postmerge`, leave a marked box unticked and still set `done`.

**Keys.** `AC<n>` is the 1-based position of a task bullet in Acceptance criteria.

**Deferral record.** `state.deferrals`: a list of `{key, text_sha256, source: marked|judged,
how_to_check, reason, at, commit, idea_id: null}`.

**Spec section.** The queue writes, and commits in the campaign worktree:

```markdown
## Post-merge checks

- AC13 — pending — <campaign id> — <how to check>
```

States are `pending`, `passed <date>: <evidence>` and `failed <date>: <evidence>`. When the
worktree has `tools/spec_lint.py`, the ledger is regenerated in the same commit.
`_normalize_spec` (`close.py:182`) skips this section, so writing it is not a governing change.
The section is a display record; the authority is `state.deferrals`.

**Close gate.** Before `spec_dod`, when `accept_postmerge` is on, the close step creates
`marked` records if every unticked criterion carries the marker, and writes the section. It
recomputes `marked` records on every close, so turning the switch off before merge removes
them and their lines. It does not change `status` on this path.

`spec_dod` receives `state.deferrals`. It passes when `status` is `done` and every unticked
criterion has a record whose `text_sha256` matches. It fails on a section line with no matching
record (a hand-written entry in a campaign worktree), unless that line already exists in the
open-time spec. While a criterion is pending, the Definition of done box starting
"Acceptance criteria" may stay unticked; any other unticked box there still blocks.

**Readers.** `verify_spec_file` (`verify.py:89`) and `spec_lint` rule 5 accept an unticked box
listed `pending` or `failed`, and the same Definition of done exception. `nw spec verify` adds
a `postmerge` check with status `warn` naming the open keys and says "N/M AC checked, K
pending". `spec_lint` rejects a `pending` line whose box is ticked, and a `passed` line whose
box is not. The ledger row's status reads `done (pending post-merge: AC13)`, or
`done (failed post-merge: AC13)`.

**Follow-up at merge.** When a campaign with records becomes `MERGED` (both the close path and
the PR sweep, beside `_reconcile_closed`), the queue captures one idea per record in the
campaign's project with `add_idea`: title
`Run post-merge check AC<n> of SPEC-NNNN [postmerge <campaign> AC<n>]`, with the criterion and
`how_to_check` in its log. It does not set `:SPEC:` or claim the spec. It looks for the title
marker first, so a retry creates no duplicate. A failure never changes `MERGED`: it adds a
`major` `bookkeeping` finding and the tick retries until `idea_id` is set.

**Recording the result.** `nw spec postmerge SPEC-NNNN AC<n> (--passed|--failed)
--evidence "…"` edits the spec file (section line; ticks the box on `--passed` only). A person
or an agent that ran the check calls it; the queue never does. `--evidence` is added to the
completion free-text names (`completion.py`).

### The judge

**Persona.** `agentic/persona_defs/park_judge.yaml` and `agentic/personas/park_judge.md`:
read-only, `tier: deep`, schema `park_judge`; added to `persona_registry`, the builtin
profiles and `flow.py` as those require. Its input is the spec, the open boxes and status, the
latest reviews and findings, the last gate results and the diff summary.

```json
{"choice": "defer|implement|rework|escalate", "reason": "…", "scope_or_product": false,
 "boxes": [{"key": "AC13", "observable_before_merge": false, "why": "…", "how_to_check": "…"}],
 "brief": null, "question": null, "options": []}
```

**When it runs.** A tick step for each campaign that is `PARKED` `spec_status`, has
`mode != off`, has no hold (SPEC-0631) and no open escalation, and has not been judged for this
cause. The cause key hashes the spec file, the status, the open boxes and the branch head.
There is one run per cause. An invalid verdict or a failed run is recorded as `error`, is not
retried, and leaves today's park. A provider usage limit is not a verdict: it follows the
existing host pause. The run's cost counts toward the campaign; if the campaign cost cap would
block it, it records `skipped: cost_cap`. The model call runs outside the item lock.

The park carries `park.judge = {status: pending|done|error|skipped, mode, cause, choice,
reason, verdict_run_id}`. `pending` is set in the same write that creates the park when the
mode is not `off`. A `park_judged` event, delivered to the conductor, reports the result.

**Mechanical checks** (in `auto_decisions.py`, applied to every verdict before it is stored):

1. `boxes` must cover exactly the open boxes; otherwise `error`.
2. `scope_or_product: true` forces `escalate`.
3. `defer` is allowed only if the only `spec-dod` failures are the status and unticked
   criteria (plus the Definition of done line above), every open criterion has
   `observable_before_merge: false` with non-empty `how_to_check`, and at least one criterion
   is ticked. A criterion that could be met before merge is therefore never deferred: a mixed
   set must be `implement`.
4. `implement` and `rework` need a non-empty `brief`.

A verdict that fails 3 or 4 becomes `escalate`, with the failed check as its reason.

**Applying.** `escalate` files an open escalation in both `suggest` and `auto`, with a
human-only topic (`scope`, `product` or `manual_ac`), so it never times out. For the other
choices, `suggest` only records. `auto` applies a choice listed in `apply`; an unlisted one
stays a suggestion.

| Choice | Effect |
|---|---|
| `defer` | add `judged` records, write the section, set `status: done`, commit, resume to `CLOSING`; no box is ticked |
| `implement` | `pending_brief = {source: "park_judge", fix_brief}`, resume to `IMPLEMENTING` |
| `rework` | same brief, resume to `SPEC_WRITING` (the path `diverging_rework` uses) |

The queue applies `implement` and `rework` at most once each per campaign; a second one stays a
suggestion. `rework` on a campaign that cannot write specs stays a suggestion. Plain
`nw queue resume --to IMPLEMENTING` from `spec_status` is still refused; only an applied
judgement may take that edge. Applying re-reads the cause key under the item lock and refuses a
stale judgement, so a person who moved the campaign first wins.

### CLI, conductor and dashboard

- `nw queue apply-judgement <id> [--by who] [--yes]` applies the recorded suggestion (dry run
  without `--yes`), with the same checks and staleness rule. It works for choices not in
  `apply`.
- `nw queue undo-judgement <id> [--yes]`, for a campaign not yet merged: parks it
  `spec_status` again; for `defer` it also reverts the queue's commit and drops the records.
  For `implement`/`rework` it does not revert later work and prints those commits. It refuses
  while a step is running.
- `nw queue auto-decisions [--project P] [--json]` prints the effective settings and config
  problems per project, then every automatic decision (applied judge choices, judge
  escalations and marked-criterion acceptances) with its reason and undo. The undo is
  `undo-judgement` before merge; after merge, run the check and record it with
  `nw spec postmerge`, or revert the merge.
- Each automatic decision is also a `by: queue` record in the decision log (SPEC-0301), rule
  `parked.spec_status.judge` or `close.postmerge`.
- `nw campaign show` and the campaign page (`agentic/dashboard/campaign.py`) show the active
  mode, `accept_postmerge`, the judge's choice and reason, pending checks and follow-up ids.
- `skills/nw-conduct/SKILL.md`, row `parked.spec_status`: with `park.judge.status: pending`,
  wait for `park_judged`; with an applied choice or an open escalation, do nothing; with a
  suggestion, apply it with `apply-judgement` or keep the current handling; with `off`,
  `error` or `skipped`, handle it as today.

## Alternatives considered

- **Always auto-defer marked criteria, no judge** — does not help unmarked cases such as
  SPEC-0655, and the human asked for an optional system.
- **Let the conductor or steward waive** — a waiver drops the check; a follow-up keeps it, and
  a prompt-only rule has no mechanical limit.
- **Time out the `manual_ac` escalation** — SPEC-0425 keeps it human-only.
- **Tick the box with a "deferred" note** — it reads as passed.
- **Per-project switch in `.nw/project.yaml`** — campaign agents could enable it for
  themselves.

## Acceptance criteria

- [ ] With no `auto_decisions` config, a `spec_status` park starts no judge, has no
      `park.judge`, and a marked unticked criterion still fails `spec_dod`.
- [ ] `effective()` merges the project overlay key by key, fails closed on invalid values and
      ignores `.nw/project.yaml`.
- [ ] A config change applies on the next tick without a restart.
- [ ] The judge uses the configured tier or model (default `deep`) and `max_budget_usd`.
- [ ] One judge run per cause; a new cause runs again; an invalid or failed run is not retried
      and leaves the park; a usage limit does not use up the run.
- [ ] `suggest` records choice and reason and moves nothing (an `escalate` still files its
      escalation).
- [ ] `auto` applies only choices in `apply`; the others stay suggestions.
- [ ] `defer` is refused when any open criterion is observable before merge, lacks a
      `how_to_check`, none is ticked, or `spec-dod` fails for another reason.
- [ ] `scope_or_product` always yields an open human-only escalation.
- [ ] No queue path ticks a box.
- [ ] `implement` and `rework` carry the brief to the right state, at most once each per
      campaign; plain resume to `IMPLEMENTING` is still refused.
- [ ] A stale judgement is not applied.
- [ ] `spec_lint` rejects a `(post-merge)` bullet without `Check:` and an inconsistent
      `## Post-merge checks` line.
- [ ] With `accept_postmerge` on, a `done` spec whose only unticked criteria are marked closes
      without a park; one unmarked open criterion still parks.
- [ ] A section line with no matching deferral record fails the close gate, and writing the
      section does not trip the spec-change guard.
- [ ] `nw spec verify`, `spec_lint` and the ledger show a deferred criterion as pending, never
      as passed.
- [ ] At merge each record gets exactly one follow-up idea; a capture failure leaves the
      campaign `MERGED` and is retried.
- [ ] `nw spec postmerge` ticks only on `--passed`, and requires `--evidence`.
- [ ] `nw queue auto-decisions` lists every automatic decision with its undo; `campaign show`
      and the campaign page show the active mode.
- [ ] `apply-judgement` and `undo-judgement` behave as described, dry run by default.
- [ ] The `spec_writer`, `spec_reviewer` and implementer prompts and the conductor row carry
      the rules above.

## Test plan

- **Automated tests:**
  - New `tests/test_agentic_park_judge.py` (`pytestmark = pytest.mark.fast`), with the fake
    runner and a temporary repo: defaults-off parity, settings merge and invalid values, live
    reload, request model and budget, cause key and single run, errors and usage limit,
    `suggest`/`auto`/`apply`, each mechanical check, each action and its once-only limit,
    refused plain resume, stale judgement, apply/undo, the decision listing and `campaign show`.
  - New `tests/test_postmerge_checks.py` (`pytestmark = pytest.mark.fast`): marker parsing and
    lint errors, `spec_dod` with and without records (including a forged line), normalization,
    marked close path, verify and ledger output, follow-up creation, de-duplication and retry,
    `nw spec postmerge`, and that no path ticks a box.
  - Extend the existing dashboard campaign-page tests for the mode and judge card, and the
    prompt/skill text tests for the new rules.
  - `python3 tools/test_tiers.py --check` exits 0 (when `tools/test_tiers.py` exists).
  - `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** on a scratch config and data dir with the fake runner, park a
  campaign `spec_status`; set `mode: suggest` while the runner is up; confirm
  `nw queue auto-decisions` shows the mode and the suggestion, and
  `nw queue apply-judgement <id>` prints a dry run. Make one real `park_judge` call with the
  real runner on such a campaign and confirm the verdict passes the schema; note both here.
- **Regression guard:** the existing close, park, resume and config-reload tests
  (`tests/test_agentic_close.py`, `tests/test_agentic_queue_autopark.py`,
  `tests/test_agentic_config_reload.py`) pass unchanged.

## Rollout / migration

1. Ship with both switches off; no state migration (`deferrals` and `park.judge` are absent on
   existing campaigns, and a campaign already parked is judged on the first tick after the
   mode is turned on).
2. The human turns on `suggest` for one project, compares suggestions with what they would have
   done, then decides on `auto` and `accept_postmerge`.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None. Defaults chosen here (`apply` without `rework`, `max_budget_usd` 1.5, one automatic
`implement` and `rework` per campaign) are to be tuned from the decision listing.
