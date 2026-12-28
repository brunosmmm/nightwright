---
id: SPEC-0841
title: "Tell a Pi session that a skill from a Pi package it loaded has changed"
short_title: "Announce changed Pi package skills"
status: done
owner: user
kind: feature
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2056
parent: none
depends_on: [SPEC-0839]
tags: [agentic, skills, hooks, pi]
---

## Context

[SPEC-0830](./0830-tell-a-session-that-a-skill-it-loaded-has-changed.md) notes which skill file a
session loaded and says on its next `nw` command when the text has changed.
[SPEC-0839](./0839-tell-a-session-that-a-plugin-skill-it-loaded-has.md) added agent plugin skills.
A skill that a **Pi package** brings is still not noted: `src/nightwright/skill_note.py` looks in
user and project skill folders and in plugin and synced folders only, and a package's files are in
none of them.

How Pi 1.5.0 handles packages, as read in its `package-manager.js` and `agent-session.js`:

- An npm package is in `<agent dir>/npm/node_modules/<name>` or `.pi/npm/node_modules/<name>`, a
  git package in `<agent dir>/git/<host>/<path>` or `.pi/git/<host>/<path>`, and a local package
  stays where it is. A package's `package.json` and the settings can declare and filter its skills
  with patterns.
- An update of an installed npm or git package writes the **same folder**. So comparing the noted
  path, as SPEC-0830 does, sees the new text.
- `/skill:<name>` is expanded by Pi itself, with no `read` call.
- An extension can ask Pi for the skills it loaded: `pi.getCommands()` lists each as
  `skill:<name>` with `sourceInfo.path`, the skill's file.

## Goals / Non-goals

**Goals**
- A Pi session that loaded a skill of a Pi package, by reading its file or by `/skill:<name>`, is
  told on its next `nw` command when that skill's text has changed.
- The line names the skill as Pi does and gives the file to read now.

**Non-goals**
- Updating or reloading a package, or telling about a newer version that is not installed yet.
- Package parts that are not skills (extensions, prompt templates, themes).
- Claude Code and Cursor sessions: they do not load Pi packages.
- What SPEC-0830 leaves out: showing what changed, and sessions that never run `nw`.
- Plugins Claude Code does not list as installed (IDEA-2057): part of the split of SPEC-0839.

## Decision

nightwright does not work out Pi's package folders itself. The Pi extension sends, with each load it
reports, the skills Pi says it loaded (name and file). `nw-skill-note` notes a read of one of those
files, or a typed `/skill:<name>` of one of those names. The check of SPEC-0830 stays as it is.

The whole list is used, not only the entries Pi marks as from a package: a skill that a package's
extension adds is not marked so. Skills from the settings' `skills` paths and from `--skill` are
therefore noted too.

```nw-picture
part: Command line and terminal app
picture: none
```

## Design

### 1. The Pi extension (`src/nightwright/skill_note_pi.ts`)

Both handlers add a `skills` key to the payload they already send:

```json
{"session_id": "…", "cwd": "…", "path": "…",
 "skills": {"pdf-tools": "/home/u/.pi/agent/npm/node_modules/pi-tools/skills/pdf-tools/SKILL.md"}}
```

It is built from the `pi.getCommands()` entries with `source === "skill"`: the name without the
`skill:` prefix, and `sourceInfo.path`. If asking fails (for example an older Pi without
`getCommands`), the payload is sent without the key. As before, no error leaves a handler. The
first line of the file keeps the managed marker.

### 2. The hook (`src/nightwright/skill_note.py`)

The `skills` key is read for agent `pi` only. An entry counts when its name passes the safe-name
rule and is neither `.` nor `..`, and its path is an absolute path of a file that exists. A value of
another shape counts as absent.

- **A read path.** The lookups of today come first (user and project skill folders, then plugin and
  synced folders), so their names and the `plugin` key stay. If none matches, a listed skill whose
  file is the read file, links resolved, is noted with Pi's name. The file need not be called
  `SKILL.md`: Pi also loads single Markdown files as skills.
- **A typed `/skill:<name>` of a listed name.** The listed file is what Pi expands, so it is the one
  noted, looked up as a read of that file. A name that is not listed is looked up by name as today.

The record entry is the plain one of SPEC-0830 (`name`, `sha256`), keyed by the file's path. The
check and the notice line are unchanged. The module keeps to the standard library and
`nightwright.paths`.

Known limits, accepted: the check looks at the noted path only. Where a package comes from can be
changed (npm to git, user to project, another ref of a git package tried with `-e`); the skill is
then at another path and no line names it. A removed package or skill gives no line.

## Alternatives considered

- **Read Pi's settings and work out the package folders in Python.** It repeats Pi's source forms,
  manifests, filter patterns, project trust and old global npm installs, and drifts when Pi changes.
- **Note every `SKILL.md` a Pi session reads.** It misses `/skill:<name>`, which reads no file
  through the tool, and notes files that are not loaded as skills, such as one being edited.
- **Send only the entries with `origin: "package"`.** It misses skills that a package's extension
  adds, which Pi marks `top-level`.

## Acceptance criteria

- [x] The Pi extension sends, on a `read` call and on a `/skill:` input, a `skills` map of the names
      and files of the skills `pi.getCommands()` lists, without other commands. When `getCommands`
      fails or is missing, the payload is sent without `skills` and no error leaves the handler.
- [x] A Pi read of a listed skill file writes a record with Pi's skill name, the path and the
      fingerprint: for a file in an npm package folder, in a git package folder, in a local package
      folder and for a single Markdown skill file.
- [x] A typed `/skill:<name>` of a listed skill records the listed file, also when a user skill
      folder has a skill of the same name.
- [x] After the text of a noted package skill file changes in place, the next `nw` command of that
      session prints exactly one line on stderr naming the skill and the path, stdout is unchanged
      and the command after it prints nothing. No line when the text is the same or the file is gone.
- [x] A read of a user, project, plugin or synced skill that is also listed is recorded as without
      the list (same name, same `plugin` key).
- [x] Nothing is written for a read of a file that is neither listed nor found by today's lookups,
      or for an entry with an unsafe name, a relative path or a missing file. A `skills` value of
      another shape leaves the hook at exit 0. Claude Code and Cursor payloads ignore the key.
- [x] The earlier cases of `tests/test_skill_note.py` pass unchanged, and the hook still imports no
      `click`, `yaml`, `rich` or config.
- [ ] (post-merge) A real Pi session is told about a package skill. Check: run `nw skills install`,
      `pi install` a scratch local package with one skill, start Pi, have the model read the skill
      and in a second session type `/skill:<name>`; each time change the skill's text, run
      `nw next` in the session and see the line.

## Test plan

- **Automated tests, the hook:** extend `tests/test_skill_note.py` (it keeps its one marker,
  `pytestmark = pytest.mark.fast`). It reuses the `pi_read` and `pi_input` payload fixtures with a
  `skills` map pointing at package folders under the temporary home. It covers the record for each
  layout, the typed name and the same-name user skill, the notice through the CLI (changed, same
  text, gone), a listed skill that today's lookups also find, the refusals and wrong shapes, the
  ignored key for the other agents, and the existing import check.
- **Automated tests, the extension:** extend `tests/test_agent_permissions.py` (it keeps its one
  marker, `pytestmark = pytest.mark.fast`). A test copies the packaged extension to a temporary
  `.mts` file and runs it with `node --experimental-strip-types`, a fake `pi` object (`on`,
  `getCommands`) and a fake `nw-skill-note` on `PATH` that keeps its stdin. It asserts the payloads
  of both events, also with a `getCommands` that throws and with none. It is skipped only when
  `node` is missing or older than 22.6.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0.
- **Regression guard:** the existing tests of both files and of `tests/test_skills.py` pass; the
  project's gates pass.
- **Manual verification:** none before merge; the post-merge criterion covers a real Pi.

### Test record (2026-12-28)

`uv run pytest -q tests/test_skill_note.py tests/test_agent_permissions.py tests/test_skills.py`:
401 passed (node 22.23.1, so the extension test ran). `python3 tools/test_tiers.py --check` exits 0.
The affected tests and the regression run are left to gating.

- AC1: `tests/test_agent_permissions.py::test_pi_extension_sends_the_loaded_skills`
- AC2: `tests/test_skill_note.py::test_a_listed_package_skill_is_recorded`,
  `::test_a_read_through_a_link_records_the_listed_file`
- AC3: `tests/test_skill_note.py::test_a_typed_listed_skill_wins_over_a_user_skill_of_that_name`,
  `::test_a_typed_name_that_is_not_listed_is_looked_up_by_name`
- AC4: `tests/test_skill_note.py::test_a_changed_package_skill_is_announced_once`
- AC5: `tests/test_skill_note.py::test_a_listed_skill_that_is_also_found_is_recorded_as_without_the_list`
- AC6: `tests/test_skill_note.py::test_a_listed_skill_with_an_unsafe_name_is_not_noted`,
  `::test_a_listed_relative_path_is_not_noted`, `::test_a_listed_entry_without_a_file_is_not_noted`,
  `::test_a_read_of_a_file_that_is_not_listed_is_not_noted`,
  `::test_a_skills_value_of_another_shape_counts_as_absent`,
  `::test_the_other_agents_ignore_the_skills_key`
- AC7: the earlier cases of `tests/test_skill_note.py`, unchanged, with
  `::test_the_script_runs_without_click_yaml_rich_or_the_config`

Also tried once, beyond the plan: real Pi 1.5.0 with a temporary home, no API key and a scratch
local package. `/skill:pdf-tools` sent the `skills` map with the package's file; the hook noted that
payload and, after the text changed, the check printed the line. A model's `read` of a skill with a
real Pi was not tried; the post-merge check covers it.

## Rollout / migration

The extension's text changes, so each machine needs `nw skills install` once after the merge;
`nw skills list` reports the old copy as missing until then. A running Pi session takes the new
extension on `/reload` or restart. With the old extension everything behaves as before. Records
written before stay valid. A package skill loaded before is not noted and is not announced.

## Split remainders

None.

## Post-merge checks

- AC8 — pending — IDEA-2056-20261228-dcff — run `nw skills install`, `pi install` a scratch local package with one skill, start Pi, have the model read the skill and in a second session type `/skill:<name>`; each time change the skill's text, run `nw next` in the session and see the line.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
