---
id: SPEC-0901
title: "Tell the steward, then the human, when one project's queue runs dry"
short_title: "Dry project notice"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
kind: feature
parent: SPEC-0651
source_idea: IDEA-2023
depends_on: [SPEC-0829, SPEC-0870, SPEC-0838, SPEC-0842, SPEC-0863, SPEC-0874, SPEC-0876, SPEC-0875, SPEC-0881, SPEC-0888, SPEC-0887]
---

## Context

On 2026-12-28, from about 04:30 to 08:17, the project boardwright had an empty queue, 45 open ideas
and a live steward that only renewed its mailbox watch. Nobody was told that the project had run dry.

The work suggestions ([SPEC-0829](./0829-suggest-what-to-queue-when-the-system-is-idle.md),
[SPEC-0870](./0870-home-page-suggested-next-work-when-the-queue-is.md)) are read on request and on the
home page. They tell neither the steward nor the human, and one dry project is easy to miss while
other projects keep the slots busy. Chat-only questions are covered by
[SPEC-0828](./0828-a-question-asked-only-in-chat-is-not-on-the.md).

What exists and is reused: the runner tick (`queue._suggest_tick`), `suggest.view(cfg, project=P)`
(no model call, no write), `queue.unqueued_view`, the escalation records, the mailbox, the check for
an armed mailbox follower (`events.reader_holder`), and the one desktop and phone notice for unread
mail to `human` ([SPEC-0842](./0842-notify-on-mail-addressed-to-the-human.md)). The dashboard does not
show mail to `human`. There is no way to mark a project as paused or finished for now.

## Goals / Non-goals

**Goals**
- A project with work left and nothing in the queue is noticed per project, without a model call.
- Its steward is mailed once per dry period.
- If nothing changes, the human gets one notice on the desktop and on the dashboard.
- The human can exempt a project.
- nw-steward says what to do when the project's queue is empty.

**Non-goals**
- Queuing anything. Only a person queues suggested work (SPEC-0829).
- A question or escalation record for the notice. It blocks nothing.
- Stopping or delaying admission for an exempt project. The mark only silences this notice.
- A dashboard button for the exempt mark.
- A list of past dry periods or a wait cause for them.

## Decision

The runner judges every recently worked project on its own. A project that stays dry for 30 minutes
gets one mail to its steward, with the current work suggestions. A project still dry 30 minutes after
that mail gets one notice to the human: a mail to `human` (which raises the existing desktop and phone
notice) and a line in the head of the home page's Queued panel. With no steward listening the human
notice goes at once. A question filed after the steward mail ends the notices for that dry period,
also once it is answered. `nw queue quiet PROJECT` exempts a project.

```nw-picture
part: Queue
pictures:
  - type: design change
    title: The queue now watches each project for running dry
    inside: system
    parts:
      - {name: Queue, mark: changed, says: Runs the watch on its tick}
      - {name: Dry project watch, mark: new, says: Finds dry projects and tells once, file: dry_projects.py}
      - {name: Work suggestions, says: Lists what could be queued}
      - {name: Questions, says: Holds open questions and mail}
      - {name: Dashboard, mark: changed, says: Shows the idle line and sends notices}
    links:
      - [Queue, Dry project watch, runs]
      - [Dry project watch, Work suggestions, asks]
      - [Dry project watch, Questions, reads and mails]
      - [Dry project watch, Queue, reads backlog]
      - [Dashboard, Dry project watch, reads notices]
      - [Dashboard, Questions, reads mail]
  - type: order of events
    title: A steward hears first, and you only if the project stays dry
    actors: [Dry project watch, Steward, Human]
    steps:
      - {at: Dry project watch, says: a project has been dry for 30 minutes, mark: new}
      - {from: Dry project watch, to: Steward, says: "mails once, with suggestions", mark: new}
      - {at: Dry project watch, says: if no steward listens it does not wait, mark: new}
      - {at: Dry project watch, says: if one listens it waits 30 more minutes, mark: new}
      - {at: Dry project watch, says: "if a question was filed by then, sends no more", mark: new}
      - {from: Dry project watch, to: Human, says: "if still dry and none filed, sends one notice", mark: new}
```

## Design

### 1. When a project is dry (`agentic/dry_projects.py`, new)

Project `P` is dry when all of these hold. A campaign without a project counts as
`queue.INTERNAL_PROJECT`.

1. A campaign of `P`, in any state, was updated in the last 30 days (`suggest.RECENT_DAYS`). The
   `agentic.suggest.projects` words do not change this.
2. No campaign of `P` is outside `store.TERMINAL_STATES`. Queued, running, waiting and parked
   campaigns all count.
3. There is work left: `queue.unqueued_view(cfg, statuses=("accepted",),
   idea_states=suggest.IDEA_STATES)` has at least one row of `P` without `previous_campaign` that is
   not a generated post-merge check or review follow-up (`followups.follow_up_kind`,
   `suggest.LEFT_OUT`). Work blocked on a dependency or an open question counts: with nothing queued
   it does not unblock by itself.
4. No open escalation record (`escalations.open_live`) belongs to `P`, by its `project`, else by its
   campaign's project.
5. `P` has no quiet mark (§4).

The idea's wording "no queued, running or parked campaign, open real ideas or accepted unqueued
specs" is read as "no campaign, with open real ideas or accepted specs": the reported case had 45
open ideas.

A **dry period** starts at the first evaluation in which `P` is dry. It ends only when `P` has a
campaign outside the terminal states, has no work left, has no queue work in 30 days, or gets a quiet
mark (conditions 1, 2, 3 and 5). A later dry stretch is a new period with new notices.

An open escalation of `P` does not end a period: while one is open nothing is sent, and `since` stays.
A period in which one was open after the steward mail, or in which one was created after it, sends no
human notice and no further mail, also once it is answered: the human has the question. The period
records this as `asked`. An escalation closed before the steward mail only delays that mail.

### 2. Settings

Read from the user config only, as `agentic.suggest` is:

- `agentic.dry.after_min`: minutes dry before the steward is mailed. Default 30. `0` turns the whole
  watch off and drops the stored periods.
- `agentic.dry.human_after_min`: minutes from the steward mail to the human notice. Default 30.
  `0` sends both in one evaluation.

An invalid value is replaced by its default and reported once in the runner's log.

### 3. The pass

`dry_projects.on_tick(cfg, now=None)` is called from `queue._suggest_tick`. It never raises. It
evaluates at most once a minute, and computes the backlog only for projects that already pass
conditions 1, 2 and 5 and have a period or no open escalation. `now` is the fake clock's entry point.

The store is `<data_dir>/dry_projects.json`, read and written under `dry_projects.lock`, held across a
pass so two runner processes cannot send twice:

```json
{"schema": "nw.dry.v1", "evaluated_at": "…",
 "periods": {"boardwright": {"since": "…", "steward_at": null, "human_at": null, "asked": false}},
 "quiet": {"gizmo": {"at": "…", "by": "human", "reason": "done for now"}}}
```

A runner restart reads the same store, so a period is not reported again. An unreadable store is
logged and nothing is sent.

**Steward mail.** Once `now - since >= after_min` and `steward_at` is empty:
`mailbox.send(to="steward:P", frm="conductor", kind="info", needs_reply=False)`. The text names the
project and since when it is dry, says "nothing is queued by itself; see nw-steward, When the queue
is empty", and lists up to 5 entries of `suggest.view(cfg, project=P)["suggestions"]` (key and title,
the entry's `action` when it is `close`) with the command `nw queue suggest --project P`. With no
entries, or when the view raises, the list is left out. The mail is sent whether or not a follower is
armed, so a later steward finds it.

**Human notice.** It is due when `steward_at` is set, `human_at` is empty, `asked` is false, no
escalation of `P` is open and either
`now - steward_at >= human_after_min`, or no follower was armed for `mailbox:steward:P` at the steward
mail. It is also due at once when `steward:P` is not a valid address (then `steward_at` is set without
a mail). It is `mailbox.send(to="human", frm="conductor", kind="info", needs_reply=False)` without
`noticed`, so SPEC-0842 notifies it once per channel with no reminder. The text says "`P` is idle
since TIME: nothing is queued and there is open work", whether a steward was listening, and the
suggest command.

The steward has "done something" when the period ends (work queued, the project marked quiet) or
when it is `asked` (a question filed, answered or not). A chat line or a mail reply alone is neither.
`steward_at` and `human_at` are set only after their send succeeds, so a failed send is retried at the
next evaluation.

### 4. Exempt projects

The human's "paused" and "finished for now" are one mark:

- `nw queue quiet P [--reason TEXT]` sets it. An unknown project is refused.
- `nw queue quiet P --off` removes it.
- `nw queue quiet` lists the marked projects and the open dry periods, and writes nothing.

The mark stays until removed. It records `at`, `by` and `reason`. Setting it ends the open period.

### 5. Dashboard

`dry_projects.section(cfg)` returns `[{project, since}]` for open periods with `human_at` set, leaving
out projects marked quiet since the last pass. The snapshot serves it as `dry`
(`dashboard/snapshot.py`, with `_safe` and the store's mtime in the signature). `home.js` shows one
short text in the head of the existing Queued panel: `Idle: boardwright since 08:00`, further projects
as `+N`, with the full list as its tooltip. It shows while the queue has rows and while it has none.
No new area is added and nothing moves. The text goes away when the period ends.

### 6. nw-steward

`skills/nw-steward/SKILL.md` gets a section **When the queue is empty**:

1. Tell the human in one line that the project's queue is empty.
2. Go on with preparation that needs no answer, and with bugs the human's standing orders already
   allow.
3. Put the choice of new work to the human as an ESC record (`nw queue escalate`), not only in chat.
4. One unanswered question never stops unrelated work.
5. Do not queue suggested work: only a person does. Run `nw queue quiet` only when the human said the
   project is paused or finished for now.

### Map changes

- `Dry project watch`: Tells the steward and you when a project's queue runs dry
  (new part, `in: Queue`, owns `src/nightwright/agentic/dry_projects.py`; uses Work suggestions,
  Questions, Ideas and specs, Queue and History; the Queue runs it and the Dashboard reads it)
- `_records.yaml`: add the record `Dry project note`, where `data folder`, fields
  `[dry since and what was sent, "quiet mark, by whom and why"]`

## Alternatives considered

- **An escalation record as the human notice** — it reads as a question that blocks and waits for an
  answer.
- **Ending the dry period when an escalation opens** — an answer that queues nothing would start the
  notices again, as often as the steward asks.
- **A new source in the dashboard's watcher** — mail to `human` already gives one notice per channel
  without reminders.
- **Judging the whole system's idleness** (SPEC-0829's clock) — misses one dry project while others
  are busy.
- **Mailing the steward only when it is listening** — a steward started later would never learn of it.

## Acceptance criteria

- [x] A project that meets §1 gets no mail before `after_min` minutes and exactly one steward mail at
      or after it, also while another project has running campaigns and no slot is free.
- [x] No period starts, and a running one ends, for a project with a queued, running or parked
      campaign, without work left (only generated follow-ups count as none), without queue work in
      30 days, or with a quiet mark.
- [x] No period starts while an escalation of the project is open. One that opens later does not end
      the period, and nothing is sent while it is open.
- [x] A steward's escalation that is answered with nothing queued leads to no further steward mail and
      no human mail.
- [x] The steward mail lists the entries of `suggest.view` for that project when there are any and is
      still sent when there are none or the view raises.
- [x] With a listening steward, exactly one mail to `human` follows `human_after_min` minutes after
      the steward mail if the project is still dry and no escalation was open or created since that
      mail, and none if the period ended first.
- [x] With no steward listening, the human mail is sent in the same evaluation as the steward mail.
- [x] Further ticks and a fresh process on the same data folder send nothing more in the same period.
- [x] A second dry period sends one new steward mail and, under the same rules, one new human mail.
- [x] The human mail carries no `noticed` channel and no `needs_reply`, and no escalation record is
      created.
- [x] `after_min: 0` sends nothing.
- [x] `nw queue quiet` sets, lists and removes the mark, refuses an unknown project, and does not
      change which campaigns are admitted.
- [x] The snapshot's `dry` section holds only projects whose human notice was sent and whose period
      is open, and the home page's Queued panel head names them.
- [x] The pass makes no model call and queues nothing.
- [x] `skills/nw-steward/SKILL.md` has the section of §6 with its five rules.
- [x] The system map holds the changes under Map changes and `python3 tools/system_map.py` exits 0.

## Test plan

- **Automated tests:** new `tests/test_dry_projects.py` with `pytestmark = pytest.mark.fast`, a
  temporary data folder and a fake clock passed as `now`:
  - one dry project while another project's campaigns fill every slot;
  - each false condition of §1, including a quiet (paused) project and an open escalation;
  - an escalation filed after the steward mail and answered with nothing queued: no further steward
    mail and no human mail, however long the clock runs; also one created and answered between two
    evaluations; one closed before the steward mail only delays it;
  - a listening steward (follower lock held): steward mail, then the human mail after the wait, and
    none when the period ended first;
  - no steward running: both mails in one evaluation;
  - repeated ticks and a reload send nothing more; a second dry period sends again;
  - suggestions present, absent and raising; `after_min: 0`; a failed send is retried;
  - a model runner and the queue's add functions replaced by stubs that fail when called;
  - `nw queue quiet` through the CLI runner;
  - `dry_projects.section` and the snapshot's `dry` key;
  - the head text of the Queued panel, built by a pure function in `home.js` and run with `node`
    (skipped without `node`, as `tests/test_temp_space_notice.py` does);
  - the nw-steward section's heading and rules.
- **Manual verification:** none before merge. `python3 tools/test_tiers.py --check` and
  `python3 tools/system_map.py` exit 0.
- **Regression guard:** `tests/test_dashboard_assets.py` and `tests/test_dashboard_layout.py` pass;
  the project's gates pass.

### Test record (2026-12-29)

- `uv run pytest -q tests/test_dry_projects.py` (new, fast tier): 81 passed.
- `uv run pytest -q tests/test_dashboard_assets.py`: 59 passed.
- `tests/test_dashboard_layout.py` on a worker (GATEJOB-5576): passed.
- `python3 tools/test_tiers.py --check`, `python3 tools/system_map.py`, `python3 tools/spec_lint.py`: exit 0.
- After the gate's finding on the conductor-role guard: `uv run pytest -q tests/test_conductor_role.py
  tests/test_dry_projects.py tests/test_machine_names.py tests/test_speed_caches.py
  tests/test_queue_suggest_integration.py`: 217 passed.
- After the gate's stale watermark expectation: `tests/test_dashboard_snapshot.py`,
  `tests/test_dry_projects.py` and `tests/test_dashboard_assets.py`: 193 passed. The system map's
  own lists of parts and records in `tests/test_system_map.py` gained the new ones; with
  `tests/test_dry_projects.py`: 254 passed. `tests/test_dashboard_layout.py` on a worker again
  (GATEJOB-5586): passed.
- The affected tests and the full suites were left to gating.

All tests named below are in `tests/test_dry_projects.py`.

- AC1: `test_one_steward_mail_after_after_min_while_other_projects_fill_the_slots`
- AC2: `test_no_period_starts_when_a_condition_is_false`, `test_a_running_period_ends_when_a_condition_turns_false`
- AC3: `test_no_period_starts_while_an_escalation_is_open`, `test_an_escalation_opened_later_keeps_the_period_and_holds_the_mail`
- AC4: `test_an_answered_steward_escalation_sends_nothing_again`
- AC5: `test_the_mail_lists_up_to_five_suggestions`, `test_the_mail_goes_without_a_list`
- AC6: `test_with_a_listening_steward_the_human_hears_after_the_wait`, `test_no_human_mail_when_the_period_ended_first`, `test_an_open_one_after_the_mail_holds_everything`
- AC7: `test_no_listening_steward_both_mails_go_at_once`
- AC8: `test_a_fresh_process_sends_nothing_more`
- AC9: `test_a_second_dry_period_sends_again`
- AC10: `test_with_a_listening_steward_the_human_hears_after_the_wait`
- AC11: `test_after_min_zero_sends_nothing_and_drops_the_periods`, `test_after_min_zero_from_the_start_writes_no_store`
- AC12: `test_quiet_sets_lists_and_removes_the_mark`, `test_quiet_refusals`, `test_quiet_does_not_change_admission`;
  the conductor-role check: `tests/test_conductor_role.py::test_queue_quiet_is_checked_only_when_it_changes_a_mark`
- AC13: `test_the_section_holds_only_told_open_periods`, `test_the_queued_panel_head_names_the_idle_projects`
- AC14: `test_no_model_call_and_nothing_queued`
- AC15: `test_the_steward_skill_says_what_to_do`
- AC16: `test_the_system_map_holds_the_watch`; `tests/test_system_map.py::test_own_map_loads_and_holds_the_named_parts`
  and `::test_the_repositorys_own_list_of_records`

### As shipped

- `nw queue quiet P` and `--off` are queue writes under the conductor-role guard (SPEC-0888's
  `GUARDED` list): an agent session that lost the role, or acts as `conductor` without holding it,
  is refused; a steward is not. The bare listing is not checked.
- "The runner's log" is the runner journal: kind `dry_failed`, once per process and problem.
- `nw queue quiet` knows the registered projects and those a campaign or the store already names,
  so a project without a steward address can be marked too. `--off` on an unmarked project says so
  and succeeds.
- The steward mail carries the `nw queue suggest` command also when it has no list.
- A spec or campaign state that cannot be parsed counts as unreadable, like a failed read: the
  watch changes and sends nothing until it is mended.
- The idle text is last in the Queued panel head. `worknames.js` now exports its `hm`.

## Rollout / migration

No migration: the store is created at the first pass. The watch is on by default. At the first pass
every project that is already dry starts its period then, so nothing is sent for 30 minutes.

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
