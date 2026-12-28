---
id: SPEC-0821
title: "The conductor applies every answer on a campaign, and is reminded while the campaign stays parked"
short_title: "Answered parks get applied"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1875
parent: none
kind: feature
---

## Context

On 2026-12-27 the human answered ESC-0106 (option 1) on the dashboard at 10:44:31.
`steward:Meta-Tools` had asked it on campaign IDEA-1736-20261227-4d33, which it parked
`human_decision`. The mail to the steward said "The conductor applies it." The conductor recorded
`no_action`: "steward:Meta-Tools asked it and applies the answer". The campaign stayed PARKED for
12 minutes, until the steward noticed by chance. `nw escalations list --unapplied` showed nothing.

The code explains it:

- A record with a campaign has no carrier: `carrier_of` returns `None`
  (`src/nightwright/agentic/escalations.py:310`), so `escalation_answered` has no `data.carrier`,
  only `data.askers`, and `nw escalations show` has no `carried out by:` line.
- The `escalation_answered` row of `skills/nw-conduct/SKILL.md` says a `steward:<P>` carrier, else
  the first asker, applies the answer. That rule is meant for events without a campaign; with no
  carrier in the event it was easy to apply to one with a campaign.
- Nothing raises it again. `unapplied` (`escalations.py:1229`) excludes every record with a
  campaign, and `park_view` (`queue.py`) counts an answered park as decided
  (`answered_park`, SPEC-0704), so it never becomes overdue.

## Goals / Non-goals

**Goals**
- One stated owner for a record with a campaign, whoever opened it: the conductor, shown the same
  way in the event, the record, the mail and the skills.
- An answered record whose campaign is still parked `human_decision` counts as unapplied, and
  wakes the conductor again after a short time.

**Non-goals**
- Who carries out records without a campaign (SPEC-0766, SPEC-0718) and how often they are
  raised again (`apply_remind_s`).
- Applying an answer in code, or moving a campaign from the answer command.
- New dashboard areas or changes to the dashboard layout.

## Decision

The conductor carries out every record with a campaign. Such a record has `carrier: conductor`
and says so in the event, the record, `nw escalations show`, the mail and both skills. While its
campaign is still parked on that answer, the record counts as unapplied, and the conductor gets a
reminder mail every 5 minutes.

```nw-picture
part: Questions
pictures:
  - type: order of events
    title: The conductor applies the answer and is reminded while still parked
    actors: [Human, Questions, Conductor, Steward]
    steps:
      - {from: Steward, to: Questions, says: asks about a campaign}
      - {from: Human, to: Questions, says: answers}
      - {from: Questions, to: Conductor, says: "wakes it: the conductor applies it", mark: changed}
      - {from: Questions, to: Steward, says: "mails: the conductor applies it", mark: changed}
      - {at: Questions, says: if still parked after 5 minutes, mark: new}
      - {from: Questions, to: Conductor, says: reminds it again, mark: new}
      - {at: Conductor, says: applies the answer and moves the campaign}
```

## Design

### One owner

- `carrier_of(rec)` returns `"conductor"` for every record with a `campaign`, whatever its
  `askers` or a stored `carrier` say. Records without a campaign are unchanged. `actor()` keeps
  its output.
- **Record:** `apply_escalate` stores `carrier` on records with a campaign too. `read` fills it
  into an older open record, and `apply_answer` stores it at every answer.
- **Event:** `escalation_answered` therefore always has `data.carrier`.
- **`nw escalations show`:** `carried out by: conductor`, for open and answered records.
- **Mail to the askers:** every "answered" mail has a `carried out by: <carrier>` line. With a
  campaign it goes on "The conductor applies it; you do not need to." The mail branches on
  `rec["campaign"]`, no longer on an empty carrier. Without a campaign the text also keeps the
  `applied` command.
- `--carrier` stays refused for a question with a campaign. No `apply` block is created at answer
  time for a record with a campaign.

### Unapplied

`unapplied(cfg, rec)` replaces `unapplied(rec)`; every caller passes `cfg`. It is true for:

- a record without a campaign, as today;
- a record with a campaign when all hold: `status` is `answered`; `queue.answered_park` returns
  this record's id for the campaign's state (PARKED `human_decision`, this record is the
  campaign's newest, answered at or after the park); the human does not hold the campaign
  (`hold_of` / `_holder`, as in `park_view`); and `apply.applied_at` is not set.

The answer is derived from the campaign's state, so a resume, abandon, re-park for another reason
or newer question ends it with nothing to record. A record answered before this spec counts if
its campaign is still parked on it. A missing or unreadable state does not count.

Because the predicate is shared, `nw escalations list` (default and `--unapplied`, with
`carried out by: conductor`) and the dashboard's existing awaiting-apply list
(`dashboard/inbox.py`, same entry fields) include these records.

### `applied` for an answer that leaves the campaign parked

`nw escalations applied` accepts a record with a campaign while it is unapplied, from
`conductor` or `human`. It writes `apply.applied_at`, `applied_by` and `result`, which ends the
reminders. It is for an answer that keeps the campaign parked; a campaign that moves needs no
record. Otherwise an answered record with a campaign is refused: "has a campaign that is not
waiting for this answer", or "already applied" once recorded. A record that is not answered is
refused for its status, as records without a campaign are.

### Reminder

- New setting `agentic.escalations.park_apply_remind_s`, default `300`; `0` disables it. It and
  `apply_remind_s` each disable only their own records.
- `apply_due` also handles unapplied records with a campaign. Age counts from
  `park_remind.raised_at`, else `answered_at`. The claim is made under the escalations lock and
  stored as `park_remind: {raised, raised_at}`, so concurrent followers send one mail. A new
  answer (a reversal) removes `park_remind` and, on a record with a campaign, `apply`.
- The mail goes to `conductor` as `info`, stamped with the campaign, which puts a `message`
  event in the stream and wakes the conductor. It names the ESC id, the answer summary, that the
  campaign is still parked `human_decision`, `nw escalations show <id>`, and the `applied`
  command for an answer that leaves it parked. It never goes to a steward or the human.

### Skills

- `skills/nw-conduct/SKILL.md`, row `escalation_answered`: state first that an event with a
  campaign always has `data.carrier` `conductor`, that you apply it also when a steward asked
  (`by`, `data.askers`), and that `no_action` for that reason is wrong. The steward-carrier rule
  stays inside the part for events without a campaign.
- Same skill, *Answered escalations*: limit "When you are the carrier … record the result, also
  when there was nothing to do" and "record that as the result" to records without a campaign. The
  phrases that `tests/test_skills.py` requires stay.
  - For a record with a campaign, add: move the campaign and record nothing; run
    `nw escalations applied` only when the answer keeps the campaign parked, and do so while it is
    still parked on that record; `applied` is refused once the campaign left the park or a newer
    question was opened.
  - The `info` reminder bullet names both `apply_remind_s` (no campaign) and
    `park_apply_remind_s` (campaign), and ends with `applied` for a campaign record only when the
    answer keeps it parked.
- `skills/nw-steward/SKILL.md`: a record with a campaign says `carried out by: conductor`; the
  steward does not apply it, also when it asked.

## Alternatives considered

- **Skill text only** — the event and the record would still not name an owner, and nothing
  would catch the next miss.
- **The asking steward applies** — stewards advise and do not move campaigns; SPEC-0232 and
  SPEC-0235 give that to the conductor.
- **Make the answered park overdue (`park_undecided`)** — it would not show in
  `--unapplied`, and its timing (`park_decide_s`) serves undecided parks.
- **Reuse `apply_remind_s` (30 min)** — the idea asks for a short time, and a parked campaign
  blocks work.

## Acceptance criteria

- [x] For a record with a campaign first asked by a steward, `carrier_of` is `conductor`, the
      record file has `carrier: conductor` when opened and after the answer, `escalation_answered`
      has `data.carrier: conductor`, and `nw escalations show` prints `carried out by: conductor`.
- [x] The answer mail to that steward has `carried out by: conductor` and "The conductor applies
      it"; the mail for a record without a campaign has `carried out by: <carrier>` and the
      `applied` command.
- [x] An answered record whose campaign is PARKED `human_decision` on it is listed by
      `nw escalations list --unapplied` and in the dashboard's awaiting-apply list.
- [x] It stops being listed once the campaign leaves that park or a newer question is opened on
      it, and is not listed while the human holds the campaign.
- [x] With the default setting, no reminder is sent before 300 s; after that one `info` mail per
      interval goes to `conductor`, stamped with the campaign, and appears as a `message` event.
      None goes to a steward or the human.
- [x] `park_apply_remind_s: 0` sends none, and does not stop reminders for records without a
      campaign.
- [x] `nw escalations applied` on an unapplied record with a campaign records the result and ends
      its listing and reminders; a steward session is refused, and so is a record whose campaign
      is not waiting for the answer.
- [x] A reversed answer starts over: `park_remind` and `apply` from the earlier answer are gone.
- [x] The `nw-conduct` `escalation_answered` row and the `nw-steward` skill state that the
      conductor applies an answer on a campaign, also when a steward asked, and *Answered
      escalations* does not tell the conductor to run `applied` for a campaign it moved.

## Test plan

- **Automated tests** (existing modules; each keeps its one tier marker, no new test file):
  - `tests/test_agentic_escalations.py`: owner in record, event and mail for a steward-asked
    campaign record; `unapplied` for parked, resumed, newer-question, human-held and unreadable
    state; an older answered record without `carrier`; reminder timing, single claim, recipient,
    `message` event, the two settings, and reversal. Update
    `test_a_campaign_answer_has_no_apply_block`, which asserts no carrier.
  - `tests/test_agentic_escalations_cli.py`: `show` and `list --unapplied` output; `applied`
    accepted and refused cases. Update the `"campaign"` refusal case.
  - `tests/test_dashboard_inbox.py`: a still-parked answered record is in `awaiting_apply` and
    leaves it after a resume.
  - `tests/test_skills.py`: the new statements in the `escalation_answered` row, in the
    conductor's *Answered escalations* (the record-the-result bullets are limited to records
    without a campaign) and in `nw-steward`; the existing order and phrase assertions still hold.
- **Manual verification:** none; the CLI and event behavior is covered by the tests above.
- **Regression guard:** the named test files pass, the project's gates pass, and
  `python3 tools/test_tiers.py --check` exits 0.

### Test record (2026-12-27)

`uv run pytest -q` on `tests/test_agentic_escalations.py`, `tests/test_agentic_escalations_cli.py`,
`tests/test_dashboard_inbox.py`, `tests/test_skills.py`, `tests/test_dashboard_answers.py` and
`tests/test_worker_job_retry.py`: all pass. After the first gate run,
`tests/test_work_names_messages.py` (one outdated assertion fixed): all pass. `python3 tools/spec_lint.py` and
`python3 tools/test_tiers.py --check` pass. No manual verification. The affected tests are left to
gating.

- AC1: `tests/test_agentic_escalations.py::test_the_conductor_carries_a_campaign_record_a_steward_asked`,
  `tests/test_agentic_escalations_cli.py::test_a_parked_campaign_answer_is_shown_listed_and_applied`
- AC2: `tests/test_agentic_escalations.py::test_a_campaign_answer_has_no_apply_block`,
  `::test_the_answer_writes_the_apply_block_and_mails_the_carrier`
- AC3: `tests/test_agentic_escalations_cli.py::test_a_parked_campaign_answer_is_shown_listed_and_applied`,
  `tests/test_dashboard_inbox.py::test_awaiting_apply_lists_a_still_parked_campaign_answer`
- AC4: `tests/test_agentic_escalations.py::test_a_campaign_answer_is_unapplied_only_while_parked_on_it`
- AC5: `tests/test_agentic_escalations.py::test_apply_due_reminds_the_conductor_of_a_parked_answer`,
  `::test_concurrent_followers_claim_a_parked_answer_once`
- AC6: `tests/test_agentic_escalations.py::test_each_reminder_setting_rules_only_its_own_records`,
  `::test_a_park_setting_that_is_not_a_number_counts_as_300`
- AC7: `tests/test_agentic_escalations.py::test_applied_ends_the_reminders_of_a_parked_answer`,
  `::test_applied_is_rechecked_when_the_campaign_moved_after_the_plan`,
  `tests/test_agentic_escalations_cli.py::test_applied_refusals_write_nothing` (`moved`, `parked`)
- AC8: `tests/test_agentic_escalations.py::test_a_reversal_of_a_campaign_answer_starts_over`
- AC9: `tests/test_skills.py::test_the_conductor_applies_a_campaign_answer_spec_0821`

### As shipped

Built to the Design, with no deviation. `tests/test_dashboard_answers.py` and
`tests/test_worker_job_retry.py` changed only to follow the new `unapplied(cfg, rec)` signature. One assertion in
`tests/test_work_names_messages.py` now expects `carrier: conductor` on an older open campaign
record, which `read` fills in. The dashboard inbox fixture already holds a
campaign still parked on its answer, so its awaiting-apply test now lists that one too.

## Rollout / migration

No data moves. Older answered records whose campaigns are still parked show as unapplied and are
reminded on the first follower tick after the change is live. Running conductor and steward
sessions read the new skill text when they next load the skill; the event and mail already name
the owner.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass (`uv run pytest`); manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
