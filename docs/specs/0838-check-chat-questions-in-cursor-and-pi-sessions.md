---
id: SPEC-0838
title: "Check chat questions in Cursor and Pi sessions"
short_title: "Check Cursor and Pi chat questions"
status: done
owner: user
kind: feature
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2036
parent: none
depends_on: [SPEC-0828]
tags: [agentic, escalations, hooks]
---

## Context

[SPEC-0828](./0828-a-question-asked-only-in-chat-is-not-on-the.md) added `nw-question-guard`: when a
chat turn ends with a request for a decision that no open escalation record covers, the session is
told once to file it. Only Claude Code gets the hook (`agent_permissions.sync`), so a Cursor or Pi
chat can still ask a question that never reaches the dashboard.

Both clients have a place to run the same check:

- **Cursor** reads `~/.cursor/hooks.json`. A `stop` hook gets `conversation_id`, `status`,
  `loop_count`, `workspace_roots`, `cursor_version` and usually `transcript_path`, but not the last
  message. It may answer `{"followup_message": …}`, which is sent as the next message. `loop_count`
  returns to 0 when the human sends a message. Cursor's shell commands get
  `CURSOR_CONVERSATION_ID`. Its transcript lines carry `role`, where Claude Code's carry `type`.
  Cursor can also load Claude Code's hooks from `~/.claude/settings.json`; today the guard ignores
  that call, because the event is not named `Stop`. (Read from `cursor-agent` 2026.11.22.)
- **Pi** loads extensions from `<agent dir>/extensions/` (`~/.pi/agent`, or `PI_CODING_AGENT_DIR`).
  The `agent_before_settle` event can add a message and ask for one more run, and is skipped for an
  aborted run. Pi's shell commands get `PI_SESSION_ID`. (Read from the docs of Pi 1.5.0.) nw's own
  Pi runs load no extensions (`pi_exec.mjs`, `noExtensions: true`).

## Goals / Non-goals

**Goals**
- A Cursor or Pi chat that ends its turn with an unfiled request for a decision is told once to
  file it, with the same rules, coverage and commands as a Claude Code chat.
- `nw skills install` sets both up.
- A question filed from such a session counts as that session's own.

**Non-goals**
- Changing which sentences count as a request, or when a record covers one (SPEC-0828).
- Headless and programmatic runs: agent runs, and Pi in `print`, `json`, `rpc` or SDK mode. They
  are not chats with the human.
- Changing who a Cursor or Pi session is recorded as when it answers or files.
- Any change to the dashboard.

## Decision

Reuse `nw-question-guard` and add one thin way in for each client: a `stop` entry in Cursor's
`hooks.json` that runs `nw-question-guard --client cursor`, and a small Pi extension that hands the
last message to `nw-question-guard`. `nw skills install` adds both where the client is present, and
a filed record holds the Cursor or Pi session id as it holds a Claude one.

```nw-picture
part: Questions
pictures:
  - type: design change
    title: Chats in Cursor and Pi are also told once to file a question
    inside: system
    parts:
      - {name: "Claude, Cursor or Pi", says: "Your chat session"}
      - {name: Pi question extension, mark: new, says: "Hands Pi's last message to the check", file: chat_question_pi.js}
      - {name: Chat question check, mark: changed, says: "Once installed, checks chats in nw projects only", file: chat_question_guard.py}
      - {name: Questions, mark: changed, says: "Also records the Cursor or Pi session that filed", file: escalations.py}
      - {name: Command line and terminal app, mark: changed, says: "nw skills install also sets up Cursor and Pi", file: cli.py}
    links:
      - ["Claude, Cursor or Pi", Pi question extension, Pi ends turn]
      - [Pi question extension, Chat question check, asks]
      - ["Claude, Cursor or Pi", Chat question check, Claude and Cursor]
      - [Chat question check, Questions, reads open ones]
      - ["Claude, Cursor or Pi", Command line and terminal app, runs nw]
      - [Command line and terminal app, Questions, files a question]
```

## Design

### 1. The guard (`agentic/chat_question_guard.py`)

`--client cursor` is the only new argument. Claude Code's call stays as it is.

**Without the argument**, a payload that has `cursor_version` is left alone, so a Claude hook that
Cursor loads itself never adds a second check.

**With it**, the guard reads Cursor's `stop` payload and returns silently unless
`hook_event_name` is `stop`, `status` is `completed`, `loop_count` is 0 (the turn is not itself a
hook's follow-up) and `conversation_id` is a usable session id (`_SESSION`). Then it goes on as
SPEC-0828 section 3 does, with these sources:

| Needed | Cursor |
|---|---|
| session id | `conversation_id` |
| message | the last assistant text in `transcript_path`; without that path, silent |
| project | the first of `workspace_roots` that belongs to a registered project |
| output | `{"followup_message": <reason>}` |

`_transcript_text` also accepts a line that has `role: assistant` and no `type`. The agent-run
markers, the conductor checks, the once-per-sentence file, the 0.8 s timer, fail-open and the light
imports apply unchanged. The reason text is the same. Both outputs go through the one existing
`sys.stdout.write`, so the rich-output guard's list does not change.

### 2. The Pi extension (`agentic/chat_question_pi.js`)

A plain ES module that imports Node built-ins only, so Pi loads it and a test can run it under
`node`. On `agent_before_settle`:

1. Do nothing unless `ctx.mode` is `tui`.
2. Take the text of the last assistant message of `ctx.sessionManager.getBranch()`; without text,
   do nothing.
3. Run `nw-question-guard` without blocking the terminal (2 s limit), with a payload in Claude
   Code's shape on stdin: `hook_event_name: "Stop"`, `session_id`
   (`ctx.sessionManager.getSessionId()`), `cwd` (`ctx.cwd`), `last_assistant_message`,
   `stop_hook_active`.
4. On `decision: block`, return the event's `entries` plus one visible `custom_message`
   (`customType: "nw-question-guard"`) holding the reason, with `continue: true`.

`stop_hook_active` is true from a continuation the extension asked for until `agent_settled`, so it
cannot loop. A missing command, a non-zero exit, a timeout, unreadable output or any exception does
nothing.

### 3. Which session filed it (`agentic/escalations.py`)

`apply_escalate` and `_join` add to `sessions` every one of `CLAUDE_CODE_SESSION_ID`,
`CURSOR_CONVERSATION_ID` and `PI_SESSION_ID` that is set, without duplicates. The record shape does
not change.

### 4. Installation (`agent_permissions.py`, `nw skills install` / `list`)

- **Cursor:** add `{"command": "nw-question-guard --client cursor || true"}` to `hooks.stop` of
  `~/.cursor/hooks.json`, creating the file with `"version": 1` when absent. Other entries stay, the
  write is atomic, and a file that does not parse or has the wrong shape is reported and left
  untouched.
- **Pi:** copy the extension to `<agent dir>/extensions/nw-question-guard.js`, and replace it when
  its content differs from the shipped one. The file ships with the package.
- Each happens only when the client is present (`~/.cursor`, or the Pi agent dir, exists).
- New options `--cursor-hooks PATH` and `--pi-extensions DIR` name the targets and write them even
  when the client is absent. When `--dest` or `--settings` is given, Cursor's and Pi's files are
  touched only through their own option, so an install into a temporary place never writes the
  real ones.
- `--no-permissions` writes no Cursor or Pi file, with or without the new options, as it writes no
  Claude Code hook.
- `install` prints what it added, and warns when the command is not on the `PATH`. `list` counts
  each missing entry in its `hooks` line, under the same rules.

Map: `questions.yaml` gets `src/nightwright/agentic/chat_question_pi.js` under `owns`. No part is
added and no `does` changes.

### Limits

- The Cursor IDE reads the same `hooks.json`, but only the CLI's shapes were read. A shape that
  differs ends in silence.
- A headless Cursor run that nw did not start carries no marker. If Cursor runs `stop` hooks there,
  it can get one follow-up.

## Alternatives considered

- **Rely on Cursor loading Claude Code's hooks.** It depends on a Cursor setting and on Claude Code
  being set up, and the payload has a different event name and no message.
- **Record the text on Cursor's `afterAgentResponse`, judge it on `stop`.** Two hooks and a state
  file for what the transcript already holds.
- **Rewrite the text rules in the Pi extension.** Two copies would drift apart.
- **Send Pi's reminder from `agent_settled` as a user message.** It would look like the human typed
  it.

## Acceptance criteria

- [x] With `--client cursor`, a completed `stop` payload whose transcript ends with the recorded
      clear question, in a registered project, prints `followup_message` holding the quoted question
      and the filing command with `steward:<P>`.
- [x] With `--client cursor`, nothing is printed for a status other than `completed`, for
      `loop_count` above 0, without `transcript_path`, for workspace roots outside every registered
      project, for an agent-run marker, for a sentence already flagged in this session and for a
      question that an open record covers.
- [x] Without `--client`, a payload with `cursor_version` prints nothing, and the Claude Code
      behavior is unchanged.
- [x] A record filed or joined with `CURSOR_CONVERSATION_ID` or `PI_SESSION_ID` set holds that id in
      `sessions`. In such a session the printed close command followed by the printed `applied`
      command closes the record.
- [x] The Pi extension continues the run once with the guard's reason on `decision: block`. It does
      nothing outside `tui` mode, without assistant text, or when the command is missing, fails or
      times out, and it sends `stop_hook_active` true on the run it asked for.
- [x] `nw skills install` adds the Cursor entry once, keeping other entries, and writes the Pi
      extension; an absent client gets nothing; `nw skills list` reports each missing before and
      present after.
- [x] An install given `--no-permissions`, or given `--dest` or `--settings` without the new
      options, writes no Cursor or Pi file, and a `hooks.json` that does not parse is left byte for
      byte.
- [ ] (post-merge) In a real interactive `cursor-agent` chat in a registered project, a turn that
      ends with an unfiled question is followed up once. Check: after `nw skills install`, ask the
      agent to end with a question and look for the guard's reason; record what was seen, and
      `failed` if the transcript was not yet written or the hook did not run.
- [ ] (post-merge) In a real interactive Pi chat in a registered project, a turn that ends with an
      unfiled question is continued once. Check: after `nw skills install`, ask the agent to end with
      a question and look for the `nw-question-guard` message; record what was seen.

## Test plan

- **Fixtures:** under `tests/fixtures/chat_endings/`, a Cursor `stop` payload and a transcript in
  the shape Cursor writes (`role` lines and a closing status line), with invented text.
- **Automated tests**, all with temporary config, data, home and settings paths:
  - `tests/test_chat_question_clients.py` (new, `pytestmark = pytest.mark.fast`): the Cursor path and
    its quiet cases, the `cursor_version` rule, `sessions` for both new variables, the printed close
    and `applied` commands run through the CLI, the installer and listing rules, and the Pi
    extension run under `node` with a fake `pi` object and a stub command on the `PATH` (the `node`
    tests skip when `node` is absent).
  - `tests/test_chat_question.py`, `tests/test_agent_permissions.py`, `tests/test_skills.py` and
    `tests/test_no_settings_writes.py` (run): existing behavior is unchanged.
  - `tests/test_system_map.py` and `tests/test_rich_output_guard.py` (run): the new file is placed
    and no new raw write appears.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0.
- **Regression guard:** the tests named above and the project's gates pass.
- **Manual verification:** none before merge; the two post-merge criteria cover the real clients.

### Test record (2026-12-28)

`uv run pytest -q -n 4` on `tests/test_chat_question_clients.py`, `tests/test_chat_question.py`,
`tests/test_agent_permissions.py`, `tests/test_skills.py`, `tests/test_no_settings_writes.py`,
`tests/test_system_map.py` and `tests/test_rich_output_guard.py`: 510 passed, none skipped (`node`
present). `python3 tools/test_tiers.py --check` and `python3 tools/system_map.py` exit 0. The
affected tests were left to gating.

Tests per criterion, all in `tests/test_chat_question_clients.py` unless named:

- AC1: `::test_a_completed_cursor_turn_with_a_question_is_followed_up`,
  `::test_the_first_workspace_root_of_a_registered_project_counts`
- AC2: `::test_a_cursor_payload_that_is_not_a_finished_chat_turn_is_silent`,
  `::test_a_cursor_payload_without_a_transcript_path_is_silent`,
  `::test_workspace_roots_outside_every_registered_project_are_silent`,
  `::test_cursor_agent_runs_and_the_conductor_address_are_silent`,
  `::test_a_cursor_conversation_registered_as_the_conductor_is_silent`,
  `::test_a_cursor_sentence_is_flagged_once_per_session`,
  `::test_a_question_an_open_record_covers_is_silent_in_cursor`
- AC3: `::test_a_claude_hook_that_cursor_loads_says_nothing`, `tests/test_chat_question.py`
- AC4: `::test_a_filed_and_a_joined_record_hold_the_session`,
  `::test_every_set_session_variable_is_kept_once`,
  `::test_the_printed_close_and_applied_commands_close_the_record`
- AC5: `::test_pi_continues_once_with_the_guards_reason`,
  `::test_pi_outside_the_terminal_asks_nothing`, `::test_pi_without_assistant_text_asks_nothing`,
  `::test_pi_does_nothing_for_a_missing_failing_or_unreadable_command`,
  `::test_pi_gives_a_slow_command_up`, `::test_pi_does_nothing_when_reading_the_session_fails`
- AC6: `::test_install_sets_up_both_clients_and_list_reports_them`,
  `::test_an_absent_client_gets_nothing`, `::test_an_absent_hooks_file_is_created_with_a_version`,
  `::test_a_differing_pi_extension_counts_as_missing_and_is_replaced`,
  `::test_each_option_writes_its_target_when_the_client_is_absent`,
  `::test_install_warns_when_the_command_is_not_on_the_path`
- AC7: `::test_no_permissions_writes_no_cursor_or_pi_file`,
  `::test_an_install_elsewhere_leaves_the_real_clients_alone`,
  `::test_an_option_touches_only_its_own_client_in_an_install_elsewhere`,
  `::test_a_bad_hooks_file_is_reported_and_left_byte_for_byte`

Also run by hand: the real `pi` 1.5.0 terminal app, with temporary home, agent, config and data
directories and a local stand-in model. It loaded the installed extension, continued once with the
guard's reason, and stopped although the question was repeated (two model requests). This is not
the post-merge check, which uses a real chat.

### As shipped (2026-12-28)

Built to the Design. Details it did not fix:

- A Cursor or Pi file that cannot be written is reported after the other client is set up, and
  `install` then exits non-zero. An empty `hooks.json` counts as one that does not parse.
- `list` takes `--cursor-hooks` and `--pi-extensions`, and counts a Pi extension whose content
  differs as missing. With `--dest` and one of them it prints only the `hooks` line for those.
- A further limit: an answer a Cursor or Pi chat records after the human replies is stored as given
  by the human, not as relayed by an agent session, because attribution for these clients is
  unchanged.
- Merged with SPEC-0830, which landed first and installs its own Cursor and Pi files. One
  `hooks.json` reader serves both, so a file of a `version` other than 1, or with a non-list under an
  event either one uses, is refused by both, and an empty file is refused by both. A linked
  `hooks.json` stays a link. `--cursor-dir` and `--pi-dir` name SPEC-0830's targets only. An absent
  client still gets nothing written, and is named as not found by SPEC-0830's lines.

## Rollout / migration

After merge, run `nw skills install` once, with `nw-question-guard` on the `PATH` that Cursor and Pi
see. New sessions pick it up; a running Pi session does after `/reload`.

## Split remainders

None.

## Post-merge checks

- AC8 — pending — IDEA-2036-20261228-50f2 — after `nw skills install`, ask the agent to end with a question and look for the guard's reason; record what was seen, and `failed` if the transcript was not yet written or the hook did not run.
- AC9 — pending — IDEA-2036-20261228-50f2 — after `nw skills install`, ask the agent to end with a question and look for the `nw-question-guard` message; record what was seen.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
