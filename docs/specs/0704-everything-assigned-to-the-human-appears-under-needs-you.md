---
id: SPEC-0704
title: "Every question waiting on the human is one escalation record: shown under Needs you, answered once, and its asker is woken"
short_title: "Human questions always on the dashboard"
status: done
owner: user
created: 2026-12-26
tags: [agentic, dashboard, escalations, steward, conductor]
depends_on: [SPEC-0232, SPEC-0235, SPEC-0403, SPEC-0425, SPEC-0429, SPEC-0629, SPEC-0630]
source_idea: IDEA-1714
parent: none
---

## Context

The human's rule: "if it gets assigned to me it has to appear on the dashboard".

On 2026-12-26 it failed twice:

- **IDEA-1674 / SPEC-0683** parked as `implementer_blocked` at 14:11. The conductor asked the
  steward. The steward replied that it had asked the human in its own session, and the conductor
  recorded `wait (message.answer): steward holds the park; human decides accept_postmerge`. No
  escalation was opened, so the conductor stayed the owner and "Needs you" showed nothing until
  the campaign was resumed at 16:33.
- **SPEC-0688** waited for the human's acceptance as a draft, with no campaign and no record.

What already works, and stays as it is:

- `nw queue escalate` without a campaign opens an `ESC-NNNN` record. `inbox.escalation_entries`
  lists every open record, so it shows under "Needs you" and can be answered there.
- `nw queue escalate <campaign> --defer` (SPEC-0630) parks the campaign as `human_decision`, which
  `PARK_OWNERS` gives to the human.
- The dashboard and `nw escalations answer` close the same record under the same lock.
- A record with a human-only topic, or without a recommendation, is never due for the 30-minute
  timeout (`escalations.eligibility`, SPEC-0425).

The gaps:

1. A record without a campaign has no project, idea or spec, so the page cannot name its subject.
2. A record without a campaign has no duplicate check. With a campaign, repeating the question is
   an error instead of the same record.
3. An answer appends `escalation_answered`, which wakes the conductor only. A steward that asked is
   not told, and the texts promise that the conductor will act.
4. `plan_answer` accepts `--by conductor` or `--by steward:<P>` on a human-only record with nothing
   that says the human answered. `--by` defaults to `human` even in an agent's session.
5. A `wait` decision on a parked campaign does not say whom it waits for. The drilldown
   (`parked.waits_on`) reads every such `wait` as "you", while the home page reads the owner,
   the conductor. The two pages disagree.
6. After the human answers a `human_decision` park, the campaign stays under "Needs you" as
   `awaiting_conductor` until the conductor resumes it (`inbox.park_entries`).
7. The skills require a record only for a parked campaign, and let the steward ask in chat first.

## Goals / Non-goals

**Goals**
- One open record per thing assigned to the human, with or without a campaign, naming its subject.
- Handing over a parked campaign changes its owner through a command, never through parsed text.
- One answer, given on the dashboard or in chat, closes the item everywhere and wakes the asker.
- Only the human's own answer closes a human-only question.

**Non-goals**
- A second store, a new page or a layout change on the dashboard.
- Reading mail or chat to guess that something waits on the human.
- Proving who typed a local command. A local process can still claim to be the human outside an
  agent session, as today. The dashboard's token, CSRF and identity checks (SPEC-0429) do not change.
- Changing the timeout or the one-time reversal of `recovery` and `judgment` records.
- Asking from a remote host (`steward:<P>@<host>`).

## Decision

Keep the ESC record as the only store. `nw queue escalate` learns to name a project, idea and spec
when there is no campaign, and returns the open record when the same question is asked again. A
`wait` decision on a parked campaign must say whom it waits for, and "the human" is accepted only
when an open record exists. An answer mails the stewards that asked. An answer to a human-only
record that comes through an agent must carry the human's words. The skills require the record
before the chat question.

## Design

### 1. A question without a campaign names its subject

`nw queue escalate` gets `--project P`, `--idea IDEA-N` and `--spec ID`. They are refused together
with CAMPAIGN, whose state already gives the subject. The record gains `idea_id` and `askers`; it
already has `project` and `spec_id`. All are optional for readers, so old records need no migration.

- `--from steward:<P>` sets the project to P. Another project, or an idea of another project, is
  refused.
- `--idea` must exist. It supplies the project, and the spec from the idea's `:SPEC:` when
  `--spec` is not given. `--idea` or `--spec` without a resolvable project is refused.
- `--spec` is checked for form only. A draft often exists only on another branch (SPEC-0688 did).
- When the idea or spec has a PARKED campaign, the command is refused and names
  `nw queue escalate <campaign> --defer`. Otherwise the campaign would keep the wrong owner.
- A steward's question without a campaign is always the human's: the topic defaults to `scope`,
  and `recovery` / `judgment` are refused, as `--defer` does. The conductor's and the queue's own
  records without a campaign keep today's rules.

This covers a draft awaiting acceptance (`--spec`), a direct agent lane (`--idea`) and a plain
project question (neither).

### 2. The same question twice is one record

Two questions are the same when their campaign, project, idea and spec are equal and their texts
are equal after case folding and collapsing whitespace. They also have to be of the same class: a
human-only question never joins a `recovery` or `judgment` record, which the conductor may answer
itself, and the reverse.

- **Same question:** the command returns the open record with `existing: true`, exits 0, and sends
  no second mail or notification. A new asker is appended to `askers`. This also replaces the
  "already has an open escalation" error for a campaign when the text is the same.
- **Different text, no campaign, sharing the idea or the spec:** refused, naming the open record, since it is
  usually a rewording. `--another` opens a second record for a question that really is separate.
- **Different text, same campaign:** refused as today.
- **No idea and no spec:** only the text is compared, so unrelated questions are not blocked.

`plan_escalate` reports the match. `apply_escalate` checks again under the escalations lock before
it allocates an id, so two concurrent calls create one record. If the matched record closed in the
meantime, it refuses with "changed since the plan" and the caller runs the command again. The queue's own callers
(`backend_preflight`, `credentials`, `sentinel`, `workers`, `runner_unit`, `redmain`) pass no
subject and keep their own checks. Only an identical open question now returns the existing record.

### 3. Handing over a parked campaign

`--defer` stays the one way to make the human the owner. What changes is that a `wait` can no longer
hide a hand-over:

- `nw queue decision --kind wait` gets `--waits-on human|steward|conductor|queue`. It is required
  when the campaign, given or inferred, is PARKED and owned by the conductor. Without it the
  command is refused with nothing written, and the message prints the `--defer` command for the
  case where the human decides.
- `--waits-on human` is refused unless the campaign has an open escalation, its park is already the
  human's, or the rationale names an open human-only record without a campaign (the `main_dirty`
  row's, which several campaigns wait for). The refusal has the same message. Without a campaign it is refused and names
  `nw queue escalate --idea`. `--waits-on` with another kind is a usage error.
- The value is stored as `waits_on` in the decision record and in the ledger note's `decision`.
- The check lives in the command. `decisions.record` accepts the field but does not demand it, so
  the queue's own `wait` records and `nw queue park --kind wait` are unaffected.

`parked.waits_on` stops reading a `wait` as "you". It returns "you" only when the human owns the
park or its hold, so the drilldown and the home page always agree. This amends that one rule of
SPEC-0629. A recorded `steward` is returned as `steward`, and `moveText` in `app.js` then says
"Parked for 2h. It is with the project's steward, and you can still act here." The sentence "The
conductor chose to leave it parked, so nothing moves until you act" is removed.

Of the recorded `wait` decisions on campaigns, most are ordinary waits (a close train, a dependency,
another session's work). Treating each as the human's would fill "Needs you" with things nobody
can answer, which is why the wait must say whom it is for.

### 4. An answer wakes whoever asked

After the record closes, `apply_answer` still appends `escalation_answered`, now with `askers` in
its data (an optional key, so older events still validate). It then mails each `steward:<P>` in `askers`, except the one that gave the answer:
`kind: info`, no reply needed, with the ESC id, the subject, the question and the answer's summary.
The steward's Monitor on `nw mailbox follow` wakes it. A failed mail never reopens the record; it is
returned as `mail_error`, next to `event_error`. An auto-applied answer, a reversal and a withdrawal
mail the askers in the same way.

Who acts on the answer:

- With a campaign: the conductor, as today. The steward's mail is for information.
- Without a campaign, first asked by a steward: that steward. The conductor's `escalation_answered`
  row checks this first, from `data.askers`, and does nothing, whatever the topic: a steward may
  ask a `human_checkout` question about something else than a dirty main checkout.
- Without a campaign, first asked by the conductor or the queue: the conductor, as today. With topic
  `human_checkout` it is a `main_dirty` answer (`parked.main_dirty` step 5).

A `main_dirty` record is never first asked by a steward: only the conductor's rows open one, now with
an explicit `--from conductor`, and it cannot join a steward's record, which always has a project.
In the other direction, steps 2b and 3 of that row skip a record that a steward asked first, even
when its facts name the same root.

The subject is named as SPEC-0693 names work, `<project> IDEA-n / SPEC-n`, with the campaign id
before it when there is one. This holds for the asker's mail, the `--another` refusal, the
withdrawal and auto-applied mails, the notification, `nw escalations list` and the `about:` line of
`nw escalations show`.

`inbox.effects_of` and the `answer` command's closing line name the right one ("the Meta-Tools
steward applies it").

### 5. Only the human answers a human-only question

`escalations.human_only(rec)` is true for every record except those whose topic is in `AUTO_TOPICS`
or whose kind is in `RECOVERY_KINDS`; kind `cost` is always human-only. A record with no topic
therefore counts as the human's. An explicit human-only topic wins over a recovery kind.

For such a record:

- `--by conductor` and `--by steward:<P>` need `--human-said "<the human's words>"`. The words are
  stored as `answer.human_said`, and `answered_by` stays the agent's address, so a relayed answer
  never looks like one the human typed. A steward can answer only for its own project, or a record
  without a project that it asked itself.
- `--by` defaults to `$NW_MAILBOX_ADDR`, then to the reader the session is registered for (the
  lookup `note_actor` uses, SPEC-0425), then to `human`. Where the first two name the conductor or a
  steward, an explicit `--by human` is refused. On `recovery` and `judgment` records the default
  stays `human` and nothing is refused, as before.
- In any other agent session (`CLAUDECODE=1`), the answer stays `human` but also needs
  `--human-said`, and stores `answer.relayed_by: "agent:session"`.
- `nw escalations show` and the campaign's ledger note print the quoted words and who relayed them.

The dashboard calls `plan_answer(by="human")` directly and is unchanged. `--auto` still refuses
every human-only record. Records in `AUTO_TOPICS` keep today's rules, including the reversal.

### 6. The dashboard

`SUMMARY_KEYS` gains `idea_id` and `askers`. `identity_doc._Builder.row` gets a branch for a row
with an idea and no campaign or spec, so the bar shows the project tag and the idea number. A record
with a project only shows its ESC id. `home.js` needs no layout change. A closed record leaves the
list at the next snapshot, wherever it was answered.

An answered `human_decision` park leaves "Needs you" too. When the campaign's latest escalation was
answered after the campaign parked, and no human hold is set, `queue.dashboard_payload` gives the row
the owner `conductor` and puts it in `conductor_handling`, with the text "Answered; the conductor
applies it". The drilldown, the counts and the event summary (`events.py`) use the same helper. The
time comparison matters: a campaign parked again after an old answer is the human's again. The
stored park reason and `PARK_OWNERS` do not change. If the conductor needs more from the human, it
opens a new escalation and the row returns. `park_entries` then no longer needs the
`awaiting_conductor` state, and it is removed.

### 7. The skills

- **nw-steward:** before or together with any question to the human in chat, open the record:
  `--defer` for a parked campaign, else `nw queue escalate --idea/--spec … --question … --from
  steward:<P> --yes`. This names draft acceptance and direct lanes. Then ask in chat, quoting the
  ESC id. When the human answers in chat, run `nw escalations answer <id> … --human-said "…" --by
  steward:<P> --yes` at once. When the mail says it was answered on the dashboard, act on it and do
  not ask again. Withdraw a question that no longer applies. "Human away … decide it yourself" does
  not apply to any human-only record.
- **nw-conduct:** a `wait` on a parked campaign takes `--waits-on` (`human` in `parked.main_dirty`
  step 3); a steward reply that defers to
  the human without an ESC id means `--defer`; the `escalation_answered` row covers records
  without a campaign; a relayed answer needs `--human-said`.
- **nw-orient:** one line with the rule: a question for the human that is not an ESC record does
  not exist. It covers ordinary project sessions too.

### Files

`src/nightwright/agentic/`: `escalations.py`, `decisions.py`, `cli_queue.py`, `cli_escalations.py`,
`cli_conductor.py`, `events.py`, `queue.py` (`answered_park`, `dashboard_payload`); `dashboard/`:
`inbox.py`, `answers.py`, `identity_doc.py`, `parked.py`, `static/app.js`; `worknames.py`
(`record_names`).
Skills: `skills/nw-steward`, `skills/nw-conduct`, `skills/nw-orient`.

## Alternatives considered

- **A separate list of human tasks** — a second store to keep in step with the ESC records.
- **Detect "the human decides" in mail or notes** — free text; it would miss some and invent others.
- **Make every `wait` on a parked campaign the human's** — no new flag, but most waits are not.
- **`--waits-on human` opens the escalation itself** — a decision has no question or options to
  show the human; `--defer` does.
- **Forbid agents to answer human-only records** — it would break answering in chat, which the
  human wants to keep.
- **Detect accepted drafts and ask automatically** — not every draft is waiting on the human; the
  steward knows which is.

## Acceptance criteria

- [x] AC1: `nw queue escalate --idea IDEA-N --question … --from steward:P --yes` opens a record with
      the project, idea and spec, and topic `scope`; it changes no campaign. `--spec` works for a
      spec that is not in this checkout.
- [x] AC2: A steward is refused another project's subject and the topics `recovery` and `judgment`.
      A subject with a PARKED campaign is refused with a message naming `--defer`. The subject
      options together with CAMPAIGN are refused.
- [x] AC3: The record of AC1 is in the snapshot's `inbox.escalations` with its project, idea and spec
      identity, including when only the idea is known, and it can be answered on the dashboard.
- [x] AC4: Asking the same question again returns the same id with exit 0 and sends no second mail or
      notification, with and without a campaign. Two concurrent calls create one record. A
      different question on the same idea or spec is refused unless `--another` is given.
- [x] AC5: On a PARKED campaign the conductor owns, `nw queue decision --kind wait` without
      `--waits-on`, or with `--waits-on human` and no open escalation, exits non-zero, writes
      nothing and names the `--defer` command.
- [x] AC6: After `--defer`, the campaign is in `needs_you` and its escalation in the inbox. For every
      park, the drilldown says "you" exactly when the home page's owner is the human.
- [x] AC7: An answer from the dashboard and one from the CLI both remove the item from the inbox,
      append one `escalation_answered`, and mail each steward that asked, except the answerer. A
      second answer is refused. An answered `human_decision` park moves from `needs_you` to
      `conductor_handling` before it is resumed, and is back in `needs_you` if it parks again as
      `human_decision` after that answer. A failed mail leaves the record answered and is reported.
- [x] AC8: On a human-only record, `--by conductor`, `--by steward:P` and any answer from an agent
      session are refused without `--human-said`. With it, `answered_by` is the agent's address (or
      `human` with `relayed_by` for an unregistered session) and the words are stored and shown. A
      steward cannot answer for another project, and `--by human` is refused in a conductor's or
      steward's session.
- [x] AC9: No human-only record, with or without a campaign, is ever due for or accepts `--auto`.
      `recovery` / `judgment` timeouts and reversals, and the dashboard's token, CSRF and identity
      checks, behave as before.
- [x] AC10: The three skills state the rules of Design 7, and `tests/test_skills.py` checks for them.

## Test plan

- **Automated tests:**
  - `tests/test_agentic_escalations.py`: subject resolution and refusals (AC1, AC2); same question,
    `--another` and a two-thread race (AC4); asker mail, its failure, and withdrawal (AC7);
    `human_only` over every topic and kind, and the `--human-said` rules (AC8).
  - `tests/test_agentic_escalations_cli.py`: options, exit codes and output; the default `--by` with
    `NW_MAILBOX_ADDR`, a registered session, `CLAUDECODE=1` and none of them (AC1, AC2, AC4, AC8).
  - `tests/test_agentic_escalation_timeout.py`: a steward's record without a campaign is never due
    and refuses `--auto` (AC9).
  - `tests/test_agentic_queue_park_decision.py`: the `--waits-on` rules (AC5).
  - `tests/test_dashboard_inbox.py`, `tests/test_dashboard_answers.py`: identity, effect texts, and
    an answer through the API that mails the steward, and an answered park that leaves `needs_you`
    and returns after a new park (AC3, AC7).
  - `tests/test_dashboard_parked.py`, `tests/js/parked.test.js`, `tests/js/page_logic.test.js`: the
    drilldown agrees with the owner; the steward sentence (AC6).
  - `tests/test_skills.py`: the required rules (AC10).
- **Reproduction, IDEA-1674:** in a temporary data directory, park a campaign as
  `implementer_blocked`, mail the steward's real answer, and record the conductor's real `wait`. On
  the base the wait succeeds, `needs_you` and the inbox are empty and the drilldown says "you". With
  the change the wait is refused; the `--defer` command it prints puts the campaign under
  `needs_you`; the steward's `--human-said` answer closes it, and the conductor gets one event.
- **Reproduction, no campaign:** in a temporary data directory, the steward asks about a draft spec
  with no campaign. It appears in the snapshot with the project and spec. It is answered through the
  dashboard API, the inbox is empty, and `steward:P` has one mail. Repeat with the answer given in
  chat through the CLI.
- **Manual verification:** start the dashboard on a temporary data directory with both cases and
  check "Needs you", the preview, the answer form and the drilldown in a browser. Use no real queue
  state.
- **Regression guard:** the existing escalation, timeout, dashboard answer, hold and decision tests
  pass. Changed on purpose: the SPEC-0629 tests that assert "you" for a conductor's `wait`; the
  inbox, server and CLI tests that assert `awaiting_conductor`; the escalation tests for a repeated
  question and for an agent's answer; one inferred `wait` in `tests/test_agentic_decisions.py`; and
  the skill text checked by `tests/test_deferred_park_escalation.py`.

### Results (2026-12-26)

- The files above and the related escalation, decision, event, dashboard and skill tests pass. Three
  cases of `test_an_app_js_edit_selects_the_node_driving_tests` hit their 60 s limit while three
  test runs shared the machine; they passed on a rerun (23 to 32 s each).
- IDEA-1674 reproduction: on the base the `wait` succeeded, `needs_you` and the inbox were empty,
  and the drilldown said "you" with the conductor as owner. With the change the `wait` was refused
  and named `--defer`; that opened the record and put the campaign under `needs_you`. The steward's
  answer was refused without `--human-said`, accepted with it, and appended one event.
- No-campaign reproduction: a `--spec` and an `--idea` question appeared with their identity. The one
  answered through the dashboard API left one mail to the steward; the one the steward relayed
  through the CLI left none to it. The inbox was then empty.
- Browser (headless Chromium, temporary data): the count, list, preview, answer form, confirmation
  and drilldown were correct, with no layout change.

## Clock Log

Tracked on IDEA-1714 with `nw idea clock-in` / `clock-out`.

## Rollout / migration

1. This changes the queue's own machinery, so it is built in a direct agent lane, not as a campaign.
2. No data moves. Old records lack `idea_id` and `askers` and read as none; for them the asker is
   `by`. Records open at the merge can be answered as before, with the new rule on relayed answers.
3. Code and skills land together: an old skill would omit `--human-said` and `--waits-on`. Both
   refusals print the exact flag to add, and the followers report `skills_changed`.
4. After the merge the Meta-Tools steward records any question then open only in chat.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
