---
id: SPEC-0769
title: "A steward's reply that waits on the user reaches the dashboard"
short_title: "Steward waits on you: on the dashboard"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
parent: SPEC-0651
source_idea: IDEA-1846
depends_on: [SPEC-0718]
tags: [agentic, queue, escalations]
---

## Context

A steward can answer the conductor's park question with "I am asking the user". The reply is mail
to the conductor, so nothing reaches the dashboard. Under
[SPEC-0718](./0718-a-question-to-a-steward-nobody-is-running-for-is.md) it even counts as an answer:
the question is settled, no `steward_silent` record is filed, and the campaigns stay parked while
the human does not know they are being waited for.

## Goals / Non-goals

**Goals**
- A steward says in every reply about a parked campaign whether it waits for the user.
- A wait on the user appears under "Needs you" once per cause, with what the human needs to decide.

**Non-goals**
- Deciding the question, or changing any campaign's state.
- Replies to or from another host (`@<host>` addresses).
- Guessing from free text that a `yes` was meant; the two refused phrases are only a guard.
- Updating a parked campaign's branch: part of the split of SPEC-0768.

## Decision

A local reply from `steward:<P>` to `conductor` about a parked campaign needs
`--needs-user yes|no`. With `yes`, `nw mailbox send` first opens a human-only escalation of kind
`steward_asks`, one per project and cause, and then sends the mail. The record behaves like a
`steward_silent` record. A `yes` reply is not an answer under SPEC-0718; a later `no` reply
withdraws the record.

## Design

### 1. The flag (`agentic/cli_mailbox.py`)

`nw mailbox send` gains `--needs-user [yes|no]`.

- A **reply** is a message from a local `steward:<P>` to `conductor` with `--kind answer` or with
  `--re`.
- Its **campaigns** are the union of the `--campaign` values, the `campaign` and `campaigns` of the
  `--re` message, and, when both are empty, the campaign inferred from the text (SPEC-0431;
  `--no-campaign` turns only this inference off). It is **about a parked campaign** when one of them
  is `PARKED` and of project `<P>`.
- Usage errors, raised before anything is written: a reply about a parked campaign without the
  flag; the flag on a message that is not a reply; `--needs-user no` when the text, with whitespace
  collapsed and case ignored, contains `asking the user` or `waiting for the user`;
  `--needs-user yes` on a reply about no parked campaign. The message for a missing flag names both
  values.
- `--option` and `--recommend` are accepted with `--needs-user yes`, checked as for a question.
  `--cause` stays for questions only.
- The stored message carries `needs_user`, `options` and `recommendation` when given, and
  `covered_by` and `covered_campaigns` when a named record covers it (§3). `mailbox.send` gains
  the matching arguments.
- With `yes`, the text line and `--json` (`escalations: [ids]`) name the records opened or joined.
  When none is, because every campaign is already covered (§3), they say so.

A failure to open the record fails the command and stores no mail. A mail failure after the record
was written names the record in the error; a retry joins it.

### 2. The record (`agentic/steward_questions.py`)

`ASKS = "steward_asks"`, filed with `plan_escalate` / `apply_escalate`: no campaign,
`project=<P>`, `frm="conductor"` as for `steward_silent` (the `steward` field names the steward),
`topic="scope"` (human-only), `another=True`. The reply's parked
campaigns are grouped by cause, one record per (`<P>`, cause). The cause is `_park_cause` of the
campaign: a pending question's `cause_key`, else `cause_of(reason, detail)`.

Each record has every field of a `steward_silent` record:

| Field | Value |
|---|---|
| `steward` | `steward:<P>` |
| `asked_at` | the time of the reply |
| `cause_key` | the cause |
| `campaigns` | the reply's campaigns of this cause, plus other parked campaigns of `<P>` with a pending ask of the same cause |
| `questions` | ids of the conductor questions the reply answers (`--re`) or that are pending for the listed campaigns |
| `parks` | `{cid: {at, line}}`, `line` from `_line` |
| `intro` | `<steward> waits for you. Parked for one cause (<cause>):` |
| `asked` | `<steward> says: <reply text>` |
| `question` | `_text(record)`: intro, the park lines, `asked` |

Options and recommendation are the reply's. Without `--option` they are `DEFAULT_OPTIONS` with no
recommendation. The record also stores `after_seq`, the last seq of the conductor inbox when it was
filed or last joined by a reply. `apply_escalate` adds `after_seq` to the keys it copies.

### 3. No second open record

Find-or-file runs under one file lock (`.steward-asks.lock` in the escalations directory), so two
sends create one record.

- A campaign with its own live open escalation (`escalations.open_for`) is left out.
- When the reply text names an open human-only record without a campaign (`ESC-NNNN`) whose kind is
  neither `steward_silent` nor `steward_asks`, for example a record from
  `nw queue escalate --idea/--spec`, nothing is filed. A deferral belongs to its campaign, so the
  first bullet covers it; other campaigns of the reply are filed as usual.
- The `yes` message of such a reply is stored with `covered_by: ESC-NNNN` (the first such record the
  text names) and `covered_campaigns`: the campaigns §2 would have listed. While that record is
  open, or once it is answered after the park, `_settled` counts those campaigns as settled: the
  tick files no `steward_silent` record for them, and an open one drops them (withdrawn by `tick`
  when empty). When that record is withdrawn they are no longer settled, and the question still
  pending is handed over again after its deadline.
- **An open `steward_asks` record of the same cause** takes the new campaigns and question ids, with
  no second notification. A reply text not yet in `asked` is appended to it on a new line, and
  `after_seq` is advanced. When the reply brings `--option` values or a recommendation that differ
  from the record's, the record is instead withdrawn (by `tick`) and a new one is filed with the
  campaigns and `asked` texts of both and the new options, so an open record's options never change
  under the human.
- **An open `steward_silent` record** that lists a campaign of the new record drops it, and is
  withdrawn (by `tick`) when empty: the new record replaces it. The tick applies the same rule, so a
  record it filed concurrently is cleaned up.

A record the human already answered is not open: a later `yes` reply files a new one.

### 4. Life of the record

Everything SPEC-0718 does with `steward_silent` records covers `steward_asks` too; `records`,
`silent_record`, `_settled`, `_settle` and `tick` select both kinds.

- **Group:** the tick adds a later parked campaign with a pending ask of the same cause, preferring
  an open `steward_asks` record over a `steward_silent` one.
- **Prune:** a campaign that left the park is removed and `question` is rebuilt by `_text`, so the
  reply text stays. An empty record is withdrawn.
- **Withdraw:** only by a message from the steward with `needs_user: "no"`, seq above `after_seq`,
  that replies to one of the record's questions, names a listed campaign, or concerns the same
  cause. Other answers, earlier or later, leave a `steward_asks` record open. The withdrawal is by
  `tick`, so the park is not treated as settled by the human.
- **Not an answer:** `_answers` skips messages with `needs_user: "yes"`, so such a reply neither
  settles a pending question nor withdraws a `steward_silent` record.
- **Shown:** `park_view`, `parked.handover`, `waits_for` and the inbox already read
  `silent_record` and the record's `campaigns`. While open the owner is `human` and there is one
  card; once answered it is `conductor` with the `answered` marker. A human hold still wins.
- **Answered:** as in SPEC-0718: `escalation_answered` carries `campaigns`, the conductor applies
  the answer to each listed campaign still parked, the steward gets exactly one mail, and the
  record is not filed again by the tick for the same park.

### 5. Skill

`skills/nw-steward/SKILL.md` states the rule: every reply about a parked campaign carries
`--needs-user yes|no`; `yes` when anything waits on the user, with `--option` and `--recommend`
where there is a choice; it opens the dashboard card; send `no` once the wait is over. After a
deferral or any `nw queue escalate` record, the reply uses `yes` and names the `ESC-NNNN`. Its
reply command examples show the flag.

## Alternatives considered

- **Detect the wait from the reply text.** Lost: wording varies, and a miss is silent.
- **Let the conductor open the escalation.** Lost: it depends on a model following a rule, the
  failure this replaces.
- **Keep the `steward_silent` record when the steward replies `yes`.** Lost: it says the steward has
  not answered and lacks the steward's options.

## Acceptance criteria

- [x] A reply from `steward:<P>` to `conductor` about a parked campaign without `--needs-user` is
      refused and stores nothing, whether the campaign comes from `--campaign`, `--re` or the text.
- [x] `--needs-user no` with "asking the user" or "waiting for the user" (any case) is refused.
- [x] The flag on a non-reply, and `yes` with no parked campaign, are refused; a non-reply and a
      reply about no parked campaign are accepted without the flag.
- [x] A `yes` reply opens a human-only `steward_asks` record, before the mail is stored, with every
      field of §2, the reply's text, options and recommendation; the output names it.
- [x] Two causes give two records; a second `yes` reply for one cause joins the record without a
      second notification; differing options replace it; concurrent sends leave one.
- [x] No record duplicates an open one: a campaign with its own open escalation is left out, a
      named open human record without a campaign files nothing and a later tick past the deadline
      files no `steward_silent` record for them, and an open `steward_silent` record is replaced.
- [x] When that named record is withdrawn, a later tick past the deadline hands the pending
      question to the human.
- [x] A `yes` reply does not count as an answer under SPEC-0718, and the tick files no
      `steward_silent` record for a campaign a `steward_asks` record lists.
- [x] An earlier `answer` mail does not withdraw a `steward_asks` record; a later `no` reply does.
- [x] Pruning one of two campaigns keeps the reply text in `question`; a later parked campaign with
      a pending ask of the cause joins; an empty record is withdrawn.
- [x] While open, `park_view` and the parked drilldown give owner `human` and the inbox shows one
      card; once the human answers, the owner is `conductor`, the event carries `campaigns` and the
      steward gets one mail saying the conductor applies it.
- [x] The `nw-steward` skill states the flag rule and its reply examples carry the flag.

## Test plan

- **Automated tests:** extend `tests/test_steward_questions.py` (it already has its `fast` marker)
  with, through the CLI runner and `tick`:
  - `test_reply_about_park_needs_flag` (campaign from `--campaign`, `--re`, text; non-reply and
    unparked cases; nothing stored on refusal)
  - `test_needs_user_no_refuses_waiting_phrases`
  - `test_yes_reply_files_steward_asks_record` (all fields, default and given options, record
    present when the mail is stored)
  - `test_one_record_per_cause_join_and_replace` (two causes, join, differing options, two threads)
  - `test_yes_reply_does_not_duplicate_open_human_record` (own escalation; open `steward_silent`;
    a named open record without a campaign: nothing filed, `tick` past the deadline files no
    `steward_silent` record, and after the record is withdrawn `tick` files one)
  - `test_yes_reply_is_not_an_answer`
  - `test_earlier_answer_does_not_withdraw_asks_record` and `test_later_no_reply_withdraws`
  - `test_prune_one_of_two_keeps_reply_text` (also join of a later campaign and empty withdrawal)
  - `test_asks_record_shown_to_human` (`park_view`, `parked.handover`, `park_entries`, answered;
    exactly one mail to the steward, ending `The conductor applies it.`)
- `tests/test_skills.py`: assert the `nw-steward` skill names `--needs-user yes|no`.
- `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none beyond the tests; no new page or layout.
- **Regression guard:** the existing `tests/test_steward_questions.py` cases pass, with steward
  replies sent through the CLI given `--needs-user no`.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_steward_questions.py tests/test_skills.py`: 134 passed.
- `python3 tools/test_tiers.py --check`: exit 0.
- `python3 tools/spec_lint.py`: passes after `--write-ledger`.
- The concurrent-send, named-record and record/mail failure cases are their own tests or parts of
  `test_yes_reply_files_steward_asks_record` (`test_concurrent_replies_leave_one_record`,
  `test_named_human_record_covers_the_reply`).
- The affected tests and the no-regressions suites were left to the queue's gates.
- After the first gate run (a non-string campaign on the `--re` message raised `TypeError`; such
  values are now ignored): `uv run pytest -q tests/test_agentic_mailbox.py
  tests/test_steward_questions.py` passed.
- After review: tests added for the branches no test guarded, and the concurrent-send test now
  sends different texts. Each guarded branch, the lock included, was disabled in turn and a test
  failed, then the source was restored. `uv run pytest -q tests/test_steward_questions.py
  tests/test_test_waits.py` passed.

### As shipped

- A `covered_by` mark counts only for a reply sent since the campaign parked, as every other ask
  rule is per park.
- A campaign that an open `steward_asks` record already lists for the same park keeps that
  record's cause, so a question with a new `cause_key` does not file a second record for it.
- A replacement record is filed before the old one is withdrawn; `plan_escalate`'s plan carries
  `replaces` so it is never joined into the record it replaces.

## Rollout / migration

Messages and records without the new keys behave as before. The flag is required as soon as the
change is live; a steward that omits it gets the refusal, which names it. Running stewards re-read
the skill when `skills_changed` lists `nw-steward`.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
