---
id: SPEC-0630
title: A steward deferring a parked campaign to the human opens an escalation, and an open-ended wait on a park is refused
status: proposed
owner: user
kind: feature
created: 2026-12-22
source_idea: IDEA-1566
depends_on: [SPEC-0232, SPEC-0235, SPEC-0301, SPEC-0629]
---

## Context

A parked campaign can wait for the human with nothing telling the human. IDEA-1160 parked
`loop_exhausted` on 2026-11-10. The steward answered the conductor that shipping was the human's
decision and that it was putting it to them. The conductor recorded `wait` ("leave parked"). No
`ESC` record was opened, so Needs you showed 0 items and the campaign sat for 42 days.

- The steward skill (`skills/nw-steward/SKILL.md`, step 4) tells the steward to ask in its own
  session. That question is lost when the session ends.
- `decisions.record` (`src/nightwright/agentic/decisions.py`) accepts a `wait` with nothing that
  will end it, and `queue.park_view` then counts the park as decided.
- `nw queue escalate` (SPEC-0232) already creates a durable record, parks as `human_decision`,
  mails the human and notifies. SPEC-0235 answers it. Nothing requires a steward to use it.

## Goals / Non-goals

**Goals**
- A steward deferral is one command that opens an escalation with concrete options.
- A wait on a park that nothing will end is refused, independently of any skill being followed.
- Open-ended waits already recorded surface once for escalation.
- A deferral is never auto-applied, and a campaign never has two open escalations.

**Non-goals**
- A second question mechanism, or changes to the dashboard layout.
- `nw queue resume` dropping the implementer's brief on `loop_exhausted` (separate gap).
- Deadlines on the other decision kinds (`ask_steward`, `escalate`, `dispatch`).

## Decision

1. `nw queue escalate <cid> --defer` is how a parked campaign is deferred to the human. It reuses
   the existing record, notification, dashboard inbox and answer flow, fills in default options
   and is always human-only.
2. A `wait` or `no_action` decision on a parked campaign, by the conductor or a steward, must name
   what ends it: a time, another campaign, a queue event or an open escalation. Otherwise
   `decisions.record` refuses it and prints the commands to run.
3. A wait whose end has been reached no longer counts as a decision. A wait recorded before this
   spec, with no end, counts the same way, which lists the existing stranded parks to the conductor.

## Design

### 1. `nw queue escalate --defer`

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

Default options, in this order. `<origin>` is the park reason before any escalation.

| Option | Offered | Label |
|---|---|---|
| One more try | always | `One more try: resume --to <target> with the open findings as the brief` |
| Ship with follow-ups | not a merge campaign, and `answerable_findings` is non-empty | `Ship with follow-ups: waive the <N> open findings (<ids>), file them as follow-ups and review again` |
| Abandon | always | `Abandon the campaign` |

`<target>` is the first `RESUME_ALLOWLIST[<origin>]` entry when `<origin>` is in that table, else
`park.resume_to` (default `IMPLEMENTING`). The label adds `, reset the loop counter` when
`<origin>` is `loop_exhausted`, and `, raise the cost cap to $X` (X is 1.5 times the current cap)
when `<origin>` is `cost_cap`.

**Ship with follow-ups** is stored as `{"n", "label", "waive": [finding ids]}`. `plan_answer`,
when the chosen option has `waive`, builds the override with the existing `_plan_override` (reason:
the `--note`, else `human chose ship with follow-ups on ESC-NNNN`) and returns an answer of
`kind: "override"` that also carries `choice` and `label`. So the stored overrides, the dashboard
preview, the follow-up filing at close (SPEC-0235) and the conductor's `override` handling are the
existing ones. At escalate time the same `_plan_override` is tried; if it raises, the option is
left out.

**Never two:** the existing `open_for` check in `plan_escalate` and `_revalidate` stays. A second
`--defer` is refused and names the open `ESC-NNNN`; the caller uses that record.

**Answering in the session:** the steward runs `nw escalations answer <id> --choose <n>
--by steward:<P> --yes`, which closes the same record the dashboard shows.

### 2. The wait backstop

`decisions.record` checks, before writing anything, when all of these hold: `kind` is `wait` or
`no_action`; `by` is not `queue`; a campaign is given; it is `PARKED`; `park.reason` is not
`human`; `park.auto` is not set.

It then needs one end, stored as `ends` on the decision record and on the ledger note's
`decision` object:

| Source | `ends` | Rules |
|---|---|---|
| `--until WHEN` | `{"until": iso}` | ISO time or `2h` / `1d` from now; in the future, at most 7 days ahead |
| `--after CAMPAIGN` | `{"after": cid, "until": iso}` | another existing, non-terminal campaign |
| `--on EVENT` | `{"on": type, "until": iso}` | one of `merged`, `red_main_cleared`, `worker_updated`, `worker_drained` |
| `--esc ESC-NNNN` | `{"esc": id}` | an `open` record, with or without a campaign (the `main_dirty` case) |
| none given, campaign has a live open escalation | `{"esc": id}` | filled in by `record` |

For `--after` and `--on`, `until` is `--until` when given, else 7 days ahead. `nw queue decision`
(`cli_conductor.py`) gets the four options. Passing them for another case is refused.

Refusal (`ValueError`, exit 1, nothing written):

```
<cid> is parked <reason>: a wait needs something that will end it
  (--until, --after, --on or --esc), or ask the human:
  nw queue escalate <cid> --defer --question '…' --yes
```

Exempt, as the idea requires: decisions by `queue`, parks with `park.auto`, and parks the human
ordered (`park.reason == "human"`). `queue.settle_decision_requests` also skips the check (a flag
on `record`): that record belongs to a park order already accepted, and refusing it later would
leave the request pending forever.

### 3. Lapsed waits

`decisions.wait_lapsed(cfg, ends, decided_at, now)` is true when `until` is past, the `after`
campaign is terminal or gone, an event of type `on` is newer than `decided_at`, or the `esc`
record is not `open`.

`queue.park_view` looks at the newest note after the park. If it is a `wait` or `no_action`
decision that the check in section 2 would cover (not exempt), then:

- with `ends` and lapsed: `decided` is false;
- without `ends` (recorded before this spec): if the campaign has a live open escalation it stays
  decided; otherwise `decided` is false and `open_ended_wait` is true.

`overdue` follows from `decided` by the existing rule, so `conductor_ping` lists the park until the
conductor escalates it or records a wait with an end. `open_ended_wait` is added to the park view
keys and printed by `nw queue list --json`. This covers IDEA-1160 if it is still parked; no
migration script is needed.

`dashboard/parked.py` `waits_on`: a wait whose `ends` has `until`, `after` or `on` reads
`conductor`, not `you`. A wait with `esc` or without `ends` is unchanged. No layout change.

### 4. Skills

- `skills/nw-steward/SKILL.md`: when a parked campaign needs the human, run
  `nw queue escalate <cid> --defer --question … --fact … --from steward:<P> --yes` **first**, then
  answer the conductor with the `ESC-NNNN`. The steward may also ask in its session and closes the
  record with the human's answer. "Human away" leaves that record open.
- `skills/nw-conduct/SKILL.md`: a steward reply that defers to the human without an `ESC-NNNN`
  means run `--defer`. A parked item with `open_ended_wait: true` gets `--defer`, or a wait with an
  end if something concrete will end it. Each row that records `--kind wait` on a parked campaign
  shows the flag to use (`parked.main_dirty` step 3: `--esc`; a mail to a merge requester:
  `--until 1d`).

## Alternatives considered

- **A new `nw queue defer` verb.** It duplicates `escalate` and its JSON schema for one flag.
- **Auto-escalate on every open-ended wait.** The queue has no good question or facts to write;
  a refusal makes the caller, who has them, write them.
- **Queue auto-resumes at `--until`.** Resuming a `loop_exhausted` park blindly spends money; a
  lapsed wait returns the decision to the conductor instead.
- **A one-off migration command for old waits.** The lapsed-wait rule lists them with no new code
  path to delete later.

## Acceptance criteria

- [ ] `escalate <cid> --defer --yes` on a `loop_exhausted` park writes one open record of kind
      `deferral`, parks `human_decision` with `escalated_from: loop_exhausted`, mails `human`,
      runs the notification, and the record appears in the dashboard inbox.
- [ ] Without `--option` the options follow the table: target, loop reset, cap raise, and "ship
      with follow-ups" only when the campaign has answerable findings and is not a merge campaign.
      Given `--option` values replace them.
- [ ] `--defer` is refused without a campaign, on a campaign that is not parked, and with topic
      `recovery` or `judgment`. A deferral with `--recommend` is never returned by `timeouts_due`
      and `--auto` refuses it.
- [ ] A second `--defer` on the same campaign is refused, names the open id and writes nothing.
- [ ] Choosing "ship with follow-ups" stores waivers for exactly the listed findings and returns
      an `override` answer; "one more try" and "abandon" return `choose` answers. Each closes the
      same record from the CLI and from the dashboard answer routes.
- [ ] A bare `wait` or `no_action` by the conductor or a steward on a covered park is refused with
      the escalate command in the message; neither the ledger nor `decisions.jsonl` changes.
- [ ] Each of `--until`, `--after`, `--on`, `--esc` and an existing open escalation is accepted and
      stored as `ends`; a past or over-7-day `--until`, an unknown or terminal `--after`, an
      unlisted `--on` and a closed `--esc` are refused.
- [ ] `queue` decisions, `park.auto` parks, `human` parks and settled park requests are accepted
      with no end.
- [ ] A lapsed wait, for each form of end, shows `decided: false` in the park view and in
      `conductor_ping`; a wait not yet lapsed stays decided.
- [ ] A pre-existing wait with no end and no open escalation shows `decided: false` and
      `open_ended_wait: true`; after `--defer` it no longer does.
- [ ] `waits_on` is `conductor` for a timed, campaign or event wait.
- [ ] Both skills carry the instructions in Design section 4.

## Test plan

- **Automated tests:** new `tests/test_deferred_park_escalation.py`, with one module-level
  `pytestmark = pytest.mark.fast`:
  - `test_replay_idea_1160`: park `loop_exhausted`; a bare conductor `wait` is refused; `--defer`
    opens one record, the notify command runs and the dashboard inbox payload lists it; answering
    "one more try" leaves the campaign for the conductor, and `resume` then succeeds. A second copy
    answers "abandon" and abandons.
  - `test_defer_default_options` (table by origin reason, findings, merge kind, explicit options).
  - `test_defer_refusals_and_single_open_record`, `test_defer_never_auto_applied`.
  - `test_ship_with_follow_ups_answer_stores_waivers` (CLI and dashboard plan/apply).
  - `test_wait_needs_an_end`, `test_wait_end_validation`, `test_wait_exemptions`.
  - `test_lapsed_wait_is_undecided`, `test_legacy_open_ended_wait_is_listed`.
  - `test_skills_name_the_defer_command`.
- **Extended:** `tests/test_dashboard_parked.py` for `waits_on`. Existing tests in
  `tests/test_agentic_decisions.py` and `tests/test_agentic_queue_park_decision.py` that record a
  bare wait on a non-exempt park are given an end.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** on a scratch data dir with a copy of the IDEA-1160 campaign, run
  `nw queue list --json` (expect `open_ended_wait: true`), then
  `nw queue escalate <cid> --defer --question 'Ship it?' --yes`; open the dashboard and confirm the
  item under Needs you with three options and a desktop notification.
- **Regression guard:** `python3 tools/affected_tests.py --run uv run pytest -q`; plain
  `nw queue escalate` without `--defer` keeps its current behaviour (existing
  `tests/test_agentic_escalations*.py` pass unchanged).

## Rollout / migration

1. Merge. The record and ledger changes are additive (`ends`, `kind: deferral`, option `waive`).
2. The conductor and stewards re-read their skills on `code_changed`.
3. The next `conductor_ping` lists every stranded open-ended wait; the conductor defers each one.
4. After the merge, check `nw queue list --json` once: no `open_ended_wait: true` remains,
   including IDEA-1160 if it is still parked.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status and date).

## Open questions

None.
