---
id: SPEC-0803
title: Turn on agent test runs for nightwright
short_title: "Agent test runs on for nightwright"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1935
parent: SPEC-0552
kind: feature
tags: [agentic, tests, remote]
depends_on: [SPEC-0798]
---

## Context

[SPEC-0798](./0798-campaign-agents-can-run-their-heavy-tests-browser.md) added `nw gate test` and
the `agent_tests` block of `.nw/project.yaml`. In a project with the block, the implementer and
conflict_resolver are told to run its heavy tests on a worker box. It turned the feature on in no
project, because a queue runner that predates the key refuses a `project.yaml` that has it. So
nightwright's own agents still run their browser tests and whole-suite runs on this computer.

What was checked on 2026-12-27:

- The queue runner runs the new code: this spec's writer run has `NW_RUN_ID` set, which only the
  SPEC-0798 code sets.
- The one test that drives a real browser is `tests/test_dashboard_layout.py`. It skips where no
  Chromium is installed.
- The worker box has Playwright's `chromium_headless_shell-1208` under the worker user's
  `~/.cache/ms-playwright`, where that test looks.

## Goals / Non-goals

**Goals**
- Nightwright's implementer and conflict_resolver send the dashboard browser test and any
  whole-suite or whole-tier run they are allowed to make to a worker box.

**Non-goals**
- Changing which tests a persona may run. The implementer still runs neither the affected
  selection nor the full suite (SPEC-0645).
- Changing `nw gate test`, the prompt wording, the gates or the cadence jobs.
- The `agent_tests` block of boardwright (IDEA-1934) and the dependency cache for agent test jobs
  (IDEA-1936): each is part of the split of SPEC-0798.
- The check of SPEC-0798 AC12 from inside a real agent run (IDEA-1938).

## Decision

Add an `agent_tests` block to Meta-Tools' `.nw/project.yaml`. It names
`tests/test_dashboard_layout.py` and whole-suite or whole-tier pytest runs, and gives each test
job the size and time limit of the fast suite's close gate. Nothing else changes.

```nw-picture
part: Tests
picture: none
```

## Design

One new top-level key in `.nw/project.yaml`, with a comment naming SPEC-0803:

```yaml
agent_tests:
  heavy:
    - tests/test_dashboard_layout.py
    - 'whole-suite or whole-tier pytest runs (no test files named), in single quotes: uv run pytest -q -n $(( ${NW_GATE_CPUS:-5} - 1 ))'
  resources: {cpus: 16, mem: 8G}
  timeout_s: 2400
```

- `heavy` is text for the agent's prompt. The second entry is a description, so that it does not
  read as matching every `uv run pytest <file>` run. It gives the command form the gates use: the
  worker count follows the job's CPUs, and is 4 if the agent has to run it on this computer.
- `resources` and `timeout_s` equal those of the `pytest` close gate. One size serves the whole
  block, so the browser test reserves it too.
- `setup` is left out: the default is `worktrees.setup` (`uv sync`).
- Only the conflict_resolver may choose a whole-suite run. For the implementer, `heavy` says where
  to run a test it may already run.
- `nw gate test` and the queue read the block from the registered checkout, so it takes effect for
  agent runs that start after the merge, in campaigns already open too.
- As SPEC-0798 records, `--cmd` is free text, so `Bash(nw gate test*)` lets these two personas run
  any command on a worker. Adding the block to nightwright accepts that.

## Alternatives considered

- **List only the browser test.** The idea also names whole-suite runs.
- **List the slow tiers' test files (`tests/test_tui_*`, `tests/test_remote_*`).** Single files
  are quick enough to run where the agent is, and the idea does not name them.
- **A small size such as `{cpus: 4}`.** A whole-suite run on it could pass the time limit.

## Acceptance criteria

- [x] The committed `.nw/project.yaml` loads without a problem and its `agent_tests` block is the
      one in *Design*.
- [x] Every `heavy` entry that is a test path names a file that exists in the repository.
- [x] With the committed file and gate jobs enabled, the implementer and conflict_resolver prompt
      sections hold both `heavy` entries word for word.
- [x] The committed gates, cadence jobs, merge, worktree and agent settings are unchanged.
- [x] (post-merge) The dashboard browser test runs on a worker through the block, and is not
      skipped. Check: in the Meta-Tools checkout run
      `nw gate test --cmd 'uv run pytest -q -rs tests/test_dashboard_layout.py'`; it exits 0, and
      the test step's log under `<data_dir>/agentic/gatejobs/GATEJOB-N/gates/` reports passed
      tests and no skip for a missing Chromium.

## Test plan

- **Automated tests:** extend `tests/test_agentic_dogfood_config.py` (it already has its
  `pytestmark = pytest.mark.fast`):
  - the committed file loads, and `agent_tests` equals the block in *Design*, with `resources` and
    `timeout_s` equal to those of the `pytest` gate;
  - each `heavy` entry that starts with `tests/` is an existing file;
  - `gate_agent_tests.prompt_section` returns, for `implementer` and for `conflict_resolver`, a
    section holding both entries word for word.
- **Manual verification:** none before merge. `nw gate test` reads the block from the registered
  checkout, which has it only after the merge; the real run is the post-merge criterion.
- **Regression guard:** the existing tests of `tests/test_agentic_dogfood_config.py` pass
  unchanged; `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0; the
  project's gates pass.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_agentic_dogfood_config.py`: 17 passed (the existing tests
  unchanged, plus the new ones).
- `python3 tools/test_tiers.py --check`: exit 0.
- `python3 tools/spec_lint.py --write-ledger`, then `python3 tools/spec_lint.py`: exit 0.
- One-off check: apart from `agent_tests`, the YAML of `.nw/project.yaml` equals that of `main`.
- The affected tests and suites were left to gating. The post-merge check is pending.

All in `tests/test_agentic_dogfood_config.py`:

- AC1: `tests/test_agentic_dogfood_config.py::test_dogfood_agent_tests_block_is_the_specs_and_sized_like_the_fast_suite_gate`
- AC2: `tests/test_agentic_dogfood_config.py::test_dogfood_heavy_test_paths_exist`
- AC3: `tests/test_agentic_dogfood_config.py::test_dogfood_agents_are_told_both_heavy_entries`
- AC4: `tests/test_agentic_dogfood_config.py::test_dogfood_agent_tests_left_the_other_settings_as_they_were`

## Rollout / migration

1. Merge. The next implementer and conflict_resolver runs of Meta-Tools are told about
   `nw gate test`.
2. Run the post-merge check.
3. To turn the feature off again, remove the block.

## Split remainders

None.

## Post-merge checks

- AC5 — passed 2026-12-27 — IDEA-1935-20261227-ef59 — in the Meta-Tools checkout run `nw gate test --cmd 'uv run pytest -q -rs tests/test_dashboard_layout.py'`; it exits 0, and the test step's log under `<data_dir>/agentic/gatejobs/GATEJOB-N/gates/` reports passed tests and no skip for a missing Chromium. — evidence: GATEJOB-5250 on morais-server, 2026-12-27, main at 99ec141c: exit 0, tests/test_dashboard_layout.py 94 passed, 0 skipped (72.8 s)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
