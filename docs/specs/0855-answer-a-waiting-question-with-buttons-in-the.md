---
id: SPEC-0855
title: "Answer a waiting question with buttons in the ntfy notification"
short_title: Answer buttons on the phone
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
kind: feature
parent: SPEC-0400
source_idea: IDEA-2082
milestone: "M9: agentic workflow"
tags: [agentic, dashboard, notify, ntfy, escalation, security]
depends_on: [SPEC-0848]
---

## Context

[SPEC-0848](./0848-phone-notifications-through-an-own-ntfy-server.md) tells the human's Android
phone, through their own ntfy server, that a question waits. A tap opens the question on the
dashboard. In ESC-0120 the human chose "ntfy on our own server, with buttons". This is the second
step: the buttons. It is the first way into nw that does not go through the dashboard page, and an
answer reaches agents that can run commands.

What exists today:

- `agentic/dashboard/watch.py` sends one ntfy message per pass, about every held item;
  `agentic/dashboard/ntfy.py` builds and sends it with a send-only key.
- Every dashboard request passes a `Host` / `Origin` check and, on the tailnet listener, the
  `tailscale whois` gate (`agentic/dashboard/auth.py`). Page writes also need a per-page CSRF
  value (`server.py` `_checked_body`), which a phone app cannot have.
- The page answers through `escalations.plan_answer` / `apply_answer` with `by="human"` and an
  `origin` naming the device (`agentic/dashboard/answers.py`, SPEC-0766).
  `escalations.human_decision` accepts only the origins `dashboard` and `cli`.
- `escalations.TOPICS` has no topic for security. A question may have no topic.
- ntfy notifications can carry up to three action buttons. An `http` action makes the phone itself
  send a request with a fixed method, headers and body.

## Goals / Non-goals

**Goals**
- A safe question with at most three options is answered with one tap on the phone.
- The tap goes from the phone to nw over the tailnet and passes the dashboard's device identity
  check. It can only pick a stored option of one question.
- The answer is recorded as the human's, with the channel and the device.
- The phone shows whether it worked.

**Non-goals**
- Typed or free text from the phone: no text, note, reason, waiver or attestation.
- Buttons on anything but a question (parks, stuck work, mail).
- Reversing an auto-applied answer from the phone (the page still does).
- Buttons on Web Push or desktop notices; iPhone.
- A second factor against a device logged in as the human: such a device can already answer on
  the dashboard page.

## Decision

1. **A question that may have buttons gets its own ntfy message**, with one `http` action per
   option. Other items stay grouped as in SPEC-0848.
2. **Buttons only when all of this holds**, else the message has the link only: the question is
   open and waiting; its topic is on an allow list (`recovery`, `judgment`, `scope`, `product`,
   `manual_ac`); its kind is not human-only by kind (`cost`); it has 1 to 3 options; no option
   waives or attests anything; the whole question and every option fit in the message; the
   dashboard has a tailnet listener. No topic, an unknown topic and any topic added later count as
   risky.
3. **`security` becomes a human-only topic**, so a security question can be named and gets no
   buttons. The conductor's skill says to give every question a topic.
4. **Each button carries a random one-time code** for one question and one option. nw keeps only
   its hash. A code stops working when the question is answered, withdrawn, no longer waiting or
   changed, after one successful use, and at the latest 24 hours after it was sent (the ntfy
   server keeps messages 12 hours by default).
5. **One new route, `POST /api/ntfy/answer`, on the tailnet listener only.** It takes exactly the
   question id, the option number and the code.
6. **The answer is written by `plan_answer` / `apply_answer`** with `by="human"` and
   `origin.via="ntfy"`, which counts as the human's decision.
7. **The phone shows the result twice:** the ntfy app marks the button as done or failed from the
   HTTP status, and nw sends a short result message.
8. Buttons come with the enrolled channel. There is no config key.

## Design

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: You can answer a safe question with a button on your phone
    inside: Dashboard
    parts:
      - {name: Waiting watcher, mark: changed, says: "One message per question with buttons", file: watch.py}
      - {name: Answer buttons, mark: new, says: "Makes one-time codes and checks each tap", file: ntfy_buttons.py}
      - {name: Web server, mark: changed, says: "Takes a tap over the tailnet", file: server.py}
      - {name: Message sender, mark: changed, says: "Sends the buttons and the result", file: ntfy.py}
      - {name: Questions, mark: changed, says: "Counts a tap as yours; knows security", file: escalations.py}
      - {name: Notification server, says: "Your ntfy, on another computer"}
      - {name: Your phone}
    links:
      - [Waiting watcher, Answer buttons, asks for buttons]
      - [Waiting watcher, Message sender, asks to send]
      - [Message sender, Notification server, publishes]
      - [Your phone, Notification server, listens to]
      - [Your phone, Web server, sends the tap]
      - [Web server, Answer buttons, passes the tap]
      - [Answer buttons, Questions, records the answer]
      - [Answer buttons, Message sender, reports through]
  - type: order of events
    title: Your tap goes straight to nw, and the phone is told what happened
    actors: [Dashboard, Notification server, Your phone]
    steps:
      - {from: Dashboard, to: Notification server, says: "sends a safe question with buttons", mark: changed}
      - {from: Notification server, to: Your phone, says: "delivers it"}
      - {from: Your phone, to: Dashboard, says: "your tap with its one-time code", mark: new}
      - {at: Dashboard, says: "checks device and code, records the answer", mark: new}
      - {from: Dashboard, to: Notification server, says: "says whether it was recorded", mark: new}
      - {from: Notification server, to: Your phone, says: "shows the result", mark: new}
```

### Which questions get buttons

New module `agentic/dashboard/ntfy_buttons.py`. `eligible(cfg, rec) -> (ok, why)` applies
Decision 2:

- open and waiting: `status == "open"` and `answers.classify` accepts it;
- topic: `escalations.topic_of(rec)` is in `BUTTON_TOPICS` (an allow list, so a new topic gets no
  buttons by default), and `rec["kind"]` is not in `HUMAN_ONLY_KINDS`;
- options: 1 to 3, none with a `waive` or `attest` key (a waived finding can be a security one,
  and the notification does not show findings);
- length: question at most 1500 characters, each option label at most 300, and the message at
  most 3000 bytes of UTF-8. Nothing is cut in a message with buttons: what does not fit gets none.

`escalations.TOPICS` and `cli_constants.ESCALATION_TOPICS` gain `security` (outside
`AUTO_TOPICS`, so human-only). `skills/nw-conduct/SKILL.md` says: give `--topic` on every
question (without one the phone gets no buttons), and `security` for anything about security.

### Codes

`secrets.token_urlsafe(32)` per option per message. `agentic/dashboard/ntfy/codes.json` (0600,
written atomically under a lock file) maps `sha256(code)` to `{esc, option, created, digest,
sent_at, used}`. `created` is the record's; `digest` is a SHA-256 of the record's question,
options and topic. The plain code exists only in the message. Entries older than 24 hours are
pruned on every write. A code of an ended question stays until then, so a late tap can be told
why. Codes of a message that was not sent are removed. A reminder carries new codes; the earlier
ones keep working until the question ends or they are 24 hours old.
`nw dashboard ntfy remove` deletes the file with the folder.

### The message and the watcher

A message with buttons: title as SPEC-0848's for that one item; text `ESC-NNNN <campaign or
project>`, the whole question, the numbered options and `Recommended: N` when there is one;
priority 4; `click` the question; and per option

```json
{"action": "http", "label": "2. <label, cut at 24 characters>", "method": "POST",
 "url": "<tailnet base>/api/ntfy/answer", "headers": {"Content-Type": "application/json"},
 "body": "{\"esc\":\"ESC-0012\",\"option\":2,\"code\":\"...\"}", "clear": true}
```

In the `ntfy` channel of `watch.py` each due eligible question is sent alone, at most 5 per pass;
the rest keep no new sent time and go in later passes. The grouped message holds the other held
items and never an eligible question, whether or not it was already sent, so an eligible question's
sent time changes only with its own message. The grouped message is sent only when one of its items
is due, has no buttons and keeps SPEC-0848's link rule. The channel stamps the sent time only of
the items that were delivered and retries the rest, so one failed message does not send the
delivered ones again. The `phone` and `desktop` channels do not change.

A question raised while its campaign step is running is due at once, but its campaign has not
parked yet (pending `human_decision` park request), so `answers.classify` refuses it. A question
that fails `eligible` only for that reason is sent at once without buttons, as in SPEC-0848, and
marked in `watch.json` as waiting for buttons. In the first pass in which it is eligible it is due
again, even if `remind_s` is 0, and is sent once, alone, with buttons. The mark stays until that
message is delivered (through the limit of 5 and a failed send), and reminders after it follow
`remind_s`.

### The route

`server.py`, `POST /api/ntfy/answer`. It runs after the `Host` / `Origin` check and the identity
gate that every request passes, and does not use the page's CSRF value. Checks, in order:

| check | refusal |
|---|---|
| tailnet (`whois`) listener | 404 on the loopback listener |
| no `Origin` header (no browser page is a caller) | 403 |
| `Content-Type: application/json`, body within the write size limit | 415 / 413 |
| the body is an object with exactly `esc` (`ESC-NNNN`), `option` (integer 1 to 3), `code` (string, at most 128) | 400 |
| the code's hash is known and names the same `esc` and `option` | 403 `bad_code` |
| not used, under 24 hours, record `created` and `digest` unchanged, `eligible` still true | 409 with the reason |

Then, under the codes lock: `plan_answer(cfg, esc, choose=option, by="human", origin={"via":
"ntfy", "login", "node", "node_ip"})`, `apply_answer`, and mark every code of that question used.
A `ValueError` from either is a 409 and writes nothing. Success is 200 `{ok, esc, option}`, and
the snapshot cache is expired as after a page answer. The body and the code are never logged.
Each request past the identity gate adds an `audit.jsonl` line (`action: ntfy_answer`, question,
option, device, user agent, result).

`escalations.human_decision` accepts `via: "ntfy"`, and `answered_from` shows
`ntfy (<login>, <device>)`.

### Result on the phone

The ntfy app marks the button done or failed from the status, and `clear` removes the
notification only on success. After responding, for a request whose code matched only, nw
publishes a message without buttons: `Recorded: ESC-0012, 2. <label>` or `Not recorded:
ESC-0012 <reason>` (priority 3, `click` the question). Failing to send it changes nothing about
the answer. A request with an unknown code sends nothing, so it cannot be used to flood the phone.
If the phone is off the tailnet, the app shows the failure itself.

### Threat model

| threat | what happens |
|---|---|
| stolen code (the phone's ntfy password, the ntfy database) | useless without a device that passes the identity gate; it picks one option of one safe question |
| replay, double tap | one use; every code of the question ends with the answer; `apply_answer` refuses a non-open record |
| old notification, changed question | refused by the age, `created` and digest checks |
| forged message (someone holds the send key) | can show a fake notification, also with links elsewhere; its buttons hold no valid code, so nw records nothing |
| forged or guessed request | 256-bit random code, bound to question and option; no text field exists |
| another tailnet device, another login or a tagged node | 403 from the identity gate, also with a valid code |
| a web page in a browser on an allowed device | refused: `Origin`, `Host` and JSON type checks |
| lost or stolen phone | until removed from the tailnet, whoever can press its notifications can answer open safe questions; removal stops taps within the gate's 60 s cache |
| someone controls the ntfy computer | if it is logged in to the tailnet as the human, it can read codes and tap them, but it can already use the dashboard page; buttons add no new power |
| a program on nw's computer running as the human | can already answer with the CLI or edit the files; buttons add no new power |
| traffic read in transit | plain HTTP inside the tailnet's encryption; the server is not reachable from outside |

Nothing passes through a public server.

### Guide

`docs/product/guides/phone-notifications.md` gains a section on the buttons: which questions get
them, what success and failure look like, the threat model in plain words, hiding notification
content on the lock screen, and for a lost phone: remove the device in Tailscale first, then
`--new-phone-password`; `nw dashboard ntfy remove` ends every button. `docs/WORKFLOW.md` lists the
`security` topic where it lists topics.

### Map changes

- `docs/specs/map/_records.yaml`: add the record `Phone answer code`, where `dashboard folder`,
  fields `the question and option, as a hash` and `used or not`; link `[Question, Phone answer
  code, has many]`.

## Alternatives considered

- **Send the CSRF value or a lasting token in the button** — one stolen message would answer any
  question.
- **One code per question, option in the request** — the code would not be tied to the option.
- **Keep the codes to resend them in reminders** — stores usable secrets in plain text.
- **Block list of risky topics** — a new or missing topic would get buttons.
- **A `view` button that opens a confirm page** — not one tap, and the page already does it.

## Acceptance criteria

- [x] A due question that meets Decision 2 is sent as its own message with one `http` action per
      option, in the shape of the Design, showing the whole question, every option and the
      recommendation. A question raised before its campaign parked gets its button message in the
      first pass after the park (also with `remind_s` 0).
- [x] No action is built for: each topic outside the allow list (`security`, `spend_ceiling`,
      `spend_diverging`, `push_main`, `pr_merge`, `human_checkout`, `human_settings`), no topic,
      an unknown topic, kind `cost`, 0 or 4 options, an option that waives or attests, a question
      or message over the limits, a question not waiting, or no tailnet listener. It is sent as in
      SPEC-0848, with SPEC-0848's link rule.
- [x] `security` is accepted by `nw queue escalate --topic`, is human-only, and the nw-conduct
      skill says when to use it and to give every question a topic.
- [x] Parks, stuck items and questions without buttons are grouped as before; a failed send does
      not resend the delivered messages; `phone` and `desktop` behave as before.
- [x] At most 5 questions with buttons are sent per pass, and a sixth goes in a later pass with its
      own buttons. The grouped message never holds an eligible question, and an eligible question's
      sent time changes only with its own message.
- [x] No file under the data dir holds a plain code; `codes.json` is mode 0600.
- [x] A valid tap over the whois listener answers with `by="human"`, `choose` and no text, writes
      what the CLI writes plus `origin` (`via: ntfy`, login, node, node IP), and
      `human_decision` counts it; `nw escalations show` names the channel and device.
- [x] Every row of the route table refuses with its status and writes nothing but the audit line.
- [x] A code fails after use, after the question is answered elsewhere, withdrawn, no longer
      waiting or changed, and after 24 hours; two concurrent taps record one answer.
- [x] A denied identity (unknown login, tagged node, failed whois) gets 403 even with a valid
      code, and the code stays usable.
- [x] A matched code is followed by one result message saying recorded or not and why; an unknown
      code sends nothing; a failed result message does not undo the answer.
- [x] The guide has the buttons section with the lost-phone steps, and `_records.yaml` has the new
      record.

## Test plan

- **Automated tests:**
  - `tests/test_dashboard_ntfy_buttons.py` (new, `pytestmark = pytest.mark.fast`): eligibility
    table over every value of `TOPICS`, none and an unknown one; message and action shape;
    limits; codes (hashed, mode, pruning, 24 h, digest, use); grouping, the 5-per-pass limit with
    a sixth question, an already-sent question left out of the grouped message, per-item sent times
    and partial failure; a question whose campaign has not parked yet (sent without buttons, then
    once with buttons in the first pass after the park, also with `remind_s` 0);
    `human_decision` and `answered_from` for `ntfy`.
  - `tests/test_dashboard_ntfy_buttons_e2e.py` (new, `pytestmark = pytest.mark.integration`): a
    real HTTP server over a seeded data dir, in `whois` mode with an injected gate and peer; the
    request is made exactly from a published action (URL, headers, body) captured by a local
    stand-in ntfy server. Covers success (with a twin CLI answer compared, and a real conductor
    follower receiving `escalation_answered`), every route-table refusal, identity denial,
    answered / withdrawn / changed / reused codes, two concurrent taps and the result messages.
  - `tests/test_dashboard_ntfy_e2e.py` (extend; runs when `NW_TEST_NTFY` or `ntfy` exists): a
    real ntfy server accepts a message with three actions and returns them unchanged.
  - `tests/test_dashboard_ntfy.py`, `tests/test_dashboard_ntfy_docs.py` (extend): changed
    watcher behavior; the guide and skill text.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none before merge.
- **Regression guard:** the extended SPEC-0848 modules; `python3 tools/spec_lint.py`; the
  project's gates pass.

### Test record (2026-12-28)

Run on this computer:

- `uv run pytest -q tests/test_dashboard_ntfy_buttons.py tests/test_dashboard_ntfy_buttons_e2e.py
  tests/test_dashboard_ntfy.py tests/test_dashboard_ntfy_docs.py tests/test_system_map.py
  tests/test_agentic_escalation_timeout.py`: 478 passed (before the last move of the result send
  into `ntfy_buttons.report`; the two button modules were run again after it).
- `NW_TEST_NTFY=<ntfy 2.40.0, release archive, checksum verified> uv run pytest -q
  tests/test_dashboard_ntfy_e2e.py tests/test_dashboard_ntfy_script.py`: 24 passed. A real ntfy
  accepted a message with three actions and returned them unchanged (but for the `id` it adds).
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: pass.

The affected tests and the suites are left to the queue's gates. No check on a phone (see
Rollout).

Changed tests, none weakened: `test_dashboard_ntfy.py`'s grouping test now gives its question the
topic `security`, because an eligible question is no longer grouped; the real-ntfy test expects
the new message text; the pinned lists of human-only topics and of record kinds have the new
entry.

Criteria (`B` is `tests/test_dashboard_ntfy_buttons.py`, `E` is
`tests/test_dashboard_ntfy_buttons_e2e.py`):

- AC1: `B::test_message_and_actions_have_the_shape_of_the_design`,
  `B::test_alone_and_grouped_and_sent_times`, `B::test_buttons_follow_once_the_campaign_has_parked`
- AC2: `B::test_every_topic`, `B::test_options`, `B::test_character_limits`,
  `B::test_the_message_is_at_most_3000_bytes`, `B::test_no_tailnet_listener_and_not_open`,
  `B::test_a_question_not_waiting_and_one_not_parked_yet`,
  `B::test_a_topic_less_recovery_kind_has_buttons_and_cost_never`
- AC3: `B::test_security_can_be_named_and_is_human_only`,
  `tests/test_dashboard_ntfy_docs.py::test_the_conductor_skill_says_to_give_a_topic_and_when_security`
- AC4: `B::test_a_failed_message_does_not_resend_the_delivered_ones`,
  `B::test_a_failed_grouped_message_does_not_resend_the_buttons`,
  `B::test_phone_still_gets_every_question_in_one_push`,
  `tests/test_dashboard_ntfy.py::test_hold_grouping_priority_repeat_and_click_with_web_push_off`
- AC5: `B::test_five_per_pass_and_the_sixth_later`, `B::test_alone_and_grouped_and_sent_times`
- AC6: `B::test_an_eligible_question_alone_sends_no_grouped_message`,
  `B::test_codes_are_hashed_and_the_file_is_private`
- AC7: `E::test_a_tap_records_what_the_cli_records_and_reports_back`,
  `B::test_a_tap_answers_as_the_human_over_ntfy`
- AC8: `E::test_every_refusal_of_the_route_changes_nothing`
- AC9: `B::test_a_code_lasts_24_hours`, `B::test_a_changed_or_ended_question_refuses`,
  `B::test_a_question_no_longer_waiting_refuses`, `E::test_a_stale_button_is_refused_and_the_phone_told_why`,
  `E::test_two_concurrent_taps_record_one_answer`
- AC10: `E::test_a_denied_identity_is_refused_with_a_valid_code_which_stays_usable`
- AC11: `E::test_a_tap_records_what_the_cli_records_and_reports_back`,
  `E::test_a_stale_button_is_refused_and_the_phone_told_why`,
  `E::test_a_failed_result_message_does_not_undo_the_answer`,
  `B::test_a_code_that_does_not_match_is_bad_and_says_nothing`
- AC12: `tests/test_dashboard_ntfy_docs.py::test_the_buttons_section_says_which_what_and_the_lost_phone_steps`,
  `tests/test_system_map.py::test_the_repositorys_own_list_of_records`

After the first gate run: `tests/test_dashboard_layout.py` pinned 12 boxes in this repository's
Stored data view, which now has 13 with `Phone answer code`. The expected count is the only
change. Run on a worker: `-k "stored_data or repositorys"` and then the whole module passed, and
`-k stored_data` again with no test skipped.

After the second gate run: the concurrency test in `test_dashboard_ntfy_buttons.py` now waits
with `waits.join`, as the guard in `test_test_waits.py` asks; its assertions are unchanged.
`tests/test_test_waits.py` and that module passed here, and `-m tree_guard` passed on a worker.

### As shipped (2026-12-28)

Built to the Design and its picture. Details it did not fix:

- `docs/WORKFLOW.md` is unchanged: it has no list of topics.
- When the ntfy server gives no answer at all, the watcher stops that pass after the first failed
  message and retries later, so an unreachable server does not hold up the other channels.
- When more than 5 questions are due, the ones never sent, then the longest ago, go first.
- A failure inside nw while recording a tap is a 500, and the result message says it was not
  recorded.

## Clock Log

## Rollout / migration

1. No data migration and no new enrollment. The dashboard restarts on the new code, and an
   enrolled channel starts sending buttons with the next due safe question. The ntfy server
   script is unchanged.
2. The idea asks for a check on the human's Android phone. It is a trial, not a step of this
   spec, and nothing waits on it: answer a waiting question with its button; the button shows
   done, a result message arrives, and `nw escalations show` names `ntfy` and the phone. Android
   behavior that no test here can show (the button states, plain HTTP to the tailnet address from
   the ntfy app) is seen there. The link in the notification stays the way to answer if a button
   fails.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

_None._
