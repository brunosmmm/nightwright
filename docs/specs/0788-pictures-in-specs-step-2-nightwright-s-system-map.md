---
id: SPEC-0788
title: "Pictures in specs, step 2: nightwright's system map and its check"
short_title: "System map and its check"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1893
parent: SPEC-0785
kind: feature
milestone: "M9: agentic workflow"
tags: [specs, architecture]
---

## Context

[SPEC-0785](./0785-architecture-and-design-pictures.md) asks for a map of each project's parts that stays
true as the project changes. Today nothing describes nightwright's parts in one place. The approved mockup
(`docs/design/spec-pictures/`, `pictures.js`) holds a hand-written map: nine main parts, three things outside and the inside
of Agent runs.

A replay of 60 days of queue work (`docs/design/spec-pictures/README.md`) showed that a map listing files one by one would
have failed 101 of 397 items, mostly for bookkeeping. Failing only on an unmatched new file of 400 or more lines would have
failed 24 of 317 campaigns and caught 10 of 13 real design changes.

## Goals / Non-goals

**Goals**
- A project can describe its parts in small text files next to its specs.
- nightwright has its own map, matching the approved mockup.
- An item that leaves a big gap in the map is sent back with its first tests, and can fix it in the same change.
- A project without a map behaves as today.

**Non-goals**
- The picture block in a spec and its format check (IDEA-1892), including whether a spec's `part` names a part of the map.
- Drawing the map, showing unplaced files or the work in progress on the dashboard (IDEA-1894).
- Telling agents to read or keep up the map, or reviewers to judge a part's description (IDEA-1895).
- A map for boardwright or any other project (IDEA-1896).
- A map of stored records. The system map describes parts; stored data is a picture type of a spec.
- Insides of parts other than Agent runs: the approved mockup opens only that one.
- Catching a job that moves inside existing files. No file check sees it.

## Decision

A project's system map is the folder `docs/specs/map/`: one small YAML file per part and one `_map.yaml` that says which
files the map is about. A new module, `src/nightwright/system_map.py`, reads the map and checks it against what the item
changed. It fails only on a broken map, an entry that points to nothing, a new folder no part covers, or a new file of 400 or
more lines no part covers. Smaller files are listed as not placed yet.

The check runs in three places: a gate that runs only in the fix loop (never at the merge), `python3 tools/spec_lint.py`, and
`nw spec map` for projects that do not carry nightwright's tools. A project without `docs/specs/map/` is not checked.

## Design

### Map files

`docs/specs/map/_map.yaml`:

```yaml
title: "nightwright: the main parts"
covers:            # the files the map is about; nothing else is judged
  - src/**
  - tools/**
```

One file per entry, any other `*.yaml` name in the folder:

```yaml
name: Run wrapper
does: Keeps the agent alive when nw restarts
in: Agent runs              # optional: this entry is inside that main part
kind: part                  # optional: part (default), store or outside
uses:                       # optional: name of another entry -> label, may be ""
  Private /tmp: sets up
owns:                       # file patterns, not file lists
  - src/nightwright/agentic/runproc.py
```

Rules (a break of any of them is a format problem):

- `_map.yaml`: `covers` is a non-empty list of patterns; `title` is optional. A folder holding `*.yaml` files without
  `_map.yaml` is a format problem.
- An entry: `name` (1 to 40 characters, unique in the map) and `does` (1 to 80 characters) are required. `uses` labels have at
  most 4 words. `in` names an entry that itself has no `in` (one level only). Unknown keys are errors, so positions, sizes and
  colors cannot be written.
- `owns` is required for `kind: part` unless other entries are `in` it. `store` and `outside` entries need none.
- A pattern is repo-relative, with the syntax of a gate's `paths` (`*` inside one segment, `?`, `**` across segments, a
  trailing `/` for a whole folder), and always anchored at the repo root.

A file is **placed** when any entry's pattern matches it. It may be matched by more than one entry.

The `covers` list is why a new test or docs folder never fails an item: the idea's "new folder" and "new file" mean inside
what the map is about.

### nightwright's map

Main parts, as named in the mockup: Command line and terminal app, Dashboard, Ideas and specs, Queue, Questions, Agent runs,
Tests, Merging, History. Outside: Claude, Cursor or Pi; Test server; Your repositories. Inside Agent runs: Prompt builder,
Launcher, Remote runs, Sessions, Run wrapper, Private /tmp, and the store Run folder. `uses` carries the mockup's
connections, corrected where the code says otherwise. `covers` is `src/**` and `tools/**`. Every file of 400 or more lines
under `covers` is placed when the map is first written; smaller files may stay unplaced.

### The module

`src/nightwright/system_map.py` imports only the standard library and PyYAML (and `yamlio` when importable), so
`spec_lint.py` can load it by path as it loads `spec_links.py`. Interface, also for IDEA-1894:

- `load_map(root)`: `None` when the project has no map; else the title, `covers`, the entries and the format problems.
- `unplaced(root)`: every file under `covers` that no entry owns, with its line count. Derived on each call, never stored.
- `check(root, base=None)`: errors, warnings and the unplaced files among those the item added.

**Files and base.** The current files are `git ls-files --cached --others --exclude-standard` minus deleted ones, so
uncommitted and untracked files count and ignored ones do not. The base files are those at the merge base of HEAD and: the
given `base`; else `$NW_BASE` when it resolves; else whichever of `origin/HEAD`, `origin/main` and `main` resolve. A given
`base` that does not resolve is an error. Without any base (no git, no repository, no ref) the file rules are skipped, a
"not checked" line says why, and the exit code is 0 unless a format problem exists.

**What fails.** Only what the item caused:

| Finding | Error when | Otherwise |
|---|---|---|
| Format problem, or `uses` / `in` naming no entry | any file in `docs/specs/map/` differs from base, or there is no base | warning |
| A pattern that matches no current file | it matched a file at base, or the entry did not list it at base | warning |
| New folder: under `covers`, holds no file at base, has files now, none of them placed | always (topmost such folder only) | |
| New file: not at base, under `covers`, unplaced, 400 or more lines, not inside a reported folder | always | |

A smaller new unplaced file is printed as "not placed yet" and does not fail. A rename counts as a new path. A file with a NUL
byte is binary and has no line count, so it never fails the size rule. A line count is the number of lines, a last line
without a newline included.

Each error names the file, folder or pattern and says how to fix it (add it to a part's `owns` in `docs/specs/map/`, add a
part file, or correct the pattern). Errors are printed last, so the fix loop's log tail holds them.

### Where it runs

- **`tools/system_map.py`**: a thin wrapper over the module with `--root`, `--base` and `--unplaced` (print the whole
  unplaced list). Exit 1 on errors, 0 otherwise. Without a map it prints nothing and exits 0.
- **`nw spec map`** (`src/nightwright/cli.py`, listed with the other `spec` subcommands): the same options and output, with
  the repository of the current directory as the default root.
- **`tools/spec_lint.py`**: `main()` runs the check after the spec rules, passes its `--base`, and exits 1 when either has an
  error. A new flag `--no-map` skips it. `validate()` does not run it, so tests that call `validate()` never enforce it.
  `--write-ledger` and `--outbox` do not run it.
- **`.nw/project.yaml`**:
  - a new required gate `system-map` with `when: loop`, running `tools/system_map.py` when the file exists (a worktree
    branched earlier has none);
  - the `spec-lint` gate, which also runs at the close, passes `--no-map` to the linter when the linter's `--help` knows it.
    It keeps the ledger regeneration as it is.

No close gate and no cadence job runs the check.

### Docs

`docs/specs/SCHEMA.md` gets a short "System map" section: the folder, both file formats and what the check fails on.

## Alternatives considered

- **Judge all of the repository, with no `covers`** — a new test or design folder would fail an item for bookkeeping.
- **One map file** — parallel items would edit the same lines and conflict at the merge.
- **The check only inside `spec_lint`** — that gate also runs at the close, so it would stop merges.
- **A test that requires a complete map** — the close and cadence suites would enforce it at the merge.
- **A tool under `tools/` only** — boardwright could not run it.

## Acceptance criteria

- [x] `load_map` reads the two file formats and reports each format rule of the Design as a problem, including an unknown key,
      a duplicate name, a second level of `in`, an unknown name in `uses` or `in`, and a part with neither `owns` nor inner
      entries.
- [x] Pattern matching agrees with `project.path_matches` for anchored patterns.
- [x] In a repository with a map, an item adding an unplaced file of 400 lines under `covers` fails, one adding an unplaced
      file of 399 lines does not and sees it listed as not placed yet, and uncommitted and untracked files are judged.
- [x] A new folder under `covers` with no placed file fails and only the topmost one is named; the same folder outside
      `covers` passes.
- [x] A pattern whose files the item removed or renamed fails, as does a new pattern matching nothing; a pattern that already
      matched nothing at base only warns.
- [x] A large unplaced file or a format problem that was already at base does not fail an item that did not touch it.
- [x] A repository without `docs/specs/map/` gets no output and no change of exit code from `spec_lint`, `tools/system_map.py`
      and `nw spec map`.
- [x] `spec_lint` exits 1 on a map error and 0 with `--no-map`; `validate()` reports no map finding.
- [x] `.nw/project.yaml` has the required loop-only gate `system-map`; no close gate or cadence job runs the check, and the
      `spec-lint` gate passes `--no-map` only to a linter that knows it.
- [x] `nw spec map` and `tools/system_map.py` give the same result, and `--unplaced` lists every unplaced file under `covers`.
- [x] `docs/specs/map/` holds the entries named under "nightwright's map", loads without a problem, and
      `python3 tools/system_map.py --unplaced` lists no file of 400 or more lines and reports no error.
- [x] `docs/specs/SCHEMA.md` describes the map files and the check.

## Test plan

- **Automated tests:**
  - `tests/test_system_map.py` (new; `pytestmark = pytest.mark.fast`): format rules; parity with `project.path_matches`;
    the file rules in temporary git repositories (400 against 399 lines, new and nested folders, inside and outside `covers`,
    removed and renamed files, dead patterns old and new, untracked files, binary files, no base, bad `--base`); no map;
    `unplaced`; `tools/system_map.py`, `nw spec map` and `spec_lint.main()` with and without `--no-map`; the repository's own
    map loads without problems and holds the named parts. That last test checks no file coverage, so it cannot stop a merge
    for a gap.
  - `tests/test_agentic_dogfood_config.py`: the gate set now has `system-map`, loop only; no close gate or cadence command
    runs it; the `spec-lint` command passes `--no-map` to a linter that has it and not to an older one.
  - `tests/test_specs.py`, `tests/test_cli_startup.py` and `tests/test_completion.py` pass, updated where the new subcommand
    requires it.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** run `python3 tools/system_map.py --unplaced` and `nw spec map --unplaced` (as `uv run nw`) in the
  worktree; both report no error and no file of 400 or more lines. Record the unplaced count under `### Test record`. Compare
  the entries and their `uses` with the mockup and the code's imports, and record each difference under `### As shipped`.
- **Regression guard:** `python3 tools/spec_lint.py` exits 0 on this repository; the project's gates pass.

### Test record (2026-12-27)

Run: `uv run pytest -q -n 4` over `tests/test_system_map.py`, `test_agentic_dogfood_config.py`,
`test_specs.py`, `test_cli_startup.py`, `test_completion.py` (all passed), then `test_system_map.py`
and `test_link_conflicts.py` after the last tests were added (128 passed).
`python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0. The affected tests
were left to gating.

Manual: `python3 tools/system_map.py --unplaced` and `uv run nw spec map --unplaced` both report
no error; 10 unplaced files, none of 400 or more lines (the largest is `migrate.py`, 241):
the two `__init__.py`, `scoped_signals.py`, `buildid.py`, `config.py`, `dates.py`, `legacy.py`,
`migrate.py`, `paths.py`, `yamlio.py`.

Tests per criterion (`tests/test_system_map.py` unless named):

- AC1: `::test_load_map_reads_both_formats`, `::test_format_rules`,
  `::test_yaml_files_without_map_file_are_a_problem`
- AC2: `::test_patterns_agree_with_gate_paths`, `::test_patterns_are_anchored_at_the_root`
- AC3: `::test_new_file_size_boundary`, `::test_uncommitted_and_committed_files_are_judged`
- AC4: `::test_new_folder_names_only_the_topmost`, `::test_new_folder_nested_in_an_old_one`,
  `::test_new_folder_with_a_placed_file_or_outside_covers_passes`
- AC5: `::test_pattern_the_item_emptied_fails`, `::test_dead_patterns_new_fail_and_old_warn`,
  `::test_dead_pattern_of_a_new_entry_fails`
- AC6: `::test_a_file_already_at_base_does_not_fail`,
  `::test_format_problem_fails_only_when_the_map_changed`
- AC7: `::test_no_map_is_silent_everywhere`, `::test_spec_lint_without_a_map_is_unchanged`
- AC8: `::test_spec_lint_runs_the_check`, `::test_spec_lint_reports_both_kinds_of_error`
- AC9: `tests/test_agentic_dogfood_config.py::test_system_map_gate_is_loop_only_and_no_close_or_cadence_run_has_it`,
  `::test_system_map_gate_passes_without_the_tool_and_fails_with_it`,
  `::test_spec_lint_gate_passes_no_map_only_to_a_linter_that_knows_it`
- AC10: `::test_tool_and_command_agree`
- AC11: `::test_own_map_loads_and_holds_the_named_parts` (format and names; file coverage is the
  manual run above and the loop gate, by design)
- AC12: `::test_schema_doc_describes_the_map`

Added after review (89 passed in `tests/test_system_map.py`):

- Default base (AC3, AC6): `::test_a_remote_ref_ahead_of_a_stale_main_is_the_base`,
  `::test_every_resolving_ref_counts_not_only_the_first`,
  `::test_a_remote_ref_alone_is_enough_for_a_base`. Each fails when `origin/HEAD`, `origin/main`
  or all but the first resolving ref is dropped from `_merge_base`.
- `spec_lint --outbox` does not run the check: `::test_spec_lint_outbox_does_not_run_the_check`.

### As shipped

The map's `uses` against the mockup and the code's imports. Every mockup connection is kept;
the differences are:

- Queue also uses Prompt builder ("asks for a prompt") and Launcher ("starts a run"), taken from
  the mockup's inside picture.
- Added from imports: Dashboard reads Queue and Ideas and specs; Merging runs Tests again
  ("tests again": `close.py` imports `gates.py`); Launcher sets up Private /tmp (`runner.py`
  mounts it too, not only the run wrapper).
- The mockup's "Worker server" inside Agent runs is the entry "Test server".
- The inside picture's Queue and "Claude, Cursor or Pi" boxes are the same entries as outside it.

Other points:

- `spec_lint` checks the project that holds the specs it lints (`SPECS.parent.parent`), so a test
  that points the linter at a temporary tree never judges this repository's map.
- `nw spec map --base` completes branch names (`completion.complete_git_ref`).
- "The entry did not list it at base" identifies an entry by its `name`.

## Rollout / migration

The map, the module and the gate config land together. Gates are read from the base branch's `.nw/project.yaml`, so the gate
applies to items that run after the merge; a worktree without `tools/system_map.py` passes it. No data moves. Removing
`docs/specs/map/` turns the check off.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
