---
id: SPEC-0863
title: "nw queue events is scoped to the session's project"
short_title: "Queue events scoped by project"
status: done
owner: user
kind: feature
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2146
parent: none
---

## Context

`nw queue events` (`src/nightwright/agentic/cli_conduct.py`) returns every project's events to
any caller. It has no project filter and does not know who asks. A steward has its own mailbox,
but a session that helps a project without being its running steward has no scoped watch. It
polled `nw queue events --since` with a hand-written filter, and boardwright's questions reached
a Meta-Tools session. `--follow` also needs `--for NAME`, a reader with a cursor and an exclusive
lock, so it does not suit several helper sessions.

This change stops mistakes. It is not a security boundary: the files are readable by the same
user.

```nw-picture
part: Command line and terminal app
picture: none
```

## Goals / Non-goals

**Goals**

- `nw queue events` and `nw escalations list` show one project by default.
- One command gives a helper session a long-running watch of its project.
- The conductor and a human can still see everything, by asking.
- The dashboard, the terminal app, the watchdog and scripts keep working.

**Non-goals**

- Access control. Any process of this user can still read the files or set the variables.
- `nw queue conduct-status`, `nw queue list`, `nw queue watch`, `nw campaign …`,
  `nw mailbox …` and `nw escalations show`: status and addressed reads, unchanged.
- Resume conflicts between the conductor and another session. The idea reports that the second
  resume was refused, which is right.

## Decision

The two commands resolve the caller's scope. A session has one project: the project of its
steward address, else the registered project of its checkout. It sees that project's events plus
runner and watchdog health, and naming another project is refused with the reason. All projects
need `--all-projects`, which only the conductor and a non-agent caller get. Naming one campaign
with `--campaign` gives that campaign's events, whatever its project. The helper watch is
`nw queue events --follow` without `--for`: no cursor, no lock.

The filter is in the command layer only. The dashboard, the terminal app, the watchdog and
federation read the log in-process and do not change.

## Design

### Who is asking (`src/nightwright/agentic/cli_scope.py`, new)

- **Address:** `NW_MAILBOX_ADDR` when it is `conductor` or `steward:<P>`, else the reader that
  `CLAUDE_CODE_SESSION_ID` is registered as (`cli_campaign._session_reader`).
- **Session project:** `<P>` of a steward address; otherwise the registered project whose root
  is the main working tree of the current directory's repository (a linked or campaign worktree
  counts as its repository). Move this lookup out of `chat_question_guard._project` into a
  shared function that both use. Outside a repository, or in an unregistered one, there is none.
- **Agent session:** any of `CLAUDECODE`, `CURSOR_AGENT`, `CLAUDE_CODE_SESSION_ID`,
  `CURSOR_CONVERSATION_ID`, `PI_SESSION_ID`, `NW_PERSONA`, `NW_PERSONA_RUN`, `NW_CAMPAIGN`,
  `NW_RUN_ID` is set, or there is a `conductor` or `steward:` address. Every other caller counts
  as a human (terminal, pipe or script).
- **Post-merge command check:** it is not a session. `postcheck._command_env` sets
  `NW_EVENT_SCOPE=all`, which `cli_scope` reads before anything else (before the address, the
  agent variables and the checkout): without `--project` or `--campaign` the command gets every
  project, as today, and prints no stderr line. With `--project` or `--campaign` it gets what was
  named, without a refusal. This holds whatever identity the queue runner was started with.

### Which scope (`events` history, `events --follow`, `escalations list`)

Both commands get `--project NAME` and `--all-projects` (together: usage error; an unregistered
name: error).

| Call | Conductor | Agent with a project | Agent without one | Not an agent |
|---|---|---|---|---|
| no flag | its checkout's project; without one, error naming the flags | that project | error: name one with `--project` | its checkout's project; without one, all (as before) |
| `--project P` | P | P only if it is its own, else refused | P | P |
| `--all-projects` | all | refused | refused | all |

A refusal exits non-zero, prints nothing on stdout and says which project the session belongs to,
why, and that `--campaign ID` reads one campaign.

`events --campaign CID` replaces the project scope: it returns that campaign's events only, for
any caller, in history and in the reader-less watch. That is how the asker of work in another
project (a repair of jerome asked for by Meta-Tools) follows it.

When the result is narrowed to a project and the caller is an agent session or stderr is a
terminal, one stderr line names the project and `--all-projects`. Scripts and post-merge command
checks get no extra output. stdout formats do not change.

### Which events belong to a project

An event's project is the first of: its `project` key; the `project` of its campaign's state;
the `project` of its escalation record (`data.escalation_id`); for a `message`, the `<P>` of a
`steward:<P>` sender (`data.from`). `nw mailbox send` of a message without a campaign sets the
event's `project` to the recipient's `<P>` when the recipient is `steward:<P>`, else to the
sender's. A message between two stewards is therefore in the recipient's view only; events
written before this change are assigned by the sender.

A project view holds the events of that project plus the health types, whatever their project:
`runner_dead`, `lease_stale`, `runner_journal_silent`, `runner_draining`,
`runner_config_invalid`, `temp_pressure`, `private_tmp_off`, `worker_drained`, `worker_updated`,
`worker_update_failed`, `host_unreachable`, `host_reachable`, `host_cursor_reset`,
`code_changed`, `code_reloaded`. Health events may mention another project's campaign ids.
Every other event without a project (`conductor_ping`, `conductor_unresponsive` and the like)
is only in the all-projects view. `--campaign` applies no health events.

The project filter and `--campaign` apply before `--tail`, so `--tail N` returns the last N
events of the view.

### The helper watch

`nw queue events --follow` (no `--for`) is today a usage error. It becomes the watch:

- one line per event (JSON, or `--text`), for the resolved scope; `--type`, `--campaign`,
  `--project` and `--all-projects` apply;
- starts at now; `--since ID` starts after ID (to re-arm without a gap); `--from-start` replays;
- no reader name, cursor, lock, quiet digest or session registration, so any number run beside
  the steward and the conductor;
- exits with the `code_changed` line, or when its parent goes away, as other followers do;
- `--tail` and `--ack` are usage errors.

### `--follow --for NAME`

`--for conductor` is the conductor's watch and is itself the explicit request for all projects,
so armed conductors keep working. It is refused for a session with a `steward:` address. A
session known only by its checkout may use it: a hand-started conductor is exactly that until
its first follow registers it. Any other reader name is scoped by the table; its cursor moves
past events outside the scope. `--campaign` with `--for` is a usage error. `--ack` without
`--follow` is unchanged.

### `nw escalations list`

The same table picks the records by their `project`. A session with a `steward:` address also
sees records it asked (`by` or `askers` holds its address), so answers to questions about another
project still reach it. Records with no project are otherwise only in the all-projects view.
The stderr line also says how many records of this listing the scope hid.

### Skills and wiring

- `skills/nw-steward/SKILL.md` and `skills/nw-orient/SKILL.md` name
  `nw queue events --follow --text` as a project session's watch, `--campaign` for work asked of
  another project, and say not to poll `nw queue events --since`.
- `skills/nw-steward/SKILL.md` arms the mailbox Monitor before `nw escalations list` (the follow
  registers the session as `steward:<P>`), so catch-up also lists the records the steward asked
  about another project. A steward that is not Claude Code is not registered and prefixes that
  read with `NW_MAILBOX_ADDR=steward:<P>`.
- `skills/nw-conduct/SKILL.md` arms its Monitor before its first history or escalation read (the
  follow registers the session), puts `--all-projects` on `nw queue events` history reads and
  `nw escalations list`, and names the helper watch for non-conductor sessions. A conductor that
  is not Claude Code (nw registers only `CLAUDE_CODE_SESSION_ID`) prefixes those reads with
  `NW_MAILBOX_ADDR=conductor`; the skill's "Never prefix a command" rule is reworded to say it
  applies to Claude Code, whose allow rules it is about.
- `completion.py` classifies the new options.

## Alternatives considered

- **A filter option only, all projects by default** — the mistake stays possible.
- **A new command `nw queue follow-project`** — `nw queue watch` already means the dashboard
  view, and `events --follow` already is the stream.
- **A reader name per helper session** — cursors and locks to manage for a watch that needs
  neither.
- **Refuse `--campaign` of another project unless nw recorded who asked** — no such record
  exists for every case, and naming one campaign is already deliberate.
- **Filter in `events.read_since`** — would change the dashboard, watchdog and federation.

## Acceptance criteria

- [x] For an agent session with `NW_MAILBOX_ADDR=steward:A`, one registered as `steward:A`, and
      one with only a checkout of A (a linked worktree included), history and the watch return
      A's events and the health events, and no event of project B nor a `conductor_ping`.
- [x] A steward address wins over the checkout's project.
- [x] An event without a `project` key is assigned by its campaign, its escalation record or its
      steward sender. A new campaign-less message to `steward:A` carries `project` A; one from
      `steward:B` to `steward:A` is in A's view and not in B's; one from `steward:B` to a
      non-steward carries `project` B.
- [x] A session marked only by `PI_SESSION_ID`, and one marked only by
      `CURSOR_CONVERSATION_ID`, counts as an agent session.
- [x] `nw queue events` run with the post-merge command environment from a project worktree
      returns every project's events, with empty stderr, also when the parent environment holds a
      steward address.
- [x] Such a session is refused `--project B` and `--all-projects`, in history, the watch and
      `escalations list`: non-zero exit, empty stdout, the reason on stderr.
- [x] An agent session with no project gets an error naming `--project`; `--project A` then
      works.
- [x] A conductor session and a non-agent caller get every project with `--all-projects`.
- [x] A non-agent caller outside any project gets every project without a flag; inside a
      project's checkout it gets that project, with no stderr line when stderr is not a
      terminal.
- [x] `--campaign` of a campaign of B, from a session of A, returns that campaign's events only,
      in history and in the watch.
- [x] `--tail N` returns the last N events of the scoped view.
- [x] Two reader-less watches run at once while another process holds the `conductor` reader
      lock; each prints one line per event of its scope, and no cursor, lock or session row is
      written by them.
- [x] The watch starts at now, `--since ID` starts after ID, and `--tail` or `--ack` with it is
      a usage error.
- [x] `--follow --for conductor` delivers every project as before and is refused for a steward
      address; another reader name is scoped.
- [x] `escalations list` follows the same scope, keeps records the steward asked about another
      project, and reports the number hidden.
- [x] The three skills name the commands described under *Skills and wiring*, and nw-steward and
      nw-orient say not to poll the raw stream.
- [x] In nw-steward the mailbox Monitor step comes before the `nw escalations list` read, and a
      steward that is not Claude Code is told to prefix that read.
- [x] nw-conduct tells a conductor that is not Claude Code to prefix its reads with
      `NW_MAILBOX_ADDR=conductor`, and its "Never prefix a command" rule says it applies to
      Claude Code.

## Test plan

- **Automated tests:** new `tests/test_agentic_event_scope.py`, with
  `pytestmark = pytest.mark.fast`. It registers two temporary projects with git checkouts (one
  with a linked worktree), writes events and escalation records for both plus health and
  project-less ones, and drives the commands through `CliRunner` with the environment and
  current directory of each caller in the table. An autouse fixture clears `NW_EVENT_SCOPE`,
  `NW_MAILBOX_ADDR` and every agent variable first. It covers every acceptance criterion but the
  three about the skills; the watch cases use `follow`'s `max_events` / `stop` hooks and
  `tests/waits.py`. Among its cases:
  - a session marked only by `PI_SESSION_ID` and one marked only by `CURSOR_CONVERSATION_ID` are
    refused `--all-projects`;
  - the environment built by `postcheck._command_env`, over a parent environment holding a
    steward address, run from a project's linked worktree, returns every project's events
    (a `conductor_ping` included) with empty stderr;
  - a campaign-less message between two stewards is in the recipient's view only.
- The skill criteria: assertions in the same module that the three `SKILL.md` files hold the
  command strings, that nw-steward's Monitor step precedes its escalation read, and that the
  prefix rules read as described.
- **Regression guard:** run `tests/test_agentic_events.py`, `tests/test_agentic_quiet.py`,
  `tests/test_agentic_escalations_cli.py`, `tests/test_agentic_escalation_timeout.py`,
  `tests/test_herdr_autowatch.py`, `tests/test_identity_documents.py`,
  `tests/test_dashboard_inbox.py`, `tests/test_skill_note.py`,
  `tests/test_unmerged_spec_names.py`, `tests/test_work_names_messages.py`,
  `tests/test_postmerge_checks.py` and `tests/test_postmerge_run_e2e.py`. `tests/conftest.py` adds `NW_EVENT_SCOPE` to the variables
  it clears, so a post-merge check that runs tests does not widen their scope. Where one of them
  relied on unscoped output while setting an agent variable, it passes `--all-projects` as the
  conductor or clears the variable.
- `python3 tools/test_tiers.py --check` exits 0, and `python3 tools/spec_lint.py` exits 0.
- The project's gates pass.

### Test record (2026-12-28)

- AC1: `tests/test_agentic_event_scope.py::test_a_session_of_a_project_sees_it_and_the_health_events` (with test_health_types_are_in_every_view)
- AC2: `tests/test_agentic_event_scope.py::test_a_steward_address_wins_over_the_checkout`
- AC3: `tests/test_agentic_event_scope.py::test_a_session_of_a_project_sees_it_and_the_health_events` (campaign, record and sender events), test_new_mail_without_a_campaign_belongs_to_a_steward
- AC4: `tests/test_agentic_event_scope.py::test_each_agent_variable_makes_an_agent_session`
- AC5: `tests/test_agentic_event_scope.py::test_a_post_merge_command_check_reads_every_project`
- AC6: `tests/test_agentic_event_scope.py::test_another_project_is_refused`
- AC7: `tests/test_agentic_event_scope.py::test_an_agent_without_a_project_must_name_one`
- AC8: `tests/test_agentic_event_scope.py::test_conductor_and_non_agent_get_every_project`, test_escalations_list_is_scoped_and_counts_the_hidden
- AC9: `tests/test_agentic_event_scope.py::test_non_agent_without_a_flag`
- AC10: `tests/test_agentic_event_scope.py::test_campaign_reads_one_campaign_of_another_project`
- AC11: `tests/test_agentic_event_scope.py::test_tail_is_of_the_scoped_view`
- AC12: `tests/test_agentic_event_scope.py::test_two_watches_run_beside_a_held_conductor_reader`
- AC13: `tests/test_agentic_event_scope.py::test_watch_starts_now_or_after_since`, test_watch_delivers_what_arrives_after_it_started
- AC14: `tests/test_agentic_event_scope.py::test_the_conductor_watch_delivers_every_project`, test_the_conductor_watch_is_refused_for_a_steward, test_another_reader_is_scoped_and_its_cursor_moves_on
- AC15: `tests/test_agentic_event_scope.py::test_escalations_list_is_scoped_and_counts_the_hidden`
- AC16: `tests/test_agentic_event_scope.py::test_the_skills_name_the_watch_and_forbid_polling`
- AC17: `tests/test_agentic_event_scope.py::test_the_steward_arms_its_monitor_before_reading_escalations`
- AC18: `tests/test_agentic_event_scope.py::test_the_conductor_skill_reads_every_project`

Run and passing (2330 tests): `uv run pytest -q -n 6` on the new module, every file of the
regression guard above, `tests/test_completion.py`, `tests/test_skills.py`,
`tests/test_agentic_conduct_cli.py`, `tests/test_agentic_followers.py`,
`tests/test_agentic_ping.py`, `tests/test_agentic_campaign_cli.py`,
`tests/test_agentic_drain_signal.py`, `tests/test_conductor_liveness.py`,
`tests/test_agentic_mailbox.py`, `tests/test_cli_startup.py`, `tests/test_main_dirty_plan.py` and
`tests/test_chat_question.py`. `python3 tools/test_tiers.py --check` and
`python3 tools/spec_lint.py` exit 0. A smoke run of `uv run nw escalations list` in the campaign
worktree was narrowed to Meta-Tools, and `--all-projects` was refused. The affected tests are left
to gating.

After the first gate run: `uv run pytest -q -n 6` on the 46 test files that read the nw-conduct,
nw-steward or nw-orient skill (the new module, `tests/test_skills.py` and
`tests/test_agentic_conductor_guard.py` among them) reported one failure in
`tests/test_steward_questions.py`, fixed above; that file, the new module, `tests/test_skills.py`
and the guard file then passed.

After the second gate run: `test_health_maps_conductor_and_held_stewards` now expects a lag of 4.
`uv run pytest -q -n 6` on that file, the new module, the Test plan's regression guard and the
other changed test files passed (1656 tests).

### As shipped

- **Steward mail is new in the event log.** Only mail to the conductor was mirrored, so a message
  between stewards had no event to show. A message to a steward without a campaign is now a
  `message` event too, with `data.to`. `events.follow` leaves it out unless the reader's scope
  picks it, so the conductor's watch delivers what it did before. History,
  `conduct-status` recent events and the terminal app's event list can show it.
- A follower's `lag` counts steward mail until the follower moves past it.
- A steward's event views also hold the events of escalation records it asked (`by` or `askers`),
  so an answer about another project reaches its watch.
- `--campaign` with `--project` or `--all-projects` is a usage error, and so is `--for conductor`
  with `--project`.
- A registered project root that is itself a linked worktree counts as its repository. Under
  `uv run nw` in a nightwright worktree, Meta-Tools is registered at that worktree. A project
  whose root cannot be resolved (a wrong `nw_checkout`) is skipped, not an error.
- The shared checkout lookup is `cli_scope.repo_project`.
- Skills: nw-conduct arms its Monitor as step 3 and reads escalations in step 4, and also tells a
  session that is not the conductor not to poll. nw-steward's steps 2 and 3 changed places.
- Tests: `tests/conftest.py` also clears `CURSOR_AGENT`, `NW_CAMPAIGN` and `NW_RUN_ID`. In
  `tests/test_agentic_events.py` the assertion that `--follow` without `--for` is a usage error now
  uses `--follow --ack`, because the Decision makes the former the helper watch. One conductor
  read in `tests/test_agentic_escalations_cli.py` and one in `tests/test_steward_questions.py`
  pass `--all-projects`, and three test helpers run from their temporary directory so a checkout
  does not narrow their reads.

## Rollout / migration

No data moves. A conductor or steward that is already running picks up the new skills when its
follower reports `code_changed`; until it adds `--all-projects`, a conductor's history reads are
narrowed and the stderr line says so. Its armed `--follow --for conductor` is unaffected.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass; the project's gates pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
