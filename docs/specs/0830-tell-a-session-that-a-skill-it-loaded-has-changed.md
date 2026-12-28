---
id: SPEC-0830
title: "Tell a session that a skill it loaded has changed"
short_title: "Announce changed skills to sessions"
status: done
owner: user
kind: feature
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2019
parent: none
tags: [agentic, skills, hooks]
---

## Context

A coding agent reads a skill's `SKILL.md` once and keeps that text for the rest of the session.
When the file changes, for example when a rule is added to `skills/nw-orient/SKILL.md`, a running
session goes on following the old text and nothing tells it.

What exists:

- `nw skills install` puts the skills into `~/.claude/skills` as links to the repository (or as
  copies) and merges nightwright's Claude Code hooks into the user settings
  (`src/nightwright/skills.py`, `src/nightwright/agent_permissions.py`).
- Cursor and Pi load the same `SKILL.md` files. Cursor runs hooks from `~/.cursor/hooks.json`; Pi
  runs extensions from its agent folder.
- Each agent gives the commands it runs its session id: `CLAUDE_CODE_SESSION_ID` (Claude Code),
  `CURSOR_CONVERSATION_ID` (Cursor), `PI_SESSION_ID` (Pi).

## Goals / Non-goals

**Goals**
- A Claude Code, Cursor or Pi session that loaded a skill whose file has changed since is told so on
  its next `nw` command, in one line that names the skill.
- Once per changed text. Loading the skill again records the new text.
- Noting a load and checking for changes use no model, load no config and fail silently.

**Non-goals**
- Reloading a skill for the session, or showing what changed.
- Telling a session that never runs `nw`.
- Telling about a skill loaded before the hooks were installed; nothing was noted for it.
- The check for questions asked only in chat: part of the split of SPEC-0828.

## Decision

Each agent's own hook notes, per session, which skill file was loaded and a fingerprint of its text.
Every `nw` command run by that session compares the fingerprints with the files and prints one line
on stderr when one differs. `nw skills install` installs the hooks for Claude Code and Cursor and
an extension for Pi.

```nw-picture
part: Command line and terminal app
pictures:
  - type: design change
    title: The next nw command names a loaded skill that has since changed
    inside: system
    parts:
      - {name: "Claude, Cursor or Pi", says: "A running session that loads a skill"}
      - {name: Skill load notes, mark: new, says: "Notes the skill text each session loaded", file: skill_note.py}
      - {name: Command line and terminal app, mark: changed, says: "Says once that a loaded skill changed", file: cli.py}
    links:
      - ["Claude, Cursor or Pi", Skill load notes, reports a load]
      - ["Claude, Cursor or Pi", Command line and terminal app, runs nw]
      - [Command line and terminal app, Skill load notes, checks for changes]
```

## Design

### 1. What counts as loading a skill

New module `src/nightwright/skill_note.py` and console script `nw-skill-note` (`pyproject.toml`).
It takes the agent (`claude`, `cursor` or `pi`) as its argument and the hook's JSON on stdin. It
imports only the standard library and `nightwright.paths`.

A **skill file** is `<root>/<name>/SKILL.md`. The user roots are `~/.claude/skills`,
`~/.agents/skills`, `~/.cursor/skills` and the Pi agent folder's `skills` (`PI_CODING_AGENT_DIR`,
else `~/.pi/agent`). The project roots are `.claude/skills`, `.agents/skills`, `.cursor/skills` and
`.pi/skills` in the session's working directory and its parents, up to the repository root. A name
is looked up in the user roots first, then in the project roots; `claude` looks only in the
`.claude` ones. A path that was read counts when it is, after resolving links, the same file as a
skill file.

| Agent | Event | Loaded skill |
|---|---|---|
| Claude Code | `PreToolUse` on `Skill` | the name in `tool_input.skill` |
| Claude Code | `UserPromptSubmit` | the name of a prompt that starts with `/<name>` |
| Cursor | `beforeReadFile` | `file_path`, when it is a skill file |
| Cursor | `beforeSubmitPrompt` | the name of a prompt that starts with `/<name>`, and attached skill files |
| Pi | `tool_call` of `read` | the path, when it is a skill file |
| Pi | `input` | the name of a text that starts with `/skill:<name>` |

A name with no skill file (a built-in command, a `plugin:skill`) is ignored. A Claude Code payload
with an `agent_id` comes from a sub-agent and is ignored.

The session id is `session_id` (Claude Code and the Pi extension) or `conversation_id` (Cursor). An
id with characters outside `A-Z a-z 0-9 . _ -` is ignored.

### 2. The record

`<data_dir>/agentic/skill_loads/<session id>.json`, written atomically:

```json
{"skills": {"/home/u/.claude/skills/nw-orient/SKILL.md": {"name": "nw-orient", "sha256": "…"}}}
```

The key is the path the skill was found at, not the resolved one, so a link install follows the
repository and a `--copy` install changes when it is installed again. A later load of the same path
replaces the fingerprint. Writing a record also removes records untouched for 30 days.

`nw-skill-note` always exits 0, whatever goes wrong. It prints nothing for Claude Code (the output
of a `UserPromptSubmit` hook would enter the context) and for Pi. For Cursor it prints the answer
that lets the step go on (`{"permission": "allow"}` for a read, `{"continue": true}` for a prompt).

### 3. The notice

`skill_note.changed(env)` is called from the root group in `src/nightwright/cli.py` before the
subcommand runs, also for a bare `nw`. It takes the first of `PI_SESSION_ID`,
`CURSOR_CONVERSATION_ID` and `CLAUDE_CODE_SESSION_ID` that is set, reads that session's record,
hashes each listed file and touches the record. When files differ it prints one line on **stderr**,
so `--json` output stays clean:

```
nw: the skill nw-orient changed since this session loaded it; read /home/u/.claude/skills/nw-orient/SKILL.md again
```

Several changed skills share the one line, each with its path. It then stores the new fingerprints,
so the same text is announced once. A file that is gone is not announced. Any error means no line
and the command runs as before.

No line is printed, and nothing is marked as told, for commands whose stderr the session does not
read: `queue conductor-guard` (a hook), `queue events --follow` and `mailbox follow` (monitors).

Known limits, accepted: a sub-agent shares its session's id, so its `nw` command can receive the
line; and a command run with `2>/dev/null` hides it.

### 4. Installation

- **Claude Code.** `agent_permissions.sync` adds, only when the command is not there yet, a
  `PreToolUse` entry with matcher `Skill` and a `UserPromptSubmit` entry without a matcher, both
  running `nw-skill-note claude || true`. `_load` checks that an existing `hooks.UserPromptSubmit`
  is a list, and `_has_hook` looks under the event it is given.
- **Cursor.** Entries `beforeReadFile` and `beforeSubmitPrompt` running
  `nw-skill-note cursor || true` are merged into `<cursor dir>/hooks.json` (`version: 1`). Other
  entries are kept. A file that is not valid JSON of that shape is an error and is not rewritten.
- **Pi.** The packaged `src/nightwright/skill_note_pi.ts` is written to
  `<pi dir>/extensions/nw-skill-note.ts`. It passes `{session_id, cwd, path}` or
  `{session_id, cwd, prompt}` to `nw-skill-note pi` and ignores every failure. It starts with a
  marker comment; a file of that name without it is not overwritten unless `--force`.

`nw skills install` and `nw skills list` take `--cursor-dir` and `--pi-dir`. The defaults
(`~/.cursor`, the Pi agent folder) apply only when neither `--dest` nor `--settings` is given, and an
agent whose default folder does not exist is skipped and reported as not found.
`--no-permissions` installs no hooks and no extension. `install` prints what it added; `list` counts
a missing entry or an outdated extension as missing.

Each install step adds to the hooks already there, so it does not depend on which other nightwright
hooks exist.

### Map changes

- `Command line and terminal app`: `does` unchanged; add `src/nightwright/skill_note*` to `owns`.
- `_records.yaml`: add the record `Skill load note` (`where`: one file per session; `fields`: skill,
  "its text, as a fingerprint"). It relates to no other record.

## Alternatives considered

- **Compare the session's start time with the file's modification time.** It does not know which
  skills were loaded, and a checkout or reinstall touches files whose text is unchanged.
- **Read each agent's transcript at the time of the `nw` command.** Three private formats, large
  files on every command.
- **Tell the session from a hook on its next turn.** It needs a second path per agent; the `nw`
  command is common to all three.
- **Print on stdout.** It would break `--json` output and pipes.

## Acceptance criteria

- [x] For each row of the table in Design 1, the recorded payload writes a record with the skill's
      path, name and fingerprint; an unknown name, a read of a file that is not a skill file, a
      Claude Code sub-agent payload and an unsafe session id write nothing.
- [x] After the file of a noted skill changes, the next `nw` command of that session prints exactly
      one line on stderr naming the skill and its path, its stdout is unchanged, and the command
      after it prints nothing. Two changed skills are named in that one line.
- [x] No line for an unchanged or removed file, for a text changed and changed back, for another
      session, or without any of the three session variables. Loading the skill again records the
      new text.
- [x] A link install is announced when the repository file changes, and a `--copy` install when it
      is installed again with a changed file.
- [x] `queue conductor-guard`, `queue events --follow` and `mailbox follow` print no line and leave
      the change to be announced by the next command.
- [x] `nw-skill-note` exits 0 on unreadable input and an unwritable store, prints nothing for
      Claude Code and Pi, prints the allowing answer for Cursor, and does not import `click`,
      `yaml`, `rich` or the config. An unreadable record leaves an `nw` command's result unchanged.
- [x] Records untouched for 30 days are removed when a record is written.
- [x] `nw skills install` adds the two Claude Code entries, the two Cursor entries and the Pi
      extension once, keeps existing entries, refuses a malformed Cursor file and a foreign
      extension file, and skips an absent agent folder. `nw skills list` reports them missing before
      and present after.
- [x] With `--dest` or `--settings` and no `--cursor-dir` / `--pi-dir`, and with `--no-permissions`,
      nothing is written for Cursor or Pi.
- [ ] (post-merge) A real Claude Code session is told. Check: after `nw skills install`, in a scratch
      repository with a skill under `.claude/skills/`, load it once through the model and once by
      typing its name, edit it each time, run `nw next` and see the line.
- [ ] (post-merge) A real Cursor session is told. Check: the same scratch skill in Cursor; also see
      that reads and prompts still go through, or record `failed` with what was seen.
- [ ] (post-merge) A real Pi session is told. Check: the same scratch skill in Pi, loaded by a read
      and by `/skill:<name>`.

## Test plan

- **Fixtures:** `tests/fixtures/skill_note/*.json`, one hook payload per row of the table in
  Design 1, in the shape the agent sends.
- **Automated tests**, all with temporary home, config, data, settings, Cursor and Pi paths:
  - `tests/test_skill_note.py` (new, `pytestmark = pytest.mark.fast`): payload parsing and lookup,
    the record, the notice through the CLI (stderr, stdout unchanged, once, several skills, the
    skipped commands, each session variable), link and copy installs, fail-silent paths, the import
    check in a subprocess, pruning.
  - `tests/test_agent_permissions.py` and `tests/test_skills.py` (extended): the Claude Code,
    Cursor and Pi entries, idempotence, kept entries, refusals, the listing and the write guards.
    The Pi extension is checked as installed text; its behavior is the post-merge check.
  - `tests/test_no_settings_writes.py` (run): still passes.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0.
- **Regression guard:** the existing tests in the named modules pass; the project's gates pass.
- **Manual verification:** none before merge; the post-merge criteria cover the real agents.

### Test record (2026-12-28)

`uv run pytest -q -n 4 tests/test_skill_note.py tests/test_agent_permissions.py tests/test_skills.py
tests/test_no_settings_writes.py` passed. `python3 tools/test_tiers.py --check`,
`python3 tools/system_map.py` and `python3 tools/spec_lint.py` exit 0. The affected tests and the
suites are left to the queue's gates.

After the first gate run: `tests/test_dashboard_layout.py` (on a worker), `tests/test_system_map.py`,
`tests/test_rich_output_guard.py` and the four files above passed.

After the second gate run: `tests/test_rename_nightwright.py`, which now expects the
`skill_note_hook` key from `agent_permissions.sync`, passed, as did `tests/test_agent_permissions.py`,
`tests/test_skills.py`, `tests/test_skill_note.py`, `tests/test_doctor.py`, `tests/test_nw_checkout.py`,
`tests/test_no_settings_writes.py` and `tests/test_conductor_git_guard.py`.

After the review: `tests/test_skill_note.py`, `tests/test_agent_permissions.py`,
`tests/test_skills.py`, `tests/test_no_settings_writes.py`, `tests/test_rich_output_guard.py` and
`tests/test_rename_nightwright.py` passed. The tests of the background commands and of the `nw`
child processes fail with the muting and the new skipped forms taken out.

Also run by hand, with a temporary home and data dir: the installed `nw-skill-note` and `nw` (the
line once, stdout unchanged), and the Pi extension loaded by Node against a stub `pi` object, with
and without `nw-skill-note` on the `PATH`. No real agent was driven; that is the post-merge checks.

- AC1: `tests/test_skill_note.py::test_each_payload_writes_a_record`,
  `::test_payloads_that_write_nothing`
- AC2: `tests/test_skill_note.py::test_next_command_names_the_changed_skill_once`,
  `::test_two_changed_skills_share_one_line`,
  `::test_nw_children_of_a_command_neither_print_nor_consume`,
  `::test_the_forms_the_session_reads_still_tell`,
  `::test_muting_is_only_for_the_session_that_was_muted`
- AC3: `tests/test_skill_note.py::test_no_line_when_unchanged_removed_reverted_or_another_session`,
  `::test_loading_again_records_the_new_text`
- AC4: `tests/test_skill_note.py::test_link_and_copy_installs`
- AC5: `tests/test_skill_note.py::test_hooks_and_monitors_neither_print_nor_consume`
- AC6: `tests/test_skill_note.py::test_unreadable_input`,
  `::test_output_with_a_writable_and_an_unwritable_store`,
  `::test_the_script_runs_without_click_yaml_rich_or_the_config`,
  `::test_an_unreadable_record_leaves_the_command_unchanged`
- AC7: `tests/test_skill_note.py::test_old_records_are_removed_when_one_is_written`
- AC8: `tests/test_skills.py::test_default_install_and_list_cover_cursor_and_pi`,
  `::test_absent_agent_folders_are_skipped_and_reported`,
  `::test_install_refuses_bad_cursor_and_foreign_pi_files`, and the SPEC-0830 tests in
  `tests/test_agent_permissions.py`
- AC9: `tests/test_skills.py::test_nothing_for_cursor_or_pi_with_dest_settings_or_no_permissions`,
  `::test_no_permissions_beats_given_agent_folders`

### As shipped (2026-12-28)

- More than the three commands of Design 3 print and mark nothing: `queue run` without `--detach`
  (the runner, also after it restarts itself), `queue runner-job`, `herdr watch`, `gate _exec` and
  `campaign tail --follow-campaign` (a viewer pane). `queue run --detach` itself still tells.
- Every `nw` process an `nw` command starts is muted for that command's session, through the
  environment variable `NW_SKILL_NOTICE_MUTED`. This covers the follower's `mailbox list` preflight
  and the runner's `mailbox wake`, whose stderr the session never reads. An agent started under
  such a process has its own session id and is told as usual.
- A skill found by the path that was read is noted only when its folder name is one a typed name
  could have, because the name goes into the notice.
- A `hooks.json` that is a link stays a link. `nw skills install` warns when `nw-skill-note` is not
  on the `PATH`.
- A session started inside another agent's session inherits its variable. Where that one comes
  first in the order, the inner session is not told and can use up the outer session's notice.
- Reading and writing a record holds a lock on the records folder, so two skills loaded at once are
  both noted.
- For Cursor, input whose event cannot be read is answered with both `permission: allow` and
  `continue: true`.
- `nw skills list` counts the Claude Code, Cursor and Pi entries in its one `hooks` line and names
  an agent that was not found on its own line.
- `--force` also applies to the Pi extension file.
- The new record makes nine boxes in the stored data view, so the tests that pin this repository's
  list of records (`tests/test_system_map.py`, `tests/test_dashboard_layout.py`) name it.
- `tests/test_rich_output_guard.py` lists the two plain writes of `skill_note.py`: the notice line,
  which Rich would wrap, and Cursor's JSON answer.
- `tests/conftest.py` now clears `CURSOR_CONVERSATION_ID` and `PI_SESSION_ID` too, so a test run
  inside such a session reads no real record.

## Rollout / migration

After merge, run `nw skills install` once, with `nw-skill-note` on the `PATH` each agent uses for
hooks. Sessions started afterwards are noted. No data moves.

## Split remainders

- IDEA-2039 — Tell a session that a plugin skill it loaded has changed — a skill that comes from an agent plugin (`plugin:skill`) has no file in a user or project skill folder, so its loads are not noted (needs: this)

## Post-merge checks

- AC10 — pending — IDEA-2019-20261228-645e — after `nw skills install`, in a scratch repository with a skill under `.claude/skills/`, load it once through the model and once by typing its name, edit it each time, run `nw next` and see the line.
- AC11 — pending — IDEA-2019-20261228-645e — the same scratch skill in Cursor; also see that reads and prompts still go through, or record `failed` with what was seen.
- AC12 — pending — IDEA-2019-20261228-645e — the same scratch skill in Pi, loaded by a read and by `/skill:<name>`.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
