---
id: SPEC-0853
title: "Note the skills of a plugin loaded from a zip file or a URL"
short_title: "Note skills of zip and URL plugins"
status: done
owner: user
kind: feature
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2086
parent: none
depends_on: [SPEC-0843]
tags: [agentic, skills, hooks, plugins]
---

## Context

[SPEC-0843](./0843-note-the-skills-of-plugins-claude-code-does-not.md) notes the skills of plugins
that Claude Code does not list as installed, but not of a plugin loaded from a `--plugin-dir` `.zip`
or a `--plugin-url`. Claude Code unpacks those in a folder that the command line does not name, so
nothing is noted and nothing is said. When such a plugin has the name of an installed one, the
installed plugin's file is noted instead.

Seen with Claude Code 2.1.358 in probe sessions (no model call was made):

- The unpacked plugins are under `<temp>/claude-plugin-session-<16 hex>/`, where `<temp>` is
  `CLAUDE_CODE_TMPDIR`, else `TMPDIR`. The folder is there when the `UserPromptSubmit` hook runs and
  is removed when the session ends.
- A `--plugin-dir a.zip` is unpacked to `inline-<n>-a`. A `--plugin-url …/a.zip` is saved as
  `url-<n>-a.zip` and unpacked to `inline-<n>-url-<n>-a`. The query of the URL is not used, and `.`
  and `%` of a name became `-`.
- A zip that holds one folder with the plugin in it is loaded from that folder.
- A plugin without a manifest is called by the unpacked folder's name without `inline-<n>-`
  (`a`, or `url-<n>-a` for a URL).
- The files get the time of unpacking, not the times stored in the zip.
- Nothing of the process names the folder: not its command line, its environment, its open files or
  its `PATH`. The hook's environment has `CLAUDE_PID`, the `claude` process.

## Goals / Non-goals

**Goals**
- A Claude Code session that loaded a skill of a plugin from a zip file or a URL is told, on its
  next `nw` command, when Claude Code's copy of that skill's text has changed.
- Nothing to install again: the hooks of SPEC-0830 stay as they are.

**Non-goals**
- Cursor and Pi sessions.
- Downloading a URL or opening a zip file from nightwright.
- Reading the session transcript.
- Systems without `/proc`, as in SPEC-0843.

## Decision

For a Claude Code session started with a plugin zip or a plugin URL, `skill_note` looks the
`plugin:skill` up in the copy that Claude Code unpacked for that session, and treats it as an inline
plugin. The copy is found in the temporary folder by the zip names the process was started with and
by the time the process started.

The notice follows that copy: a zip rebuilt on disk, or new content behind a URL, is announced once
Claude Code has unpacked it again (a resumed session, or a reload of the plugins), which is also
when the session can read it.

```nw-picture
part: Command line and terminal app
picture: none
```

## Design

All changes are in `src/nightwright/skill_note.py`, which keeps to the standard library and
`nightwright.paths`.

### 1. What the session was started with

From `/proc/<CLAUDE_PID>/cmdline` and `CLAUDE_CODE_PLUGIN_DIRS`, read as in SPEC-0843:

- every `--plugin-dir` value and variable part that ends in `.zip` (any case): kind `dir`, name the
  file name without `.zip`;
- every `--plugin-url <url>` and `--plugin-url=<url>`: kind `url`, name the last part of the URL's
  path (query and fragment left out) without `.zip`.

With neither, and without a numeric `CLAUDE_PID` of a readable process, the temporary folder is not
looked at.

Names are compared by their **slug**: every character outside `A-Za-z0-9` becomes `-`, on the
expected name and on the unpacked folder's name alike.

### 2. The session's unpacked folder

The temporary folders looked in are: that of the process (`CLAUDE_CODE_TMPDIR`, else `TMPDIR`, else
`/tmp`, from `/proc/<pid>/environ`; no other value of that file is used), and the hook's or
command's own `CLAUDE_CODE_TMPDIR` when set.

An **unpacked plugin** is a folder `inline-<n>-<name>` directly under a
`claude-plugin-session-*` folder; with `url-<m>-` after `inline-<n>-` it is of kind `url`, else
`dir`. A folder with a `.` in its name (a staging folder) is skipped.

A `claude-plugin-session-*` folder can be the session's only when:

- it belongs to the current user;
- it has at least one unpacked plugin, and the kind and slug of each is among those of section 1;
- none of its unpacked plugins was modified before the process started (0.1 s of slack). The start
  is the field `starttime` of `/proc/<pid>/stat` set against `CLOCK_BOOTTIME`.

Of several, the one whose oldest unpacked plugin was modified first is the session's: a process
unpacks right after it starts, so a session started later has later times.

### 3. The plugins in it

In the order of `<n>` as a number. The plugin's folder is the unpacked folder, or its only child
folder when the unpacked folder has neither `.claude-plugin/plugin.json` nor `skills/`. The
plugin's name is the `name` of its `plugin.json` when that is a safe name, else the unpacked
folder's name without `inline-<n>-`. Its skills are found with the existing `_skills`.

### 4. Where it stands in the lookup

These are inline plugins (rule 1 of SPEC-0843 section 1): if any inline plugin has the name
`<plugin>`, only inline ones are looked in. Those in named folders come first, then the unpacked
ones. `<plugin>@inline` set to `false` in `enabledPlugins` skips both.

### 5. The record and the check

An unpacked plugin's folder is new in every process, so its entry has
`"plugin": {"source": "unpacked", "id": "<plugin>", "project": ""}`, and `_current` looks the skill
up again as in sections 1 to 4, for the `CLAUDE_PID` of the running command. When nothing is found
(the plugin was not given again, or the command has no `CLAUDE_PID`) the entry stays and nothing is
printed. The notice line is unchanged.

### Known limits, accepted

- A change of the zip on disk or behind the URL is not seen before Claude Code unpacks it again.
- A session that reloaded a changed plugin while a session with the same zip names, started after
  it, is alive may be given the other session's copy.
- A URL or file name that Claude Code turns into a folder name in another way than the slug gives
  (not seen beyond `.` and `%`) is not found. Then nothing is noted, or the installed plugin of the
  same name.
- A zip named by `CLAUDE_CODE_PLUGIN_DIRS`, a reload of the plugins and the `/tmp` fallback were not
  seen in the probes.

## Alternatives considered

- **Read the skill from the zip file.** It sees a rebuilt zip at once, but the session cannot read a
  file inside a zip, the plugin's name and layout would have to be worked out a second time, and a
  URL has no zip to read without the session's folder.
- **Take any unpacked folder with the plugin's name.** Sessions with other zips, and folders left by
  a killed session, would answer for each other.
- **Take the folder from the transcript.** Rejected in SPEC-0843: it is written after the hook.
- **Download the URL again at the check.** A hook and an `nw` command must not use the network.

## Acceptance criteria

- [x] A Claude Code `Skill` payload and a typed `/plugin:skill` prompt write a record with `source`
      `unpacked` and the unpacked file's path, for a plugin of a `--plugin-dir` zip, of a
      `--plugin-url` (also in the `=` form and with a query) and of a zip in
      `CLAUDE_CODE_PLUGIN_DIRS`.
- [x] A zip with one wrapping folder is noted, a plugin without a manifest is named by the unpacked
      folder without `inline-<n>-`, and a name with `.`, `%` or a space is matched.
- [x] The temporary folder is the process's `CLAUDE_CODE_TMPDIR`, else its `TMPDIR`.
- [x] A session folder older than the process, one with an unpacked plugin the process was not
      started with, and one of another user are not used; of two that qualify, the one unpacked
      first is used. A process started with no zip and no URL uses none.
- [x] A zip or URL plugin wins over an installed plugin of the same name, also when it lacks the
      skill (nothing is written then), and is skipped when `<plugin>@inline` is `false`.
- [x] After a new process of the same session has unpacked a changed text in another folder, the
      next `nw` command prints exactly one line on stderr naming `plugin:skill` and the new file,
      and the command after it prints nothing. With an unchanged text nothing is printed. Without a
      folder for the plugin nothing is printed and the entry stays.
- [x] A process that has ended, a zip that was not unpacked, a sub-agent payload and a `cursor` or
      `pi` payload write nothing, and the hook exits 0 with its usual output.
- [x] The earlier cases of `tests/test_skill_note.py` pass with their assertions unchanged, and the
      hook still imports no `click`, `yaml`, `rich` or config.
- [ ] (post-merge) A real Claude Code session is told about skills of zip and URL plugins. Check:
      (no person needed) run `claude -p --plugin-dir <scratch>.zip` with the prompt
      `/<plugin>:<skill>` and see the entry with `source` `unpacked` in the session's record under
      `agentic/skill_loads/`; change the text, build the zip again, resume with
      `claude -p --resume <id> --plugin-dir <scratch>.zip --allowedTools 'Bash(nw *)'` asking it to
      run `nw next`, and see the line. Repeat with `--plugin-url` served by
      `python3 -m http.server` on `127.0.0.1`.

## Test plan

- **Automated tests:** extend `tests/test_skill_note.py` (it keeps its one marker,
  `pytestmark = pytest.mark.fast`). Its `env` fixture also sets `TMPDIR` and `CLAUDE_CODE_TMPDIR`
  under the temporary home, so no real session folder is read. The stand-in `claude` process of
  SPEC-0843 is started with `--plugin-dir <name>.zip` and `--plugin-url` arguments; the tests build
  the unpacked session folders after it has started and set their times with `os.utime` for the
  older and later cases. Another user's folder is made by replacing the user id the module compares
  with. The tests cover every criterion above that is not marked post-merge.
- **Regression guard:** the earlier tests of `tests/test_skill_note.py` and
  `tests/test_no_settings_writes.py` pass; the project's gates pass.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none before merge; the post-merge criterion covers the real program.

### Test record (2026-12-28)

`uv run pytest -q tests/test_skill_note.py tests/test_no_settings_writes.py`: all passed.
`python3 tools/test_tiers.py --check`: exit 0. `python3 tools/spec_lint.py`: exit 0. The affected
tests were left to gating. No manual verification before merge; the post-merge check is pending.

The test for each criterion:

- AC1: `tests/test_skill_note.py::test_a_zip_or_url_skill_load_is_recorded`
- AC2: `tests/test_skill_note.py::test_a_zip_with_one_wrapping_folder_is_noted`,
  `tests/test_skill_note.py::test_a_zip_with_two_folders_is_not_unwrapped`,
  `tests/test_skill_note.py::test_a_folder_with_a_manifest_and_no_skills_folder_is_not_unwrapped`,
  `tests/test_skill_note.py::test_an_unpacked_plugin_without_a_manifest_name_is_named_by_its_folder`,
  `tests/test_skill_note.py::test_a_name_with_other_characters_is_matched`
- AC3: `tests/test_skill_note.py::test_the_temporary_folder_of_the_process_is_looked_in`,
  `tests/test_skill_note.py::test_the_temporary_folder_is_tmp_without_a_variable`
- AC4: `tests/test_skill_note.py::test_a_session_folder_that_cannot_be_this_sessions_is_not_used`,
  `tests/test_skill_note.py::test_a_time_just_before_the_start_is_within_the_slack`,
  `tests/test_skill_note.py::test_a_staging_folder_and_other_folders_are_skipped`,
  `tests/test_skill_note.py::test_of_two_session_folders_the_one_unpacked_first_is_used`
- AC5: `tests/test_skill_note.py::test_a_zip_plugin_replaces_the_installed_one`,
  `tests/test_skill_note.py::test_a_named_folder_comes_before_an_unpacked_plugin`,
  `tests/test_skill_note.py::test_unpacked_plugins_are_looked_in_by_number`
- AC6: `tests/test_skill_note.py::test_a_new_process_that_unpacked_a_changed_text_is_announced_once`,
  `tests/test_skill_note.py::test_without_a_folder_for_the_plugin_the_entry_stays`
- AC7: `tests/test_skill_note.py::test_a_zip_skill_that_cannot_be_found_writes_nothing`,
  `tests/test_skill_note.py::test_cursor_and_pi_do_not_look_in_unpacked_plugins`
- AC8: the earlier tests of the file with their assertions unchanged (the `env` fixture now sets the
  two temporary-folder variables and the `claude` stand-in takes an environment), and
  `tests/test_skill_note.py::test_the_script_runs_without_click_yaml_rich_or_the_config`

### As shipped

Built as designed.

## Rollout / migration

None needed beyond the merge: the installed hooks call the new code, and earlier records stay
valid. A skill loaded before the merge was not noted and is not announced.

## Split remainders

None.

## Post-merge checks

- AC9 — pending — IDEA-2086-20261228-b16b — (no person needed) run `claude -p --plugin-dir <scratch>.zip` with the prompt `/<plugin>:<skill>` and see the entry with `source` `unpacked` in the session's record under `agentic/skill_loads/`; change the text, build the zip again, resume with `claude -p --resume <id> --plugin-dir <scratch>.zip --allowedTools 'Bash(nw *)'` asking it to run `nw next`, and see the line. Repeat with `--plugin-url` served by `python3 -m http.server` on `127.0.0.1`.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
