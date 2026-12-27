---
id: SPEC-0783
title: The conductor records links between parks, and between a steward answer and a park
short_title: "Recorded links between parks and answers"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
source_idea: IDEA-1887
parent: none
tags: [agentic, queue, scheduling]
depends_on: [SPEC-0778]
---

## Context

[SPEC-0778](./0778-parks-with-one-cause-are-treated-as-different.md) gives two parks one cause when
a question's `--cause` or the failing test names match. A gate that names no tests gives only a hash
of the park's wording. On 2026-12-26 BOARDWRIGHT-0007, 0008, 0018 and 0019 parked for one host
fault under such a gate, so their keys differ. The conductor saw the common cause and wrote it in
decision rationales ("same pcb 0.4.122 vs pin 0.4.121 host fault as BOARDWRIGHT-0007", "covered by
conductor:595"), which no code reads. An answer about one park did not count for the others.

This spec lets the conductor record those two statements as data.

## Goals / Non-goals

**Goals**
- The conductor can record that a park has the cause of another park, or that a steward answer
  covers a park.
- Grouping and answer counting use these links.
- A link holds for the parks it was recorded for, and for no later park of the same campaign.
- Open records that a link connects become one, without a second notification.

**Non-goals**
- A stable key for a failed gate that names no tests (IDEA-1886): part of the split of SPEC-0778.
- The wording of the steward question (IDEA-1888): part of the split of SPEC-0778.
- Inferring links from rationale text, park details or a model.
- Removing or editing a recorded link. A link ends when its park ends.
- Resuming, abandoning or waiving anything.

## Decision

`nw queue decision` gets `--same-cause-as CAMPAIGN` and `--answered-by MSG_ID`. Each writes a link,
bound to the current park of each campaign involved, into the decision record. Parks joined by
links are one cause. `--answered-by` covers the one park it names, also with an answer older than
that park; `--same-cause-as` alone never applies an answer to a park newer than the answer. The tick
merges open records that a link connects.

## Design

### 1. The command

`nw queue decision CAMPAIGN --kind K --rule R [--same-cause-as OTHER] [--answered-by MSG_ID]
RATIONALE` (`agentic/cli_conductor.py`, `queue_decision`). Both flags may be given at once. The
command refuses, with a message naming the reason and with no note and no decision written, when:

| Flag | Refused when |
|---|---|
| either | no `CAMPAIGN` argument (a campaign is never inferred for a link) |
| either | `CAMPAIGN` is not PARKED, or its ledger has no `park` entry |
| `--same-cause-as` | `OTHER` is unknown, is `CAMPAIGN`, is not PARKED, has no `park` entry, or is of another project |
| `--answered-by` | `MSG_ID` is not in the conductor's inbox, or is not from `steward:<project of CAMPAIGN>` |
| `--answered-by` | the message neither has kind `answer` nor replies to a conductor question (what `_answers` counts) |
| `--answered-by` | the message has `needs_user: yes` (SPEC-0769: it waits on the user) |
| `--answered-by` | `--kind ask_steward` (one decision cannot both ask and record the answer) |

The decision record in `decisions.jsonl` (`decisions.record`) gains, only when a flag is given:

```json
"link": {"park": {"campaign": "…", "park_seq": 12, "parked_at": "…"},
         "same_cause_as": {"campaign": "…", "park_seq": 7, "parked_at": "…"},
         "answered_by": "conductor:595"}
```

`park_seq` is the ledger `seq` of the park entry in force when the link is recorded. The ledger
note's text names the link. The command's output line names it too. `decisions.py` gets a reader of
the link records, cached on the log file's size and modification time.

### 2. Cause classes

In `agentic/steward_questions.py`. The **base key** of a park is the SPEC-0778 §1 key. Within a
project, two parks are in one **cause class** when a `same_cause_as` link connects them or their base
keys are equal, transitively. Parks that have left PARKED stay in their class; their base key is read
from their ledger. A link is matched by `(campaign, park_seq)`, so a campaign that resumed and parked
again is not linked.

A class has:
- its **keys**: the base keys of all its parks;
- its **cause**: a question's `--cause` slug if a park of the class has one (the oldest such park's),
  else the base key of the oldest park. Oldest is by park time, then campaign id.

One function returns a park's cause and keys, and `parks`, `_park_cause` and `_asks` use it. A park
with no link has the cause and grouping of SPEC-0778.

Grouping, deadlines and new records use the class cause. A message covers a park when a cause of the
message is among the park's keys and the message is not older than the park (SPEC-0778 §2,
otherwise unchanged; a message about one park has that park's keys as causes). So a link alone
never applies an older answer to a newer park.

A link does not start a clock: a park with no pending ask joins no record.

### 3. A linked answer

A park with an `answered_by` link is covered by that message, whatever the message's age. The
covering time used by `_judge` is the later of the message time and the link record's time: questions
and `ask_steward` decisions up to it are answered, newer ones start a new clock. The coverage holds
for that park only, not for the rest of its class. It acts like any other coverage: the tick drops
the park from a `steward_silent` record and withdraws an empty one. It ends no `steward_asks` record,
which still ends only on a `--needs-user no` reply (SPEC-0769).

That reply also ends such a record when its causes meet the keys of a listed park through a link.
When the class of a listed park holds a link, every match by cause (the record's `cause_key` or the
keys of a listed park) ends the record only if no park it lists is newer than the reply. Matches by
`re` or by a named campaign, and records whose classes hold no link, are matched as today.

### 4. Open records

- **Join.** A group joins the open record of its project that lists a park of its class or has one
  of the class keys as `cause_key`. The order among several is SPEC-0778's: `steward_asks` first,
  then the oldest.
- **Merge.** Each tick, after pruning and before joining or filing, takes the open records of a
  project that list parks connected through at least one link. The target is the oldest
  `steward_asks` record among them, else the oldest `steward_silent` one. Every other
  `steward_silent` record moves its campaigns, park entries and question ids into the target, whose
  text is rebuilt, and is withdrawn with the reason `merged into ESC-N`. A `steward_asks` record is
  never merged away. The target keeps its options, recommendation, intro and `cause_key`.
- **No second notification.** The merge files no record. `escalations.withdraw` gets a keyword that
  skips the `human` info mail, and the merge passes it. The ledger notes and the
  `escalation_withdrawn` event stay.

The target is written before a source is withdrawn, so a tick that stops between the two finishes on
the next one.

### 5. The skill

`skills/nw-conduct/SKILL.md`, beside the paragraph on asking a steward, says: when a park has the
cause of another park that is still parked, record it with
`nw queue decision <id> --same-cause-as <other-id>`; when a steward answer covers a park that it does
not name, record it with `nw queue decision <id> --answered-by <msg_id>`; a link alone does not apply
an older answer to a newer park, which needs `--answered-by`.

## Alternatives considered

- **Read "same cause as X" from the rationale.** Lost: free text would silence a question, and there
  would be no refusal to correct a wrong id.
- **Link campaigns, not parks.** Lost: a later park of the same campaign for another fault would
  inherit the cause and the answer.
- **Refuse `--answered-by` for an answer older than the park.** Lost: a park that follows the answer
  is the case the flag exists for, and the statement is explicit.
- **A separate links file.** Lost: the decision log already records who said what and when.

## Acceptance criteria

- [x] Each refusal of the §1 table exits non-zero, names its reason, and leaves the decision log and
      the campaign ledger unchanged.
- [x] A successful `--same-cause-as` or `--answered-by` writes `link` with the `park_seq` of each
      park, and names the link in the ledger note and the output.
- [x] Two parks with different base keys and a link between them get one cause and one record; a
      `--cause` slug in the class is the cause.
- [x] A park with the same base key as a linked park stays in one class with it.
- [x] An answer about one park of a class covers the others that are not newer than it, also after
      the named campaign has left its park.
- [x] With only `--same-cause-as`, a park newer than the answer is not covered.
- [x] A campaign that resumes and parks again is not linked by the earlier link.
- [x] `--answered-by` covers the named park with an older answer, drops it from a `steward_silent`
      record and covers no other park of its class; a later question starts a new clock.
- [x] `--answered-by` withdraws no `steward_asks` record. A `--needs-user no` reply about a park
      linked to a listed one ends the record when no listed park is newer than the reply; a reply
      older than a park the record lists does not end the record through a link.
- [x] Two open `steward_silent` records connected by a link become one on the next tick: the oldest
      lists all campaigns, the other is withdrawn as `merged into ESC-N`, no record is filed and no
      mail goes to `human`.
- [x] A linked `steward_silent` record merges into a `steward_asks` record; two linked
      `steward_asks` records both stay.
- [x] A park linked to a park of an open record, with a different base key, joins that record on
      the next tick (a `steward_asks` record before a `steward_silent` one), and no new record or
      `human` mail is made; a `--needs-user yes` reply about two linked parks files one
      `steward_asks` record.
- [x] `skills/nw-conduct/SKILL.md` states the two flags and that a link alone does not apply an
      older answer to a newer park.
- [x] The replay of the 2026-12-26 parks (Test plan) gives the stated records.

## Test plan

- **Automated tests:** extend two modules; each keeps its one module-level marker,
  `pytestmark = pytest.mark.fast`, and no module is added.
  - `tests/test_agentic_decisions.py`: one case per refusal row, asserting log and ledger unchanged;
    the `link` shape for each flag and for both together; the note and output text.
  - `tests/test_steward_questions.py`, with its temporary data dir and injected clock:
    - cause classes: linked, linked with a `--cause` slug, linked plus equal base key, departed
      named campaign, re-park;
    - answers: newer and older than a linked park; `--answered-by` with an older answer, then a new
      question; its effect on `steward_asks` records; a `--needs-user no` reply about a linked
      park, and one older than a park the record lists, which joined it through a link and keeps
      the record open;
    - join: a linked park with a different base key joins an open record (`steward_asks` before
      `steward_silent`) with no new record or `human` mail; a `--needs-user yes` reply about two
      linked parks files one `steward_asks` record;
    - merge: silent into silent, silent into asks, asks beside asks; human mail and record counts;
      a second tick changes nothing;
    - the skill phrases, added to `test_the_skills_say_how_park_questions_work`.
  - **Replay** (`tests/test_steward_questions.py`), with the times of 2026-12-26 and park details
    worded differently under a gate that names no tests: 0007 (23:06) and 0008 (23:07) are asked,
    0018 (23:23) has an `ask_steward` decision; 0008 and 0018 are linked to 0007. The answer to the
    0007 question arrives at 23:31.
    1. Without the links the parks have different causes.
    2. With the links and no answer, a tick past the deadline files one record listing the three.
    3. With the links and the 23:31 answer, no record lists them.
    4. 0019 parks at 00:05 with a `wait` on the steward and is linked to 0007: past the deadline one
       record lists 0019 alone.
    5. `--answered-by` that answer on 0019 withdraws it.
- `uv run pytest -q tests/test_agentic_decisions.py tests/test_steward_questions.py
  tests/test_skills.py` passes.
- `python3 tools/test_tiers.py --check` exits 0; `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** none needed; every behavior is observable in the tests.
- **Regression guard:** the existing tests of the two extended modules pass unchanged.

### Test record (2026-12-27)

`uv run pytest -q tests/test_agentic_decisions.py tests/test_steward_questions.py
tests/test_skills.py` passed. `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`
exit 0. The affected tests and the close-gate suites are left to the queue's gates. No manual step.

Tests are in `tests/test_steward_questions.py` unless named:

- AC1: `tests/test_agentic_decisions.py::test_a_refused_link_writes_nothing`
- AC2: `tests/test_agentic_decisions.py::test_a_link_is_bound_to_each_current_park`
- AC3: `test_linked_parks_are_one_cause_and_one_record`,
  `test_a_cause_slug_in_the_class_is_the_cause`, `test_without_a_slug_the_oldest_parks_key_is_the_cause`
- AC4: `test_an_equal_base_key_joins_the_linked_class`
- AC5: `test_an_answer_covers_the_linked_parks_not_newer_than_it`
- AC6: `test_a_same_cause_link_alone_does_not_cover_a_newer_park`
- AC7: `test_a_later_park_of_the_campaign_is_not_linked`
- AC8: `test_answered_by_covers_only_the_named_park_with_an_older_answer`,
  `test_the_time_of_the_link_answers_what_was_asked_before_it`
- AC9: `test_answered_by_ends_no_steward_asks_record`,
  `test_a_no_reply_about_a_linked_park_ends_the_record`,
  `test_a_reply_older_than_a_listed_park_ends_nothing_through_a_link`
- AC10: `test_two_linked_silent_records_become_the_oldest`
- AC11: `test_a_linked_silent_record_merges_into_the_asks_record`,
  `test_two_linked_asks_records_both_stay`
- AC12: `test_a_linked_park_joins_the_open_silent_record`,
  `test_a_linked_park_joins_the_asks_record_before_the_silent_one`,
  `test_a_yes_reply_about_two_linked_parks_files_one_record`,
  `test_a_yes_reply_takes_the_pending_linked_park_and_joins_its_record`
- AC13: `test_the_skills_say_how_park_questions_work`
- AC14: `test_replay_of_the_2026_12_26_parks`, `test_replay_of_the_2026_12_26_parks_unanswered`

A link alone starting no clock: `test_a_link_alone_starts_no_clock`.

### As shipped

- A class and its cause are computed from the parks being judged and the parks a link record names;
  no other ledger is read. A park whose class holds no link has the cause and grouping of SPEC-0778.
- The merge takes open records whose listed parks are in one cause class that holds a link, also
  when the connection runs through a departed park or an equal base key.
- Both new options complete in the shell, as SPEC-0582 requires: `--same-cause-as` with campaign
  ids, `--answered-by` with the ids of steward messages (`completion.complete_steward_message_id`).
- The existing tests of the two extended modules keep every assertion; the skill test gained phrases.

## Rollout / migration

No data moves. Decision records without `link` read as before. Open records keep their stored text
and `cause_key`. Campaigns parked at rollout can be linked at once.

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
