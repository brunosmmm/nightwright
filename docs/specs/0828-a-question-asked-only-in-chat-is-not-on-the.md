---
id: SPEC-0828
title: "A question asked only in chat is caught when the turn ends"
short_title: "Catch questions asked only in chat"
status: done
owner: user
kind: feature
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2018
parent: none
depends_on: [SPEC-0704]
tags: [agentic, escalations, hooks]
---

## Context

On 2026-12-28 a session asked the human two questions. Only the one filed as ESC-0110 was on the
dashboard; the other stood only in chat.

The rule exists since [SPEC-0704](./0704-everything-assigned-to-the-human-appears-under-needs-you.md):
`skills/nw-orient/SKILL.md` says that a question that is not an `ESC-NNNN` record does not exist.
It is only text. Nothing checks it, and a session that loaded `nw-orient` before the rule was added
never sees it.

What exists and is reused:

- `nw skills install` merges nightwright's Claude Code hooks into the user settings
  (`src/nightwright/agent_permissions.py`, `sync`).
- `nw-conductor-git-guard` (`src/nightwright/agentic/git_guard.py`) is a light console script run
  by a hook: few imports, fails open, decides through JSON on stdout.
- `nw queue escalate`, `nw escalations answer` and `nw escalations applied` file, close and record a
  question. All three only dry-run without `--yes`.

## Goals / Non-goals

**Goals**
- A Claude Code session that talks to the human and ends its turn asking for a decision it has not
  filed is told once to file it, before the turn ends.
- The check uses no model, takes under a second, fails open and never loops.
- The conductor, queue agents and sub-agents never hear from it.
- A question filed this way can still be closed by an answer that comes in chat.

**Non-goals**
- Understanding the message. The check is a fixed set of text rules; it can miss a question and it
  can flag one that asks for nothing.
- Questions asked through the `AskUserQuestion` tool, which do not end the turn.
- Closing a record automatically from what the human types.
- Any change to the dashboard.
- Changing who carries out an answer (`carrier_of`).

## Decision

Install a `Stop` hook, `nw-question-guard`. It reads the session's last message, finds requests for
a decision by fixed text rules, and compares them with the open escalation records. When one is not
covered, it blocks the end of the turn once, with a reason that holds the commands to file it, or
says to state that it is no decision.

```nw-picture
part: Questions
pictures:
  - type: design change
    title: A chat with you is told once to file a question it asked only there
    inside: system
    parts:
      - {name: "Claude, Cursor or Pi", says: "Your chat session; Cursor and Pi are not checked"}
      - {name: Chat question check, mark: new, says: "Stops a chat with you once, in nw projects, if not filed", file: chat_question_guard.py}
      - {name: Questions, mark: changed, says: "Records which Claude session filed a question", file: escalations.py}
      - {name: Command line and terminal app}
    links:
      - ["Claude, Cursor or Pi", Chat question check, ends a turn]
      - [Chat question check, Questions, reads open ones]
      - ["Claude, Cursor or Pi", Command line and terminal app, runs nw]
      - [Command line and terminal app, Questions, files a question]
```

## Design

### 1. Finding a request for a decision

New module `src/nightwright/agentic/chat_question.py`, pure functions, standard library only.

**Text prepared.** Fenced code, inline code, quoted lines (`>`), table rows and headings are
ignored. The rest is split into blocks (a paragraph or a list item) and sentences. Matching ignores
case.

**A sentence is a request** when one of these holds, wherever it stands in the message:

- it ends with `?` and contains `should i`, `should we`, `shall i`, `shall we`, `do you want`,
  `would you like`, `want me to`, `do you prefer`, `would you prefer`, `can i`, `may i`, `ok to`,
  `okay to`, or `which` together with `you` or `should`;
- it contains `let me know which`, `let me know whether`, `let me know if you want`,
  `tell me which`, `tell me whether`, `your call`, `up to you`, `i need your`, `please confirm`,
  `please decide`, `please choose`, `waiting for your` or `waiting on your`.

Any other sentence that ends with `?` is a request only when it is the last sentence of the message.

**Not a request (rhetorical or courtesy):**

- a question that starts with `why` or `how come`;
- a question followed in the same block by a sentence that starts with `because`, `no,`, `yes,`,
  `it turns out` or `the answer`;
- a sentence with `anything else`, `any questions`, `any other questions`, `make sense`,
  `let me know if you have` or `let me know if there is`.

An offer such as "Want me to commit this?" counts: it asks the human to decide, and dismissing it
costs one short turn.

### 2. When a request is already on the dashboard

The guard reads the records in `<data_dir>/agentic/escalations/`, open ones only. A request is
covered when:

- its block names the id of an open record (`ESC-NNNN`); or
- at least half of its content words (four letters or more, a fixed stop list removed) stand in the
  question and options of an open record that this session filed.

One record covers at most one request, and ids are matched first. A session that filed one of its
two questions is therefore still told about the other.

To know which records a session filed, `apply_escalate` and `_join`
(`src/nightwright/agentic/escalations.py`) add `$CLAUDE_CODE_SESSION_ID`, when set, to a new
optional list `sessions` on the record. A call that returns an existing record adds it too. Old
records have no list and need no migration.

### 3. The guard

New module `src/nightwright/agentic/chat_question_guard.py`, console script `nw-question-guard`
(`pyproject.toml`), written like `git_guard.py`. It reads the `Stop` payload on stdin and returns
silently with exit 0 at the first of these, in this order:

1. The payload is not a readable `Stop` object, `stop_hook_active` is true, or it has an `agent_id`.
2. The environment marks an agent run: `NW_PERSONA`, `NW_PERSONA_RUN=1`, `NW_CAMPAIGN` or
   `NW_RUN_ID` is set, or `CLAUDE_CODE_ENTRYPOINT` starts with `sdk` (headless `claude -p` and the
   Agent SDK).
3. `NW_MAILBOX_ADDR` is `conductor`, or the session is registered as the conductor.
4. No request is found (section 1).
5. The payload's `cwd` belongs to no registered project. A linked worktree counts as its
   repository's main working tree. Only from here on is the config loaded.
6. Every request is covered (section 2), or this session was already told about it.

The message is the payload's `last_assistant_message`. Without it, the guard takes the text of the
last assistant entry that is not a sidechain from the last 256 KB of `transcript_path`.

Otherwise it prints `{"decision": "block", "reason": …}`. The reason holds at most three uncovered
sentences (200 characters each). `<addr>` in its commands is filled in by the guard:
`$NW_MAILBOX_ADDR`, else `steward:<P>` of the project found in step 5. It says:

- File each question:
  `nw queue escalate --from <addr> --question "…" --yes`, adding `--idea` or `--spec` when it has
  one; for a parked campaign,
  `nw queue escalate <campaign> --defer --from <addr> --question "…" --yes`.
- When the command is refused because another question is open on that idea or spec and this one is
  a separate question, add `--another`. When the campaign already has a different open question,
  file this one without a campaign, `--idea` or `--spec`.
- If it is already filed, name its `ESC-NNNN` next to the question; if it is no decision, say so.
- When the human answers in chat, close it:
  `nw escalations answer <id> --text "…" --human-said "<the human's words>" --yes`.
  For a record without a campaign, after you have acted on the answer, record it:
  `nw escalations applied <id> --by <addr> --result "…" --yes`.

`--by` is needed: `plan_applied` refuses an agent session that would record as `human`.

**Who carries out an answer** (`carrier_of`, unchanged):

| Record | Answered | Carried out by |
|---|---|---|
| with a campaign | anywhere | the conductor |
| without a campaign, filed as `steward:<P>` | in the asking chat | the asking session, which then records `applied` under `<addr>` |
| without a campaign, filed as `steward:<P>` | on the dashboard | the P steward |

A record that a session outside a steward files as `steward:<P>` is carried out by the P steward
when it is answered on the dashboard; the asking session is not told. A chat answer still mails the
steward, as every answer does (SPEC-0704); the `applied` record ends the steward's part.

**Once, no loop.** `stop_hook_active` stops a second block in the same turn. A hash of each
flagged sentence is kept in `<data_dir>/agentic/chat_questions/<session_id>.json`, so a later turn
is not told again about the same sentence.

**Fails open, under a second.** Every exception ends in exit 0 with no output. A 0.8 s interval
timer (`SIGALRM`) ends the check the same way. The imports before step 5 are the standard library
and `nightwright.paths`.

`skills/nw-orient/SKILL.md` gets one sentence at the SPEC-0704 rule: a hook checks it at the end of
a turn, and a session outside a steward files with `--from steward:<P>`.

### 4. Installation

`agent_permissions.sync` adds, next to its two hooks and only when the command is not there yet, a
`Stop` entry without a matcher that runs `nw-question-guard || true`. `_load` checks that
`hooks.Stop` is a list, as it does for `hooks.PreToolUse`, and `_has_hook` looks under the given
event. `sync` reports the new hook, `nw skills install` prints it, and `nw skills list` counts it
as missing until installed. Other entries stay as they are, and `--dest` without `--settings` still
writes no settings.

Map: `questions.yaml` gets `src/nightwright/agentic/chat_question*.py` under `owns`. No part is
added to the map and no `does` changes.

## Alternatives considered

- **A model judges the message.** The idea rules it out: it costs money and time on every turn.
- **Any open record of the session silences the check.** It would have missed the failure this spec
  comes from, one question filed and one not.
- **More text in the skill.** A session that already loaded the skill does not read it.
- **File as `human` or `conductor`.** The conductor would carry out an answer to a question it knows
  nothing about.

## Acceptance criteria

- [x] The recorded clear question blocks the turn's end with `decision: block`; the reason quotes
      the question, names the "no decision" way out and `--another`, and each command it prints
      carries `--yes`. The test runs the printed filing command and finds an open record.
- [x] The recorded rhetorical question, the recorded ending with no question and a courtesy closer
      produce no output.
- [x] A question covered by an open record (by its id, and by word overlap with a record this
      session filed) produces no output, a closed record covers nothing, and of two questions with
      one filed only the unfiled one is quoted.
- [x] No output when `stop_hook_active` is true, when the same sentence was already flagged in this
      session, for the conductor (address or registry), for each agent-run marker of step 2, for a
      payload with `agent_id` and for a `cwd` outside every registered project; a linked worktree of
      a project counts as that project.
- [x] Without `last_assistant_message` the text comes from `transcript_path`; unreadable input, an
      unreadable store and a hanging lookup (ended by the timer) give exit 0 with no output; a
      message with no request is judged without importing `click`, `yaml`, `rich` or the config.
- [x] A record filed or joined from a session holds its id in `sessions`. In an agent session
      outside a steward, the printed close command followed by the printed `applied` command closes
      the record and leaves nothing for the steward to apply.
- [x] With an open record on an idea, the printed filing command with `--idea` and `--another`
      files a second, separate question.
- [x] `nw skills install` adds the `Stop` entry once and keeps existing entries, and
      `nw skills list` reports it missing before and present after.
- [x] `skills/nw-orient/SKILL.md` says the rule is checked at the end of a turn and which `--from`
      a session outside a steward uses.
- [x] (post-merge) In a real interactive Claude Code session of a registered project, a turn that
      ends with an unfiled question is blocked once. Check: after `nw skills install`, search the
      session transcripts for the guard's reason; note that the check finished within its timer with
      the real config, or record `failed` with what was seen.

## Test plan

- **Fixtures:** `tests/fixtures/chat_endings/*.json`, `Stop` payloads in the shape Claude Code sends:
  `clear.json`, `rhetorical.json`, `on_dashboard.json`, `no_question.json`, and `two_questions.json`
  (the 2026-12-28 case, one question filed).
- **Automated tests**, all with temporary config, data and settings paths:
  - `tests/test_chat_question.py` (new, `pytestmark = pytest.mark.fast`): the text rules, coverage,
    every quiet case, the once-only state, transcript fallback, fail-open and timer paths, the
    import check in a subprocess, the printed filing, close, `applied` and `--another` commands run
    through the CLI, and `sessions` on filed and joined records.
  - `tests/test_agent_permissions.py` and `tests/test_skills.py` (extended): the `Stop` entry,
    idempotence and the listing.
  - `tests/test_no_settings_writes.py` (run): still passes.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0.
- **Regression guard:** the existing hook tests in `tests/test_agent_permissions.py` and
  `tests/test_agentic_conductor_guard.py` pass; the project's gates pass.
- **Manual verification:** none before merge; the post-merge criterion covers the real binary.

### Test record (2026-12-28)

Run on this computer, all green:
`uv run pytest -q tests/test_chat_question.py tests/test_agent_permissions.py tests/test_skills.py tests/test_no_settings_writes.py tests/test_agentic_conductor_guard.py`,
and, for the code and map this touches, `tests/test_agentic_escalations.py`,
`tests/test_agentic_escalations_cli.py`, `tests/test_agentic_launch.py`, `tests/test_doctor.py`,
`tests/test_nw_checkout.py`, `tests/test_rename_nightwright.py`,
`tests/test_docs_product_capabilities.py`, `tests/test_system_map.py`, `tests/test_test_waits.py`,
`tests/test_picture_notes.py`, `tests/test_agentic_dogfood_config.py` and
`tests/test_dashboard_ideas_integration.py`. `python3 tools/test_tiers.py --check` exits 0.
The affected tests as a whole are left to the queue's gates.

By hand: the installed `nw-question-guard`, with the real config and an empty data dir, blocked a
request in a registered repository in 0.3 s. This is not the post-merge check.

Three existing assertions on the exact result of `agent_permissions.sync`, on the settings it
writes and on the count of missing hooks were extended with the new `Stop` hook
(`tests/test_agent_permissions.py`, `tests/test_rename_nightwright.py`). None was weakened.

The first gate run failed `tests/test_rich_output_guard.py::test_no_unlisted_raw_writes` on the
guard's `sys.stdout.write`. That write is now listed in the test's `ALLOWED`, beside the
`git_guard.py` entry: it is the hook's JSON decision, and the module must not import `rich`. After
it, `tests/test_rich_output_guard.py`, `tests/test_chat_question.py`,
`tests/test_agent_permissions.py`, `tests/test_skills.py` and `tests/test_rename_nightwright.py`
pass (261 tests).

- AC1: `tests/test_chat_question.py::test_the_clear_question_blocks_and_the_printed_command_files_it`,
  `::test_the_printed_defer_command_files_a_parked_campaigns_question`
- AC2: `::test_the_recorded_endings_without_a_request_are_silent`, `::test_a_courtesy_closer_is_silent`
- AC3: `::test_a_record_named_by_id_covers_and_a_closed_one_does_not`,
  `::test_of_two_questions_with_one_filed_only_the_other_is_quoted`,
  `::test_an_overlapping_record_of_another_session_or_a_closed_one_covers_nothing`,
  `::test_a_filed_question_with_a_closer_is_silent`, `::test_a_closer_is_part_of_the_question_it_closes`,
  `::test_closers_that_lead_name_an_id_or_stand_alone`, `::test_a_short_second_question_is_no_closer`,
  `::test_a_closer_further_than_the_next_block_is_its_own_question`
- AC4: `::test_payloads_that_are_left_alone`, `::test_a_session_is_told_once_per_sentence`,
  `::test_agent_runs_and_the_conductor_address_are_silent`, `::test_the_registered_conductor_is_silent`,
  `::test_only_a_registered_project_is_checked_and_a_linked_worktree_is_one`
- AC5: `::test_the_message_comes_from_the_transcript_when_the_payload_has_none`,
  `::test_unreadable_input_is_silent`, `::test_an_unreadable_store_is_silent`,
  `::test_a_hanging_lookup_is_ended_by_the_timer`,
  `::test_a_message_with_no_request_is_judged_without_the_heavy_imports`
- AC6: `::test_filed_and_joined_records_hold_the_session`,
  `::test_a_campaigns_record_holds_the_session_when_filed_and_joined`,
  `::test_closing_from_chat_leaves_nothing_for_the_steward`
- AC7: `::test_the_printed_command_with_idea_and_another_files_a_second_question`
- AC8: `tests/test_agent_permissions.py::test_the_stop_entry_is_added_once_and_existing_entries_are_kept`,
  `tests/test_skills.py::test_cli_skills_list_counts_the_stop_hook_until_installed`
- AC9: `tests/test_chat_question.py::test_the_orient_skill_says_the_rule_is_checked`

### As shipped

Built to the Design, with these details settled:

- `nw skills install` also warns when `nw-question-guard` is not on the `PATH`, because the hook's
  `|| true` would hide it.
- The "Not a request" rules win over every request rule.
- A `.` before a lower-case letter ends no sentence ("e.g. this"), and a piece without a word, such
  as a closing emoji, is no sentence.
- Only the sentences quoted (at most three) are remembered, so the others are quoted in a later turn.
- Before the project lookup the guard also imports its light neighbors `chat_question` and
  `git_guard` (for the conductor registry). It reads the record files itself instead of loading
  `escalations`.
- A folder outside any git repository belongs to no project.
- A closer, a request made of asking words alone ("Please confirm.", "Let me know which you
  prefer."), is part of the request before it (of the first one when it leads) when it stands in
  the same paragraph or list item, or in the next one. That request takes the ids the closer names.
  Without this a filed question followed by a closer would still block. A closer further away, such
  as a later "Want me to do that?", is a question of its own, and so is a short sentence with any
  other word ("Should I tag?").
- The guard writes its decision straight to stdout, so it is listed as an exception in the rich
  output guard (`tests/test_rich_output_guard.py`, SPEC-0185).
- `docs/specs/map/_records.yaml` is unchanged: the file of told sentences is bookkeeping of one
  session, like the session registries the drawing also leaves out.

## Rollout / migration

After merge, run `nw skills install` once, with the new console script on the `PATH` Claude Code
uses for hooks. New sessions pick the hook up.

## Split remainders

- IDEA-2019 — Tell a session that a skill it loaded has changed — after a skill file changes, a running session that loaded the old text is told so on its next nw command, in one line naming the skill; for Claude Code, hooks installed by nw skills install note which skill text a session loaded (PreToolUse on Skill, UserPromptSubmit), and Cursor and Pi sessions are part of this line (needs: none)
- IDEA-2036 — Check chat questions in Cursor and Pi sessions — nw installs hooks only for Claude Code, so these sessions are not checked (needs: this)

## Post-merge checks

- AC10 — passed 2026-12-28 — IDEA-2018-20261228-a482 — after `nw skills install`, search the session transcripts for the guard's reason; note that the check finished within its timer with the real config, or record `failed` with what was seen. — evidence: ~/.claude/settings.json has a Stop hook, `nw-question-guard || true`. A real interactive session, with entrypoint "cli", cwd /home/bruno/work/boardwright and session 702ae554-4fa6-49a4-8810-38855d6d091d, ended a turn at 18:48:31.967Z with "May I plan the ATS board with `J3` ... ?". That question was not filed. The transcript then shows a `hook_blocking_error` attachment and a `stop_hook_summary` for command "nw-question-guard || true". Its text is the guard's reason: "nightwright: your last message asks for a decision that is not on the dashboard: - "May I plan the ATS board..." - File each question: `nw queue escalate --from steward:boardwright ...`". The reason quotes the question once and fills in `<addr>` as steward:boardwright. The summary has failedHookErrorIndexes [] and no timeout or error. It was logged at 18:48:32.382Z, about 0.4 s after the message and inside the 0.8 s timer, with the real config. The same reason appears in the nightwright project session 9c52df1d. Other mat

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
