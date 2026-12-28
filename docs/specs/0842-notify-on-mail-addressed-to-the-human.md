---
id: SPEC-0842
title: "Notify on mail addressed to the human: desktop and phone notice for unread human mail"
short_title: Notices for mail to you
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
kind: feature
parent: SPEC-0400
source_idea: IDEA-2054
milestone: "M9: agentic workflow"
tags: [agentic, dashboard, notify, mailbox, web-push]
depends_on: [SPEC-0836, SPEC-0183]
---

## Context

IDEA-059 lists mail addressed to the human among the things the human should be notified about.
[SPEC-0836](./0836-phone-notifications-via-web-push-over-the-tailnet.md) built the desktop and
phone notices for waiting decisions and a stuck queue, and left mail out.

What exists today:

- Mail to `human` is appended to `<data_dir>/agentic/mailbox/human.jsonl`
  (`mailbox.send`, [SPEC-0183](./0183-conductor-mailbox.md)). Nobody is told: the human sees it
  with `nw mailbox list --to human`, a `nw mailbox follow --to human`, or the TUI mailbox tab.
- The only read mark is the follower's cursor `mailbox:human` (`events.cursor_get`). `list` and
  the TUI move no cursor.
- Some of this mail repeats a notice that already goes out. A new escalation mails `human`
  (`escalations._announce`) beside its own desktop notice and the phone's `esc:` item. An
  auto-applied escalation mails `human` beside its own desktop notice.
- The dashboard's watcher (`agentic/dashboard/watch.py`) sends the SPEC-0836 notices.

## Goals / Non-goals

**Goals**
- Unread mail to `human` produces a desktop notice and, on opted-in phones, a push.
- One event produces no second notice on a channel that already reports it.

**Non-goals**
- Reading or listing mail on the dashboard page. A tap opens the dashboard as it does today.
- New ways to mark mail read (`nw mailbox list` and the TUI stay as they are).
- Repeating a mail notice. Nothing but a follower can mark human mail read, so a reminder would
  never stop.
- Mail to the conductor or a steward.
- New settings. The SPEC-0836 settings turn mail notices on and off with the rest.

## Decision

1. The SPEC-0836 watcher also reads the `human` inbox, on the same two channels and with the same
   switches: desktop on by default, phone only with `push.enabled` and a subscribed device.
2. A message is **unread** while its `seq` is past the `mailbox:human` cursor. Each unread message
   is notified **once** per channel, with no hold and no reminder.
3. Mail notices are separate from the decision and stuck notices: their own sent marks, their own
   message, and they stack on the phone instead of replacing each other or a decision notice.
4. A sender records on the message which channels already report it (`noticed`). The watcher
   skips those.
5. Mail that is already in the inbox when a channel first runs is not notified, so that the first
   start does not report the whole history.

## Design

```nw-picture
part: Dashboard
picture: none
```

### The `noticed` key (`agentic/mailbox.py`, `agentic/escalations.py`)

`mailbox.send` takes an optional `noticed`, a list of `"phone"` and `"desktop"`, stored on the
`nw.message.v1` record only when non-empty.

| sender | `noticed` | why |
|---|---|---|
| the escalation announce (`escalations._announce`) | `["phone", "desktop"]` | the `esc:` push and the escalation desktop notice |
| the auto-applied escalation mail | `["desktop"]` | it has a desktop notice; the phone has none |
| every other sender | absent | nothing else reports it |

### Watcher (`agentic/dashboard/watch.py`)

`watch.json` gains `mail: {"phone": <seq>, "desktop": <seq>}`, the highest inbox `seq` each
channel has dealt with. The inbox is read with `mailbox.read_inbox(cfg, "human")` and the cursor
with `events.cursor_get(cfg, "mailbox:human")`; neither writes.

For each channel that is on, in every pass, with `last` the highest `seq` in the inbox (0 when it
is empty):

1. No mark yet: set the mark to `last` and send nothing.
2. A mark above `last` is lowered to `last`.
3. The candidates are the messages with `seq` above both the mark and the cursor, whose `from` is
   not `human` and whose `noticed` does not hold the channel.
4. No candidate: set the mark to `last`.
5. Otherwise send one notice for all candidates. On success set the mark to `last`. On failure
   keep it and retry no sooner than 60 s later (`retry.mail_phone`, `retry.mail_desktop`).

- A push counts as sent when at least one device accepted it, as for the other notices.
- A channel that is off keeps its mark. Turned on again, it sends one notice for the mail since
  then that is still unread.
- A failure to read the inbox keeps the marks, is logged once and does not stop the decision and
  stuck notices. Their failures do not stop mail either.
- The SPEC-0836 items, holds, reminders and messages do not change. A pass may now send one
  decision or stuck notice **and** one mail notice on each channel.

**Desktop.** Title `nightwright: new mail`; urgency `critical`, through the same `notify.auto_argv`
/ `run_argv` as the other notices. The body has one line per message, `<from>: <text>`, with
whitespace collapsed and each line cut at 120 characters. At most 5 messages are listed, oldest
first, then `and N more`. It is silent in the same cases as the other desktop notices
(`desktop_on`).

**Phone.** The payload is `{"v": 1, "mail": N}`: a count only, with no sender, text or campaign.
The request has no `Topic` header, so the push service does not replace one mail push with
another or with a decision push: `webpush.send` and `push_store.send_all` take `topic`, default
`nightwright`, and `None` omits the header. `sw.js` shows `nightwright: N new message(s)` for a
payload with `mail`, with no `tag` and no `renotify`, so these notices stack.

### Docs

The Notifications section of `docs/WORKFLOW.md` says that unread mail to `human` is notified once,
what counts as unread, that mail already there at the first start is not reported, and that
`nw mailbox list --to human` shows the text.

## Alternatives considered

- **Mail as more items of the SPEC-0836 message.** Mail is never cleared without a follower, so
  the count and the desktop body would grow with every unread message.
- **Reminders like decisions.** They would repeat forever for anyone who reads mail with `list` or
  the TUI.
- **Skipping every mail that names a campaign or an escalation.** It would drop mail that has no
  other notice, such as a withdrawal or a stuck conductor.

## Acceptance criteria

- [x] A new message to `human` produces one desktop notice with the title and body of the Design,
      and, with push enabled and a subscription, one push per device that decrypts to exactly
      `v` and `mail`. Later passes send nothing more for it, whatever `remind_s` is.
- [x] A message at or below the `mailbox:human` cursor, one from `human`, and one already in the
      inbox at a channel's first pass produce no notice. Several new messages in one pass produce
      one notice per channel with their number.
- [x] An escalation announce mail produces no mail notice on either channel. An auto-applied
      escalation mail produces a phone notice and no desktop mail notice. Other mail from the
      escalation code, such as a withdrawal, is notified on both.
- [x] A failed send is retried after 60 s and not before. A mail notice and a decision notice due
      in the same pass are both sent, and the decision and stuck notices are otherwise unchanged.
- [x] With `notify.desktop: false` or a non-`auto` `escalations.notify` there is no desktop mail
      notice; with push disabled or no subscription nothing is sent to a push service.
- [x] A mail push has no `Topic` header and `sw.js` shows `nightwright: N new message(s)` without
      a `tag` or `renotify`; other pushes keep their `Topic`, `tag` and text.
- [x] A running `nw serve --dashboard` process sends a push for a message that
      `nw mailbox send --to human` appends, and the watcher writes nothing outside
      `agentic/dashboard/`.
- [x] `docs/WORKFLOW.md` describes the mail notices; `python3 tools/spec_lint.py` exits 0.

## Test plan

- **Automated tests**, all in existing modules (each keeps its one tier marker); fake desktop
  notifier and injected push sender or local fake push server, no real network:
  - `tests/test_dashboard_notify.py`: baseline, one notice per message, no reminder, cursor,
    `from: human`, coalescing and the 5-line body cut, each `noticed` value, retry, desktop off
    modes, push disabled and no subscription, a lowered mark, an unreadable inbox, a mail notice
    and a decision notice in one pass, and no write outside `agentic/dashboard/`.
  - `tests/test_agentic_mailbox.py`: `noticed` is stored when given and absent otherwise.
  - `tests/test_agentic_escalations.py` and `tests/test_agentic_escalation_timeout.py`: the
    announce and auto-applied mails carry the `noticed` values of the table, and a withdrawal
    mail carries none.
  - `tests/test_webpush.py`: the `Topic` header with the default and with `topic=None`.
  - `tests/test_dashboard_push_page.py`: `sw.js` under node shows the mail text with no `tag` or
    `renotify`, and keeps both for the other payloads.
  - `tests/test_dashboard_push_e2e.py`: start `nw serve --dashboard` with push enabled, a small
    `interval_s`, desktop off and a seeded subscription to a local fake push server; wait for the
    mail mark in `watch.json`, run `nw mailbox send --to human` as a subprocess, then receive and
    decrypt the push. Waits use `tests/waits.py`.
- **Manual verification:** none required before merge. A real push service and phone are not
  exercised.
- **Regression guard:** `tests/test_mailbox_follow_reload_e2e.py`,
  `tests/test_dashboard_push.py` and `tests/test_tui_mailbox_model.py` pass.

### Test record (2026-12-28)

`uv run pytest -q -n 4` over `tests/test_dashboard_notify.py`, `test_agentic_mailbox.py`,
`test_agentic_escalations.py`, `test_agentic_escalation_timeout.py`, `test_webpush.py`,
`test_dashboard_push_page.py`, `test_dashboard_push_e2e.py`, `test_mailbox_follow_reload_e2e.py`,
`test_dashboard_push.py` and `test_tui_mailbox_model.py`: 502 passed (the e2e module passed again,
5 tests, after a last edit to it). `tools/test_tiers.py --check`, `tools/system_map.py` and
`tools/spec_lint.py` exit 0. The affected tests were left to gating. No real push service or phone
was used.

The integration gate then failed the mail e2e test: the server's own warm-up writes the derived
identity caches under `<data_dir>/cache/` (SPEC-0682), whenever it gets there. Both push e2e tree
comparisons now leave that folder out. The watcher's own writes are still checked without that
exception by `test_mail_notices_write_only_under_the_dashboard_dir`. After the fix,
`test_dashboard_push_e2e.py` passed three runs in a row (5 tests each).

- AC1: `tests/test_dashboard_notify.py::test_mail_is_notified_once_and_history_never`,
  `::test_each_device_gets_the_mail_push_and_the_desktop_is_urgent`
- AC2: `::test_read_mail_and_own_mail_are_not_notified`, `::test_several_messages_are_one_notice`,
  `::test_mail_is_notified_once_and_history_never`
- AC3: `::test_a_noticed_channel_is_skipped`,
  `::test_escalation_mail_is_left_out_and_its_withdrawal_is_not`,
  `tests/test_agentic_escalations.py::test_event_and_human_mail`,
  `::test_withdraw_mails_human_info_for_manual_and_automatic_withdrawals`,
  `tests/test_agentic_escalation_timeout.py::test_auto_success_path`
- AC4: `tests/test_dashboard_notify.py::test_a_failed_mail_push_is_retried_after_60s`,
  `::test_a_failed_mail_desktop_notice_is_retried_after_60s`,
  `::test_a_mail_and_a_decision_notice_go_out_in_the_same_pass`,
  `::test_a_failing_decision_send_or_reader_does_not_stop_mail`,
  `::test_an_unreadable_inbox_keeps_the_marks_and_the_other_notices`
- AC5: `::test_no_desktop_mail_notice_when_desktop_is_off`,
  `::test_no_mail_push_without_push_and_a_subscription`
- AC6: `tests/test_webpush.py::test_send_topic`, `::test_send_body_headers_and_vapid_jwt`,
  `tests/test_dashboard_push_page.py::test_mail_notification_has_no_tag_so_notices_stack`,
  `::test_notification_texts`,
  `tests/test_dashboard_notify.py::test_a_mail_and_a_decision_notice_go_out_in_the_same_pass`
- AC7: `tests/test_dashboard_push_e2e.py::test_serve_pushes_mail_sent_to_the_human`,
  `tests/test_dashboard_notify.py::test_mail_notices_write_only_under_the_dashboard_dir`
- AC8: `docs/WORKFLOW.md` (Notifications, **Mail**); `python3 tools/spec_lint.py`

### As shipped

Built to the Design. Two details it did not say: a pending retry wait is dropped when a channel has
no unread mail left, so it does not delay the next message; a mark in `watch.json` that is not a
number counts as no mark.

## Rollout / migration

No data migration: the first pass adds the `mail` marks to `watch.json`, and messages without
`noticed` stay valid. After merge the dashboard restarts on the new code (SPEC-0404) with desktop
mail notices on. A phone still running the old service worker shows a mail push as
`nightwright: test notification` until the browser updates the worker.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests and the queue's gates pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

_None._
