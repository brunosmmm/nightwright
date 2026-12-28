---
id: SPEC-0806
title: Dependency cache for Python virtual environments
short_title: "Dependency cache for Python venvs"
status: accepted
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1952
parent: SPEC-0552
kind: feature
tags: [agentic, tests, workers]
depends_on: [SPEC-0804]
---

## Context

[SPEC-0804](./0804-dependency-cache-for-agent-test-jobs.md) lets agent test jobs on a worker reuse
installed directories (`agentic/dep_cache.py`). It refuses to save a directory that holds a
`pyvenv.cfg` (`_inspect`), because a virtual environment names the checkout it was installed in and
each job's checkout has a different path. So a Python project installs its environment in every job.

Tried with uv 0.13.7 on an environment made by `uv sync` for a package with a `src` layout:

- The checkout path stands in text files only (`.pyc` files aside): the `bin/activate*` scripts, the
  `bin/` entry-point scripts, the editable install's `.pth` and its `direct_url.json`.
  `bin/python` links to an interpreter outside the checkout.
- Copied to another path as it is, the dependencies' scripts fail. `uv sync` reinstalls the root
  project only and does not repair them.
- With the old path replaced by the new one in those files, the scripts run, the package imports
  from the new checkout and `uv sync` rebuilds the root project only.

With a warm uv cache `uv sync` is already quick, so the saving is largest where an install builds
packages from source or uses `pip`.

## Goals / Non-goals

**Goals**
- An agent test job whose dependency inputs match an earlier job's on the same worker reuses that
  job's virtual environment, working at the new checkout's path.
- A reused environment never runs a stale copy of the checkout's code.
- The cache still only saves time: a problem with it leads to a normal install.

**Non-goals**
- Environments outside the checkout (`paths` are relative to the repository root) and conda
  environments (no `pyvenv.cfg`).
- Changing the `agent_tests.cache` block, the key inputs a project lists, the store's limits or
  eviction.
- Relocating anything outside a virtual environment, such as `node_modules`.
- Sharing entries between workers, or between repositories.

## Decision

Directories that hold a virtual environment are saved like any other. On save, the cache records
which of the environment's files name the checkout. On restore, it rewrites those files in the
job's copy to the new checkout path and checks that the environment's interpreter runs. An
environment that cannot be moved safely is not saved, or is not reused, and the job installs as
usual. No project setting is added: a project lists `.venv` in `agent_tests.cache.paths`.

```nw-picture
part: Tests
picture: none
```

## Design

All changes are in `src/nightwright/agentic/dep_cache.py`, which runs on the worker. The step
command, `worker.py` and `project.py` do not change.

### Which directories are relocated

A virtual environment is a directory, at or under a `paths` entry, that holds a `pyvenv.cfg`.
`_inspect` collects these directories and no longer refuses them. Everything below applies only to
files inside them. A `paths` entry without one is saved and restored as today.

The **checkout path** is the job's working directory in the two forms `_inspect` compares today
(absolute and resolved), each also in its percent-encoded `file:` URL spelling when that differs.
An occurrence counts only when the next byte is not a letter, digit, `_`, `.` or `-`, so
`…/tree2` is not an occurrence of `…/tree`.

### Save

Before copying, `_save` reads every regular file of each environment except `*.pyc` (Python sets a
loaded module's file name from where it loaded it). It saves nothing, with the reason reported,
when:

- a file that holds the checkout path contains a NUL byte (it is not text and cannot be rewritten);
- a `direct_url.json` points into the checkout and is not an editable install
  (`dir_info.editable` is not true). Such a package is a copy of the checkout's code, and a later
  job would test that old copy. A `direct_url.json` that cannot be parsed counts the same way.

The manifest gains `venvs` (the environment directories), `roots` (the checkout path's forms) and
`moved` (the files that hold one of them), all paths relative to the checkout. The other rules of
SPEC-0804 stay, the refusal of an absolute symlink into the checkout among them.

### Restore

After `_copy_out` has copied the directories:

1. Each file in `moved` has every saved root replaced by this checkout's path, in the matching
   spelling. The result is written to a new file with the same mode and renamed over the copy. It
   gets the current time, so no compiled file made from the old text is taken as current.
2. For each directory in `venvs`, `<venv>/bin/python -c ""` must exit 0. It fails, for example,
   when the worker no longer has the interpreter the environment links to.

A failure of either is a failed restore as in SPEC-0804: what was written in the checkout is
removed, the entry is marked bad and the install runs. The saved entry's files are never
rewritten.

### Key format

`FORMAT` becomes 2. A worker moved back to older code then never restores an environment without
rewriting it. Entries saved before are not reused; eviction removes them in time.

### What a project puts in its block

For a uv project:

```yaml
agent_tests:
  cache:
    install: ["uv sync"]
    key: [uv.lock, pyproject.toml]           # add .python-version when the project has one
    toolchain: ["uv --version", "python3 --version"]
    paths: [.venv]
```

- A toolchain command must print the same before and after the install. One that looks up the
  interpreter, such as `uv python find`, reports `.venv` afterwards, and nothing is ever saved.
- As in SPEC-0804, what an install writes in the checkout outside `paths` is absent on a hit. A
  project that builds extensions or generates files inside its source tree does that in `setup`.
- A project whose install puts its own code into the environment as a copy (`pip install .`) is
  never saved; an editable install is.

## Alternatives considered

- **`uv venv --relocatable`** — covers the scripts but not an editable install's paths, works for
  uv only and asks each project to change how it makes the environment.
- **Give every job the same checkout path** (a mount namespace) — needs sandbox support on every
  worker and changes how all jobs run.
- **Run the install again after a restore** — `uv sync` leaves the dependencies' scripts broken.
- **Rely on uv's download cache alone** — does nothing for `pip` installs that build from source.

## Acceptance criteria

- [ ] A virtual environment saved from one checkout is restored into a checkout at another path
      without running the install: its `bin/` scripts run, and its editable install imports the
      module from the new checkout.
- [ ] No file of the restored environment except `*.pyc` holds the first checkout's path, also for a
      path whose `file:` URL spelling differs; a longer path that only starts with it is left as it
      is.
- [ ] A restore leaves the saved entry's files unchanged, and a later restore into a third checkout
      works.
- [ ] An environment made by real `uv sync` with an editable root project works after a restore at
      another path.
- [ ] An environment holding a non-editable or unreadable `direct_url.json` install from the
      checkout, or a non-text file (other than `*.pyc`) with the checkout path, is not saved; the job
      reports why and its install result stands.
- [ ] A restore whose rewrite fails, or whose interpreter does not run, leaves nothing in the
      checkout, marks the entry bad and runs the install.
- [ ] A cached directory without a `pyvenv.cfg` is restored unchanged, the checkout path in its
      files included, and an absolute symlink into the checkout is still refused.
- [ ] The key of unchanged inputs differs from the one format 1 gave.
- [ ] (post-merge) On a real worker running the new code, a second job of a uv project reuses the
      first job's `.venv` and its tests run. Check: in a scratch uv project with `pytest` and a
      `cache` block for `.venv`, run `nw gate test --cmd 'uv run pytest'` until two runs report the
      same worker; the later one passes and prints `dependencies: reused`.

## Test plan

- **Automated tests:**
  - `tests/test_agentic_dep_cache.py` (extended): two checkout directories, one with a space in its
    path, and an environment made with `python3 -m venv --without-pip` plus a hand-written script,
    `.pth` and `direct_url.json`; restore and run; the longer-path and saved-entry cases; each
    not-saved and failed-restore case; the unchanged `node_modules`-like directory; the key format.
    The `pyvenv.cfg` case of `test_an_unsaveable_job_installs_normally_and_stores_nothing` is
    replaced, since such a directory is now saved.
  - In the same module, one test with real `uv` (`uv init --package`, `uv sync --offline`, no
    dependencies): save, restore elsewhere, run the project's script. Skipped when `uv` is not
    installed.
  - `tests/test_remote_agent_tests.py` (extended): two jobs through the loopback worker install a
    `.venv`; the second reuses it and runs a script from it.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none before merge; the post-merge criterion covers a real worker.
- **Regression guard:** the other cases of the two modules still pass, and the project's gates pass.

## Rollout / migration

No project setting changes. Workers get the behavior with `nw workers update`; until then a job
there reports that the environment is not saved and installs as before. The new key format makes
each worker install once more for entries it already holds.

## Split remainders

- Turn on the dependency cache for nightwright — add `agent_tests.cache` for its `uv sync` and `.venv` to nightwright's `.nw/project.yaml`, once the workers run the new code (project: Meta-Tools) (needs: this)

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
