---
id: SPEC-0792
title: A steward that stops watching its mailbox while campaigns are open or parked is noticed and woken
short_title: "Wake a steward that stops watching"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
source_idea: IDEA-1844
parent: none
tags: [agentic, queue, dashboard]
depends_on: [SPEC-0778]
---

## Context

On 2026-12-27 the boardwright steward chose not to re-arm its mailbox watch after 01:27 while four
campaigns were parked. Nothing noticed for more than six hours.
[SPEC-0718](./0718-a-question-to-a-steward-nobody-is-running-for-is.md) acts only on a message:
`nw mailbox send` wakes an unfollowed steward, and the runner hands an unanswered park question to
the human. A steward that stops watching while nothing is being asked raises nothing.

Two things make silence easy. The session's Monitor ends every 30 minutes, and `nw mailbox follow`
exits on every code change
([SPEC-0231](./0231-followers-exit-on-code-change-sessions-re-arm.md)). Each end needs the session
to start the watch again. The Monitor's time limit belongs to the harness; the exit on a code change
is ours.

## Goals / Non-goals

**Goals**
- A live steward session whose mailbox nobody follows, while its project has campaigns, is woken.
- If the mailbox stays unfollowed, the human sees one dashboard item, which goes away by itself.
- A code change no longer ends the mailbox follower when the new code can safely take over.
- The steward skill says never to stop the watch while campaigns are open or parked.

**Non-goals**
- Starting a steward session, or restarting a dead one.
- Stewards on another host (`steward:<P>@<host>`).
- Sessions that register no session id and `claude_pid` (they are not registered steward sessions).
- The harness's own time limit on a Monitor.
- The event follower (`nw queue events --follow`): it still exits on a code change.
- Changing what SPEC-0718 does with park questions.

## Decision

The runner tick watches every local steward mailbox. A **lapse** is: the project has a campaign in a
non-terminal state, a steward session of the project is alive, and nobody follows its mailbox. After
300 s of lapse the tick wakes the session through herdr. After 900 s it opens one human-only
escalation for the project, and withdraws it when the lapse ends.

`nw mailbox follow` restarts itself in place on a code change when a preflight of the new code
passes, and prints a `code_reloaded` line. Otherwise it exits with `code_changed` as before. This
amends SPEC-0231 for mailbox followers only.

## Design

### 1. Detecting a lapse

New `agentic/steward_watch.py` with `tick(cfg, now=None)`, called from the runner tick next to
`steward_questions.tick`, outside any item lock. It imports no herdr module (SPEC-0361). For each
steward address `steward:<P>`, a lapse holds when all of these are true:

- A campaign of `<P>` is not in `store.TERMINAL_STATES`. A campaign without a project counts for the
  internal project, as in SPEC-0718.
- **Registered:** a row of `conductor_cost.sessions(cfg, "steward:<P>")` has a live `claude_pid`.
  `mailbox.follow` now also records `claude_start_ticks` (refreshed with `claude_pid`); a row whose
  stored ticks differ from the process's is dead, so a reused pid does not count. A row without
  ticks is judged by the pid alone.
- **Unfollowed:** `events.reader_holder(cfg, "mailbox:steward:<P>")` is None.

The episode state is kept in `<data_dir>/agentic/steward_watch.json`:
`{"steward:<P>": {"since", "tried_at", "woken_at", "why", "escalation_id"}}`. `since` is the first
tick that saw the lapse. A tick that sees no lapse deletes the entry, after withdrawing its open
record (§3). A normal re-arm takes seconds, well inside 300 s. A failure is journaled
(`steward_watch_failed`), stops nothing else in the tick and is retried on the next one. The watch
runs only while a runner ticks.

New settings in `agentic.events`, read through `events.settings`:

- `steward_unfollowed_s` (300): lapse age before the wake; `0` turns the whole watch off.
- `steward_unfollowed_item_s` (900): lapse age before the item; `0` files no item. A value below
  `steward_unfollowed_s` acts as that value.

### 2. Waking the session

At `steward_unfollowed_s` the tick runs a new hidden command in a child process,
`nw mailbox wake --to steward:<P> --json` (30 s timeout), which prints `{woken, why}`. The child
imports herdr; the runner does not. Until one wake succeeds, the tick retries at most once per 60 s
(a session in the middle of a turn is not typed into). After a success there is no second wake in
that episode.

`steward_wake.wake` gets an optional `line` (with `msg_id` optional). All its existing checks stay:
`agentic.steward_wake`, the placement of the last follower, a live registered pid in the pane, and
an `idle` or `done` agent. The line typed is:

`nw: nobody is following steward:<P> while campaigns are open or parked. Arm the mailbox follower (/nw-steward) and keep it armed.`

The runner is a systemd unit without herdr's environment. So `conductor_cost.record_herdr_pane`
also stores `socket_path` (`HERDR_SOCKET_PATH`) and `herdr_bin` (`shutil.which("herdr")`) in the
placement, and `nw mailbox wake` builds the herdr client's environment from them: `HERDR_ENV=1`, the
socket path, and the binary's directory added to `PATH`. A placement without them (written by an
older follower) uses the command's own environment, and the reason is reported. The wake inside
`nw mailbox send` is unchanged.

### 3. The dashboard item

At `steward_unfollowed_item_s` the tick files one escalation with `plan_escalate` /
`apply_escalate`: no campaign, `project=<P>`, `frm="conductor"`, `kind="steward_unwatched"`,
`topic="scope"` (human-only, never times out or auto-applies) and `another=True`. It appears under
"Needs you" through the existing escalation card, and in `nw escalations list`. It sets neither
`campaign` nor `campaigns`, so it hides no park card.

The question says how long nobody has followed the mailbox, lists the non-terminal campaigns with
their states, gives the last wake result, and says to run `/nw-steward` in the steward session. Its
options are "I will get the steward watching again" and "leave it until the mailbox is followed
again". There is no recommendation. The text is written once, at filing.

- One record per episode: after filing, `escalation_id` is set and nothing more is filed until the
  entry is deleted, also when the human answered or withdrew the record.
- When the lapse ends (the mailbox is followed again, the session is gone, or no campaign is left),
  an open record is withdrawn by the tick with a reason that says which.
- An answered record needs nothing carried out. The conductor records it as for any question without
  a campaign ([SPEC-0766](./0766-an-answer-the-human-gives-on-the-dashboard-is.md)).

### 4. The follower survives a code change

`mailbox.follow` takes an optional `preflight` callable (default None, which keeps today's
behavior). On a change it asks to restart only when all of these hold:

1. the diff did not fail;
2. `pyproject.toml` is not among the changed paths (dependencies may need a sync);
3. the preflight passes: a child process
   `sys.executable -m nightwright <global options> mailbox list --to <addr> --json`, in the same
   environment, exits 0 within 60 s. It loads the new code and the config, and moves no cursor.

It then prints one `code_reloaded` line (same fields as `code_changed`, including `skills_changed`),
releases the reader lock and returns a restart result. `cli_mailbox.mailbox_follow` re-executes
`sys.executable -m nightwright <same arguments>` with `os.execv`: same pid and stdout, so the
Monitor keeps running, and the persisted cursor resumes. If `execv` raises, or any condition above
fails, the follower prints `code_changed` and exits 0. `--no-code-watch` is unchanged.

`code_reloaded` is added to the event schema tables in `events.py` with the same required and
optional keys as `code_changed`; like it, it is never appended to `events.jsonl`.

### 5. Skills

`skills/nw-steward/SKILL.md`, step 3:

- "Never stop the mailbox watch, and never leave it ended, while the project has a campaign that is
  open or parked, also when you are waiting for the user. When the Monitor ends, arm it again in the
  same turn."
- `code_reloaded` means the follower restarted itself: do not arm another; re-read the skills named
  in `skills_changed`. `code_changed` still means re-arm at once.

`skills/nw-conduct/SKILL.md`: a `steward_unwatched` record is the human's; do not answer it, and once
it is answered record it as applied with nothing to carry out.

## Alternatives considered

- **A card computed by the dashboard, with no record.** Lost: it needs new card code and would be
  missing from `nw escalations list` and from the event stream that notifies.
- **Let the runner call herdr itself.** Lost: the queue loop never imports herdr (SPEC-0361).
- **Watch from `nw herdr watch`.** Lost: that process is optional and stops with its session.
- **Always restart the follower on a code change.** Lost: broken code or a new dependency would kill
  the follower with no line telling the session why.
- **Keep the `code_changed` type for a restart.** Lost: the skill tells the session to re-arm on it,
  and a second follower fails on the reader lock.

## Acceptance criteria

- [x] With a non-terminal campaign, a live registered steward session and no follower, a lapse of
      300 s runs one wake; a shorter lapse runs none.
- [x] No lapse is recorded when the mailbox is followed, the project has only terminal campaigns, no
      session is registered, its pid is dead or its start ticks differ, or
      `steward_unfollowed_s` is 0.
- [x] A failed wake is retried no sooner than 60 s later; after a successful one there is no other in
      the same episode.
- [x] `nw mailbox wake`, run without herdr's environment, uses the placement's socket and binary,
      types the §2 line only when every `steward_wake` check passes, and reports why when it does not.
- [x] A lapse of 900 s files exactly one human-only `steward_unwatched` escalation per project; it
      shows under "Needs you" and hides no park card.
- [x] The record is withdrawn on the next tick once the mailbox is followed, the session is gone or
      no campaign is left; after a human answer or withdrawal no second one is filed in that episode;
      a new lapse can file again.
- [x] The watch changes no campaign's state or park, a failure in it does not stop the tick, and
      importing it loads no herdr module.
- [x] On a safe code change `nw mailbox follow` prints `code_reloaded` with `skills_changed`, keeps
      its pid, and delivers a message sent afterwards, without repeating earlier ones; with a failed
      diff, a changed `pyproject.toml`, a failing preflight or a failing `execv` it prints
      `code_changed` and exits 0.
- [x] Both skills say what §5 says.
- [ ] (post-merge) A live steward session whose follower was stopped is woken by the runner through
      herdr and arms the follower again. Check: in a steward pane confirm its entry in
      `herdr_panes.json` has `socket_path` and `herdr_bin`, stop its follower while a campaign of the
      project is open, wait 300 s and see the §2 line submitted and the follower armed.

## Test plan

- **Automated tests:**
  - New `tests/test_steward_watch.py`, with `pytestmark = pytest.mark.fast`, a temporary data dir,
    an injected clock, an injected wake runner and a fake herdr client: each lapse condition and its
    absence; wake timing, retry and single success; the placement's `socket_path` and `herdr_bin`
    reaching the client's environment, and a placement without them; item filing, its text and
    options, one per episode, each withdrawal reason, answered and hand-withdrawn records, a second
    episode; `steward_unfollowed_item_s` 0 and below the wake value; `build_inbox` lists the record
    and keeps the park cards; campaign state unchanged; a failing wake runner is journaled;
    `follow` with each unsafe condition and `cli_mailbox` with a raising `execv`; both skills'
    wording.
  - New `tests/test_mailbox_follow_reload_e2e.py`, with `pytestmark = pytest.mark.integration`:
    copy `src/nightwright`, `pyproject.toml` and `skills` into a temporary git repo, run
    `nw mailbox follow` from it as a subprocess on a temporary data dir, commit a change under
    `skills/` and `src/`, and assert the `code_reloaded` line, the same live pid and delivery of one
    later message. Then commit a module that fails to import and assert `code_changed` and exit 0.
    Waits use `tests/waits.py`.
  - `tests/test_herdr.py`: add `steward_watch` to
    `test_queue_runner_runproc_never_import_herdr`.
  - `tests/test_agentic_mailbox.py` and `tests/test_steward_questions.py` pass.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none before merge; the live herdr check is the post-merge criterion.
- **Regression guard:** the project's gates pass.

### Test record (2026-12-27)

`uv run pytest -q` on `tests/test_steward_watch.py`, `tests/test_mailbox_follow_reload_e2e.py`,
`tests/test_herdr.py`, `tests/test_herdr_autowatch.py`, `tests/test_agentic_mailbox.py`,
`tests/test_steward_questions.py`, `tests/test_agentic_events.py`, `tests/test_cli_startup.py`,
`tests/test_console_piped.py`, `tests/test_speed_caches.py` and `tests/test_test_waits.py`: all
passed (two opt-in tests that need a real herdr are skipped). `python3 tools/test_tiers.py --check`
and `python3 tools/spec_lint.py` exit 0. The affected tests were left to gating. No manual step
before merge; the post-merge criterion is not run.

After the first gate run, `_reexec`'s raw write of the follower line was listed in
`tests/test_rich_output_guard.py` (3 passed). The gate's affected selection was then run to the end:
8580 passed, 7 skipped, 3 failed. The three (two in `tests/test_dashboard_server.py`, one in
`tests/test_dashboard_roadmap.py`, each a 304 where a 200 was expected) passed when run again alone
on a less loaded machine.

After the review, `tests/test_steward_watch.py`, `tests/test_mailbox_follow_reload_e2e.py`,
`tests/test_agentic_mailbox.py`, `tests/test_steward_questions.py` and `tests/test_rich_output_guard.py`: 279
passed.

- AC1: `tests/test_steward_watch.py::test_wake_runs_at_300s_and_not_before`,
  `tests/test_steward_watch.py::test_a_delay_shorter_than_the_tick_interval_still_wakes_and_files`
- AC2: `tests/test_steward_watch.py::test_no_lapse_is_recorded`,
  `tests/test_steward_watch.py::test_an_older_dead_row_does_not_hide_a_live_session`
- AC3: `tests/test_steward_watch.py::test_failed_wake_retries_after_60s_and_success_is_final`
- AC4: `tests/test_steward_watch.py::test_wake_command_uses_the_placement_socket_and_binary`,
  `tests/test_steward_watch.py::test_wake_command_types_nothing_and_says_why`,
  `tests/test_steward_watch.py::test_wake_command_reports_an_older_placement`
- AC5: `tests/test_steward_watch.py::test_item_at_900s_with_its_text_and_options`,
  `tests/test_steward_watch.py::test_item_shows_under_needs_you_and_hides_no_park_card`,
  `tests/test_steward_watch.py::test_item_delay_settings`,
  `tests/test_steward_watch.py::test_each_project_gets_its_own_record`
- AC6: `tests/test_steward_watch.py::test_record_is_withdrawn_when_the_lapse_ends`,
  `tests/test_steward_watch.py::test_no_second_record_in_an_episode_but_one_in_the_next`,
  `tests/test_steward_watch.py::test_a_gap_in_ticking_files_nothing_after_the_record_was_closed`
- AC7: `tests/test_steward_watch.py::test_the_watch_changes_no_campaign`,
  `tests/test_steward_watch.py::test_a_failing_scan_is_journaled_and_retried`,
  `tests/test_steward_watch.py::test_importing_the_watch_loads_no_herdr_module`
- AC8: `tests/test_mailbox_follow_reload_e2e.py::test_follower_restarts_in_place_then_exits_on_broken_code`,
  `tests/test_steward_watch.py::test_unsafe_change_exits_with_code_changed`,
  `tests/test_steward_watch.py::test_cli_reexecutes_or_says_code_changed`,
  `tests/test_steward_watch.py::test_cli_follow_passes_the_preflight_unless_the_watch_is_off`
- AC9: `tests/test_steward_watch.py::test_skills_say_what_the_spec_says`

### As shipped

As designed, with these additions from the spec review:

- The tick looks at the union of the projects with non-terminal campaigns, the state file's entries
  and the open `steward_unwatched` records. An open record is found by kind and project: it is
  adopted into a lapse's entry instead of filing a second one, and withdrawn when its project has no
  lapse, with or without an entry, also when `steward_unfollowed_s` is 0.
- An entry also holds `seen_at`. One not seen for more than `steward_unfollowed_s`, and at least
  60 s, starts its timer again: `since`, `tried_at`, `woken_at` and the last wake result are new.
  Its `escalation_id` is kept, also when that record was answered or withdrawn, so a gap files no
  second record; only a tick that sees the lapse end drops it. A runner tick held longer than that
  (a long close gate) therefore delays the wake. The 60 s floor keeps a delay shorter than the
  tick interval from restarting the timer on every tick.
- The `-m nightwright` child processes (wake, preflight, restart) also get `-P`, so the steward's
  working directory is not on `sys.path`.

```nw-picture
part: Questions
pictures:
  - type: order of events
    title: While work is open, a steward that stops watching is woken
    actors: [Queue, Steward session, You]
    steps:
      - {at: Steward session, says: stops watching its mailbox}
      - {from: Queue, to: Steward session, says: "if 5 minutes pass, types a line in its herdr pane", mark: new}
      - {from: Queue, to: You, says: "if 15 minutes pass, asks one question", mark: new}
      - {at: Queue, says: "if watched again, withdraws the question", mark: new}
```

## Rollout / migration

No data migration: the state file and the placement keys are new and optional. Followers running at
merge time are old code, so they exit with `code_changed` once; `skills_changed` has `nw-steward`, so
their sessions re-read the skill and re-arm. A placement gets its herdr keys at that re-arm.

## Split remainders

None.

## Post-merge checks

- AC10 — pending — IDEA-1844-20261227-0e1e — in a steward pane confirm its entry in `herdr_panes.json` has `socket_path` and `herdr_bin`, stop its follower while a campaign of the project is open, wait 300 s and see the §2 line submitted and the follower armed.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
