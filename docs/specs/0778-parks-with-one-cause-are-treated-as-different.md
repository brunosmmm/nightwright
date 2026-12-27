---
id: SPEC-0778
title: Parks with one cause are grouped and answered as one, and the question says what is unanswered
short_title: "One cause for linked parks"
status: proposed
owner: user
created: 2026-12-27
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
get different keys.

On 2026-12-26 BOARDWRIGHT-0007, 0008 and 0018 parked on one fault (keys `auto-5ee022a27a42`,
`auto-c2d25a14e5aa`, `auto-3984a64b8bc6`; 0019 later got `auto-5b2ffef61344`). The conductor wrote
"same cause as 0007 and 0008" in its decision rationale and "one answer covers all three" to the
steward (`steward:boardwright:12`). Nothing reads either. The steward answered for 0007 and 0008
at 23:31 (`conductor:595`, `conductor:596`), and ESC-0096 still told the human that the steward had
"not answered for 86 min" about 0018.

The matching also has an open defect (finding `a30807d9bb1b`, IDEA-1758): `_park_cause` takes the
last `park` event at or before a message without checking that the campaign was still parked then,
so a message about something else can cover the cause of an old park. SPEC-0736 does not cover any
of this.

## Goals / Non-goals

**Goals**
- The conductor can record, on a decision, that a park has the same cause as another, or that a
  given steward answer covers it, and the queue uses that for grouping and for counting answers.
- Without a link, parks that fail the same gate on the same tests get one key.
- The text the human reads says what is unanswered and since when, and shows the steward's answers
  for linked parks.
- A message covers only the parks it is about.

**Non-goals**
- Reading links out of free text (rationales or mail bodies).
- Resuming, abandoning or waiving anything.
- Changing what `--needs-user` replies do
  ([SPEC-0769](./0769-a-steward-s-reply-that-waits-on-the-user-reaches.md)).

## Decision

`nw queue decision` gains `--same-cause-as` and `--answered-by`. Both are stored on the decision
and bound to specific parks, not to campaigns. Two parks have one cause when they are linked or
have equal keys; the key is the question's `--cause`, else the failing gate and tests, else the
text hash. An answer covers the parks of its cause that began before it, and counts for a campaign
only while that campaign was in the park the message is about. The escalation text lists the
unanswered questions with their send times, and the answers the steward did give.

## Design

### 1. Recording a link

`nw queue decision <CAMPAIGN> "…"` (`agentic/cli_conductor.py`, `decisions.record`) gains:

- `--same-cause-as <CAMPAIGN>`, repeatable: this park has the cause of that campaign's newest park.
- `--answered-by <MSG_ID>`: that steward message answers this park.

Both work with every `--kind` and need an explicit CAMPAIGN (never an inferred one) that is
PARKED. The command refuses, writing nothing, when:

- a `--same-cause-as` target is unknown, is the campaign itself, is of another project, or has no
  `park` ledger entry;
- the `--answered-by` message is not in the conductor's inbox, is not from the campaign's
  `steward:<P>`, is neither of kind `answer` nor a reply (`re`), or has `needs_user: yes`.

The `decisions.jsonl` record and the ledger note's `decision` object gain the optional keys
`park` (the `seq` of this campaign's newest `park` entry), `links` (`[{campaign, park}]`) and
`answered_by`. A link holds for those parks only: after either campaign parks again, the new park
is not linked. The command's output line names the links.

### 2. The cause of a park

In `agentic/steward_questions.py` a park is `(campaign, park seq)`. Its **key** is the first of:

1. the `cause_key` of a conductor question about that park (as today);
2. a **gate key**, `gate-<12 hex>`: a hash of the park reason and the sorted
   `(gate name, failing test id)` pairs of the red run. The run is the newest `gate` ledger event
   before the park event and after the previous one. It gives a key only if it has `ok: false` and
   every required result that is not ok has a non-empty `summary.failing`. A timeout, or a gate
   that names no tests, gives none: a gate name alone is too loose;
3. the text hash `cause_of(reason, detail)` (as today).

Two parks have **one cause** when a chain of links (read from the decision log, either direction,
including through a park that has ended) or equal keys connects them. Only the parks that are
current, named by a message under consideration, or reached by a link from one of these take part.
The `cause_key` a record stores is the key of the earliest park of its group. `parks`, `tick` and
`_asks` share this one resolver.

### 3. What an answer covers

A campaign named by a message counts only if it was parked at the named time: there is a `park`
entry at or before it, and no transition out of PARKED between the two. This applies to:

- for a reply to a conductor question: the question's campaigns, at the question's time;
- the message's own campaigns, at the message's time. When the reply has such a question, own
  campaigns stamped by inference (`campaign_from`) are ignored.

A message covers a park when a park it names has the same cause and the message is not older than
the park. As today, a reply to a question also marks that question replied to, and `needs_user: yes`
covers nothing.

`--answered-by` covers only the park it is recorded on, whatever the message's age. It is the way
to say that an answer given before a park still holds for it. The decision's time counts as the
answer's time, so a later question or `ask_steward` starts a new clock, as today.

A `same_cause` link alone never makes an older answer cover a newer park.

### 4. Open records

- **Join.** A group joins an open record that lists one of its parks or has one of its keys.
- **Merge.** When links put the campaigns of an open `steward_silent` record into the group of
  another open record, the tick moves them to the older one (a `steward_asks` record is always the
  one kept) and withdraws the emptied record with reason `same cause as <ESC id>`. A
  `steward_asks` record is never merged away. No second notification.
- **Answered.** A `steward_silent` record loses the campaigns whose park is covered (§3), and is
  withdrawn when none is left. A campaign that parked after the answer stays listed. This replaces
  SPEC-0718's rule that any answer withdraws the whole record.
- A `steward_asks` record still ends only on a `--needs-user no` reply; `--answered-by` naming
  such a reply drops that campaign from it.

### 5. What the human reads

A `steward_silent` record no longer says "has not answered for N min". Its text is:

- an intro: `steward:<P> has no recorded answer for these parks (<followed or not> when filed)`
  and the cause key;
- one line per park, as today;
- `Unanswered:` one line per unanswered question, with its id, send time (date, time, offset),
  campaigns and text (the first in full, later ones cut at 300 characters). A park with no mail
  gets `no question was mailed; the conductor recorded at <time> that <campaign> waits for the
  steward`;
- `The steward did answer:` one line per answer that does not cover the listed parks, with id,
  time, campaigns and the first 300 characters. First every answer about a park of the same cause,
  whatever its age (`same cause, given before <campaigns> parked`), then up to 3 newest other
  answers of this steward since the earliest listed park (`not recorded as about these parks`).
  The section is left out when there is none.

The record keeps the answer lines in an optional key `answers`; `_text` renders it and the tick
rewrites it when it changes, without a notification. Join adds the unanswered lines of new parks.
Records filed before this spec render as they did.

### 6. Skills

`skills/nw-conduct/SKILL.md`: whenever a park has the cause of another, record it with
`--same-cause-as`, not only in prose; when one steward answer covers further parks, record
`--answered-by` on each of them.

## Alternatives considered

- **Match the park details by similarity, or have a model do it.** Lost: it can silence an
  unrelated question, and nobody can say why two parks matched.
- **Parse campaign ids from the rationale.** Lost: "unlike 0007" would link them.
- **Key on park reason and gate name.** Lost: every red `test` gate of a project would be one
  cause.
- **Rely on `--cause` alone.** Lost: it is set only on a mailed question, and the conductor often
  learns that two parks share a cause after it has asked.
- **Let a link carry older answers forward.** Lost: an answer such as "fixed on main" may not hold
  for a later park. `--answered-by` says so explicitly.

## Acceptance criteria

- [ ] `nw queue decision` with `--same-cause-as` or `--answered-by` stores `park` with `links` or
      `answered_by` in `decisions.jsonl` and in the ledger note.
- [ ] Each refusal case of §1 exits non-zero and writes neither a note nor a decision.
- [ ] With three asked parks of differently worded details, linked with `--same-cause-as`, the tick
      files one record; with an answer about one of them after all three parked, it files none.
- [ ] A link made after two records were filed leaves one open record listing all campaigns, with
      no second notification.
- [ ] A link does not apply after either campaign parks again.
- [ ] Two parks with the same reason, red gate and failing tests share a key although their
      details differ; a different test, a different reason, a timeout or a result without test
      names does not.
- [ ] A question's `--cause` still wins over the gate key.
- [ ] A message naming a campaign that had left its park covers no cause through that campaign,
      and withdraws or prunes no record (finding `a30807d9bb1b`).
- [ ] A link alone leaves a park newer than the answer pending; `--answered-by` covers that park
      and no other, and removes it from an open record.
- [ ] `--answered-by` removes a campaign from a `steward_asks` record only when the message has
      `needs_user: no`.
- [ ] A late answer drops the campaigns parked before it from a record and keeps one parked after
      it.
- [ ] The record text lists each unanswered question with its id and send time, or the decision
      time where nothing was mailed, and contains no "has not answered for".
- [ ] The text shows the steward's non-covering answers as §5 says, and gains one that arrives
      after filing without a new notification.
- [ ] `skills/nw-conduct/SKILL.md` says what §6 says.

## Test plan

- **Automated tests:** extend `tests/test_steward_questions.py` (its one module-level marker,
  `pytestmark = pytest.mark.fast`, stays; no new module), with its temporary data dir and injected
  clock:
  - the two flags through the CLI: stored fields, output line and each refusal;
  - a replay of the incident: parks 0007, 0008 and 0018 with three wordings, the links, the two
    answers: no record. A fourth park after the answers is filed, its text shows
    `conductor:`-answer lines, and `--answered-by` removes it;
  - gate keys from synthetic `gate` ledger events, one case per line of the criterion;
  - the finding: park, resume, then a message naming that campaign, while another campaign of the
    old key is parked;
  - link after filing (merge), re-park (link gone), `steward_asks` handling, partial prune, and
    the record text;
  - the skill carries both flags.
  SPEC-0718 and SPEC-0769 tests that assert "an answer withdraws the whole record" or the old
  intro text are updated to §4 and §5.
- `python3 tools/test_tiers.py --check` exits 0; `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** none needed; every behavior is observable in the tests.
- **Regression guard:** the existing tests of `tests/test_steward_questions.py` not named above
  pass unchanged.

## Rollout / migration

No data moves. Decisions recorded earlier carry no links. Open records keep their stored text and
`cause_key`; parks join them by membership even when their key is now a gate key. The conductor
uses the new flags after its session loads the updated skill.

## Split remainders

- Stable key for a failed gate that names no tests — a gate without parsed test results (as
  BOARDWRIGHT's `test` gate was on 2026-12-26) or a timeout still groups by the text hash unless
  the conductor links the parks. (needs: this)

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
