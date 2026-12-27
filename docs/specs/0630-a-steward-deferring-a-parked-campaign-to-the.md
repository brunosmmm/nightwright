---
id: SPEC-0630
title: "nw queue escalate --defer: a deferral of a parked campaign opens a human-only escalation with default options"
status: done
owner: user
kind: feature
created: 2026-12-22
updated: 2026-12-22
source_idea: IDEA-1566
depends_on: [SPEC-0232, SPEC-0235]
parent: none
---

## Context

A parked campaign can wait for the human with nothing telling the human. IDEA-1160 parked
`loop_exhausted` on 2026-11-10. The steward answered the conductor that shipping was the human's
decision and that it was putting it to them. The conductor recorded `wait` ("leave parked"). No
`ESC` record was opened, so Needs you showed 0 items and the campaign sat for 42 days.

- The steward skill (`skills/nw-steward/SKILL.md`, step 4) tells the steward to ask in its own
  session. That question is lost when the session ends.
- `nw queue escalate` (SPEC-0232) already creates a durable record, parks as `human_decision`,
  mails the human and notifies. SPEC-0235 answers it. Nothing tells a steward to use it for a
  parked campaign, and the steward has to write the options itself.

This spec is the first of two parts of IDEA-1566: the deferral command and its answer path. The
backstop that refuses an open-ended hand-off is the second part (see Non-goals).

## Goals / Non-goals

**Goals**
- A steward deferral is one command that opens an escalation with concrete options.
- Answering it resumes or abandons the campaign through the existing answer flow.
- A deferral is never auto-applied, and a campaign never has two open escalations.

**Non-goals**
- The backstop, a follow-up spec that depends on this one. It covers:
  - refusing a `wait` or `no_action` decision on a parked campaign that names nothing to end it
    (a time, another campaign, an event or an open escalation), with queue-recorded waits and
    parks the human ordered exempt;
  - refusing an `escalate` decision on such a park without an open `ESC` record, including
    `--esc` for the `parked.main_dirty` conductor rows;
  - counting a lapsed or open-ended wait as undecided, so parks already stranded are listed.
    Plain notes written after the wait (the escalation answer note, `nw campaign note`) must not
    hide it: only notes that carry a `decision` object count.
- A second question mechanism, or changes to the dashboard layout.
- `nw queue resume` dropping the implementer's brief on `loop_exhausted` (separate gap).

## Decision

`nw queue escalate <cid> --defer` is how a parked campaign is deferred to the human. It reuses the
existing record, notification, dashboard inbox and answer flow, fills in default options and is
always human-only. The steward and conductor skills require it.

## Design

### `--defer`

`escalations.plan_escalate` takes `defer: bool`; the CLI (`cli_queue.py`, `queue_escalate`) adds
the flag. `--question` stays required. With `defer`:

- A campaign is required and it must be `PARKED`, else refused. A campaign already parked
  `human_decision` with an answered or withdrawn record is allowed.
- `topic` defaults to `scope`. `recovery` and `judgment` are refused. `--recommend` is allowed;
  the human-only topic keeps `eligibility()` false, so no timeout applies it.
- The record has `kind: "deferral"`.
- With no `--option`, the options below are filled in. With `--option`, only the given ones are
  used.
- The facts start with the origin park reason (`escalated_from`, else the park reason) and its
  detail, then one line per answerable finding (`<id>: <title>`, at most 10, then a count of the
  rest). The caller's `--fact` values follow.

### Default options

In this order. `<origin>` is the park reason before any escalation.

| Option | Offered | Label |
|---|---|---|
| One more try | always | `One more try: resume --to <target> with the open findings as the brief` |
| Ship with follow-ups | not a merge campaign, and `answerable_findings` is non-empty | `Ship with follow-ups: waive the <N> open findings (<ids>), file them as follow-ups and review again` |
| Abandon | always | `Abandon the campaign` |

`<target>` is the first `RESUME_ALLOWLIST[<origin>]` entry when `<origin>` is in that table, else
`park.resume_to` (default `IMPLEMENTING`). The label adds `, reset the loop counter` when
`<origin>` is `loop_exhausted`, and `, raise the cost cap to $X` (X is 1.5 times the current cap)
when `<origin>` is `cost_cap`.

### Answering

**Ship with follow-ups** is stored as `{"n", "label", "waive": [finding ids]}`. `plan_answer`,
when the chosen option has `waive`, builds the override with the existing `_plan_override` (reason:
the `--note`, else `human chose ship with follow-ups on ESC-NNNN`) and returns an answer of
`kind: "override"` that also carries `choice` and `label`. So the stored overrides, the dashboard
preview, the follow-up filing at close (SPEC-0235) and the conductor's `override` handling are the
existing ones. Only the listed ids are waived. At escalate time the same `_plan_override` is
tried; if it raises, the option is left out.

The other two options are ordinary `choose` answers: the conductor's `escalation_answered` row
does what the label says.

**Answering in the session:** the steward runs `nw escalations answer <id> --choose <n>
--by steward:<P> --yes`, which closes the same record the dashboard shows.

**Never two:** the existing `open_for` check in `plan_escalate` and `_revalidate` stays. A second
`--defer` is refused and names the open `ESC-NNNN`; the caller uses that record.

### Skills

- `skills/nw-steward/SKILL.md`: when a parked campaign needs the human, run
  `nw queue escalate <cid> --defer --question … --fact … --from steward:<P> --yes` **first**, then
  answer the conductor with the `ESC-NNNN`. The steward may also ask in its session and closes the
  record with the human's answer. "Human away" leaves that record open. The steward launch
  allow-list already covers every `nw` command.
- `skills/nw-conduct/SKILL.md`: a steward reply that defers to the human without an `ESC-NNNN`
  means the conductor runs `--defer` itself, and does not record a `wait`.

## Alternatives considered

- **A new `nw queue defer` verb.** It duplicates `escalate` and its JSON schema for one flag.
- **Default options on every `escalate` of a parked campaign.** It would silently change existing
  free-text escalations; the flag keeps them as they are.
- **Skill text only, with the steward writing the options.** The "ship with follow-ups" choice
  would then not record any waiver, so the next review would reject the work again.

## Acceptance criteria

- [x] `escalate <cid> --defer --yes` on a `loop_exhausted` park writes one open record of kind
      `deferral`, parks `human_decision` with `escalated_from: loop_exhausted` and no `park.auto`,
      mails `human`, runs the notification, and the record appears in the dashboard inbox.
- [x] Without `--option` the options follow the table (target, loop reset, cap raise, and "ship
      with follow-ups" only when the campaign has answerable findings, is not a merge campaign and
      the override can be planned) and the facts start with the origin reason and findings. Given
      `--option` values replace the default options.
- [x] `--defer` is refused without a campaign, on a campaign that is not parked, and with topic
      `recovery` or `judgment`. A deferral with `--recommend` is never returned by `timeouts_due`
      and `--auto` refuses it.
- [x] A second `--defer` on the same campaign is refused, names the open id and writes nothing.
- [x] Choosing "ship with follow-ups" stores waivers for exactly the listed findings and returns
      an `override` answer; "one more try" and "abandon" return `choose` answers. Each closes the
      same record from the CLI and from the dashboard answer routes.
- [x] Both skills carry the instructions in the Design's Skills section.

## Test plan

- **Automated tests:** new `tests/test_deferred_park_escalation.py`, with one module-level
  `pytestmark = pytest.mark.fast`:
  - `test_replay_idea_1160`: park `loop_exhausted`; `--defer` opens one record, the notify command
    runs and the dashboard inbox payload lists it; answering "one more try" leaves the campaign
    for the conductor, and `resume` then succeeds. A second copy answers "abandon" and abandons.
  - `test_defer_default_options` (table by origin reason, findings, merge kind, explicit options,
    facts).
  - `test_defer_refusals_and_single_open_record`.
  - `test_defer_never_auto_applied`.
  - `test_ship_with_follow_ups_answer_stores_waivers` (CLI and dashboard plan/apply).
  - `test_skills_name_the_defer_command`.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** on a scratch data dir with a copy of the IDEA-1160 campaign, run
  `nw queue escalate <cid> --defer --question 'Ship it?' --yes`; open the dashboard and confirm the
  item under Needs you with its default options, and a desktop notification.
- **Regression guard:** `python3 tools/affected_tests.py --run uv run pytest -q`; plain
  `nw queue escalate` without `--defer` keeps its current behaviour (existing
  `tests/test_agentic_escalations*.py` pass unchanged).

### Test record (2026-12-22)

- `tests/test_deferred_park_escalation.py` with `tests/test_agentic_escalations*.py`,
  `tests/test_agentic_escalation_timeout.py` and `tests/test_dashboard_answers.py`: 248 passed.
  The existing escalation tests are unchanged.
- `python3 tools/test_tiers.py --check`: exit 0.
- Affected tests (`tools/affected_tests.py --guards --exclude-marks integration,tui,remote,perf`,
  156 of 410 files): 4474 passed, 3 skipped. The full suite is left to gating.
- Manual, on a scratch data dir with a copy of the IDEA-1160 campaign and the user's profile
  files: `--defer` opened ESC-0001 with the three default options and 16 finding facts. A
  headless Firefox screenshot of the dashboard showed it under Needs you. `notify-send` returned
  ok; the notification itself was not watched on screen.
- Loop 1 (review): added tests for a review that changes between `--defer` and the answer, an
  unreadable review, the cut park detail and the rest of the steward instructions.
  `tests/test_deferred_park_escalation.py`: 20 passed. The new review tests fail when the answer
  recomputes the findings, or when the unreadable-review guard is removed.

### As shipped

Differences from the Design, mostly from the spec-review findings carried into implementation:

- Finding facts are `<id>: <severity>: <title>`. When "Ship with follow-ups" is offered, every
  waived finding is listed; the cap of 10 applies otherwise (including with `--option`).
- The "Ship with follow-ups" label ends with `, including <M> unmet acceptance criteria` when the
  waiver clears any unmet AC.
- The park detail in the first fact is cut at 300 characters (a real `loop_exhausted` detail
  carries the whole fix brief).
- The steward skill says a `deferral` record is answered only with the human's own words; the
  step 4 "Human away" rule does not apply to it.
- The dashboard plan response shows the effect text of the answer's own kind, so choosing a
  waiving option reads as an override.
- A review that cannot be read (for example an unknown profile) does not block `--defer`; the
  findings and the follow-up option are left out.

## Rollout / migration

1. Merge. The record changes are additive (`kind: deferral`, option `waive`).
2. The conductor and stewards re-read their skills on `code_changed`.
3. If IDEA-1160 is still parked on an open-ended wait, run `--defer` on it once. Listing other
   stranded parks belongs to the follow-up spec.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status and date).

## Open questions

None.
