---
id: SPEC-0977
title: "Phone notification with the opening sentence of the away story"
short_title: "Away story opening on your phone"
status: done
owner: user
kind: feature
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2342
parent: none
depends_on: [SPEC-0848, SPEC-0965, SPEC-0970, SPEC-0975]
---

## Context

nw writes a story of what finished while you were away
([SPEC-0965](./0965-the-story-of-what-happened-while-i-was-away.md)) and shows it on a main-page
line ([SPEC-0975](./0975-visits-and-the-main-page-line.md)). The idea asks: when the away story is
ready, send its opening sentence as a phone notification.

Today a story is written only when an open dashboard page asks for it, and an absence is recorded
only when you come back. A notification sent at that moment would reach someone who is already
looking at the page. So nw has to write the story while you are still away. It already has a phone
channel that carries text: the `ntfy` channel
([SPEC-0848](./0848-phone-notifications-through-an-own-ntfy-server.md)).

## Goals / Non-goals

**Goals**
- After a long absence, one notification on the phone gives the opening sentence of each project's
  away story.
- Coming back shows the story that was already written; it is not paid for twice.

**Non-goals**
- Web Push ([SPEC-0836](./0836-phone-notifications-via-web-push-over-the-tailnet.md)), which carries
  counts only, and desktop notices.
- How a story is written, checked and limited (SPEC-0965), and any page or server route.
- A second notification in the same absence, and quiet hours (the phone's own settings do that).

## Decision

When nobody has visited the dashboard for `phone_after_hours` (8) and at least `min_items` items
have finished since, the dashboard's notification watcher has the away story of that running absence
written and sends one `ntfy` message with its opening sentences. It does this once per absence.

This adds one caller to SPEC-0965, where only a page asked for a story. The writing, its limits and
the daily spending cap stay as they are.

Why 8 hours: it covers a night or a working day. The 2 hours of `min_away_hours` would send during
a break, and the single message of that absence would tell only its first items.

## Design

```nw-picture
part: Dashboard
pictures:
  - type: order of events
    title: After 8 hours away, your phone can get the story's opening sentence
    actors: [Dashboard, Stories, Ntfy server, Phone]
    steps:
      - {at: Dashboard, says: "if no visit for 8 hours and enough finished", mark: new}
      - {from: Dashboard, to: Stories, says: "asks for the away story", mark: new}
      - {at: Stories, says: "writes it while you are still away, if it may", mark: new}
      - {from: Dashboard, to: Ntfy server, says: "if set up, sends the openings once", mark: new}
      - {from: Ntfy server, to: Phone, says: delivers the message}
      - {from: Phone, to: Dashboard, says: "if you open it, the story is already there"}
```

### Setting

`agentic.story.phone_after_hours`: a number of 0 or more, default 8, added to `stories.DEFAULTS` and
its checks. 0 turns the notification off. The wait used is the larger of `phone_after_hours` and
`min_away_hours`, so coming back after a notification always records an absence.

### The running absence (`agentic/stories.py`)

While you are away, the absence starts at `visit.json`'s `last_seen`. `starts`, `collect` and
`write` gain an optional `away_from`: when given, the `away` period starts there instead of at the
kept `away.from`. `write` hands it on to its thread. Without it, nothing changes.

The story is kept in the usual `<project>.away.json` with `from` = `last_seen`. The next visit sets
`away.from` to that same time, so `GET /api/story` serves it and it is written again only if more
items have finished.

### The notice (`agentic/dashboard/story_notice.py`, new)

`Watcher.run_pass` (`dashboard/watch.py`) calls it under the watcher's lock, so only one dashboard
sends, and only when the `ntfy` channel is enrolled. It uses the watcher's clock. A failure is
warned once and does not stop the other notifications.

1. Stop when the setting is 0, the story settings have a problem, there is no `last_seen`, the wait
   has not passed, this `last_seen` was already sent, or `next_look` is in the future.
2. Collect the `away` period from `last_seen`. Below `min_items` items over all projects, stop.
3. Call `stories.write` for each project with two or more items that is not in `asked`; when it
   returns True, add the project to `asked` in `notice.json`. A project is asked for at most once per
   `last_seen`; a call that returns False without starting (held, spacing, daily limit) is not
   recorded. While any such story is being written (`stories.running`), stop; a later pass
   continues.
4. Make one line per project, in name order, `<Project>: <sentence>`. The sentence is the opening
   of its kept story for this absence. A project with one item uses the item's `now`, else its
   title, as the main-page line does. A project with two or more items and no story gets no line.
5. When no line comes from a story (failed, held or over the daily limit), send nothing.
6. Read `last_seen` again. If it changed, you are back: send nothing.
7. Send with `ntfy.publish`.

The message: title `nightwright: while you were away`; the lines, at most `ntfy.MAX_LINES` and then
`and N more`, cut to `ntfy.MESSAGE_MAX_BYTES`; priority 3, below a waiting question. With a tailnet
dashboard address (`ntfy.click_base`), tapping opens `#/story/<project>` (URL-encoded) for one line,
else the main page.

`<data_dir>/story/notice.json` holds `sent_from` (the `last_seen` of the absence sent),
`next_look` and `asked` (the projects asked for in the absence `last_seen`, kept with that time and
emptied when `last_seen` changes). `sent_from` is set only after a delivered message. A look that
ends at step 2 or 5, or a failed send, sets `next_look` 10 minutes later, so items are not collected
on every pass.

A story call that fails or times out stores nothing, so without `asked` the watcher would repeat it
until the daily limit. With it, such a project gets no line in this absence, and items that finish
before the send do not have its story written again. Coming back, the page asks as it does today.

### Guide

`docs/product/guides/phone-notifications.md` says when this message comes, what it holds, that it
needs the `ntfy` channel, that writing the story can cost up to the story's daily limit, and how
`phone_after_hours` changes it or turns it off.

### Map changes

- `_records.yaml`, record `Story`: add the field `time away already sent to your phone`.
- No entry of the system map changes: `Dashboard` already uses `Stories: reads and asks`, and the
  new module is under `dashboard/**`.

### As shipped (2026-12-29)

Built to the Design, with these points from the spec review:

- A project with two or more items and no story does get a line, unlike step 4 says: the `now`,
  else the title, of its latest merged item. The message is sent once, so the project would
  otherwise never reach the phone. This includes a project whose story call failed. A message with
  no line from a story is still not sent (step 5).
- Step 5 also covers the case where every project has only one item: there is no story, so nothing
  is sent.
- On coming back, a story is written again when more items have finished, and also when an item's
  summary has arrived since (the rule of SPEC-0965, unchanged).
- The guide also says that answering a question from the phone counts as a visit.

## Alternatives considered

- **Send when a page has had the story written** — you are then already looking at the dashboard.
- **Send through Web Push** — its message holds no text, by design.
- **Send after `min_away_hours`** — see Decision.
- **Send at a fixed time of day** — needs a clock setting and misses a day away.

## Acceptance criteria

- [x] With `ntfy` enrolled, no visit for `phone_after_hours` and `min_items` finished items since,
      the watcher has each project with two or more items written for the absence starting at
      `last_seen`, then sends one message with the title, lines and priority of the Design.
- [x] Nothing is sent and no story call is made when the wait has not passed, when fewer than
      `min_items` items finished, when `phone_after_hours` is 0, when the story settings have a
      problem, or when `ntfy` is not enrolled. With `phone_after_hours` below `min_away_hours`, the
      wait is `min_away_hours`.
- [x] Nothing is sent while a story is being written, when no project has a story, or when a visit
      arrived before the send.
- [x] One absence gives at most one delivered message, also across a restart of the watcher; a
      failed send is tried again no sooner than 10 minutes later; a new absence gives a new one. The
      watcher has a project's story written at most once per absence, also when that call fails.
- [x] A visit after the message serves the same story as the `away` story, with no further call
      when no item was added.
- [x] Tapping opens the project's story page for one line, else the main page; without a tailnet
      address the message has no link.
- [x] A failure in the notice leaves the watcher's other notifications unchanged.
- [x] The guide says what the Design lists, `_records.yaml` holds the new field and
      `python3 tools/system_map.py` exits 0.

## Test plan

- **Automated tests:**
  - New `tests/test_story_notice.py`, one module marker `pytestmark = pytest.mark.fast`, temporary
    data dir, a fake clock, a fake story runner and a replaced `ntfy.publish`; it drives
    `Watcher.run_pass`. It covers the first seven criteria: the message for several projects and for
    one, each no-send case, a visit between writing and sending, once per absence with a new watcher,
    a failed send, reuse after a visit, both link forms and a raising notice beside a due question.
    For a failing story call: passes more than 10 minutes apart, also with a new watcher and a newly
    finished item, make one call in that absence; a new absence asks again. A call that did not
    start because of a hold is made once the hold ends.
  - `tests/test_stories.py`: `away_from` starts the away period and is kept as `from`; the new
    setting's default and refusal of a bad value.
  - Run: `uv run pytest -q tests/test_story_notice.py tests/test_stories.py
    tests/test_dashboard_story.py tests/test_dashboard_notify.py tests/test_dashboard_ntfy.py
    tests/test_dashboard_ntfy_docs.py tests/test_system_map.py`.
- **Tiers and map:** `python3 tools/test_tiers.py --check` and `python3 tools/system_map.py` exit 0.
- **Manual verification:** none before merge; the send itself is SPEC-0848's, unchanged.
- **Regression guard:** the project's gates pass.

### Test record (2026-12-29)

- `uv run pytest -q tests/test_story_notice.py tests/test_stories.py tests/test_dashboard_story.py
  tests/test_dashboard_notify.py tests/test_dashboard_ntfy.py tests/test_dashboard_ntfy_docs.py
  tests/test_system_map.py`: 461 passed. Three tests were added to `tests/test_story_notice.py`
  after that run; that file then passed alone (30 tests).
- `python3 tools/test_tiers.py --check` and `python3 tools/system_map.py` exit 0.
- The affected tests and the full suite were left to gating. No manual step before merge.

By criterion (`notice::` is `tests/test_story_notice.py::`):

- AC1: `notice::test_one_message_gives_each_projects_opening`,
  `notice::test_the_message_for_one_project`,
  `notice::test_only_what_finished_since_the_last_visit_is_told`,
  `tests/test_stories.py::test_away_from_starts_the_away_period_of_a_running_absence`
- AC2: `notice::test_the_wait_must_have_passed`,
  `notice::test_the_wait_is_at_least_min_away_hours`,
  `notice::test_off_or_a_settings_problem_sends_nothing`,
  `notice::test_without_a_visit_nothing_is_sent`,
  `notice::test_without_the_ntfy_channel_nothing_is_asked`,
  `notice::test_too_few_items_are_looked_at_again_after_ten_minutes`
- AC3: `notice::test_nothing_is_sent_while_a_story_is_being_written`,
  `notice::test_only_single_item_projects_send_nothing`,
  `notice::test_a_refused_story_is_no_story`,
  `notice::test_a_visit_before_the_send_sends_nothing`
- AC4: `notice::test_one_message_an_absence_also_after_a_restart`,
  `notice::test_a_failed_send_is_tried_again_after_ten_minutes`,
  `notice::test_a_failing_story_call_is_made_once_an_absence`,
  `notice::test_a_held_call_is_made_once_the_hold_ends`,
  `notice::test_another_dashboard_holding_the_watcher_lock_keeps_this_one_quiet`
- AC5: `notice::test_coming_back_serves_the_story_that_was_written`
- AC6: `notice::test_tapping_opens_the_story_page_or_the_main_page`; no link:
  `notice::test_one_message_gives_each_projects_opening`
- AC7: `notice::test_a_failing_notice_leaves_the_other_notices`
- AC8: `tests/test_dashboard_ntfy_docs.py::test_it_says_when_the_away_story_comes_and_what_it_costs`,
  `notice::test_the_record_list_names_the_new_field`,
  `tests/test_system_map.py::test_the_repositorys_own_list_of_records`

## Rollout / migration

No data moves. It takes effect when the dashboard runs the new code, and only with `ntfy` enrolled.
`agentic.story.phone_after_hours: 0` turns it off.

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
