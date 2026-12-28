---
id: SPEC-0798
title: Campaign agents can run their heavy tests (browser tests, whole-suite runs) on the worker box
short_title: "Agents' heavy tests on the worker"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1919
parent: SPEC-0552
kind: feature
tags: [agentic, tests, remote]
---

## Context

Project gates of Meta-Tools and boardwright run on a worker box, but the tests a campaign agent
starts itself run on the coordinator. On 2026-12-27 this computer was at 100% on all 8 cores
(load about 24): a boardwright implementer ran 5 vitest browser files (42 processes), a
boardwright conflict_resolver ran the whole `npm test` and then `tests/view3d.test.ts`, and a
nightwright conflict_resolver ran the dashboard tests with `pytest -n 4`. The human asked for
agents to be able to run these on the worker.

What exists:

- `nw gate run --cmd` (SPEC-0381, SPEC-0571) runs an ad-hoc command on a worker
  (`agentic/cli_gate.py`, `agentic/gate_jobs.py`). It does not fit an agent:
  - it refuses a worktree with untracked files (`remote_gates.ineligible`), and cannot cut a
    commit while a rebase has unmerged files;
  - its default requester is `$USER@<project>`, so all campaigns of a project share one cap of 2
    (`max_per_requester`);
  - `--wait` blocks for up to 1800 s of waiting plus the run, longer than one tool call may take
    (600 s);
  - it starts from a clean checkout and runs no setup, so `npm` tests have no `node_modules`.
- The private `/tmp` wrapper (`agentic/private_tmp.py`) binds the whole filesystem
  (`--dev-bind / /`) and the ssh agent socket, so an agent run can read the nw config and reach a
  worker over ssh.

## Goals / Non-goals

**Goals**
- An implementer or conflict_resolver can run a test command on a worker box, on its current
  files, and read the result and failure output in the same run.
- A project names its heavy tests and the setup they need.
- Agent test runs do not share the cap of hand-started gate jobs, and official gates go first.
- With no worker free, the agent is told so and runs the test on this computer.

**Non-goals**
- Limiting which tests or how many tests an agent runs (human decision 2026-12-27). Small, quick
  test files stay local.
- Changing SPEC-0645: an implementer still runs neither the affected selection nor the full suite,
  here or on a worker.
- Intercepting or blocking a heavy test that an agent starts locally anyway.
- Running whole agents on the worker.
- Review personas: they are read-only and do not run tests.

## Decision

Add `nw gate test`, a gate job made for campaign agents, and an `agent_tests` block in
`.nw/project.yaml`. In a project with that block, the implementer and conflict_resolver
instructions say to send heavy test commands through `nw gate test`, and name them. A project
without the block sees no change in any prompt or allowlist.

The command tests a snapshot of the worktree as it is, returns before the agent's tool call times
out and can be re-attached, has its own slot cap, and never runs anything locally: when no worker
is free within a short wait it says so, and the agent runs the command itself.

```nw-picture
part: Tests
pictures:
  - type: design change
    title: Where turned on, coding agents can run heavy tests on the server
    inside: system
    parts:
      - {name: Agent runs, mark: changed, says: "Told which tests to send, if turned on"}
      - {name: Command line and terminal app, mark: changed, says: "New command for an agent's test run"}
      - {name: Tests, mark: changed, says: "Snapshots the files, gives agents own slots"}
      - {name: Test server}
    links:
      - [Agent runs, Command line and terminal app, asks to test]
      - [Command line and terminal app, Tests, starts a job]
      - [Tests, Test server, sends jobs]
```

## Design

### Project block

A new optional top-level key in `.nw/project.yaml`, validated in `agentic/project.py` (unknown
sub-keys are errors, as elsewhere):

```yaml
agent_tests:
  heavy:                      # required, non-empty list of strings: commands or test paths
    - npm test
    - tests/view3d.test.ts
    - tests/browser/**
  setup: ["npm ci"]           # optional; default: worktrees.setup
  resources: {cpus: 8, mem: 12G}   # optional; same shape as a gate's `resources`
  timeout_s: 1200             # optional, per step; default 1200
```

`heavy` is text for the agent's prompt; nothing matches it against commands. `resources` is a
project declaration like a gate's, so the ad-hoc caps (`agentic.gate_jobs.adhoc`) do not apply.

### The command

`nw gate test --cmd CMD [--cmd CMD …] [--project P] [--worktree DIR] [--base REF]
[--wait-s S] [--timeout-s S] [--block-s S]`, and `nw gate test --attach GATEJOB-N`.

The logic lives in a new module `agentic/gate_agent_tests.py`; `cli_gate.py` holds the click
command. It builds a gate job (`gate_jobs`) whose steps are the setup commands followed by each
`--cmd`. A failed setup step is reported as such. `--base` defaults to `$NW_BASE`, then as
`nw gate run`.

- **Snapshot.** The commit under test is cut with a temporary copy of the index
  (`GIT_INDEX_FILE`): `git add -A`, `git write-tree`, `git commit-tree -p HEAD`. It holds
  modified, staged, untracked non-ignored and conflicted files as they are on disk. The
  worktree's index, HEAD, branches, stash list and files are not changed, and the
  untracked-files refusal does not apply.
- **Run and block.** The job always runs in the detached `gate _exec` child, with `TMPDIR`,
  `TMP` and `TEMP` removed from its environment (the run's private folder is deleted with the
  run). The command follows it for at most `--block-s` (default 540 s). If the job is still
  going it prints the job id and `nw gate test --attach <id>` and exits 5.
- **Output.** The status, each step's result and duration, and for each failed step the last
  200 lines of its log and the log's path. The setup duration is shown.
- **Exit codes.** 0 passed, 1 failed, 2 cannot start (no git, project sets
  `remote_gates: false`, gate jobs disabled), 3 no worker or no slot, 4 transport failure,
  5 still running, 130 cancelled. On 2, 3 and 4 the last line is
  `not run on a worker: run the command on this computer instead`.
- **Waiting.** `--wait-s` defaults to `agentic.gate_jobs.agent.wait_s` (300 s). With no
  placeable worker the command exits 3 at once. A bounded wait then a local run was chosen
  over waiting longer: an agent run has its own time limit, and tests must not be lost.

### Slots

- The requester of a job started in a campaign (`NW_CAMPAIGN` set) is `campaign:<id>`. The
  campaign id and the run id (see *Cleanup*) are part of the job's reuse key.
- Agent jobs take neither a `max_per_requester` token nor a standalone share token. They take a
  token of their own line, capped at `min(agentic.gate_jobs.agent.max_running,
  max(1, placeable slots - 1))`; `max_running` defaults to 4. So agent jobs never hold every
  worker slot when there is more than one.
- They then take a worker slot like a standalone job: a waiting campaign or sentinel gate goes
  first. A running agent job is not preempted; with one slot in total, a gate can wait for at most
  that job's timeouts.

### Cleanup

The job records the run that started it: the run id from `NW_RUN_ID`, a new env variable that
the runner sets for a persona run wherever it sets the run's private `TMPDIR`. Where the runner
removes a persona run's private `TMPDIR` (SPEC-0253, on the run's `run.end`), it cancels the live
agent test jobs of that run only, the way `nw gate cancel` does. Other runs of the campaign may
still be alive, so their jobs are not touched. When a campaign reaches a terminal state
(`store.TERMINAL_STATES`), all its live agent test jobs are cancelled.

### Instructions and allowlist

When the project has `agent_tests`, `remote_gates` is not `false` and gate jobs are enabled,
`personas.build_request` adds for `implementer` and `conflict_resolver` only:

- `Bash(nw gate test*)` to the allowed tools;
- a prompt section with the `heavy` list and how to use the command: `nw gate test --cmd …`,
  with the Bash tool's timeout set to 600000 ms; on exit 5 attach again; on exit 2, 3 or 4 run
  the command here; run small test files here as before.

All new text is in this conditional section; `personas/implementer.md` and
`personas/conflict_resolver.md` get no unconditional wording. What to send differs by persona:

- **implementer:** "`heavy` says where to run a test, not which tests you may run. Of the tests
  your instructions already allow, run those matching the list, and any browser test, with
  `nw gate test --cmd …`. Do not run the affected selection or the full suite, neither locally,
  nor through `nw gate run`, nor through `nw gate test`."
- **conflict_resolver:** "Run the test files that cover the files you resolved. Send those
  matching `heavy`, any browser test, and a whole-suite run if you choose one, through
  `nw gate test`."

A run whose agent already executes on a worker (`remote_personas`) has no workers of its own, so
the command exits 3 and the agent runs the tests where it is.

The feature is off until a project adds the block. The two project files are not changed here:
a runner that predates the key refuses a `project.yaml` that has it (see *Split remainders*).

## Alternatives considered

- **Run the whole agent on the worker (`remote_personas`).** Already a configuration choice. It
  moves credentials, sessions and the model process to the box to solve a test-load problem.
- **Reuse `nw gate run --cmd` with prompt text only.** Fails on untracked files and mid-rebase,
  shares one requester cap across campaigns, runs no setup and outlasts a tool call.
- **Let the queue runner execute tests on the agent's request.** Needs a request channel between
  the run and the runner for what a command can do itself.
- **Wait for a worker until the run's time limit.** Loses the run to waiting.

## Acceptance criteria

- [x] `agent_tests` is accepted with the shape above; a missing or empty `heavy` and an unknown
      sub-key are reported by key path.
- [x] Without the block, the implementer and conflict_resolver prompts and allowed tools are the
      same as before.
- [x] With the block, both get `Bash(nw gate test*)` and the section with the `heavy` list; no
      other persona does; with `remote_gates: false` or gate jobs disabled neither does.
- [x] `personas/implementer.md` and `personas/conflict_resolver.md` get no unconditional new
      wording. The added implementer section forbids the affected selection and the full suite
      locally, through `nw gate run` and through `nw gate test`, and never tells it to run a
      whole-suite run. The added conflict_resolver section tells it to run the test files covering
      what it resolved and forbids no test.
- [x] The commit under test holds modified, staged, untracked non-ignored and conflicted files,
      also mid-rebase; index, HEAD, refs, stash list and worktree files are unchanged.
- [x] On a worker, setup steps (default `worktrees.setup`) run before the commands, with the
      block's `resources` and timeout, and a failing command's output is printed with exit 1.
- [x] A job that outlasts `--block-s` gives exit 5 and its id; `--attach` returns its result
      and exit code.
- [x] With no placeable worker, no slot within `--wait-s`, a transport failure or a refusal, the
      exit code is 3, 3, 4 or 2, the run-it-here line is printed and nothing ran locally.
- [x] A campaign's agent job takes no `max_per_requester` or standalone share token, is capped
      by the agent line, never takes the last worker slot through agent jobs when there is more
      than one, and yields to a waiting campaign gate.
- [x] When a persona run's private `TMPDIR` is removed, live agent test jobs started by that run
      are cancelled; jobs of other runs (same campaign or not) and `nw gate run` jobs are left
      alone.
- [x] When a campaign reaches a terminal state, all its live agent test jobs are cancelled.
- [x] (post-merge) From inside a real agent run (private `/tmp` wrapper, real worker over ssh),
      `nw gate test` runs on the worker and the agent gets the result. Check: once a project has
      the block, read the next implementer or conflict_resolver run that ran a heavy test, and
      find in `nw gate list` a job with requester `campaign:<id>` that ended `passed` or
      `failed`.

## Test plan

- **Automated tests:**
  - `tests/test_agentic_agent_tests.py` (new, `pytestmark = pytest.mark.fast`): block
    validation; prompts and allowed tools per persona with and without the block; the snapshot
    in temporary repositories (untracked file, unmerged mid-rebase state, state unchanged);
    exit codes and output with the remote run stubbed; `--block-s` and `--attach`; requester,
    token lines and the last-slot rule; cancel when a run's `TMPDIR` is removed, with a job of
    another run of the same campaign left running; cancel at a terminal campaign state.
  - `tests/test_remote_agent_tests.py` (new, `pytestmark = pytest.mark.remote`): with a loopback
    worker, a dirty worktree with an untracked failing test runs after a setup step, exits 1 and
    prints the failure; after the fix it exits 0.
- **Manual verification:** none before merge; the real-run check is the post-merge criterion.
- **Regression guard:** `tests/test_gate_jobs.py` passes unchanged (`nw gate run` behaves as
  before); `python3 tools/test_tiers.py --check` exits 0; `python3 tools/spec_lint.py` exits 0;
  the project's gates pass.

### Test record (2026-12-27)

`uv run pytest -q tests/test_agentic_agent_tests.py tests/test_remote_agent_tests.py
tests/test_remote_personas.py tests/test_gate_jobs.py tests/test_agentic_personas.py`: 329 passed.
One test was added after that run; `tests/test_agentic_agent_tests.py` then passed alone (72).
Then the gate's `tests/test_rich_output_guard.py` failed on the new module's `click.echo` calls;
they are listed in its `ALLOWED` table (plain status and verbatim log lines for the calling
agent), and one output test was added. `tests/test_rich_output_guard.py`,
`tests/test_agentic_agent_tests.py` and the other `tree_guard` files then passed (718 before that
last test was added).

After review: the project lookup was fixed for linked worktrees, and the review's smaller findings
were addressed. `uv run pytest -q -n 4 tests/test_agentic_agent_tests.py
tests/test_remote_agent_tests.py tests/test_rich_output_guard.py tests/test_gate_jobs.py`: 180
passed. A read-only call of the lookup on this computer's registry found the project of real
boardwright, comfort-assistant and Meta-Tools campaign worktrees.
One test was added after that run; `tests/test_agentic_agent_tests.py`,
`tests/test_remote_agent_tests.py`, `tests/test_rich_output_guard.py`, `tests/test_test_waits.py`
and `tests/test_test_tiers.py` then passed (109).
`tests/test_agentic_project.py` passed in an earlier run of the same session. `python3
tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0. The affected tests are left
to gating. `tests/test_gate_jobs.py` is unchanged.

Then the shell-completion guard (`tests/test_completion.py`) failed on the new command: its
`--project`, `--base` and `--attach` options got completers (`--attach` offers agent test jobs,
`A::test_attach_completes_agent_test_jobs_only_newest_first`) and `--cmd` is listed as free text,
which also retired the `gate run:cmds` exemption. `uv run pytest -q -n 4 tests/test_completion.py
tests/test_agentic_agent_tests.py tests/test_rich_output_guard.py`: 135 passed.

Tests per criterion (`A` = `tests/test_agentic_agent_tests.py`, `R` =
`tests/test_remote_agent_tests.py`):

- AC1: `A::test_block_with_every_key_loads`, `A::test_bad_block_is_reported_by_key_path`
- AC2: `A::test_without_the_block_prompt_and_tools_are_unchanged`
- AC3: `A::test_with_the_block_the_persona_gets_the_tool_and_the_list`,
  `A::test_no_other_persona_is_told`, `A::test_off_switches_leave_the_persona_untold`,
  `A::test_a_continued_session_and_its_fresh_fallback_both_get_the_section`
- AC4: `A::test_persona_sections_differ_and_the_files_say_nothing`
- AC5: `A::test_snapshot_holds_the_files_as_they_are_and_changes_nothing`,
  `A::test_snapshot_mid_rebase_holds_the_conflicted_file`,
  `A::test_snapshot_of_a_linked_worktree_changes_nothing`
- AC6: `R::test_a_dirty_tree_with_an_untracked_failing_test_fails_then_passes`,
  `R::test_a_failing_setup_step_runs_no_command_on_the_worker`,
  `A::test_the_block_sets_setup_resources_timeout_and_the_flags_override`,
  `A::test_steps_run_setup_first_and_commands_after_it`,
  `A::test_a_failing_setup_step_runs_no_later_step`,
  `A::test_a_failing_setup_step_is_reported_as_setup_with_exit_2`,
  `A::test_a_failing_command_exits_1_with_the_last_200_lines_and_path`,
  `A::test_an_infra_failure_is_labelled_and_a_missing_log_is_said`
- AC7: `A::test_a_job_outlasting_block_s_exits_5_and_attach_returns_its_result`,
  `A::test_block_s_defaults_to_less_than_the_tool_timeout`
- AC8: `A::test_no_placeable_worker_exits_3_and_nothing_runs`,
  `A::test_no_slot_within_wait_s_exits_3`, `A::test_transport_failure_exits_4`,
  `A::test_a_linked_worktree_finds_its_project_in_the_registry`,
  `A::test_a_git_dir_kept_elsewhere_maps_to_no_project`,
  `A::test_refusals_exit_2_with_the_run_here_line`, `A::test_lost_exits_4_and_cancelled_exits_130`
- AC9: `A::test_a_campaign_job_has_the_campaign_requester_and_only_the_agent_token`,
  `A::test_the_agent_line_never_covers_every_slot`,
  `A::test_agent_jobs_take_no_requester_cap_and_leave_the_last_slot`,
  `A::test_an_agent_job_yields_to_a_waiting_campaign_gate`,
  `A::test_a_worker_in_cooldown_adds_no_agent_slots`
- AC10: `A::test_removing_a_runs_tmpdir_cancels_that_runs_jobs_only`;
  `A::test_a_reused_pid_is_flagged_but_not_signaled`; `tests/test_remote_personas.py` asserts
  `NW_RUN_ID` on a re-run and an adopted run
- AC11: `A::test_a_terminal_campaign_cancels_all_its_agent_jobs`
- AC12 (post-merge): passed on 2026-12-27; evidence under *Post-merge checks*.

### As shipped

- The detached child's `TMPDIR`, `TMP` and `TEMP` are set to `<job dir>/tmp`, not only removed:
  under the private `/tmp` wrapper its `/tmp` is still the run's folder.
  `R::test_the_job_outlives_the_runs_private_folder` runs it under `bwrap`.
- A worker runs every gate of a job whatever the earlier ones did, so each setup step leaves a
  marker in the job's `TMPDIR`, and every later step first checks it. A failed setup step runs no
  command; `nw gate test` prints `setup failed: <step>` and exits 2. The job record itself says
  `failed`, so `nw gate status` on that job exits 1.
- Without `--project`, the project is the registered one rooted at the worktree, else the one
  rooted at its main checkout, so a campaign's linked worktree finds it
  (`R::test_a_dirty_tree_with_an_untracked_failing_test_fails_then_passes` runs that way).
- The agent slot cap counts the slots of placeable workers that are not in cooldown.
- Cleanup signals a recorded process only while its command line is that job's `gate _exec`; a
  child that has not started yet reads the cancel flag on its record itself.
- A log's last 200 lines are taken from its last 256 KiB.
- The job id and the `--attach` line are printed as soon as the job exists. A project without
  `agent_tests`, an unknown `--attach` id (or the id of a `nw gate run` job) and a job that cannot
  be started or recorded exit 2; a `lost` job exits 4; each with the run-it-here line.
- With no placeable worker the command exits 3 before it looks at the project, so a run on a
  worker gets exit 3 even when the project is not registered there.
- `NW_RUN_ID` is in `runner.ENV_RESET`: it does not travel to a worker's persona job.
  `tests/test_agentic_personas.py` gained it in the expected env of a persona run.
- `agentic.gate_jobs.agent` is read by `gate_jobs.agent_settings`, so `gate_jobs.settings` keeps
  its shape.
- `--cmd` is free text, so `Bash(nw gate test*)` lets a run execute any command on a worker,
  whatever else its allowlist restricts. Adding `agent_tests` to a project accepts that.
- Agent jobs do not reserve slots against official gates that fall back to the local pool: while
  agent jobs hold worker slots, an official gate may run on this computer.
  `agentic.gate_jobs.agent.max_running` lowers the share.

Corrected picture (SPEC-0822):

```nw-picture
part: Tests
pictures:
  - type: design change
    title: Where turned on, coding agents can run heavy tests on the server
    inside: system
    parts:
      - {name: Agent runs, mark: changed, says: "Told which tests to send, if turned on"}
      - {name: Command line and terminal app, mark: changed, says: "New command for an agent's test run"}
      - {name: Tests, mark: changed, says: "Snapshots the files; agent jobs get a limit, share slots"}
      - {name: Test server}
    links:
      - [Agent runs, Command line and terminal app, asks to test]
      - [Command line and terminal app, Tests, starts a job]
      - [Tests, Test server, sends jobs]
```

## Rollout / migration

1. Merge. No project has the block, so nothing changes.
2. After the queue runner runs the new code, add the block to boardwright and nightwright.
3. Read the first runs that use it (post-merge criterion) and the setup durations.

## Split remainders

- IDEA-1934 — Turn on agent test runs for boardwright — add the `agent_tests` block to boardwright's `.nw/project.yaml`, naming its browser tests and `npm test` (project: boardwright) (needs: this)
- IDEA-1935 — Turn on agent test runs for nightwright — add the `agent_tests` block to Meta-Tools' `.nw/project.yaml`, naming its dashboard browser tests and whole-suite runs, once the queue runner runs the new code (project: Meta-Tools) (needs: this)
- IDEA-1936 — Dependency cache for agent test jobs — reuse installed dependencies between jobs on a worker, keyed on the lock file, instead of a full setup such as `npm ci` in each job (project: Meta-Tools) (needs: this)

## Post-merge checks

- AC12 — passed 2026-12-27 — IDEA-1919-20261227-e586 — once a project has the block, read the next implementer or conflict_resolver run that ran a heavy test, and find in `nw gate list` a job with requester `campaign:<id>` that ended `passed` or `failed`. — evidence: 2026-12-27: implementer run 011 of IDEA-1943-20261227-3cd8 ran nw gate test twice on morais-server and got both results: GATEJOB-5254 (requester campaign:IDEA-1943-20261227-3cd8) passed, 99 tests, 79.7 s; GATEJOB-5255 (same requester) failed as the agent intended, with the CSS fix removed to prove the test catches it, 10.6 s

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).
