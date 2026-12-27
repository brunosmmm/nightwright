---
id: SPEC-0718
title: A park question a steward does not answer goes to the human
short_title: "Unanswered steward questions"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-27
kind: feature
source_idea: IDEA-1748
parent: SPEC-0651
tags: [agentic, queue, scheduling]
---

## Context

On 2026-12-26 BOARDWRIGHT-0007, 0008 and 0018 parked (23:06, 23:07, 23:23) because the machine's
`pcb` tool had updated itself. The conductor asked `steward:boardwright` at once and held the parks,
as its rules say. No session followed that mailbox. Nobody read the question,
`nw escalations list` was empty, the dashboard asked nobody, and 12 more items waited behind the
three.

The cause is that a question to a steward counts as handled once it is sent. `mailbox.send`
(`src/nightwright/agentic/mailbox.py`) appends to the inbox whether or not a reader exists.
`events.reader_holder` can tell whether one does, but no sender asks. The conductor skill names a
steward timeout (`agentic.steward_answer_timeout_s`, 1800 s) that no code reads.
[SPEC-0704](./0704-everything-assigned-to-the-human-appears-under-needs-you.md) covers questions
already held for the human, not questions to an absent steward.

## Goals / Non-goals

**Goals**
- A sender learns at once that nobody follows the steward's mailbox.
- A park question that stays unanswered reaches the human under "Needs you", once per cause.
- Every parked item says whom it waits for and whether that reader is there.

**Non-goals**
- Deciding the question. Nothing is resumed, abandoned or waived; only who is asked changes.
- Starting a new steward session when none is running.
- Stewards on another host (`steward:<P>@<host>`).
- Questions that are not about a parked campaign: they get the warning and the wake, never the
  hand-over to the human.

## Decision

`nw mailbox send` reports whether the steward's mailbox is followed and, when it is not, wakes a
running steward session if it safely can. The runner tick watches park questions. One that has no
answer in 10 minutes (5 when work waits behind it) becomes one open escalation per project and
cause, listing every affected campaign. The campaigns stay parked as they are. The steward's later
answer withdraws the escalation. The CLI and the dashboard show whom each park waits for.

## Design

### 1. Asking: presence and wake

A steward is **followed** when `events.reader_holder(cfg, "mailbox:steward:<P>")` is not None.

`nw mailbox send` to a local `steward:<P>` with kind `question` or `request`, when not followed,
prints `nobody is following steward:<P>` and the wake result after the usual line. With `--json`
the output gains `reader: {followed, woken, why}`. The message is stored and the exit status is 0.

**Registration.** The wake needs the session's `claude_pid`, which no steward path records today:
`mailbox.follow` calls only `record_herdr_pane`, and `nw launch` and `conductor-session add` register
with an empty env. So `mailbox.follow` for a `steward:<P>` address also registers the session, with
`conductor_cost.record_session(cfg, addr)` and the real environment, so the row carries
`CLAUDE_CODE_SESSION_ID` and `CLAUDE_PID`. When a row for that session already exists (written by
`nw launch` with no pid), its `claude_pid` is filled in, or replaced after a resume (`refresh=True`,
`extra={"claude_pid": …}`). Without a numeric `CLAUDE_PID` no `extra` is passed, so a known pid is
not erased. A failed registration never stops the follower.

**Wake** (new `agentic/steward_wake.py`). The session to wake is the one named by
`session_id` in `conductor_cost.herdr_panes(cfg)["steward:<P>"]`, the placement its last follower
left; that follower having stopped is expected. It is woken only when its row in
`conductor_cost.sessions(cfg, "steward:<P>")` has a live `claude_pid` and `herdr pane process-info`
shows that pid in the pane. Then `herdr.pane_run_args` types one line:
`nw: <msg_id> is waiting for steward:<P>. Arm the mailbox follower (/nw-steward) and answer it.`
The message text is never typed. Any other case (no placement, no registered live session, a pid not
in the pane, no herdr, a failed call) types nothing and returns `woken: false` with the reason. A
session that has never followed the mailbox, or only happens to have its directory in the project,
is left alone. `agentic.steward_wake: false` turns typing off.

### 2. The question carries what the human will need

`nw mailbox send` gains, for a `question` to a steward:

- `--campaign` repeatable. The first stays `campaign`; with two or more the record also stores
  `campaigns`. `--action` still takes exactly one.
- `--cause KEY`: a short slug for what went wrong (`pcb-tool-updated`).
- `--option TEXT` (repeatable) and `--recommend N`, checked as `escalations._check_recommend` does.

All new record keys (`campaigns`, `cause_key`, `options`, `recommendation`) are optional. Using any
of the last three flags with another kind or recipient is a usage error.

### 3. Which parks wait for a steward

New `agentic/steward_questions.py`. A PARKED campaign has a **pending ask** when, since it parked:

- a `question` from `conductor` to `steward:<P>` names it (`campaign` or `campaigns`), or
- its conductor decision is `ask_steward`, or `wait` with `waits_on: steward`
  ([SPEC-0704](./0704-everything-assigned-to-the-human-appears-under-needs-you.md)).

The ask time is the earliest such record. It is **answered** by a later message from that steward
whose `re` is the question, or whose kind is `answer` and names a campaign of the same cause. A
steward who answers "leave it, I am on it" has answered.

Excluded: parks already owned by the human (`park_view.owner`), parks with `park.auto`, and
campaigns with an open or answered escalation newer than the park.

**Cause key:** the question's `cause_key`; otherwise a hash of the park reason and the park detail
with campaign, spec and idea ids, timestamps, hex strings and numbers removed. Grouping is by
project and cause key.

### 4. Handing the question to the human

`agentic.events` gains `steward_answer_s` (600) and `steward_answer_waiting_s` (300), read through
`events.settings`. `steward_answer_s: 0` turns the hand-over off. A group's deadline is its oldest
pending ask plus `steward_answer_s`, or plus the smaller of the two values when a queued campaign
waits (directly or through a chain) on any campaign of the group.

Once per tick, outside any item lock, the runner runs `steward_questions.tick(cfg)`:

1. **File.** Past the deadline, create an escalation through `plan_escalate` / `apply_escalate`
   with no campaign, `project=<P>`, `frm="conductor"`, `kind="steward_silent"`, `topic="scope"`
   (human-only, so it never times out or auto-applies) and `another=True`. It gains the optional
   keys `campaigns` and `cause_key`. The question text names the steward, how long it was silent,
   whether it is followed, each campaign with its park reason and detail, and the conductor's
   question. Options and recommendation come from the question mail. Without them the record lists
   "resume the listed campaigns", "abandon them" and "keep them parked for the steward", with no
   recommendation.
2. **Join.** A group whose project and cause key have an open record adds its campaigns to it,
   under the escalations lock, with no second notification.
3. **Prune and withdraw.** A campaign that left the park is removed from the list. The record is
   withdrawn when the list is empty, or when the steward answers (reason: the message id). A steward
   answer withdraws the whole record, since it covers the cause.

A failure is journaled (`steward_question_failed`) and retried on the next tick. The tick writes no
campaign `note` events, because `park_view` would read one as the conductor's decision, and it never
changes campaign state.

The human's answer closes the record through the existing `apply_answer`. The
`escalation_answered` event carries `campaigns`, the steward gets an `info` mail that the human
answered, and the conductor applies the answer to each listed campaign still parked. A record the
human answered or withdrew is not filed again for the same park.

### 5. Showing whom a park waits for

One helper, `steward_questions.silent_record(cfg, cid, parked_at)`, looks up the record: an open
`steward_silent` record whose `campaigns` lists the campaign, else one answered at or after
`parked_at`. `answered_park` cannot do this, since it covers only `human_decision` parks with a
campaign-bound record.

`park_view` returns owner `human` while the record is open, and `conductor` with the `answered`
marker once it is answered, whatever the park reason.

The parked drilldown does not go through `park_view`, so `dashboard/parked.handover` and `waits_on`
use the same helper. While the record is open, `handover` returns owner `human`, `waits_on: you` and
the record as `question`. Once it is answered, it returns owner `conductor`, `waits_on: conductor`
and `answered: <ESC id>`, even when the last decision says the park waits for the steward. A human
hold still wins over both.

`queue_payload` and
`dashboard_payload` add to each parked row:

`waits_for: {who, followed, asks_human_at, escalation_id}`

`who` is `human`, `steward:<P>`, `conductor` or `queue`. `followed` is a boolean for a steward or
the conductor (its events follower) and null otherwise. `asks_human_at` is the deadline of §4, set
only while a steward ask is pending.

- `nw queue list` / `status` show it in the parked table, for example
  `steward:boardwright (nobody following) · asks you in 6 min`.
- The dashboard's parked row and drilldown show the same words.
- `dashboard/inbox.park_entries` leaves out every campaign in an open record's `campaigns`, so
  "Needs you" holds one card. The card, `nw escalations list` and `show` list all its campaigns.

### 6. Skills

`skills/nw-conduct/SKILL.md`: ask with `--cause`, all affected `--campaign`, and the options and
recommendation; replace the 1800 s rule with "the queue hands an unanswered park question to the
human; do not file a second one"; when `escalation_answered` carries `campaigns`, apply the answer
to each. `skills/nw-steward/SKILL.md`: answer with `--re`.

## Alternatives considered

- **Ask the human at once when nobody follows.** Lost: a woken or restarting steward often answers
  within minutes, and one deadline is easier to predict.
- **Re-park each campaign as `human_decision`.** Lost: it overwrites the original park reason, has
  to be restored when the steward answers, and gives one question per campaign.
- **Let the conductor run the timer.** Lost: it is a model following a rule, and the rule already
  named a timeout that nothing enforced.
- **Start a steward session.** Lost: it spends money and acts on a project nobody asked to staff.
- **Type into any session whose directory is in the project.** Lost: it can interrupt unrelated
  work or an implementer.

## Acceptance criteria

- [x] Sending a question to an unfollowed steward says so at once, in text and `--json`; a followed
      one prints nothing extra.
- [x] Running `nw mailbox follow` for a steward records the session's `claude_pid`, also on a row
      `nw launch` wrote without one.
- [x] After its follower stops, a live steward session in a matching herdr pane receives exactly one
      wake line; a dead session, a pane that does not match, no herdr, or `steward_wake: false`
      types nothing and reports why.
- [x] A park question unanswered for 600 s yields one open human-only escalation with the
      question's options and recommendation; with work waiting behind it, after 300 s.
- [x] An `ask_steward` or `wait --waits-on steward` decision without a mail starts the same clock.
- [x] Three parks with one cause give one record and one "Needs you" card listing all three; a
      fourth joins it without a new notification.
- [x] A steward answer before the deadline files nothing; after it, the record is withdrawn on the
      next tick and the parks are the conductor's again.
- [x] A human answer reaches the conductor with every campaign, mails the steward, and no second
      record is filed.
- [x] Filing, joining and withdrawing change no campaign's state or park reason, and no record of
      kind `steward_silent` is ever auto-applied.
- [x] `nw queue status` and the dashboard show, for each parked item, whom it waits for and whether
      that reader is followed.
- [x] The parked drilldown of a campaign listed in a `steward_silent` record says it waits for the
      human while the record is open and for the conductor once it is answered, matching
      "Needs you".
- [x] Both skills say what §6 says.

## Test plan

- **Automated tests:** new `tests/test_steward_questions.py`, with
  `pytestmark = pytest.mark.fast`, a temporary data dir, injected clock and a fake herdr client:
  - send to a followed and an unfollowed steward (the follower is held with `events.reader_lock`);
  - each wake case, asserting the exact calls made;
  - a session that only ran the mailbox follower, and one created by `nw launch`'s registration and
    then followed, are both woken after the follower stops; `mailbox.follow` writes the registry and
    placement from a patched environment, and the test seeds no `claude_pid`;
  - `dashboard/parked.handover` for an open and for an answered record, on a park that is not
    `human_decision` and whose last decision is `wait` with `waits_on: steward`: owner, `waits_on`,
    `question` and `answered`;
  - both deadlines, a chained dependency, `steward_answer_s: 0`, and each excluded park;
  - replay of the 2026-12-26 case: three parks, one cause, one record, a fourth joins;
  - grouping by derived cause key when `--cause` is absent, and different causes staying apart;
  - answer before and after filing, human answer, campaign leaving the park, a failed filing
    retried;
  - `queue_payload` and `dashboard_payload` rows, `park_entries` exclusion, and campaign state
    unchanged throughout.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** with the real `herdr` binary, start a steward session in a pane, let it
  arm its mailbox follower, confirm its registry row has a `claude_pid`, stop the follower, send a
  question, and confirm the line is submitted to that session and the session arms the follower. On a scratch queue with `steward_answer_s: 60`, leave a park question
  unanswered, check the card and `nw queue status`, then answer as the steward and check that the
  card goes.
- **Regression guard:** existing mailbox, escalation, park view and dashboard inbox tests pass at
  the queue's close gate.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_steward_questions.py`: 18 passed.
- `tests/test_agentic_mailbox.py`, `tests/test_dashboard_inbox.py`, `tests/test_dashboard_parked.py`:
  90 passed. `tests/test_herdr.py -k never_import`: passed. `node --test tests/js/parked.test.js
  tests/js/page_logic.test.js`: 92 passed. `python3 tools/test_tiers.py --check` and
  `python3 tools/spec_lint.py`: exit 0. The affected tests are left to the queue's gates.
- Manual, real `herdr` and a real Claude (Haiku) steward session in a temporary tab on a scratch
  data dir: the follower's registry row had the session's `claude_pid`; after the follower was
  killed, `nw mailbox send` reported `woken: true`, the line was submitted to the session, and the
  session armed the follower again. The tab was closed afterwards.
- Manual, scratch queue with `steward_answer_s: 60`: `nw queue status` showed
  `steward:Demo (nobody following) · asks you in 1 min`; after the deadline one tick filed
  `ESC-0001`, the parked row and drilldown both said `you`, and the campaign stayed PARKED with its
  reason; after a steward answer with `--re` the card went and both said
  `conductor (nobody following)`. The card was checked in the data the page renders and the
  rendering by the JS tests; the dashboard was not opened in a browser.
- Both `SKILL.md` diffs read against §6; `steward_answer_timeout_s` is gone from the skills.
- After the first gate run: the Test plan's mailbox, escalation, park view and inbox files, the
  other tests that render the queue list, `tests/test_completion.py` and the new tests: 1861 passed
  and 1 failed (a pinned JS test count), fixed; `tests/test_dashboard_parked.py` and
  `tests/test_dashboard_page_logic.py` then passed (61). The affected selection is left to the gates.
- After the second gate run (a failing open-records read of escalations also failed the parks
  section, SPEC-0403; fixed): `tests/test_dashboard_snapshot.py`, `test_steward_questions.py`,
  `test_dashboard_inbox.py`, `test_dashboard_parked.py` and `test_agentic_dashboard.py`: 152 passed.
- After the review: tests added for both skills' wording, followed readers, the drilldown's words,
  a human hold, a hand withdrawal, `show`/`list`, registration, later parks, departed campaigns and
  the idle check. Those five files with `test_agentic_mailbox.py`, `test_agentic_escalations.py`
  and `test_completion.py`: 416 passed. The real `herdr` client read `done` from a live Claude pane
  and nothing from a missing one; the wake was not typed into a session again after adding the check.

### As shipped

- A second question in the same park is tracked: after a steward answer, a new question or an
  `ask_steward` decision starts a new clock. A `wait --waits-on steward` alone does not, since it
  records waiting on the steward who just answered. That applies only to a park that had begun when
  the answer came: on a later park (the campaign parked again, or a new campaign of the cause) a
  `wait` starts the clock as usual. A question asked while a record is open counts for the
  withdrawal too.
- An answer keeps covering its cause after the campaign it was about leaves the park. The cause of
  that campaign at the time of the question or answer is read from its ledger `park` event, so
  nothing extra is stored.
- A record withdrawn by hand is not filed again for the same park; the tick's own withdrawals are
  marked `by: tick` and do not block a later filing.
- Besides `campaigns` and `cause_key`, the record stores `steward`, `asked_at`, `questions`,
  `parks`, `intro` and `asked`, so it is pruned and its text rebuilt from the record itself.
- Rows and the drilldown also carry `waits_for_text`, so the CLI and the page show the same words.
- `nw queue list` shows the words in their own `waits for` column. When the table does not fit, it
  is the first to fold into the title, so no other column is pushed out. The width snapshots under
  `tests/data/queue_visibility/` were regenerated for it.
- The wake needs the session's pid among the pane's foreground processes, and `herdr pane get` must
  report the agent `idle` or `done` (idle and not yet looked at). Otherwise, for `working`,
  `blocked`, `unknown` or an unreadable state, nothing is typed, so the Enter cannot answer a
  permission or question dialog. A dialog `herdr` does not recognise, or a half-typed line in an
  idle session, is not detected.
- `nw mailbox send` rejects an empty `--option`.
- Work "waits behind" a group when a queued campaign that is not ready names one of its campaigns,
  ideas or specs. That is the first link of any chain of campaigns; a chain through a spec that has
  no campaign is not followed.
- A parked campaign without a project is asked of the internal project's steward.
- The conductor skill's "No steward, or silent past the timeout" sentence now keeps direct
  escalation for questions that are not about a parked campaign.

## Rollout / migration

No data migration: all new keys are optional. Merging it restarts the runner and followers as any
code change does. Asks older than the deploy are picked up on the first tick, so a park already
waiting on a silent steward reaches the human then.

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
