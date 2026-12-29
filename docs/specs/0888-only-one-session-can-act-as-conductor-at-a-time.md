---
id: SPEC-0888
title: "Only one session can act as conductor at a time"
short_title: "One conductor at a time"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2189
parent: SPEC-0865
kind: feature
depends_on: [SPEC-0874]
tags: [queue, conductor]
---

## Context

The only lock of the conductor's role is the follower's reader lock (`events.reader_lock`). It
keeps two followers from running at once and nothing else. `commit_ack` does not look at it, so
any session can move the conductor's cursor. Queue writes carry only a `--by` label
(`cli_queue._actor`). A conductor that paused (a usage limit, a sleeping machine) and wakes after
another session took over can still act, and can ack events it never handled. A stand-in
(IDEA-2190) cannot be built safely on this.

## Goals / Non-goals

**Goals**
- One session holds the conductor's role. The role has a number, kept on disk, that only grows.
- Every conductor write and ack with `nw` checks it. An older holder is refused and told who
  holds the role now and since when.
- Taking over is an explicit command, recorded in the event log.
- The human can always act.

**Non-goals**
- Fencing what a session does without `nw` (git, shell commands, file edits).
- A stand-in that takes the role by itself (IDEA-2190).
- A role for stewards, or one role shared by several machines: the role belongs to one data
  directory.
- Protection against a session that deliberately clears its environment to pass as the human.
  This guards against a confused session, not a hostile one.

## Decision

A role record on disk names the holding session and its number. `nw queue conductor-take` gives
the role to the calling session with the next number. Once the role is held, an agent session
that is not the holder is refused every `nw` command that acts as conductor, and a session that
was conductor before is refused every state-changing `nw` command. The old holder's follower
exits by itself. A person at a terminal is never refused.

```nw-picture
part: Queue
pictures:
  - type: order of events
    title: After a takeover, the old conductor's nw writes and acks are refused
    actors: [Old conductor, New conductor, Queue]
    steps:
      - {from: New conductor, to: Queue, says: takes the role with a command, mark: new}
      - {at: Queue, says: gives it the next number and records it, mark: new}
      - {at: Queue, says: stops the old conductor's watch, mark: new}
      - {from: Old conductor, to: Queue, says: wakes and tries to act or ack}
      - {from: Queue, to: Old conductor, says: "refuses, naming the holder and since when", mark: new}
      - {from: Queue, to: New conductor, says: sends the events not yet acked}
```

## Design

### The role record

New module `agentic/conductor_role.py` (listed in the Queue part's `owns`).

- File `<agentic>/conductor/role.json`, written atomically under `role.lock`:
  `{term, session_id, runner, host, since}`. `term` is the role's number.
- A session is identified by the first set variable of `skill_note.SESSION_VARS`. A session is
  an **agent** when any of `cli_scope.AGENT_VARS` is set; otherwise it is the human.
- `take` writes `term = 1 + max(term in the file, term of the last conductor_role_taken event)`,
  so a lost or damaged file never reuses a number.
- A session **was conductor before** when it has a `reader == "conductor"` row in
  `conductor_cost.sessions` and is not the holder. `take` records that row for the taker.
- No record means the role is free: nothing is refused. A record that cannot be read refuses
  agent sessions as below and says to run `conductor-take`, which rewrites it.

### Taking the role

- `nw queue conductor-take [--reason TEXT]` needs a session id; without one it exits with an
  error. If the caller already holds the role it changes nothing and prints the number.
  Otherwise, holding `role.lock` and the conductor's cursor lock, it writes the record and
  appends one `conductor_role_taken` event:
  `{term, session_id, runner, host, previous, reason}`, `previous` being
  `{term, session_id, since}` or null.
- It then waits up to 15 s for the conductor's reader lock to come free, and if it does not,
  prints the old follower's pid to stop. It kills nothing.
- A first `events --follow --for conductor` by an agent session while the role is free takes it
  the same way. This is a first claim, not a takeover. A follower started by a non-holder agent
  session while the role is held is refused.
- `conductor-brief` and `conduct-status` show the holder, the number, since when, and whether
  the caller is the holder.

### The check

`conductor_role.check(cfg, env, acting_as)` returns nothing or raises a refusal:

| caller | result |
|---|---|
| not an agent session | allowed |
| role free | allowed |
| the holder | allowed |
| acts as a steward (`steward:<P>`) | allowed |
| acts as `conductor` | refused |
| was conductor before, any other actor (`human` included) | refused |
| any other agent session | allowed |

The refusal is one message with exit status 1, and nothing is written:
`refused: the conductor role is held by session 1a2b3c4d (claude on HOST) since 2026-12-29 14:03
(number 4). Stop acting as conductor. If the human wants this session to conduct again: nw queue
conductor-take`. A person can also run the command from their own terminal.

`acting_as` is the command's resolved actor or reader: `--by` or `--from` (with its
`NW_MAILBOX_ADDR` and default values), `--for` on `queue events`, and `--to` on the mailbox
commands that read or ack an inbox (not on `send`).

### Which commands are checked

- The check runs at the command line, not in library functions (the cursor writes below are the
  one exception).
- `conductor_role` holds two lists of command paths, **guarded** (changes state) and **open**
  (reads, hooks, `conductor-take`). The guard is attached to every guarded leaf command after
  the command tree is built. A test walks the tree and fails on a command in neither list, so a
  new command cannot be left unclassified.
- `queue events` is guarded only with `--ack`, or with `--follow --for`.
- A guarded command is checked once, when it starts. One that already runs when the role is
  taken finishes.

### The runner is not a session

A runner started from a session inherits its variables (`queue.detach_runner` copies the
environment), and it runs `nw` through the command line itself.

- Once `queue run` has passed its own check, however it was started (foreground, `--detach`,
  unit or re-exec), it removes `cli_scope.AGENT_VARS` and `NW_MAILBOX_ADDR` from its
  environment. `--detach` removes them before it starts the child. So nothing the runner starts
  (`queue runner-job`, `mailbox wake`, post-merge command checks, agent runs) is taken for the
  session that started it.
- `restart.clean_env` removes the same variables: `queue restart` can start the new runner with
  the old one's exec environment, which `/proc` still shows.
- A `queue run` that carries the lease handover (`lease.HANDOVER_ENV`) is the running runner
  re-executing itself and is not checked.
- `queue runner-job` and `mailbox wake` are **open**: the runner starts them, also while it
  still runs code from before this change. `--to` on `mailbox wake` names who is woken, not who
  acts.

### Acks and the follower

- Every write of the conductor's cursor file (`commit_ack`, `cursor_note_pending`, the
  follower's `cursor_set`) repeats the check inside the cursor lock. `take` holds that lock, so
  no ack of the old holder lands after the takeover.
- A follower of an agent session remembers the number it started with and compares it each
  poll, and before it advances the cursor. When it differs, it prints one line
  `{"type": "role_lost", "term", "session_id", "since"}` (words with `--text`), releases the
  reader lock and exits 0. A human's follower never does.
- The cursor is not moved by `take`, so the new holder gets every event the old one had not
  acked, and the pending quiet digest.
- The new holder's follower does not wake for its own `conductor_role_taken` event.

### Skill

`skills/nw-conduct/SKILL.md`:
- The start of conducting (the human asked for it) runs `nw queue conductor-take` before arming
  the follower. Re-arming, compaction and `code_changed` never run it.
- On `role_lost` or a role refusal: do not re-arm, do not take the role, tell the human once and
  stop conducting.
- A decision table row for `conductor_role_taken`: nothing to do.

### Map changes

`_records.yaml`, no map entry's `does` changes:

- New record `Conductor role` (where: conductor folder; fields: holding session, its number,
  since when).
- New link `[Conductor role, Event, changes become]`, and a place for the record in `rows`.

### As shipped

Built as designed, with these details:

- `mailbox list` and `mailbox thread` are **open**: they only read. `mailbox follow --to
  conductor` and `mailbox send --from conductor` are checked.
- `take` takes `events.lock` before the conductor's cursor lock. `events.sync` takes them in that
  order, so the other order could deadlock.
- The guard is attached at import to the commands defined so far, and again when the agentic
  commands are first looked up, so it does not load them at startup (SPEC-0687). `projects config`
  and `hosts check` only read, so they are open.
- A follower restarted on new code after a takeover prints `role_lost` and exits 0: the command
  check lets a restarted conductor follower through, and the follower's own check decides. The
  mailbox follower now marks its restart for this (`events.RESUME_ENV`).
- `queue escalate` and `escalations withdraw` are checked as `conductor` when there is no `--from`
  or `NW_MAILBOX_ADDR`, the actor they then record.
- A follower of an agent session with no session id, started while the role was free, exits with
  `role_lost` once someone takes it.
- `conductor_role_taken` is in `cli_scope.NEVER_IN_PROJECT`: it has no project or campaign.
- One test in `tests/test_conductor_wake.py` now has its newer session take the role before it
  follows. The pinned set in `tests/test_agentic_event_scope.py` gained the new event type.

## Alternatives considered

- **Check the reader lock on every write** — the lock is free whenever the follower is down, and
  it cannot tell an old holder from a new one.
- **The session passes its number on each command (`--term N`)** — a model that resumes after a
  pause can read the current number and pass it. The session id it cannot mistake.
- **A lease that expires** — a long turn or a sleeping machine would lose the role without
  anyone deciding it.
- **Hold the role lock for the length of every write** — a hung command would block the
  takeover that is meant to get past it.

## Acceptance criteria

- [x] `conductor-take` writes the record with a number one higher than any before (also after the
      file is removed), appends one `conductor_role_taken` event naming the previous holder, and
      does neither when the caller already holds the role.
- [x] `conductor-take` from a shell with no session id fails and writes nothing.
- [x] After session B takes the role from A, `events --ack ID --for conductor` from A fails,
      leaves the cursor where it was, and the message names B's session, host, number and since
      when.
- [x] After the takeover, A is refused a queue write with `--by conductor`, with
      `NW_MAILBOX_ADDR=conductor`, with `--by human` and with no `--by`, and the ledger is
      unchanged. B's same writes work.
- [x] An agent session that was never conductor is refused `--by conductor` while the role is
      held, and works as before with `--by human`. A steward's writes work.
- [x] With no session variables set, every command above works, as `--by conductor` too.
- [x] A runner started by session A keeps none of A's session variables: after B takes the role,
      its re-exec, its `queue runner-job` child and its `mailbox wake --to conductor` child are
      not refused, and `queue restart` by B starts a runner that is not refused.
- [x] With the role free, writes and acks behave as before, and a first
      `--follow --for conductor` claims the role.
- [x] A's running follower prints `role_lost`, exits 0 and frees the reader lock after B's take,
      without advancing the cursor. A new follower by A is refused.
- [x] B's follower delivers the events A had not acked.
- [x] `take` reports the pid when the old follower does not release the reader lock.
- [x] Every command of the `nw` command tree is listed as guarded or open.
- [x] `conductor-brief` and `conduct-status` show the holder, the number and since when.
- [x] The nw-conduct skill says the three things under *Skill*.
- [x] The stored-data map lists `Conductor role` and its link.

## Test plan

- **Automated tests:** new `tests/test_conductor_role.py`
  (`pytestmark = pytest.mark.fast`), with a temporary data directory and the session variables
  set or cleared by `monkeypatch`: taking and numbering; the check table; refused acks and queue
  writes through the command line; the follower exiting and being refused; redelivery of unacked
  events; the old follower that keeps the lock; the command-tree classification; a runner
  started by the old holder (foreground and `--detach`, its re-exec, its `runner-job` and
  `mailbox wake` children, `queue restart`), with process starts and `execve` replaced by
  fakes; brief and status output; the skill's text.
- Update the pinned stored records in `tests/test_system_map.py`.
- **Regression guard:** `tests/test_conductor_liveness.py`, `tests/test_conductor_presence.py`,
  `tests/test_conductor_wake.py`, `tests/test_events_follow_reload_e2e.py` and
  `tests/test_system_map.py` pass. `python3 tools/test_tiers.py --check` and
  `python3 tools/spec_lint.py` exit 0.

### Test record (2026-12-29)

Ran `tests/test_conductor_role.py` (46 passed), `tests/test_system_map.py`,
`tests/test_conductor_liveness.py`, `tests/test_conductor_presence.py`,
`tests/test_conductor_wake.py`, `tests/test_events_follow_reload_e2e.py`,
`tests/test_agentic_event_scope.py`, `tests/test_agentic_events.py` and the skill, quiet, mailbox,
restart and runner test files around the change: all passed. `python3 tools/test_tiers.py --check`
and `python3 tools/spec_lint.py` exit 0. The affected tests were left to gating.

After the first gate, fixed: `conductor-take` printed with `click.echo`; a follower's first claim
recorded its session as `take`, and failed when the record could not be written. Then ran
`tests/test_rich_output_guard.py`, `tests/test_agentic_conductor_cost.py`,
`tests/test_cli_startup.py`, `tests/test_agentic_detach.py`,
`tests/test_agentic_queue_restart.py`, `tests/test_agentic_reexec.py`, `tests/test_herdr.py` and
`tests/test_runner_jobs.py` with the files above: all passed.

After the second gate, fixed: attaching the guard at import loaded every agentic command. Then ran
`tests/test_speed_caches.py`, `tests/test_cli_startup.py`, `tests/test_conductor_role.py` and the
other conductor, map and output-guard files: all passed.

After review, fixed: `queue escalate` and `escalations withdraw` were checked as `human` although
they act as `conductor` by default, and the command check refused a restarted follower before it
could print `role_lost`. Added tests for both through the command line, for `queue merge --by`, and
for two follower and take edge cases. Then ran `tests/test_conductor_role.py`, the Test plan's
files, `tests/test_steward_watch.py`, `tests/test_speed_caches.py`, `tests/test_cli_startup.py` and
`tests/test_rich_output_guard.py`: all passed.

Names below are in `tests/test_conductor_role.py` unless another file is given.

- AC1: `test_take_numbers_upward_also_after_the_file_is_removed`,
  `test_take_by_the_holder_changes_nothing`;
  unreadable record: `test_an_unreadable_record_refuses_conductors_until_taken_again`
- AC2: `test_take_without_a_session_id_writes_nothing`
- AC3: `test_the_old_holders_ack_is_refused_and_names_the_new_one`
- AC4: `test_the_old_holder_is_refused_queue_writes`
- AC5: `test_other_sessions_and_stewards`, `test_mailbox_and_event_commands_resolve_the_actor`,
  `test_commands_that_act_as_conductor_by_default`, `test_queue_merge_is_checked_as_its_by`
- AC6: `test_a_person_is_never_refused`
- AC7: `test_a_runner_started_by_the_old_holder_is_not_refused`
- AC8: `test_free_role_behaves_as_before`,
  `test_a_first_follower_claims_the_free_role_once_it_has_the_lock`
- AC9: `test_the_old_follower_leaves_and_the_new_one_gets_what_was_not_acked`,
  `test_the_follow_command_exits_0_when_the_role_moves`,
  `test_a_follower_restarted_after_a_takeover_says_role_lost`,
  `test_a_restarted_mailbox_follower_says_role_lost`
- AC10: `test_the_old_follower_leaves_and_the_new_one_gets_what_was_not_acked`,
  `test_a_lost_role_leaves_the_held_digest_to_the_new_holder`
- AC11: `test_take_reports_the_follower_that_keeps_the_reader_lock`
- AC12: `test_every_command_is_guarded_or_open`,
  `test_commands_are_wrapped_once_and_the_guard_loads_nothing`
- AC13: `test_brief_and_status_show_the_holder`
- AC14: `test_the_skill_says_how_to_take_and_lose_the_role`
- AC15: `tests/test_system_map.py` (the pinned stored records)

## Rollout / migration

No data moves. Until a role record exists nothing is refused. The running conductor's follower
restarts in place when the code merges and claims the free role.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the project's gates pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
