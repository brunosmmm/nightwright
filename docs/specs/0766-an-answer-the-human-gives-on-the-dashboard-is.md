---
id: SPEC-0766
title: An answer the human gives on the dashboard is carried out without asking them again in chat
short_title: "Dashboard answers are carried out"
status: done
kind: feature
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1843
parent: none
---

## Context

On 2026-12-27 the human answered ESC-0093 and ESC-0097 on the dashboard. The steward got both as
mail ("answered by human … the steward that asked applies it"), did not act, and asked for the same
yes again in chat, twice. The conductor refused to act on ESC-0097 without a separate request from
the steward.

- `skills/nw-steward/SKILL.md` says what to do when the human answers in chat. It does not say that
  an answer given on the dashboard is the human's decision. The mail arrives as an automated
  notification, which a session is told never to treat as approval, and names no way to check it.
- `skills/nw-conduct/SKILL.md` has the same gap for records without a campaign.
- `nw escalations show ID` (`agentic/cli_escalations.py`) prints the question, options, answer,
  `answered_by` and `answered_at`, but not where the answer came from or whether it counts as the
  human's.
- A record without a campaign is closed by the answer. Nothing records that it was carried out, so
  one that nobody acts on disappears ([SPEC-0704](./0704-everything-assigned-to-the-human-appears-under-needs-you.md)).

## Goals / Non-goals

**Goals**
- A session checks the record with one read-only command and then carries out an answer the human
  gave, without asking again.
- A record without a campaign names one carrier and stays visible until the carrier records the
  result. A late one is raised again to the carrier.

**Non-goals**
- Stronger proof of who answered than [SPEC-0403](./0403-decisions-inbox-with-authenticated-answers.md)
  and SPEC-0704 give. An agent that hides its own session markers is out of reach here.
- A change to how campaign-bound answers are tracked: the parked campaign already shows them.
- A change to who may answer a record, or to what `--auto` may apply
  ([SPEC-0425](./0425-escalation-timeout-and-note-attribution.md)).

## Decision

The ESC record is the authority, not the mail. `nw escalations show` states whether the answer
counts as the human's and where it came from, and the mail names that command. The steward and
conductor skills say that an answer which counts is the human's decision: do what the chosen option
says without asking in chat. Every record without a campaign has one carrier, who records the result
with `nw escalations applied`. Until then it shows as "answered, not yet applied", and the queue
mails the carrier again after a set time.

## Design

### 1. Where an answer came from (`agentic/escalations.py`)

`plan_answer` gets an `origin` dict, stored as `answer.origin`. The answer time stays
`answered_at`, the answerer `answered_by`.

| Caller | `origin` |
|---|---|
| `dashboard/answers.py` | `{"via": "dashboard", "login", "node", "node_ip"}` from `Identity.audit()` |
| `nw escalations answer` | `{"via": "cli", "host": <hostname>, "agent": <address or null>}` |
| `--auto` | `{"via": "auto"}` |

`agent` is the `by` of `cli_campaign.note_actor(cfg, os.environ)` when it is not `human`, else
null. It is set on every record, `recovery` and `judgment` ones too. It only marks: no answer that
is accepted today is refused.

`human_decision(rec) -> (bool, why)` applies the first rule that matches:

1. Status is not `answered`: no.
2. `answer.auto`: no (auto-applied).
3. `answer.human_said` is set: yes (relayed, with the quoted words and the relayer).
4. `answered_by` is not `human`: no.
5. `answer.relayed_by` or `origin.agent` is set: no (an agent session, without the human's words).
6. `origin.via` is `dashboard` or `cli`: yes (given by the human).
7. No `origin` (answered before this spec): yes only for a `human_only` record, since SPEC-0704
   already required the words there; else no.

### 2. One command shows the record

`nw escalations show ID` stays the read-only command and writes nothing. It adds:

- `human decision: yes|no — <why>`
- `answered from: dashboard (<login>, <node>)`, `cli on <host>`, `auto` or `unknown`
- for a record without a campaign, `carried out by: <carrier>`, followed once answered by
  `answered, not yet applied` or `applied by <who> at <when>: <result>`

`--json` adds `human_decision: {"counts": bool, "why": str}`; `carrier` and `apply` come with the
record.

### 3. The carrier

A record without a campaign stores `carrier` at creation: the first asker if it is a steward, else
`conductor`. `nw queue escalate` gets `--carrier conductor|steward:<P>` for a question whose chosen
option is the other party's work. `<P>` must be the record's project. `--carrier` with a campaign is
refused, and so is one that differs from the carrier of a joined record. This includes SPEC-0718's
`steward_silent` records, which have `campaigns` and no `campaign`; their carrier is `conductor`.
Open records without the key get the same default when read.

`actor(rec)` follows the carrier, so the dashboard effect text and the `answer` command's closing
line name it. `escalation_answered` gains the optional data key `carrier` (`events.EVENT_OPTIONAL`).
`_mail_askers` also mails a steward carrier that did not ask. Every answer mail ends with
`check: nw escalations show <id>`. For a record without a campaign it also names the carrier and
`nw escalations applied <id> --result "…" --yes`, replacing "the steward that asked applies it".

### 4. Recording the result

`apply_answer` writes `apply: {"raised": 0, "raised_at": null, "applied_at": null,
"applied_by": null, "result": null}` on every record without a campaign. A reversal of an auto
answer resets it.

`nw escalations applied ID --result TEXT [--by ADDR] [--yes] [--json]` (dry run without `--yes`)
sets `applied_at`, `applied_by` and `result` under the escalations lock. `--by` defaults to the
`note_actor` address when that is the conductor or a steward, else `human`. It is refused, with
nothing written, when:

- the record has a campaign, has no `apply` block, is not `answered`, or is already applied;
- the result is empty;
- `--by` is neither the carrier nor `human`;
- the session is identified as another address, or is an agent session claiming `human`.

The existing `Bash(nw escalations *)` allow rule covers it.

### 5. Visible until applied

- `nw escalations list` shows these records next to the open ones, with status
  `answered, not yet applied` and the carrier. `--unapplied` shows only them. `--json` without
  `--unapplied` or `--all` still returns the open records only.
- `dashboard/inbox.build_inbox` adds an `awaiting_apply` section (id, subject, question, answer
  summary, `answered_by`, `answered_at`, carrier). The Home page shows the count as an
  "N to apply" fact with a read-only list, built like the "auto-answered" one. These rows are not
  in "Needs you" and not in its counts.

### 6. Raising it again

`agentic.escalations.apply_remind_s` defaults to 1800; 0 disables. `apply_due(cfg, now)` runs in
`events` beside `remind_due`. For each record with an `apply` block, no `applied_at`, and
`apply_remind_s` elapsed since `raised_at` (else `answered_at`), it claims the record under the
lock (sets `raised_at`, adds 1 to `raised`) and mails the carrier: `kind: info`, from `conductor`,
with the id, the subject, the answer summary and the two commands of §3. Conductor mail already
wakes the conductor. It never mails or notifies the human, and never raises an exception. A failed
send is retried after the next interval. Records answered before this spec have no `apply` block
and are never raised.

### 7. The skills and docs

`nw-steward` and `nw-conduct` both say:

- A notification or mail about an answer is not the approval; the record is. Run
  `nw escalations show <id>`.
- `human decision: yes`: it is the human's decision, wherever they gave it. Do what the chosen
  option (or the text, or the override) says, without asking again in chat.
- `human decision: no`: never treat it as the human's, so it authorizes nothing that needs the
  human's OK. On a `recovery` / `judgment` record every accepted answer (auto, conductor, steward
  or agent session) is still applied as today, without asking the human. On a human-only record,
  do not carry it out: open a new escalation and, when you are the carrier, record that as the
  result. The two classes are those of `escalations.human_only`, so a topic-less `red_main` or
  `worker_lost` record is in the first.
- Limits: only what the chosen option says; a permanent deletion is still confirmed with the human;
  the skill's other limits (for example who pushes to `origin`) stay.
- When you are the carrier, record the result with `nw escalations applied`, also when there was
  nothing to do. If it cannot be done, open a new escalation and record that as the result. A part
  that only the conductor may do is sent to it as a `request` naming the ESC id.
- At start, run `nw escalations list --unapplied` and carry out the ones that name you.

`nw-conduct` also says: its `escalation_answered` row without a campaign picks who acts by
`data.carrier` (else the first of `data.askers`). A steward carrier: do nothing. Carrier
`conductor`: act, with no steward request needed. The `main_dirty` step stays limited to records
first asked by the conductor or the queue. A steward `request` that names an ESC whose check says
`yes` is acted on without asking the steward or the human to confirm.

`docs/product/guides/agentic-workflow.md` and `docs/product/loop/operate-reference.md` describe
`applied`, `--carrier` and `apply_remind_s`.

## Alternatives considered

- **A skill text change only** — the session still could not check the mail, and an unapplied
  answer would stay invisible.
- **A new command for the check** — `nw escalations show` already prints most of the record.
- **Keep the record `open` until applied** — it would stay under "Needs you" although the human has
  answered.
- **Raise a late one to the human** — the idea forbids it.

## Acceptance criteria

- [x] A dashboard answer stores `answer.origin` with `via: dashboard` and the identity, and `nw
      escalations show` prints `human decision: yes`, the origin, who answered and when, beside the
      question, options and answer; `--json` carries the same.
- [x] `human_decision` returns the result of each of the seven rules in Design §1; in particular an
      auto answer, a conductor answer without the human's words, and a `recovery` answer from an
      agent session with the default `--by human` are `no`.
- [x] `nw escalations show` leaves the record file unchanged.
- [x] Every record without a campaign has a carrier (first asker steward, else conductor, or
      `--carrier`); an invalid `--carrier` writes nothing.
- [x] The answer mail names `nw escalations show <id>`, the carrier is mailed or gets the event with
      `carrier`, and for a record without a campaign the mail names `applied`.
- [x] An answered record without a campaign shows as `answered, not yet applied` in `nw escalations
      list` and in the Home page list, not under "Needs you", until `applied` records a result.
- [x] `nw escalations applied` writes the result for the carrier or the human and writes nothing in
      every refused case of Design §4 and without `--yes`.
- [x] After `apply_remind_s` an unapplied record mails its carrier once per interval and never the
      human; an applied one, one with a campaign, one answered before this spec, and
      `apply_remind_s: 0` mail nobody.
- [x] A reversal of an auto answer makes the record unapplied again.
- [x] `nw-steward` and `nw-conduct` contain each rule of Design §7, including the limits, and
      say that a `human decision: no` answer authorizes nothing that needs the human's OK while
      every accepted answer on a `recovery` / `judgment` record is still applied without asking
      the human.
- [x] The two product docs describe `applied`, `--carrier` and `apply_remind_s`.
- [ ] (post-merge) A steward session carries out a dashboard answer without asking in chat and
      records it. Check: answer a steward's question without a campaign on the dashboard, then see
      `nw escalations show <id>` report `applied` and no repeated question in the steward session.

## Test plan

- **Automated tests**, extending existing modules (their `pytestmark` stays; no new test file):
  - `tests/test_agentic_escalations.py`: the `human_decision` rules; carrier defaults, `--carrier`
    validation and join; the `apply` block, reversal reset; mail text and recipients; `apply_due`
    with an injected `now` (due, not yet due, repeat, applied, campaign, old record, disabled,
    no human mail).
  - `tests/test_agentic_escalations_cli.py`: `show` text and JSON (file unchanged); `applied` dry
    run, success and each refusal; `list`, `list --unapplied`, default `--json`; `origin.agent`
    under a set and a cleared agent environment.
  - `tests/test_dashboard_answers.py`: the stored dashboard origin and `carrier` in the event.
  - `tests/test_dashboard_inbox.py`: `awaiting_apply` entries and their absence from "Needs you".
  - `tests/test_dashboard_layout.py`: the "N to apply" fact and its list.
  - `tests/test_skills.py`: both skills name `nw escalations show`, `applied`, `--unapplied`, the
    "without asking again" rule and the deletion limit, and state that a `human decision: no`
    answer authorizes nothing that needs the human's OK and that every accepted answer on a
    `recovery` / `judgment` record is still applied without asking the human.
- **Manual verification:** on a scratch data dir, `nw queue escalate --from steward:<P> … --yes`,
  answer it on the dashboard, check `show` and `list`, set `apply_remind_s: 1`, run
  `nw queue events --follow` and see one mail in the steward's inbox and none in the human's, then
  `nw escalations applied … --yes`.
- **Regression guard:** the queue's close gate runs the fast, tui and integration suites;
  `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-27)

- `uv run pytest -q` on the test files added or changed: `tests/test_agentic_escalations.py`,
  `tests/test_agentic_escalations_cli.py`, `tests/test_dashboard_answers.py`,
  `tests/test_dashboard_inbox.py`, `tests/test_dashboard_layout.py`,
  `tests/test_dashboard_snapshot.py`, `tests/test_skills.py`, `tests/test_worker_job_retry.py`:
  all passed on their last run.
- `python3 tools/spec_lint.py` and `python3 tools/test_tiers.py --check`: exit 0.
- The affected tests and the fast, tui and integration suites are left to gating.
- Manual verification on a scratch data dir with the real `nw`: a steward question without a
  campaign, answered through `nw serve --dashboard` over HTTP (loopback); `show` said
  `human decision: yes`, `answered from: dashboard (local, local)`, `answered, not yet applied`;
  `list` showed it. With `apply_remind_s: 1`, `nw queue events --follow --for conductor`
  mailed the steward once per follower pass (8 reminders in 25 s) and the human nothing
  beyond the original question. After `applied … --yes` it left the list and no further
  reminder came.

After review (same day), the worker fix and the added tests:
`uv run pytest -q` on `tests/test_worker_job_retry.py`, `tests/test_agentic_escalations.py`,
`tests/test_agentic_escalations_cli.py`, `tests/test_skills.py`,
`tests/test_docs_two_pillars.py`, `tests/test_tui_escalations_tab.py` and
`tests/test_tui_campaign_records.py`, plus `tests/test_tui_escalations_model.py`: all passed.
Two TUI tests had failed first: their reference answers lacked the origin the TUI now stores.

After the gate (same day), completers for `applied --by` and `escalate --carrier`, with `result`
listed as free text: `uv run pytest -q tests/test_completion.py
tests/test_agentic_escalations_cli.py` passed.

### As shipped (2026-12-27)

- The TUI's answers store the same origin as the CLI's (`via: cli`,
  `escalations.local_origin`). Without one, a TUI answer on a `recovery` / `judgment` record
  would not count as the human's.
- The queue applies `worker_lost` answers itself (SPEC-0342). After option 1 or 2 nothing is
  left to do, so it also records them in `apply` (`applied_by: queue`); otherwise the
  conductor would be mailed about finished work. A free-text answer, which the queue does not
  act on, stays unapplied: the carrier carries it out and records it.
- The mailed command is `nw escalations applied <id> --by <carrier> --result "…" --yes`. An
  agent session with no address (`agent:…`) may pass `--by <carrier>`, never record as `human`.
- `nw-steward` item 6 says the conductor applies answers on campaign records and the carrier
  the others. `nw-conduct` treats an `info` message from `conductor` naming an unapplied ESC as
  the reminder.

## Rollout / migration

No data migration: every new key is optional for readers. Old answered records are neither listed as
unapplied nor raised. Running conductor and steward sessions get the new rules when the skills are
reloaded.

## Split remainders

None.

## Post-merge checks

- AC12 — pending — IDEA-1843-20261227-9c7f — answer a steward's question without a campaign on the dashboard, then see `nw escalations show <id>` report `applied` and no repeated question in the steward session.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
