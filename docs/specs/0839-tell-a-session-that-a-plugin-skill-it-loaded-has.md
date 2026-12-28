---
id: SPEC-0839
title: "Tell a session that a plugin skill it loaded has changed"
short_title: "Announce changed plugin skills"
status: done
owner: user
kind: feature
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2039
parent: none
depends_on: [SPEC-0830]
tags: [agentic, skills, hooks, plugins]
---

## Context

[SPEC-0830](./0830-tell-a-session-that-a-skill-it-loaded-has-changed.md) notes which skill file a
session loaded and says on its next `nw` command when the text has changed. It looks for
`<root>/<name>/SKILL.md` in user and project skill folders only. A skill that comes from an agent
plugin (`plugin:skill`) has no file there, so `src/nightwright/skill_note.py` ignores its load, and
`_SLASH` does not even match a typed `/plugin:skill`.

Where such files are, as seen on a machine with Claude Code 2.1.358 and Cursor:

- **Installed Claude Code plugins** are listed in `~/.claude/plugins/installed_plugins.json`
  (`plugins: {"<plugin>@<marketplace>": [{scope, installPath, projectPath?}]}`). `installPath` is
  `plugins/cache/<marketplace>/<plugin>/<version>`, so an update puts the new text **in another
  folder** and leaves the old file as it was. Comparing the noted path alone would never see it.
- **Skills synced from claude.ai** (`anthropic-skills:<name>`) are at
  `~/.claude/skills/synced/<bucket>/<name>/SKILL.md`, one bucket folder per account, with a
  `manifest.json`.
- **Cursor plugins** are at `~/.cursor/plugins/cache/<marketplace>/<plugin>/<revision>/`, a complete
  revision holding a `.cache-complete` file.

## Goals / Non-goals

**Goals**
- A session that loaded a plugin skill is told, on its next `nw` command, when that skill's text has
  changed, also when a plugin update moved it to a new folder.
- The line names the skill as `plugin:skill` and gives the file to read now.
- Nothing to install again: the hooks and the Pi extension of SPEC-0830 stay as they are.

**Non-goals**
- Updating or reloading a plugin, or telling about a newer version that is not installed yet.
- Plugin parts that are not skills (commands, agents, hooks, MCP servers).
- What SPEC-0830 leaves out: showing what changed, and sessions that never run `nw`.

## Decision

A plugin skill's load is noted like any other, with the plugin it came from. At check time the file
is looked up again where that plugin is installed **now**, so an update that moves the folder is
seen. Installed Claude Code plugins, skills synced from claude.ai and Cursor plugins are covered.

```nw-picture
part: Command line and terminal app
picture: none
```

## Design

All changes are in `src/nightwright/skill_note.py`, which keeps to the standard library and
`nightwright.paths`. The **Claude folder** below is `CLAUDE_CONFIG_DIR`, else `~/.claude`.

### 1. Names

A skill name is either `<skill>`, looked up as today and never in Claude Code plugins, or
`<plugin>:<skill>`. Both parts must match the existing safe-name rule and be neither `.` nor `..`.
The typed forms (`_SLASH`, `_PI_SKILL`) accept one `:`.

| What was loaded | Where the file is looked up |
|---|---|
| `anthropic-skills:<skill>` | the synced folder; if not there, a plugin of that name |
| `<plugin>:<skill>`, agent `claude` | installed Claude Code plugins |
| `<plugin>:<skill>`, agent `cursor` or `pi` | Cursor plugins, then installed Claude Code plugins |
| `<skill>` with no user or project file, agent `cursor` | Cursor plugins, noted only when exactly one has it |
| a read file (Cursor, Pi) that is no user or project skill | the plugin or synced folder that holds it |

### 2. Finding the file

- **Installed Claude Code plugin.** Candidates are the keys `<plugin>@*` of
  `installed_plugins.json` that have an entry for the session: an entry with `projectPath` counts
  when a working directory is that folder or inside it, and wins over an entry without one. A key
  set to `false` in `enabledPlugins` is skipped; the settings read are the Claude folder's
  `settings.json`, then each working directory's `.claude/settings.json` and
  `.claude/settings.local.json`, the later one winning. Of several keys left, the first in sorted
  order that has the skill is used.
- **Skills inside a plugin folder.** `skills/<skill>/SKILL.md`, plus the paths of the `skills` key
  (a string or a list) of the plugin's `plugin.json` (`.claude-plugin/`, for a Cursor plugin
  `.cursor-plugin/` first) and of the plugin's entry in its marketplace's `marketplace.json`
  (the marketplace folder is `installLocation` in `plugins/known_marketplaces.json`). A declared
  path that holds a `SKILL.md` is one skill, named by the `name:` line of its front matter when that
  is a safe name, else by its folder. Otherwise each of its sub-folders with a `SKILL.md` is a skill
  named by the folder. A path that resolves outside the plugin folder is ignored.
- **Synced skill.** `<Claude folder>/skills/synced/<bucket>/<skill>/SKILL.md`, in the bucket whose
  `manifest.json` was modified last.
- **Cursor plugin.** `~/.cursor/plugins/cache/<marketplace>/<plugin>/<revision>/`, taking the
  revision with `.cache-complete` that was modified last. Of several marketplaces with the plugin,
  the first in sorted order that has the skill.
- **A read path.** The read file must be named `SKILL.md` and lie, links resolved, in a skill folder
  of a plugin revision or version under one of the two caches, or in a synced bucket. The plugin and
  skill names come from that place. A file in an older version folder is noted with the text that
  was read.

A file that is not there, or a list, manifest or settings file that cannot be read or has another
shape, counts as absent. Nothing raises out of the hook or the check.

### 3. The record

An entry of a plugin skill (not of a synced one, whose path stays) gains one key:

```json
{"name": "frontend-design:frontend-design", "sha256": "…",
 "plugin": {"source": "claude", "id": "frontend-design@claude-plugins-official", "project": ""}}
```

`source` is `claude` or `cursor`; `id` is `<plugin>@<marketplace>` or `<marketplace>/<plugin>`;
`project` is the `projectPath` of the install used, else empty. The key of the entry is still the
path of the file that was loaded. A later load of the same plugin skill replaces the older entry,
whatever its path. Entries without `plugin` behave as in SPEC-0830.

### 4. The check

For an entry with `plugin`, `changed()` looks the file up again from `source`, `id`, `project` and
the skill name, and hashes that file:

- another text: it is named in the one notice line with the **current** path, and the entry moves to
  that path;
- the same text at a new path: the entry moves, no line;
- not found (plugin removed, skill gone): no line, the entry stays.

The rest of SPEC-0830's notice (stderr, once, muted commands, any error means no line) is unchanged.

Known limits, accepted: a session keeps a plugin's old version until it reloads plugins. A first load
made by name between an update and that reload is noted with the new text and is not announced. The
same holds for a second load made by name between an update and the next `nw` command.

### Map changes

- `Command line and terminal app`: `does` unchanged.
- `_records.yaml`: `Skill load note` gets the fields `[skill, "its text, as a fingerprint", "its
  plugin, if it has one"]`.

## Alternatives considered

- **Compare only the noted path.** A plugin update leaves the old version's file unchanged, so the
  most common change would never be announced.
- **Ask `claude plugin list`.** It starts a slow process from a hook and from `nw` commands, and
  says nothing about Cursor.
- **Search the whole plugin cache for a skill of that name.** It finds old versions and plugins that
  are not installed.

## Acceptance criteria

- [x] A Claude Code `Skill` payload and a typed `/plugin:skill` prompt for a skill of an installed
      plugin write a record with that name, the file's path and fingerprint and the `plugin` key.
      Skills declared in `plugin.json` or in the marketplace entry are found too.
- [x] A project-scoped install is used only inside its project and wins there over a user install;
      a plugin set to `false` in `enabledPlugins` is skipped.
- [x] `anthropic-skills:<skill>` notes the file in the newest synced bucket, and a later change of
      that file is announced.
- [x] For Cursor, a read or an attachment of a plugin skill file, a typed `/plugin:skill` and a bare
      name that exactly one Cursor plugin has are noted. For Pi, a read of a plugin or synced skill
      file is noted.
- [x] After a plugin update that puts a changed skill in a new folder (old folder left in place), the
      next `nw` command prints exactly one line on stderr naming `plugin:skill` and the new path,
      stdout is unchanged and the command after it prints nothing. This holds for a Claude Code
      plugin and for a Cursor plugin.
- [x] No line when the new version has the same skill text, when the plugin or skill was removed, or
      for a change in another plugin with a skill of the same name. After the same-text update, a
      change of the new file is announced.
- [x] Loading the skill again after an update records the new text and leaves one entry for it.
- [x] An unknown plugin or skill, an unsafe name (`..:x`, `a:b:c`), a declared path that leaves the
      plugin folder and a sub-agent payload write nothing. A broken `installed_plugins.json`,
      manifest or settings file leaves the hook at exit 0 with its usual output and the `nw`
      command's result unchanged.
- [x] The SPEC-0830 cases for user and project skills pass unchanged, and the hook still imports no
      `click`, `yaml`, `rich` or config.
- [ ] (post-merge) A real Claude Code session is told about a plugin skill. Check: with a scratch
      local marketplace holding one plugin with one skill, install it, load the skill once through
      the model and once by typing `/plugin:skill`, each time change the text, raise the version,
      update the plugin, run `nw next` and see the line. Also load one `anthropic-skills:` skill and
      see its path in the session's record.
- [ ] (post-merge) A real Cursor session records a plugin skill. Check: load an installed Cursor
      plugin's skill and see it, with its `plugin` key, in the session's record.

## Test plan

- **Automated tests:** extend `tests/test_skill_note.py` (it keeps its one marker,
  `pytestmark = pytest.mark.fast`). It builds, under a temporary home and data dir and with
  `CLAUDE_CONFIG_DIR` cleared, an `installed_plugins.json` with versioned plugin folders, a
  marketplace entry, a synced bucket and a Cursor plugin cache, and reuses the payload fixtures of
  `tests/fixtures/skill_note/` with plugin names and paths. It covers every criterion above that is
  not marked post-merge: lookup and scope, the record, the notice through the CLI after an update,
  the silent cases, refusals and broken files, and the existing import check.
- **Map:** `tests/test_system_map.py` and `tests/test_dashboard_layout.py` pass with the added record
  field; `python3 tools/system_map.py` exits 0.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0.
- **Regression guard:** the existing tests of `tests/test_skill_note.py` pass unchanged; the
  project's gates pass.
- **Manual verification:** none before merge; the post-merge criteria cover the real agents.

### Test record (2026-12-28)

`uv run pytest -q -n 4 tests/test_skill_note.py tests/test_system_map.py
tests/test_rich_output_guard.py tests/test_skills.py tests/test_agent_permissions.py` passed, and
`tests/test_dashboard_layout.py` passed on a worker (GATEJOB-5361). `python3 tools/test_tiers.py
--check` and `python3 tools/system_map.py` exit 0. The affected tests and the suites are left to
the queue's gates.

Also run by hand, read-only, against this computer's installed plugins: `frontend-design`,
`superdesign`, `ui-theme-designer` and the synced `docx` skill are found by name and again by
their path, and the Cursor `google-drive` plugin's skill is listed. No real agent was driven; that
is the post-merge checks.

After the first gate run: `uv run pytest -q tests/test_no_settings_writes.py
tests/test_skill_note.py` passed. The guard's exception is tested by
`tests/test_no_settings_writes.py::test_the_read_only_exception_is_narrow`, and
`tests/test_skill_note.py::test_the_settings_files_are_only_read` checks that a load and a check
leave the settings files byte for byte.

After the review: `uv run pytest -q tests/test_skill_note.py` passed. The new tests of links that
leave a plugin, of Pi's order and of an unsafe Cursor folder name each fail with their check taken
out of `skill_note.py`.

All in `tests/test_skill_note.py`:

- AC1: `::test_a_plugin_skill_load_is_recorded`, `::test_declared_skills_are_found`,
  `::test_a_declared_single_skill_is_named_by_its_front_matter`
- AC2: `::test_a_project_install_is_used_only_inside_its_project_and_wins`,
  `::test_the_nearest_of_two_project_installs_is_used`,
  `::test_a_project_install_is_looked_up_again_for_its_project`,
  `::test_a_disabled_plugin_is_skipped`,
  `::test_the_first_enabled_marketplace_with_the_skill_is_used`
- AC3: `::test_a_synced_skill_is_noted_in_the_newest_bucket_and_announced`,
  `::test_a_skill_that_is_not_synced_comes_from_a_plugin_of_that_name`,
  `::test_the_claude_folder_can_be_elsewhere`
- AC4: `::test_cursor_loads_of_a_plugin_skill`, `::test_cursor_plugins_come_before_claude_plugins`,
  `::test_a_bare_name_counts_only_for_cursor_and_exactly_one_plugin`,
  `::test_a_bare_name_of_a_user_skill_wins_over_a_cursor_plugin`,
  `::test_the_cursor_revision_and_marketplace`, `::test_cursor_plugin_json_declares_skills`,
  `::test_pi_notes_a_read_of_a_plugin_or_synced_skill`, `::test_pi_notes_a_typed_plugin_skill`,
  `::test_pi_takes_a_cursor_plugin_before_a_claude_one`,
  `::test_a_cursor_folder_that_is_not_a_plugin_name_does_not_count`,
  `::test_a_read_takes_the_project_of_the_install_it_is_in`
- AC5: `::test_an_update_that_moves_the_skill_is_announced_once`,
  `::test_a_read_in_an_older_version_is_noted_with_the_text_read`
- AC6: `::test_the_same_text_in_a_new_folder_is_silent_and_then_followed`,
  `::test_no_line_for_a_removed_or_another_plugin`,
  `::test_no_line_for_a_removed_cursor_plugin_or_skill`
- AC7: `::test_loading_again_after_an_update_leaves_one_entry`
- AC8: `::test_unknown_and_unsafe_plugin_names_write_nothing`,
  `::test_a_sub_agent_loads_no_plugin_skill`,
  `::test_a_declared_path_that_leaves_the_plugin_is_ignored`,
  `::test_a_skill_that_links_outside_the_plugin_is_ignored`,
  `::test_reads_that_are_no_skill_write_nothing`,
  `::test_a_broken_installed_list_counts_as_absent`,
  `::test_a_broken_manifest_or_settings_file_counts_as_absent`,
  `::test_a_plugin_key_of_another_shape_is_silent`
- AC9: the SPEC-0830 tests in the same file, unchanged but for the fixture also clearing
  `CLAUDE_CONFIG_DIR`, among them `::test_the_script_runs_without_click_yaml_rich_or_the_config`

### As shipped (2026-12-28)

Built to the Design. Points it did not spell out:

- A skill file that resolves outside its plugin folder is ignored, also one under `skills/`, not
  only one at a declared path.
- Of two project installs that both hold a working directory, the nearest project's is used.
- A read file takes the `projectPath` of the install whose folder holds it, else of the install the
  session would use. A plugin turned off in `enabledPlugins` is still noted when its file is read.
- The newest Cursor revision is the one whose `.cache-complete` was modified last. A plugin of one
  name in two marketplaces counts as two for a bare name.
- `tests/test_system_map.py`, which pins this repository's list of records, names the new field.
- The SPEC-0424 guard (`tests/test_no_settings_writes.py`) flags a file that names `settings.json`
  and writes any file. `skill_note.py` reads the settings for `enabledPlugins` and writes its skill
  records, so the guard now lets it through by name, only while the settings files are named in
  `_enabled` alone and `_enabled` calls no writer. Every other writer still fails it.

## Rollout / migration

None needed beyond the merge: the installed hooks call the new code. Records written before stay
valid. A plugin skill loaded before the merge was not noted and is not announced.

## Split remainders

- IDEA-2056 — Tell a Pi session that a skill from a Pi package it loaded has changed — a skill that a Pi package brings, outside the user and project skill folders and the plugin folders above, is still not noted (needs: this)
- IDEA-2057 — Note the skills of plugins Claude Code does not list as installed — a plugin started with `--plugin-dir`, or one synced from claude.ai under `plugins/synced`, is not in `installed_plugins.json`, so loads of its skills are not noted (needs: this)

## Post-merge checks

- AC10 — pending — IDEA-2039-20261228-8229 — with a scratch local marketplace holding one plugin with one skill, install it, load the skill once through the model and once by typing `/plugin:skill`, each time change the text, raise the version, update the plugin, run `nw next` and see the line. Also load one `anthropic-skills:` skill and see its path in the session's record.
- AC11 — pending — IDEA-2039-20261228-8229 — load an installed Cursor plugin's skill and see it, with its `plugin` key, in the session's record.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
