---
id: SPEC-0786
title: The steward question says what is unanswered, since when, and what the steward did answer
short_title: "Truthful steward question text"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
source_idea: IDEA-1888
parent: none
tags: [agentic, queue]
depends_on: [SPEC-0778, SPEC-0783]
---

## Context

When a steward does not answer a park question in time, the tick files one `steward_silent`
escalation ([SPEC-0718](./0718-a-question-to-a-steward-nobody-is-running-for-is.md)). Its first line
says `steward:<P> has not answered for N min`. `N` is computed once, when the record is filed, and
never changes, so the card soon states a wrong duration. The dashboard's summaries show only that
line. The steward may also have answered other questions, or the same fault earlier, so "has not
answered" reads as silence that did not happen.

The record quotes one question (`The conductor asked: …`), although several can be open for the
listed campaigns. It shows none of the steward's answers, so the human cannot tell that the steward
already said something about a linked park that does not count for this one
([SPEC-0778](./0778-parks-with-one-cause-are-treated-as-different.md) §2,
[SPEC-0783](./0783-recorded-links-between-parks-and-answers.md)).

## Goals / Non-goals

**Goals**
- The card says what is unanswered and since when, and the statement stays true while the record is
  open.
- Every unanswered question of the listed campaigns is shown, and none of a dropped campaign.
- The steward's answers that do not cover the parks are shown, those for the same cause first.
- Changes to the text notify nobody a second time.

**Non-goals**
- Changing the text of a `steward_asks` record
  ([SPEC-0769](./0769-a-steward-s-reply-that-waits-on-the-user-reaches.md)): it quotes the steward
  and claims no silence.
- Changing which parks are grouped, covered, pruned or merged, the deadline, the options or the
  recommendation.
- Rewriting records that were filed before this spec.
- A stable key for a failed gate that names no tests (IDEA-1886): part of the split of SPEC-0778.
- Recording links between parks and answers (SPEC-0783): part of the split of SPEC-0778.

## Decision

A `steward_silent` record keeps, per listed park, the unanswered asks as data, and keeps the
steward's non-covering answers. Its whole text is rendered from that data. The first line says that
there is no recorded answer for these parks and since which time, not for how many minutes. The tick
refreshes the data of open records and rewrites the text without a notification.

## Design

In `agentic/steward_questions.py`, except the key list in §1.

### 1. Record data

A new `steward_silent` record has these keys beside today's:

- `followed` (bool): whether the steward's mailbox was followed when the record was filed. Its
  presence marks a record of this form.
- `parks[cid].unanswered`: the pending asks about that park. For mailed questions, one
  `{id, seq, at, text}` per pending question. With none mailed, one `{at, text}` from the oldest
  pending decision (`ask_steward`, or `wait` on the steward). "Pending" is what `_judge` computes
  today (`questions`, `asked_at`, `asked`).
- `answers`: a list of `{id, at, campaigns, text, same}` (§3), and `answers_more`, the number of
  answers left out by the cap.

`escalations.apply_escalate` copies `followed`, `answers` and `answers_more` into the record, as it
does `intro` today. `parks[cid].asked` stays as it is, for records of the old form.

### 2. The text

For a record with `followed`, `_text` renders, in this order, and also stores the first line in
`intro`:

```
No recorded answer from steward:<P> since <time> for these parks (<presence>). Parked for one cause (<cause>):
- <cid>: <reason>: <detail>
Unanswered:
- <msg_id>, <time>, <cids>: <question text>
- no question was mailed about <cid>; the conductor recorded at <time> that it waits for the steward: <text>
The steward did answer, about the same cause:
- <msg_id>, <time>, <cids>: <answer text>
Other answers of the steward, not recorded as about these parks:
- <msg_id>, <time>, <cids>: <answer text>
(<n> more answers not shown)
```

- `<presence>` is `its mailbox was followed when this was filed` or
  `nobody was following its mailbox when this was filed`.
- `<time>` is the stored stamp with date, minutes and offset (`2026-12-26 23:06+01:00`). The first
  line's time is the oldest `at` among the unanswered entries of the listed campaigns. With no such
  entry, `since <time>` is left out.
- `Unanswered:` holds the entries of the listed campaigns only, oldest first. A question that
  several listed parks hold is one line naming those campaigns. The oldest mailed question is shown
  in full, every other text is cut at 300 characters. A listed park without `unanswered` but with
  `asked` (moved in from a record of the old form) shows that text with `time not recorded`.
- A section without lines is left out, and so is the last line when `answers_more` is 0.
- Each entry is one line: whitespace in a shown text is collapsed, except in the question shown in
  full.

A record without `followed`, and every `steward_asks` record, renders as today.

### 3. The steward's answers

An answer is what `_answers` counts: a message of the project's steward that replies to a conductor
question or has kind `answer`, without `needs_user: yes`. Only the newest 50 such messages in the
conductor's inbox are looked at, which bounds the ledger reads of a tick.

- `same: true`: the message's causes (`_about`) meet the keys of a listed park's cause class, or an
  `answered_by` link of a park in that class names it. Its age does not matter. This includes linked
  campaigns, also ones that have left their park.
- `same: false`: any other answer sent at or after the earliest park time of the listed campaigns.

At most 5 answers are kept: first the `same` ones, newest first, then the newest other ones, at most
3 of them. `answers_more` counts the rest of both kinds. Each `text` is cut at 300 characters.
`<cids>` are the campaigns the message names, else those of the question it replies to, else
`no campaign`.

An answer that covers a listed park and leaves no pending ask takes that park off the record, as
today (SPEC-0778 §3). The answers shown are therefore never an answer to a question still listed.

### 4. Keeping it current

- **File.** `_file` builds `unanswered`, `answers` and `followed`; the minutes count is removed.
- **Join.** `_join` sets the joined park's `unanswered` from the judged park and rebuilds the text.
- **Prune** (`_drop`) and **merge** (`_move`). `unanswered` lives in the park entry, so it leaves
  or moves with the campaign. The text is rebuilt from the listed campaigns.
- **Refresh.** At the end of the tick, after join and file, each open record with `followed` has the
  `unanswered` of each listed, still parked campaign with a pending ask replaced by the current one,
  and `answers` and `answers_more` recomputed for the listed parks. The record is written only when
  one of them changed, with `question` rebuilt. A failure is journaled
  (`steward_question_failed`) and does not stop the other records.

None of these files a record, sends a mail, appends an `escalation` event or calls the notifier.

## Alternatives considered

- **Recompute the minutes on every tick.** Lost: the record would be rewritten each minute, and the
  mail and notification already sent would still hold the old number.
- **Render the text when it is read.** Lost: the CLI, dashboard, mail and notification all read the
  stored `question`.
- **Show every answer of the steward.** Lost: the card grows with the inbox.
- **Convert open records of the old form.** Lost: they end when the human or the steward answers,
  and a conversion would need times they do not hold.

## Acceptance criteria

- [x] A newly filed `steward_silent` record's first line says there is no recorded answer from the
      steward since the time of the oldest pending ask, states the followed state at filing, and
      the text contains no `has not answered for`.
- [x] `Unanswered:` lists every pending question of the listed campaigns once, with message id, time
      and campaigns; a park with no mail shows the time the conductor recorded that it waits.
- [x] A second question about a listed park appears on the next tick.
- [x] After a join, a partial prune and a merge of two silent records, `Unanswered:` holds exactly
      the entries of the listed campaigns, and the first line's time is the oldest of them.
- [x] An answer about a park of the same cause given before a listed park parked, also through a
      link or an `answered_by` link and after its campaign left the park, is listed under the
      same-cause heading.
- [x] Another answer of the steward sent after the earliest listed park is listed under the other
      heading; one sent before it, a `needs_user: yes` reply and another steward's message are not.
- [x] At most 5 answers are shown, the same-cause ones first and at most 3 others, texts are cut at
      300 characters, and the number left out is stated.
- [x] An answer that arrives after filing and covers no listed park appears on the next tick; no
      record, `human` mail, `escalation` event or notifier call is added, and a further tick with
      nothing new leaves the record unchanged.
- [x] A record without `followed` keeps its text form through join and prune, and a
      `steward_asks` record's text is as before.
- [x] In the 2026-12-26 replay, the record filed for 0019 lists its `wait` under `Unanswered:` and
      the 23:31 answer under the same-cause heading.

## Test plan

- **Automated tests:** extend `tests/test_steward_questions.py` (its one module-level marker,
  `pytestmark = pytest.mark.fast`, stays; no new module), with its temporary data dir and injected
  clock:
  - the first line and the `Unanswered:` lines: one question for two campaigns, a decision with no
    mail, followed and not followed;
  - a second question; join, partial prune and merge of two silent records, with the entries and the
    first line's time;
  - answers: same cause before the park, through a `same_cause_as` link with the named campaign
    departed, through `answered_by`; an unrelated one after and one before the earliest park; a
    `needs_user: yes` reply; another steward;
  - the caps, the cut and the left-out count;
  - an answer after filing: record, mail, event and notifier counts, and an unchanged record on the
    next tick;
  - a record with `followed` removed, through join and prune; a silent record merged into a
    `steward_asks` record;
  - the replay test of SPEC-0783, extended with the two lines for 0019.
  Existing tests that assert `The conductor asked:` on a new `steward_silent` record are updated to
  the `Unanswered:` lines. The stored-text case removes `followed`. A check that a dropped campaign
  appears nowhere in the text is narrowed to the park lines and `Unanswered:`, because an answer may
  name it.
- `uv run pytest -q tests/test_steward_questions.py` passes.
- `python3 tools/test_tiers.py --check` exits 0; `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** none needed; every behavior is observable in the tests.
- **Regression guard:** the tests of `tests/test_steward_questions.py` not named above pass
  unchanged.

### Test record (2026-12-27)

`uv run pytest -q tests/test_steward_questions.py`: 156 passed. `python3 tools/test_tiers.py
--check` and `python3 tools/spec_lint.py` exit 0. The affected-test selection was left to the
queue's gates. All tests are in `tests/test_steward_questions.py`:

- AC1: `::test_the_record_says_what_is_unanswered_and_since_when`
- AC2: `::test_the_record_says_what_is_unanswered_and_since_when`,
  `::test_only_the_oldest_pending_decision_is_kept_without_a_mail`
- AC3: `::test_a_second_question_appears_on_the_next_tick`
- AC4: `::test_join_merge_and_prune_keep_the_unanswered_of_the_listed_campaigns`
- AC5: `::test_an_answer_of_the_same_cause_before_the_park_is_shown`,
  `::test_an_answer_reaches_through_a_link_to_a_departed_campaign`,
  `::test_an_answer_an_answered_by_link_names_is_of_the_same_cause`
- AC6: `::test_other_answers_count_from_the_earliest_listed_park`,
  `::test_the_earliest_of_two_listed_parks_bounds_the_other_answers`
- AC7: `::test_the_answers_are_capped`, `::test_only_the_newest_answers_are_looked_at`
- AC8: `::test_a_later_answer_appears_without_a_second_notification`,
  `::test_a_change_of_the_pending_ask_alone_is_written`,
  `::test_only_the_newest_answers_are_looked_at`
- AC9: `::test_a_record_of_the_old_form_keeps_its_text`,
  `::test_a_linked_silent_record_merges_into_the_asks_record`,
  `::test_yes_reply_files_steward_asks_record`
- AC10: `::test_replay_of_the_2026_12_26_parks`

### As shipped

As designed, with these details the Design does not settle:

- Under `Unanswered:`, a mailed question sorts before a decision recorded in the same second.
- A reply whose campaign stamp was inferred (`campaign_from`) shows the campaigns of the question
  it replies to.
- An answer's `text` is stored with its whitespace collapsed.
- Every `answered_by` link of a park counts, not only its newest one (`_graph` returns `said`).

## Rollout / migration

No data moves. Records filed before this spec keep their text form. Records filed after it have the
new keys.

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
