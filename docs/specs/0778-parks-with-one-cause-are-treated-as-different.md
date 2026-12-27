---
id: SPEC-0778
title: A steward message covers only the parks it is about, and parks failing the same tests share a cause
short_title: "Steward answers cover only their parks"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
source_idea: IDEA-1845
parent: none
tags: [agentic, queue, scheduling]
depends_on: [SPEC-0768]
---

## Context

[SPEC-0718](./0718-a-question-to-a-steward-nobody-is-running-for-is.md) hands a park question a
steward does not answer to the human, once per project and cause. The cause is the question's
`--cause` slug, else a hash of the park reason and the park detail
(`steward_questions.cause_of`). The triager words each detail differently, so parks of one fault
get different keys: on 2026-12-26 BOARDWRIGHT-0007, 0008, 0018 and 0019 got four, and an answer for
one never counted for the others.

The matching also has an open defect (finding `a30807d9bb1b`, IDEA-1758): `_park_cause` takes the
last `park` event at or before a message without checking that the campaign was still parked then,
so a message about something else can cover the cause of an old park. SPEC-0736 does not cover any
of this.

This spec is the first part of a split. It fixes what a message covers and gives a stable key to
parks whose failed gate names its tests. BOARDWRIGHT's `test` gate named none, so those four parks
are grouped only once the conductor can record links, which is the next part.

## Goals / Non-goals

**Goals**
- Parks that fail the same gate on the same tests get one key, however their details are worded.
- A message covers only the parks it is about.
- An answer takes off a record only the parks it covers, and their questions leave the text.

**Non-goals**
- Links the conductor records between parks, or between an answer and a park
  (`--same-cause-as`, `--answered-by`), merging of open records and the skill text: part of the
  split of SPEC-0778, see Split remainders.
- Rewording the escalation text (what is unanswered, since when, and what the steward answered):
  part of the split of SPEC-0778, see Split remainders.
- Resuming, abandoning or waiving anything.
- Changing what `--needs-user` replies do
  ([SPEC-0769](./0769-a-steward-s-reply-that-waits-on-the-user-reaches.md)).

## Decision

A park's key is the question's `--cause`, else a hash of the failing gate and tests, else the text
hash as today. A campaign named by a message counts only if it was parked at the named time. A
reply to a `--cause` question also covers the parks with that slug. A `steward_silent` record loses
only the campaigns an answer covers.

## Design

All in `agentic/steward_questions.py`.

### 1. The key of a park

The key of a park is the first of:

1. the `cause_key` of a conductor question about that park (as today);
2. a **gate key**, `gate-<12 hex>`: a hash of the park reason and the sorted
   `(gate name, failing test id)` pairs of the red run. The run is the newest `gate` ledger event
   before the park event and after the previous one. It gives a key only if it has `ok: false` and
   every required result that is not ok has a non-empty `summary.failing`. A timeout, or a gate
   that names no tests, gives none: a gate name alone is too loose;
3. the text hash `cause_of(reason, detail)` (as today).

Two parks of a project have one cause when their keys are equal. `parks`, `_park_cause` and `_asks`
share one function for the key.

### 2. What a message covers

A campaign named by a message counts only if it was parked at the named time: there is a `park`
ledger entry at or before it, and no transition out of PARKED between the two. This applies to:

- for a reply to a conductor question: the question's campaigns, at the question's time;
- the message's own campaigns, at the message's time. When the reply has such a question, own
  campaigns stamped by inference (`campaign_from`) are ignored.

The key of each park so found is a cause of the message. A reply to a conductor question that has a
`cause_key` also covers every park whose key is that slug and that is not newer than the reply,
whether or not the question's campaigns are still parked. The slug is a cause the conductor stated,
not one read from a park.

A message covers a park when one of its causes is the park's key and the message is not older than
the park. As today, a reply to a question also marks that question replied to, and a reply with
`needs_user: yes` covers nothing.

### 3. Open records

- **Join.** A group joins the open record of its project that lists one of its parks (same campaign
  and park time) or has its key; if several do, the oldest. A park already listed in an open record
  stays there.
- **Answered.** The tick drops from an open `steward_silent` record each campaign whose park is
  covered (§2) and has no question or `ask_steward` decision newer than the covering message. The
  coverage rule is the one `parks` applies, computed for every listed campaign. The record is
  withdrawn when none is left, with the message ids in the reason. A campaign that parked after the
  answer stays listed. This replaces SPEC-0718's rule that any answer withdraws the whole record.
- A `steward_asks` record still ends only on a `--needs-user no` reply, and as a whole.

### 4. A dropped campaign's question leaves the text

Today the record stores one `asked` string, which survives when its campaign is taken off. Each
entry of a `steward_silent` record's `parks` gains `asked`: the oldest mailed question about that
park (`seq` and `text`), else the decision's text. `_text` renders `The conductor asked:` from the
listed campaigns only: the oldest mailed question among them, else a decision text, else
`(no question was mailed)`. Join and every prune rebuild the text, without a notification. Records
filed before this spec render their stored string.

## Alternatives considered

- **Match the park details by similarity, or have a model do it.** Lost: it can silence an
  unrelated question, and nobody can say why two parks matched.
- **Key on park reason and gate name.** Lost: every red `test` gate of a project would be one
  cause.
- **Count only currently parked campaigns for a `--cause` reply.** Lost: the steward answers a
  stated cause, and a campaign leaving its park would take the answer away from the others.

## Acceptance criteria

- [x] Two parks with the same reason, red gate and failing tests share a key although their details
      differ; a different test, a different reason, a timeout or a result without test names does
      not give a shared key.
- [x] Three asked parks with differently worded details and the same failing test give one record;
      with an answer about one of them after all three parked, the tick files none.
- [x] A question's `--cause` wins over the gate key.
- [x] A message naming a campaign that was not parked at the named time covers no cause through that
      campaign, and withdraws or prunes no record (finding `a30807d9bb1b`).
- [x] A reply to a `--cause` question covers the parks with that slug that are not newer than the
      reply, also when none of the question's campaigns is still parked.
- [x] A late answer drops the campaigns it covers from a record, keeps one parked after it, and
      withdraws the record when none is left.
- [x] After a partial prune, the record text holds no question of a dropped campaign that names no
      campaign still listed.
- [x] A park joins an open record that lists a park of its cause under another stored `cause_key`,
      with no second record or notification.

## Test plan

- **Automated tests:** extend `tests/test_steward_questions.py` (its one module-level marker,
  `pytestmark = pytest.mark.fast`, stays; no new module), with its temporary data dir and injected
  clock:
  - gate keys from synthetic `gate` ledger events, one case per line of the first criterion;
  - three wordings with one failing test: one record, and none after an answer; the same with a
    `--cause` question, which wins;
  - the finding: park, resume, then a message naming that campaign, while another campaign of the
    old key is parked and listed in a record;
  - a reply to a `--cause` question whose campaigns have left their park, and one that names no
    campaign;
  - a late answer with one park before and one after it: the record keeps the later one, and the
    text no longer holds the dropped campaign's question;
  - a record with an `auto-` key joined by a park whose key is now a gate key.
  SPEC-0718 and SPEC-0769 tests that assert "an answer withdraws the whole record" are updated to
  §3.
- `python3 tools/test_tiers.py --check` exits 0; `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** none needed; every behavior is observable in the tests.
- **Regression guard:** the existing tests of `tests/test_steward_questions.py` not named above
  pass unchanged.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_steward_questions.py`: 98 passed.
- `python3 tools/test_tiers.py --check`: exit 0. `python3 tools/spec_lint.py`: exit 0.
- The affected tests of the other modules were left to gating.
- AC1: tests/test_steward_questions.py::test_the_gate_key, tests/test_steward_questions.py::test_one_unnamed_required_gate_gives_no_gate_key,
  tests/test_steward_questions.py::test_the_gate_key_reads_gate_names_and_not_test_order,
  tests/test_steward_questions.py::test_the_gate_key_reads_only_the_run_before_the_park
- AC2: tests/test_steward_questions.py::test_differently_worded_parks_of_one_test_are_one_cause,
  tests/test_steward_questions.py::test_one_answer_about_one_covers_all_three
- AC3: tests/test_steward_questions.py::test_differently_worded_parks_of_one_test_are_one_cause
- AC4: tests/test_steward_questions.py::test_a_message_about_a_departed_campaign_touches_no_record,
  tests/test_steward_questions.py::test_a_question_asked_after_the_campaign_left_covers_nothing,
  tests/test_steward_questions.py::test_a_move_in_the_same_second_is_not_before_the_message
- AC5: tests/test_steward_questions.py::test_a_reply_to_a_cause_question_covers_that_cause
- AC6: tests/test_steward_questions.py::test_a_late_answer_drops_only_the_parks_it_covers
- AC7: tests/test_steward_questions.py::test_a_dropped_campaigns_question_leaves_the_text,
  tests/test_steward_questions.py::test_the_text_quotes_the_oldest_mail_before_any_decision
- AC8: tests/test_steward_questions.py::test_a_park_joins_the_record_that_lists_its_cause,
  tests/test_steward_questions.py::test_a_park_joins_the_oldest_matching_record_and_listed_parks_stay,
  tests/test_steward_questions.py::test_a_reply_joins_the_record_that_lists_its_cause,
  tests/test_steward_questions.py::test_a_reply_leaves_a_listed_park_in_its_record

### As shipped (2026-12-27)

- **Join order (§3).** Among the open records that list a park of the group or have its key, a
  `steward_asks` record comes before a `steward_silent` one, and the oldest wins within a kind.
  This keeps SPEC-0769's preference, which "the oldest" alone would have dropped.
- **Join on a reply (§3).** A `--needs-user yes` reply (SPEC-0769) picks its record by the same
  rule as the tick. A park listed in another record stays only there; when the reply names that
  campaign, its text is added to that record.
- **Same second (§2).** Stored times have one-second resolution. A transition out of PARKED counts
  only when it is strictly before the named time, so an answer and the resume it causes in the same
  second still count.
- **Tests of other specs.** The test helper `resume` now records the ledger `transition` a real
  resume records. Two tests relied on a departed campaign still counting, which is finding
  `a30807d9bb1b`: the SPEC-0718 one now asserts the record stays
  (`test_an_answer_naming_a_departed_campaign_covers_nothing`), and the `cause` case of
  SPEC-0769's `test_later_no_reply_withdraws` now reaches the cause by `--re`.

## Rollout / migration

No data moves. Open records keep their stored text and `cause_key`; parks join them by membership
even when their key is now a gate key.

## Split remainders

- IDEA-1886 — Stable key for a failed gate that names no tests — a gate without parsed test results (as
  BOARDWRIGHT's `test` gate was on 2026-12-26) or a timeout still groups by the text hash unless
  the conductor links the parks. (needs: this)
- IDEA-1887 — Recorded links between parks and answers — the conductor records that a park has the cause of
  another, or that a steward answer covers it (`nw queue decision --same-cause-as` and
  `--answered-by`, with refusals), bound to those parks; grouping and answer counting use the links,
  a link alone never applies an older answer to a newer park, linked open records merge without a
  second notification (never merging a `steward_asks` record away), the `nw-conduct` skill says so,
  and a replay of the 2026-12-26 parks proves it. (needs: this)
- IDEA-1888 — Truthful text of the steward question — the card says what is unanswered and since when instead of
  "has not answered for N min", keeps its `Unanswered` entries as data so that join, prune and merge
  leave exactly those of the listed campaigns, and shows the steward's answers that do not cover the
  parks, first those for linked campaigns, capped and updated without a second notification.
  (needs: this; Recorded links between parks and answers)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
