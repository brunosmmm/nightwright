---
id: SPEC-0841
title: "Tell a Pi session that a skill from a Pi package it loaded has changed"
short_title: "Announce changed Pi package skills"
status: accepted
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

- [ ] The Pi extension sends, on a `read` call and on a `/skill:` input, a `skills` map of the names
      and files of the skills `pi.getCommands()` lists, without other commands. When `getCommands`
      fails or is missing, the payload is sent without `skills` and no error leaves the handler.
- [ ] A Pi read of a listed skill file writes a record with Pi's skill name, the path and the
      fingerprint: for a file in an npm package folder, in a git package folder, in a local package
      folder and for a single Markdown skill file.
- [ ] A typed `/skill:<name>` of a listed skill records the listed file, also when a user skill
      folder has a skill of the same name.
- [ ] After the text of a noted package skill file changes in place, the next `nw` command of that
      session prints exactly one line on stderr naming the skill and the path, stdout is unchanged
      and the command after it prints nothing. No line when the text is the same or the file is gone.
- [ ] A read of a user, project, plugin or synced skill that is also listed is recorded as without
      the list (same name, same `plugin` key).
- [ ] Nothing is written for a read of a file that is neither listed nor found by today's lookups,
      or for an entry with an unsafe name, a relative path or a missing file. A `skills` value of
      another shape leaves the hook at exit 0. Claude Code and Cursor payloads ignore the key.
- [ ] The earlier cases of `tests/test_skill_note.py` pass unchanged, and the hook still imports no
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

## Rollout / migration

The extension's text changes, so each machine needs `nw skills install` once after the merge;
`nw skills list` reports the old copy as missing until then. A running Pi session takes the new
extension on `/reload` or restart. With the old extension everything behaves as before. Records
written before stay valid. A package skill loaded before is not noted and is not announced.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; the named tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
