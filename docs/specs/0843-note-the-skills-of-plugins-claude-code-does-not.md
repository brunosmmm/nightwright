---
id: SPEC-0843
title: "Note the skills of plugins Claude Code does not list as installed"
short_title: "Note skills of unlisted plugins"
status: done
owner: user
kind: feature
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2057
parent: none
depends_on: [SPEC-0839]
tags: [agentic, skills, hooks, plugins]
---

## Context

[SPEC-0839](./0839-tell-a-session-that-a-plugin-skill-it-loaded-has.md) notes the load of a plugin
skill so that a later `nw` command can say the text has changed. For Claude Code it looks only in
the plugins of `installed_plugins.json` (and in the skills synced from claude.ai under
`skills/synced`). A plugin that Claude Code loads without listing it there is missed, so nothing is
noted and nothing is ever said.

Seen with Claude Code 2.1.358, in its own text and in two probe sessions:

- Claude Code calls such a plugin `<plugin>@inline` (`--plugin-dir`), `<plugin>@synced` (delivered
  from claude.ai) or `<plugin>@skills-dir` (a plugin folder under `.claude/skills/`).
- `--plugin-dir rel` and `--plugin-dir=rel` work, a relative path counts from the folder `claude`
  was started in, and a folder of plugins loads each child. The variable
  `CLAUDE_CODE_PLUGIN_DIRS`, a `:`-separated list, loads inline plugins too.
- A hook's input names only the skill (`plugin:skill`), no folder. The hook's environment has
  `CLAUDE_PID`; in a session's own commands that is the `claude` process, whose command line holds
  the `--plugin-dir` arguments.
- The session transcript does record the skill's folder, but only after the `PreToolUse` hook has
  run.
- Synced plugins are kept under `<Claude folder>/plugins/synced/<bucket>/`; a complete bucket holds
  a `.last-complete-round` file. This computer has no synced plugin, so the folders inside a bucket
  have **not** been seen.

## Goals / Non-goals

**Goals**
- A Claude Code session that loaded a skill of a `--plugin-dir` plugin, a synced plugin or a
  skills-folder plugin is told, on its next `nw` command, when that skill's text has changed.
- Nothing to install again: the hooks of SPEC-0830 stay as they are.

**Non-goals**
- Cursor and Pi sessions: their lookup stays that of SPEC-0839.
- Plugins built into Claude Code: they have no skill file on disk.
- Reading the session transcript.
- Systems without `/proc`: there only `CLAUDE_CODE_PLUGIN_DIRS` names inline plugins. nightwright
  runs its agents on Linux.

## Decision

For a Claude Code session, `skill_note` also looks up `plugin:skill` in the folders the session was
started with (`--plugin-dir`, read from the `claude` process, and `CLAUDE_CODE_PLUGIN_DIRS`), in
plugin folders under `.claude/skills/`, and in the synced plugins folder. A plugin loaded from a zip
file or a URL is left to a later spec.

```nw-picture
part: Command line and terminal app
picture: none
```

## Design

All changes are in `src/nightwright/skill_note.py`, which keeps to the standard library and
`nightwright.paths`. The **Claude folder** is as in SPEC-0839.

### 1. Where a `plugin:skill` is looked up

Only for agent `claude`. `anthropic-skills:<skill>` is looked up in the synced skills first, as
today. Then, in this order, the first hit wins:

1. **Inline plugins.** If any inline plugin has the name `<plugin>`, only inline ones are looked
   in: a local copy replaces an installed plugin of the same name.
2. **Installed plugins**, as in SPEC-0839.
3. **Skills-folder plugins.**
4. **Synced plugins.**

A plugin whose `<plugin>@inline`, `<plugin>@skills-dir` or `<plugin>@synced` key is `false` in
`enabledPlugins` is skipped (read with the existing `_enabled`, which stays the only place that
names the settings files).

In every kind the skills of a plugin folder are found with the existing `_skills` (manifest folder
`.claude-plugin`), with its rule that nothing may resolve outside the plugin folder. A plugin's name
is the `name` of its `.claude-plugin/plugin.json` when that is a safe name, else its folder's name.

### 2. Inline plugin folders

The folders named, in this order:

- every `--plugin-dir <path>` and `--plugin-dir=<path>` argument of the process `CLAUDE_PID`, read
  from `/proc/<pid>/cmdline` and split at its NUL bytes;
- every non-empty part of `CLAUDE_CODE_PLUGIN_DIRS`, split at `os.pathsep`.

A relative path counts from `/proc/<pid>/cwd`, else from the payload's `cwd`. A named folder that
has `.claude-plugin/plugin.json` or `skills/` is one plugin. Otherwise each child folder with
`.claude-plugin/plugin.json` is one. A named file (a `.zip`), a missing folder, a `CLAUDE_PID` that
is not a number and an unreadable `/proc` entry count as absent. `/proc` is read only when a
`plugin:skill` is being looked up.

### 3. Skills-folder plugins

A folder with `.claude-plugin/plugin.json` directly under `<Claude folder>/skills/`, then under the
project `.claude/skills/` folders that `_roots` lists for a Claude session.

### 4. Synced plugins

The bucket is the folder of `<Claude folder>/plugins/synced/` whose `.last-complete-round` was
modified last. Because the layout inside a bucket has not been seen, plugin folders are found by
their manifest: every folder up to three levels below the bucket that holds
`.claude-plugin/plugin.json`. Hidden folders are not entered, links to folders are not followed and
nothing below a plugin folder is searched. Of several plugins with the name that have the skill,
the one whose `plugin.json` was modified last is used. A synced plugin needs a manifest.

### 5. The record and the check

- An inline or skills-folder plugin's folder stays where it is, so its entry is a plain one (no
  `plugin` key), checked at its path as in SPEC-0830.
- A synced plugin's folder may move when claude.ai sends a new version. Its entry has
  `"plugin": {"source": "synced", "id": "<plugin>", "project": ""}`, and `_current` looks the skill
  up again as in section 4. A later load replaces the older entry, as for other plugin entries.

The notice line is unchanged.

Known limits, accepted: SPEC-0839's limits about a session that keeps an old version; and a plugin
loaded from a zip file or a URL that has the name of an installed plugin gets the installed
plugin's file noted. The folders inside a synced bucket have not been seen; the synced lookup is
tested only against built folders.

## Alternatives considered

- **Take the folder from the transcript** ("Base directory for this skill"). It is exact for every
  kind of plugin, but it is written after the hook that runs at the load. Using it needs another
  hook, installed again, or a fingerprint taken later that may already be of the new text, and it
  ties nightwright to the transcript's format.
- **Ask `claude plugin list`.** It starts a slow process from a hook and does not know the
  `--plugin-dir` of the running session.
- **Search the disk for a plugin folder of that name.** It finds folders the session did not load.

## Acceptance criteria

- [x] A Claude Code `Skill` payload and a typed `/plugin:skill` prompt write a record for a skill of
      a plugin named by `--plugin-dir <path>` or `--plugin-dir=<path>` on the `CLAUDE_PID` process,
      with a relative path, a folder of plugins, a plugin without a manifest and a
      `CLAUDE_CODE_PLUGIN_DIRS` entry each covered. The entry has no `plugin` key. A plugin whose
      `plugin.json` is broken is named by its folder, its `skills/` are still noted, and the hook
      exits 0.
- [x] An inline plugin wins over an installed plugin of the same name, also when the inline one
      lacks the skill (nothing is written then).
- [x] A skill of a plugin folder under the Claude folder's `skills/` or a project's
      `.claude/skills/` is noted.
- [x] A skill of a plugin in the newest complete synced bucket is noted with `source` `synced`, at
      one, two and three folder levels below the bucket.
- [x] A plugin set to `false` in `enabledPlugins` under its `@inline`, `@skills-dir` or `@synced`
      key is skipped.
- [x] After the text of a noted inline, skills-folder or synced skill changes, the next `nw` command
      prints exactly one line on stderr naming `plugin:skill` and the file, and the command after it
      prints nothing. This holds too when the synced plugin's new version is in another folder, and
      the line then names the new path.
- [x] A missing or non-numeric `CLAUDE_PID`, a process that has ended, a `--plugin-dir` that names a
      zip file or a missing folder, a sub-agent payload and a `cursor` or
      `pi` payload that only an unlisted plugin could answer write nothing, and the hook exits 0
      with its usual output.
- [x] The earlier cases of `tests/test_skill_note.py` pass unchanged, and the hook still imports no
      `click`, `yaml`, `rich` or config.
- [ ] (post-merge) A real Claude Code session is told about skills of unlisted plugins. Check: (no
      person needed) run `claude -p --plugin-dir <scratch plugin with one skill>` once asking the
      model to use `<plugin>:<skill>` and once with the prompt `/<plugin>:<skill>`, and see the
      skill's entry in each session's record under `agentic/skill_loads/`; change the text, resume a
      session with `claude -p --resume <id> --plugin-dir <scratch plugin>
      --allowedTools 'Bash(nw *)'` asking it to run `nw next`, and see the line. Repeat with a
      plugin folder under `~/.claude/skills/`.

## Test plan

- **Automated tests:** extend `tests/test_skill_note.py` (it keeps its one marker,
  `pytestmark = pytest.mark.fast`). Its `env` fixture also clears `CLAUDE_PID` and
  `CLAUDE_CODE_PLUGIN_DIRS`, so a test run inside a Claude session sees neither. For the command
  line cases, a real child process stands in for `claude`: Python waiting on stdin, started with
  `--plugin-dir` arguments and a chosen working directory, its id put in `CLAUDE_PID`. Plugin,
  skills-folder and synced-bucket folders are built under the temporary home. The tests cover every
  criterion above that is not marked post-merge.
- **Regression guard:** the earlier tests of `tests/test_skill_note.py` and
  `tests/test_no_settings_writes.py` pass; the project's gates pass.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none before merge; the post-merge criterion covers `--plugin-dir` and
  skills-folder plugins in the real program; synced plugins are covered by the tests only.

### Test record (2026-12-28)

`uv run pytest -q tests/test_skill_note.py tests/test_no_settings_writes.py`: all passed.
`python3 tools/test_tiers.py --check`: exit 0. `spec_lint`: exit 0. The affected tests were left to
gating. No manual verification before merge; the post-merge check is pending.

The test for each criterion:

- AC1: `tests/test_skill_note.py::test_a_plugin_dir_skill_load_is_recorded`, `tests/test_skill_note.py::test_each_child_of_a_folder_of_plugins_is_one`,
  `tests/test_skill_note.py::test_a_plugin_without_a_usable_manifest_is_named_by_its_folder`, `tests/test_skill_note.py::test_the_plugin_dirs_variable`,
  `tests/test_skill_note.py::test_every_plugin_dir_argument_counts`
- AC2: `tests/test_skill_note.py::test_an_inline_plugin_replaces_the_installed_one`
- AC3: `tests/test_skill_note.py::test_a_skills_folder_plugin_is_noted`
- AC4: `tests/test_skill_note.py::test_a_synced_plugin_is_noted_up_to_three_levels_down`,
  `tests/test_skill_note.py::test_synced_plugins_that_are_not_looked_in`,
  `tests/test_skill_note.py::test_the_newest_synced_plugin_that_has_the_skill_is_used`
- AC5: `tests/test_skill_note.py::test_a_disabled_unlisted_plugin_is_skipped`,
  `tests/test_skill_note.py::test_a_disabled_inline_plugin_does_not_hide_the_installed_one`
- AC6: `tests/test_skill_note.py::test_a_changed_unlisted_skill_is_announced_once`,
  `tests/test_skill_note.py::test_a_new_synced_version_in_another_folder_is_announced`
- AC7: `tests/test_skill_note.py::test_unlisted_plugins_that_cannot_be_found_write_nothing`,
  `tests/test_skill_note.py::test_cursor_and_pi_do_not_look_in_unlisted_plugins`
- AC8: the earlier tests of the file, unchanged but for two variables the `env` fixture now clears,
  and `tests/test_skill_note.py::test_the_script_runs_without_click_yaml_rich_or_the_config`.

### As shipped

Built as designed. Points the Design left open:

- An inline plugin that is skipped because of `enabledPlugins` does not count for rule 1: the
  installed, skills-folder and synced plugins of that name are then looked in.
- An empty `--plugin-dir` value or variable part names no folder. A relative one is skipped when
  there is neither a process folder nor a payload `cwd` to count from.
- The rules about hidden folders and folder links apply to the folders below the synced bucket.

The first gate run failed outside this spec, in
`tests/test_remote_gates.py::test_commit_under_test_cases[stat-dirty]`: on the gate host the raw
`git stash create` of its precondition exited 0, not 1, still printing nothing. That precondition
now accepts either status and still requires empty output. The assertion on `commit_under_test`
is unchanged. After the change, `uv run pytest -q -n 8 tests/test_remote_gates.py`: 143 passed.

## Rollout / migration

None needed beyond the merge: the installed hooks call the new code, and records written before
stay valid. A skill loaded before the merge was not noted and is not announced.

## Split remainders

- IDEA-2086 — Note the skills of a plugin loaded from a zip file or a URL — a `--plugin-dir` that names a `.zip`, and `--plugin-url`, unpack the plugin in a folder the command line does not name, so loads of its skills are still not noted (needs: this)

## Post-merge checks

- AC9 — pending — IDEA-2057-20261228-9e56 — (no person needed) run `claude -p --plugin-dir <scratch plugin with one skill>` once asking the model to use `<plugin>:<skill>` and once with the prompt `/<plugin>:<skill>`, and see the skill's entry in each session's record under `agentic/skill_loads/`; change the text, resume a session with `claude -p --resume <id> --plugin-dir <scratch plugin> --allowedTools 'Bash(nw *)'` asking it to run `nw next`, and see the line. Repeat with a plugin folder under `~/.claude/skills/`.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
