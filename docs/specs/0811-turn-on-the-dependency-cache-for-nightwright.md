---
id: SPEC-0811
title: Turn on the dependency cache for nightwright
short_title: "Dependency cache on for nightwright"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1964
parent: SPEC-0552
kind: feature
tags: [agentic, tests, workers]
depends_on: [SPEC-0806]
---

## Context

[SPEC-0803](./0803-turn-on-agent-test-runs-for-nightwright.md) turned on `nw gate test` for
nightwright: its implementer and conflict_resolver send heavy tests to a worker box, and every such
job runs `uv sync` in a fresh checkout.
[SPEC-0804](./0804-dependency-cache-for-agent-test-jobs.md) added the `agent_tests.cache` block,
which lets a job reuse an earlier job's installed directories, and
[SPEC-0806](./0806-dependency-cache-for-python-virtual-environments.md) made that work for a Python
virtual environment. Nightwright's `.nw/project.yaml` has no `cache` block yet.

What was checked on 2026-12-27:

- The installed `nw`, which the queue runner uses, runs from the main checkout and knows the
  `cache` key and SPEC-0806's key format (2). So it will not refuse the block.
- The save-side inspection of `dep_cache.py` accepts a `.venv` made by `uv sync` for this
  repository: one environment, 130 MiB, 22 files to rewrite on restore.

SPEC-0806 found that with a warm uv cache `uv sync` is already quick, so the time saved per job here
is likely small. It was not measured; the post-merge check records it.

## Goals / Non-goals

**Goals**
- A nightwright agent test job whose dependency inputs match an earlier job's on the same worker
  reuses that job's `.venv` instead of running `uv sync`.

**Non-goals**
- Changing the cache itself, `nw gate test`, the `heavy` entries or the job's size and time limit.
- The loop and close gates, cadence jobs and worktree setup: they do not read this cache.
- The check of SPEC-0806 AC9 in a scratch uv project (IDEA-1965).

## Decision

Add an `agent_tests.cache` block to Meta-Tools' `.nw/project.yaml`: it installs with `uv sync`,
keys on `uv.lock` and `pyproject.toml` and the uv and Python versions, and saves `.venv`. No
`setup` is added, so a job that reuses the environment runs no install step. Nothing else changes.

```nw-picture
part: Tests
picture: none
```

## Design

In `.nw/project.yaml`, under the existing `agent_tests` key:

```yaml
agent_tests:
  heavy:            # unchanged
  cache:
    install: ["uv sync"]
    key: [uv.lock, pyproject.toml]
    toolchain: ["uv --version", "python3 --version"]
    paths: [.venv]
  resources: {cpus: 16, mem: 8G}     # unchanged
  timeout_s: 2400                    # unchanged
```

- The comment above the block says that `setup` is left out and defaults to `worktrees.setup`. That
  stops being true with `cache` (an omitted `setup` then adds no step), so the comment is updated
  and names SPEC-0811.
- `install` equals `worktrees.setup`, the command a job runs today. A test keeps the two equal, so a
  later change to the worktree setup is not missed here.
- No `setup: ["uv sync"]` is needed after a restore: the `heavy` commands use `uv run`, which syncs
  the root project itself, and the restored editable install already points at the new checkout.
- The repository has no `.python-version`, so `key` lists none. The toolchain commands print the
  same before and after `uv sync`, as SPEC-0806 requires.
- The block can merge before every worker is upgraded. A worker older than SPEC-0804 runs the
  install as usual, and one without SPEC-0806 does not save a virtual environment. Reuse starts
  once a worker runs SPEC-0806's code (`nw workers update`).
- As SPEC-0804 records under *Trust*, one campaign's install can change what a later job with the
  same key gets. Turning the cache on accepts that for nightwright.

## Alternatives considered

- **`setup: ["uv sync"]` after the cache step** — `uv run` already does it, and it would add a step
  to every job.
- **Add `README.md` to `key`** — the editable install reads it only as package metadata, which no
  test depends on, and every README edit would force a new install.
- **Leave the cache off because `uv sync` is quick** — the idea asks for it, and the post-merge
  check gives the numbers to turn it off again if it saves nothing.

## Acceptance criteria

- [x] The committed `.nw/project.yaml` loads without a problem or warning, and its `agent_tests`
      block is the one in *Design*, with no `setup` key and with `heavy`, `resources` and
      `timeout_s` as before.
- [x] `agent_tests.cache.install` equals `worktrees.setup`.
- [x] The cache key of the committed block can be computed in the repository root: every `key` file
      exists and every `toolchain` command succeeds.
- [x] The committed gates, cadence jobs, merge, worktree and agent settings are unchanged.
- [x] (post-merge) On a worker running SPEC-0806's code, a second nightwright agent test job reuses
      the first one's `.venv` and its tests run. Check: in the Meta-Tools checkout run
      `nw gate test --cmd 'uv run pytest -q tests/test_agentic_dogfood_config.py'` until two runs
      report the same worker; the later one exits 0 and prints `dependencies: reused`. The evidence
      records the setup duration printed by a run that installed and by the run that reused.

## Test plan

- **Automated tests:** in `tests/test_agentic_dogfood_config.py` (it already has its
  `pytestmark = pytest.mark.fast`):
  - add the `cache` block to `_AGENT_TESTS`, so
    `test_dogfood_agent_tests_block_is_the_specs_and_sized_like_the_fast_suite_gate` pins the whole
    block, and correct its comment about `setup`;
  - a new test: `agent_tests.cache.install` equals `worktrees.setup`;
  - a new test: with the repository root as the working directory,
    `dep_cache.compute_key(doc["agent_tests"]["cache"])` returns a key and raises no `Skip`.
- **Manual verification:** none before merge. `nw gate test` reads the block from the registered
  checkout, which has it only after the merge; the real run is the post-merge criterion.
- **Regression guard:** the other tests of `tests/test_agentic_dogfood_config.py` pass unchanged,
  among them `test_dogfood_agent_tests_left_the_other_settings_as_they_were`;
  `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0; the project's
  gates pass.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_agentic_dogfood_config.py`: 19 passed.
- `python3 tools/test_tiers.py --check`: exit 0. `python3 tools/system_map.py`: OK.
- `python3 tools/spec_lint.py --write-ledger`, then `python3 tools/spec_lint.py`: exit 0.
- The affected tests and the project's gates are left to gating.
- AC1: `tests/test_agentic_dogfood_config.py::test_dogfood_agent_tests_block_is_the_specs_and_sized_like_the_fast_suite_gate`
- AC2: `tests/test_agentic_dogfood_config.py::test_dogfood_dependency_cache_installs_what_the_worktree_setup_does`
- AC3: `tests/test_agentic_dogfood_config.py::test_dogfood_dependency_cache_key_can_be_computed_in_the_repo_root`
- AC4: `tests/test_agentic_dogfood_config.py::test_dogfood_agent_tests_left_the_other_settings_as_they_were`
- AC5: post-merge, passed 2026-12-27; see Post-merge checks.

## Rollout / migration

1. Merge. Agent test jobs that start afterwards carry the `dependencies` step.
2. Upgrade any worker that does not yet run SPEC-0806's code (`nw workers update`).
3. Run the post-merge check.
4. To turn the cache off again, remove the `cache` block.

## Split remainders

None.

## Post-merge checks

- AC5 — passed 2026-12-27 — IDEA-1964-20261227-2928 — in the Meta-Tools checkout run `nw gate test --cmd 'uv run pytest -q tests/test_agentic_dogfood_config.py'` until two runs report the same worker; the later one exits 0 and prints `dependencies: reused`. The evidence records the setup duration printed by a run that installed and by the run that reused. — evidence: morais-server, cache key b60769def1f0: GATEJOB-5293 installed and saved .venv (setup 10.0 s); GATEJOB-5302 and GATEJOB-5305 ran the check's command, exit 0, 'dependencies: reused' (setup 2.3 s and 5.5 s), 19 tests passed in 5302

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
