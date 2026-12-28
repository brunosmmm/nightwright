---
id: SPEC-0804
title: Dependency cache for agent test jobs
short_title: "Dependency cache for agent tests"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1936
parent: SPEC-0552
kind: feature
tags: [agentic, tests, workers]
depends_on: [SPEC-0798]
---

## Context

[SPEC-0798](./0798-campaign-agents-can-run-their-heavy-tests-browser.md) added `nw gate test`: a
campaign agent sends a test command to a worker. Each job gets a fresh checkout, which is removed
when the job ends, and runs the setup commands first (`agent_tests.setup`, by default
`worktrees.setup`; `steps()` and `resolve()` in `agentic/gate_agent_tests.py`). So a Node project
runs a full `npm ci` in every job, even when its lock file has not changed. Download caches under
the worker's `HOME` save the download, not the unpacking and the install scripts.

A worker already keeps one repository cache per `repo_key` (`remote_gates.repo_key`), which every
campaign worktree of a repository shares. Installed directories can be kept beside it.

## Goals / Non-goals

**Goals**
- An agent test job whose dependency inputs match an earlier job's on the same worker copies the
  installed directories instead of running the install.
- The cache can only save time: a problem with it leads to a normal install, never a failed job.
- What the cache holds is bounded on the worker's disk.

**Non-goals**
- The queue's loop and close gates, cadence jobs and worktree setup on the coordinator.
- Sharing entries between workers, or between repositories.
- Download caches of package managers (`~/.npm`, uv's cache): they already persist on a worker.
- Changing any prompt or allowlist, or how `nw gate test` picks a worker.

## Decision

A project opts in with an `agent_tests.cache` block naming the install commands, the files that
decide their result, the toolchain version commands and the directories they produce. On the
worker, the job's first step computes a key from those. On a hit it copies the saved directories
into the checkout and skips the install. On a miss it runs the install and, before any test
command runs, saves the directories under the key. `setup` steps still run in every job. Without
the block nothing changes.

```nw-picture
part: Tests
pictures:
  - type: design change
    title: Where turned on, agent test jobs reuse a server's saved installs
    inside: Tests
    parts:
      - {name: Agent test job, mark: changed, says: "Looks for saved packages before installing"}
      - {name: Dependency cache, mark: new, says: "Restores, saves and names saved installs", file: dep_cache.py}
      - {name: Saved installs, mark: new, says: "Kept on each server, old ones removed"}
      - {name: Worker clean-up, mark: changed, says: "Also removes saved installs"}
    links:
      - [Agent test job, Dependency cache, asks]
      - [Dependency cache, Saved installs, reads and writes]
      - [Worker clean-up, Saved installs, trims]
```

## Design

### Project block

```yaml
agent_tests:
  heavy: [npm test]
  cache:
    install: ["npm ci"]                        # runs only on a miss
    key: [package-lock.json, package.json]     # files whose content decides the install
    toolchain: ["node --version"]              # commands whose output decides it too
    paths: [node_modules]                      # directories the install produces
  setup: ["npm run build:types"]               # optional; runs in every job, after the cache step
```

- Validated in `agentic/project.py`. All four sub-keys are required non-empty lists of non-empty
  strings; unknown sub-keys are errors.
- `key` and `paths` are relative to the repository root. An absolute path, `.`, a `..` segment, or
  one `paths` entry inside another is an error.
- With `cache`, an omitted `setup` means no further setup. It does not fall back to
  `worktrees.setup`, which would install again. Without `cache`, `setup` is as before.
- `key` should list every file the install reads, including each `package.json` whose scripts the
  install runs. An install that also writes outside `paths` (a browser download under `HOME`)
  belongs in `setup`.

### The job step

`gate_agent_tests.steps()` puts the cache step first, as a `setup` step, so the existing
failed-setup guard covers it. Its label is `dependencies`. The command is shell built by the
coordinator: it calls the new module `agentic/dep_cache.py` (`restore`, then `save`) around the
install commands, which run in the gate's own shell and environment.

The worker (`worker.py`, `_run_gates`) adds two variables to the gate environment:
`NW_DEP_CACHE_DIR` (`<data_dir>/dep-cache/<repo_key>`) and `NW_DEP_CACHE_PY` (its own
interpreter). The step runs the helper with `-P`, so the checkout is not on the import path. When
a variable is unset or the helper cannot be imported (a worker running older code), the step runs
the install commands as usual.

### Key

SHA-256 over a format version, the machine architecture and system, the OS release id and
version, the output of each `toolchain` command, the `install` commands, the `paths` list, and the
path and content hash of each `key` file. A missing key file or a failing toolchain command means
no restore and no save for this job; the install runs and the reason is reported.

`restore` records the key in the job's `TMPDIR`. `save` computes it again and saves nothing when
it differs (the install rewrote a key file).

### Store

`<NW_DEP_CACHE_DIR>/<key>/` holds `manifest.json` (paths, size, created) and `files/`.

- **Copy, not link:** `cp -a --reflink=auto` both ways. A job gets its own copy, so what tests
  write never reaches the saved entry.
- **Save:** only after every install command exited 0. Copy into a `tmp-*` directory, then rename
  to the key. If the key already exists (two jobs missed at once), the copy is discarded. Jobs
  never wait for each other to install.
- **Not saved**, with the reason reported: a `paths` entry is missing after the install; the
  directories hold a `pyvenv.cfg` or an absolute symlink into the checkout (they would break at
  the next job's path); the worker's free space is below `agentic.workers.min_free_gb`; the copy
  fails.
- **Restore:** not attempted when a `paths` entry already exists in the checkout. A failed or
  incomplete copy removes what it wrote in the checkout, marks the entry bad (writes `<key>/bad`)
  and runs the install. A restore never removes or renames files of an entry, because other jobs
  may be copying it under the same shared lock. A marked entry is a miss. After a successful copy,
  `restore` checks the marker again and treats a marked entry as a failed copy. A hit updates the
  entry's last-used time.
- **Bad entries:** until `worker gc` removes a marked entry, a `save` of its key is discarded as
  already present; after the removal the next `save` stores the key again.
- **Locks:** `restore` and `save` hold a shared flock on the repository's cache directory;
  eviction takes it exclusively and without blocking, and skips the directory when it cannot.
  An entry is removed only under the exclusive lock.

### Eviction

`worker gc` (`worker.gc`, which also runs after each job) removes, in this order: leftover
`tmp-*` directories and entries marked bad; entries unused for
`agentic.workers.dep_cache_keep_days` (default 14); then the least recently used entries until the
total is at most `agentic.workers.dep_cache_max_gb` (default 20). While free space is below
`min_free_gb` it removes every entry it can lock.

### Report

The step's log ends with one line, `nw-dep-cache: <status>`. `nw gate test` reads it and prints
`dependencies: reused (<key, 12 chars>)`, `dependencies: installed and saved (<key>)` or
`dependencies: installed, not saved: <reason>`. A job from a worker running older code has no
such line and prints none.

### Trust

The install runs code from the job's snapshot, so one campaign's install can change what a later
job of the same repository with the same key gets. This is the trust the shared download caches
under the worker's `HOME` already give. Gates do not read this cache.

### Map changes

- `Dependency cache`: Reuses installed packages between agent test jobs on a server
  (new part; `in: Tests`; owns `src/nightwright/agentic/dep_cache.py`)

## Alternatives considered

- **Keep one long-lived checkout per repository** and let `npm ci` run in it — `npm ci` deletes
  `node_modules` first, and jobs would share a tree.
- **Symlink or hardlink the saved directories** — tests write into `node_modules`, which would
  change the entry for every later job.
- **Detect lock files automatically** — nightwright cannot tell which setup commands an install
  replaces or what else they produce.
- **Skip all of `setup` on a hit** — setup may do work outside the cached directories.

## Acceptance criteria

- [x] `project.py` accepts a well-formed `agent_tests.cache` block and reports an error for a
      missing or empty sub-key, an unknown sub-key, an absolute path, `.`, a `..` segment and
      nested `paths`.
- [x] Without `cache`, `nw gate test` builds the same steps as before. With it, the cache step is
      first, `setup` steps follow it, and an omitted `setup` adds none.
- [x] Two jobs of one repository with unchanged inputs on one worker: the install runs in the
      first only, and the second's test command sees the installed files.
- [x] A change to a key file's content, a toolchain output, an install command or `paths` changes
      the key and runs the install.
- [x] What a test command writes under a cached directory is absent from the next job's copy.
- [x] A failed install saves nothing and the job reports a failed setup step.
- [x] A missing key file, a failing toolchain command, a missing produced directory, a
      `pyvenv.cfg`, an absolute symlink into the checkout, low free space, a rewritten key file, a
      failing save and a failing restore each leave the job running with a normal install (or its
      result), and nothing partial in the store.
- [x] Without the worker's variables, or when the helper cannot be imported, the step runs the
      install commands and succeeds when they do.
- [x] A failed or incomplete restore marks the entry bad and leaves its files in place. A marked
      entry is a miss, also for a restore whose copy succeeded while the marker appeared.
- [x] `worker gc` removes leftover temporary, bad, old and over-cap entries in the order above,
      and does not remove from a directory whose lock a job holds.
- [x] `nw gate test` prints the `dependencies:` line for each of the three statuses.
- [x] `docs/specs/map/` has the `Dependency cache` part and `python3 tools/system_map.py` exits 0.
- [x] (post-merge) On a real worker running the new code, a second job of an npm project reuses
      the first job's `node_modules` and its tests run. Check: in a scratch npm project with a
      `cache` block, run `nw gate test --cmd 'npm test'` twice; the second run passes and prints
      `dependencies: reused`.

## Test plan

- **Automated tests:**
  - `tests/test_agentic_dep_cache.py` (new, `pytestmark = pytest.mark.fast`): key changes, run of
    the built step command with a fake install that counts its calls, restore isolation, each
    not-saved and failed-restore case, the bad marker (files kept, miss, marker appearing during a
    copy), the fallback without the variables, eviction and locking.
  - `tests/test_agentic_agent_tests.py` (extended): block validation, built steps, `setup`
    defaults, the printed `dependencies:` line.
  - `tests/test_remote_agent_tests.py` (extended): two jobs through the loopback worker; the
    second reuses the first's install.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none before merge; the post-merge criterion covers a real `npm`.
- **Regression guard:** the existing cases in the two extended modules still pass, and the
  project's gates pass.

### Test record (2026-12-27)

Run in the campaign worktree; all passed:

- `uv run pytest tests/test_agentic_dep_cache.py tests/test_agentic_agent_tests.py
  tests/test_remote_agent_tests.py`
- `uv run pytest tests/test_remote_workers_integration.py` (changed, see As shipped)
- After the first gate run: `uv run pytest tests/test_rich_output_guard.py
  tests/test_system_map.py` with the three files of the first command.
- `python3 tools/test_tiers.py --check` and `python3 tools/system_map.py` exit 0.

The affected tests and the other suites are left to gating. No manual verification before merge.

`D` = `tests/test_agentic_dep_cache.py`, `A` = `tests/test_agentic_agent_tests.py`,
`R` = `tests/test_remote_agent_tests.py`.

- AC1: `A::test_a_cache_block_loads`, `A::test_a_bad_cache_block_is_reported`,
  `A::test_paths_sharing_a_prefix_are_not_nested`
- AC2: `A::test_without_a_cache_block_the_steps_are_the_setup_and_the_command`,
  `A::test_with_a_cache_block_its_step_is_first_and_setup_follows_it`
- AC3: `R::test_the_second_job_reuses_the_first_jobs_install`,
  `D::test_unchanged_inputs_install_once_and_the_second_job_sees_the_files`
- AC4: `D::test_each_key_input_changes_the_key_and_installs`
- AC5: `D::test_what_a_job_writes_is_absent_from_the_next_copy`
- AC6: `D::test_a_failed_install_fails_the_step_and_saves_nothing`,
  `A::test_a_failed_cache_step_is_a_failed_setup_step`
- AC7: `D::test_an_unsaveable_job_installs_normally_and_stores_nothing`,
  `D::test_a_failing_save_leaves_the_step_passing_and_no_partial_entry`,
  `D::test_a_failed_restore_marks_the_entry_bad_and_installs`,
  `D::test_a_path_already_in_the_checkout_is_neither_restored_nor_saved`
- AC8: `D::test_without_a_usable_helper_the_step_is_the_install`
- AC9: `D::test_a_failed_restore_marks_the_entry_bad_and_installs`,
  `D::test_a_marked_entry_is_a_miss_until_gc_removes_it`
- AC10: `D::test_eviction_removes_junk_then_old_then_the_least_recently_used_over_the_cap`,
  `D::test_a_repository_a_job_holds_keeps_everything`,
  `D::test_worker_gc_trims_the_dependency_cache`,
  `D::test_the_configured_keep_days_alone_removes_an_old_entry`,
  `D::test_a_hit_counts_as_a_use_so_eviction_keeps_the_entry`
- AC11: `A::test_the_dependencies_line_is_read_from_the_end_of_the_steps_log`
- AC12: `python3 tools/system_map.py`
- AC13: (post-merge), passed 2026-12-27; see Post-merge checks.

### As shipped (2026-12-27)

Built to the Design, with these additions from the spec review:

- **Free space before a save:** a save is skipped when the free space minus the disk size of the
  `paths` directories would be below `agentic.workers.min_free_gb`.
- **A `paths` entry already in the checkout:** nothing is restored or saved, the install runs and
  the job reports `installed, not saved: <path> already in the checkout`.
- **Post-merge check on a fleet with several workers:** entries are per worker, so run
  `nw gate test --cmd 'npm test'` until two runs report the same worker (`on <worker>` in the
  report); the later one passes and prints `dependencies: reused`.

Details the Design did not fix:

- The step's gate is named `setup-dependencies`, so the other `setup-N` names are unchanged.
- Eviction renames an entry to `tmp-*` before removing it, so a `gc` that is killed midway never
  leaves half an entry under its key.
- `worker gc` lists what it removed as `deps_removed`, only when there is something.
- Listing the same directory twice in `paths` is refused like a nested entry.
- `tests/test_remote_workers_integration.py` allows the two new variables in its exact list of a
  worker job's environment.
- Two guard tests name the new code: `tests/test_rich_output_guard.py` allows the plain `print`
  of the helper's step-log lines, and `tests/test_system_map.py` expects the `Dependency cache`
  part under `Tests`.

Corrected picture (SPEC-0822):

```nw-picture
part: Tests
pictures:
  - type: design change
    title: Where turned on, agent test jobs reuse a server's saved installs
    inside: Tests
    parts:
      - {name: Agent test job, mark: changed, says: "Looks for saved packages before installing"}
      - {name: Dependency cache, mark: new, says: "Restores, saves and removes saved installs", file: dep_cache.py}
      - {name: Saved installs, mark: new, says: "Kept on each server, old ones removed"}
      - {name: Worker clean-up, mark: changed, says: "Also has old saved installs removed"}
    links:
      - [Agent test job, Dependency cache, asks]
      - [Dependency cache, Saved installs, "reads, writes, trims"]
      - [Worker clean-up, Dependency cache, asks to trim]
```

## Rollout / migration

Off until a project adds `agent_tests.cache`. A runner or coordinator that predates the key
refuses a `project.yaml` that has it, so a project adds the block only after the queue runner runs
the new code. Workers reuse nothing until upgraded (`nw workers update`); until then jobs install
as before.

## Split remainders

- IDEA-1951 — Turn on the dependency cache for boardwright — add `agent_tests.cache` for its `npm ci` to boardwright's `.nw/project.yaml`, once the queue runner and workers run the new code (project: boardwright) (needs: this; IDEA-1934)
- IDEA-1952 — Dependency cache for Python virtual environments — reuse an installed virtual environment between agent test jobs although each job's checkout has a different path (project: Meta-Tools) (needs: this)

## Post-merge checks

- AC13 — passed 2026-12-27 — IDEA-1936-20261227-f42f — in a scratch npm project with a `cache` block, run `nw gate test --cmd 'npm test'` twice; the second run passes and prints `dependencies: reused`. — evidence: run on the real npm project boardwright instead of a scratch one, with 'npx vitest run' instead of 'npm test', morais-server, cache key 1b95458d92f9: GATEJOB-5281 installed and saved node_modules (setup 4.4 s); GATEJOB-5296 and GATEJOB-5303 reused them (setup 0.5 s and 0.6 s) and passed (35 and 8 tests)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
