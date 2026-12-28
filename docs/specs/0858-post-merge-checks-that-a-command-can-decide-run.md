---
id: SPEC-0858
title: Post-merge checks that a command can decide run without an agent
short_title: "Command post-merge checks"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2025
parent: SPEC-0651
kind: feature
depends_on: [SPEC-0827, SPEC-0849, SPEC-0854]
---

## Context

[SPEC-0827](./0827-the-queue-runs-post-merge-checks-an-agent-can-do.md) makes the queue pick each
pending post-merge check by fixed rules (`due`, `src/nightwright/agentic/postcheck.py`), but an
agent carries it out and decides the result. Many checks are one read-only command and a known
answer. For those, an agent costs money and time, and its judgment can differ from run to run.

The human ordered on 2026-12-28 that checks run automatically and deterministically (IDEA-2025).

## Goals / Non-goals

**Goals**
- A criterion can give its check as a command with an expected result.
- The queue runs such a check itself, with no agent, and decides by fixed rules.
- Scheduling, limits and the way of recording are those of SPEC-0827.
- The spec template and the writer's and reviewer's notes ask for this form whenever a command
  can decide the check.

**Non-goals**
- Rewriting checks already pending, or turning their wording into commands.
- Widening what a check may run. The command form allows less than the agent form.
- Pipes, redirects or several commands in one check.
- Changing how a `passed` or `failed` line closes an idea or files a bug.

```nw-picture
part: Queue
pictures:
  - type: design change
    title: The queue runs a check given as a command itself, with no agent
    inside: system
    parts:
      - {name: Queue, says: "Schedules checks as before", file: queue.py}
      - {name: Post-merge checks, mark: changed, says: "If turned on, runs commands and decides by rules", file: postcheck.py}
      - {name: Ideas and specs, mark: changed, says: "Reads the command form and what may run", file: postmerge.py}
      - {name: Agent runs, says: "Only for checks that need judgment"}
      - {name: Your repositories, says: "Main gets the result, or a pull request"}
    links:
      - [Queue, Post-merge checks, starts]
      - [Post-merge checks, Agent runs, runs checker]
      - [Post-merge checks, Your repositories, records result]
      - [Post-merge checks, Ideas and specs, reads]
```

## Decision

A `Check:` text that starts with ``command ` `` is a command check. The queue runs its command as a
plain process, without a shell and without a model, and compares the result with the expectation:
a match is `passed`, a mismatch is `failed`, and a command that could not run or has no data yet
leaves the line `pending`. Every other `Check:` text goes to the checker agent as before.

## Design

### The form

The form is read from the criterion's `Check:` text, in which runs of whitespace are already one
space:

```
command `<command line>` expects exit <N>
command `<command line>` expects output contains `<text>`
command `<command line>` expects value `<path>` equals `<value>`
```

One trailing `.` is allowed and nothing else may follow. `<N>` is 0 to 125. No part holds a
backtick or `— evidence:`. `<path>` is dot-separated object keys and list indexes into the JSON
printed on stdout. `<value>` is read as JSON when it parses, else as a string, and must equal the
value at `<path>` with the same JSON type.

### Parser and allow list

Both live in `src/nightwright/postmerge.py` (standard library only), so that the linter and the
queue cannot disagree:

- `parse_command(how)` gives `None` for a text that does not start with ``command ` `` (agent
  form), else the command and expectation, or a problem.
- `command_problem(command)` gives why a command may not run. The command is split with
  `shlex.split`. The built-in allow list and refused patterns of SPEC-0827 (`ALLOWED`, `DENIED`)
  move here, and `postcheck.py` builds the agent's rules from the same lists.

A command is allowed only when all of these hold:

- its first words are one of the listed commands; `uv run pytest` takes a `tests/…` path directly
  or after `-q`, and no word of it holds `..`;
- the words joined by one space match no `DENIED` pattern;
- no word is a lone shell operator (`|`, `||`, `&&`, `;`, `&`, `<`, `>`, `>>`, `2>&1`).

No permission layer of Claude Code stands behind a direct run, so these are refused too:

- a long option whose name is the start of a refused option's name (an abbreviation);
- for `journalctl`: `--flush`, `--sync`, `--relinquish-var`, `--smart-relinquish-var`,
  `--setup-keys`, `--update-catalog`, `--cursor-file`, `--follow`, `-f`;
- for `nw`: `--for` and `--ack` (they save a cursor), `--follow`, `--out`, `-o`;
- for `git`: `--ext-diff`.

The `allowed_tools` setting of SPEC-0827 does not apply to command checks: nothing says that an
added rule only reads, and the linter does not see user settings.

### Running it

The start conditions of SPEC-0827 are unchanged (enabled, live, one check at a time, a free slot
that no item wants, usage not paused, the check's state, `next_at` and attempts). Money limits
never apply to a command check, because a command costs nothing: `due` does not skip it for
`cost_usd >= check_usd`, `start` neither compares nor reserves `daily_usd`, `run_usd` or
`check_usd`, and no cost comparison (in `harvest` or `_after`) sets it to `stopped`. No backend is
needed. When the money caps block an older agent check, a due command check still starts.

`start` reads the record's `how_to_check` with `parse_command`. For a command check it takes the
same seat in `StepPool` and the same throwaway detached worktree of the base branch as `_run`:

- the process has no shell, `stdin` is empty, and it runs in its own process group, recorded in
  the run folder's `child.json` as an agent run is, so that a stop, drain or re-exec terminates it
  and does not count it;
- the environment is that of the checker run, with `NW_PERSONA_RUN=1`, pagers turned off, and
  `COLUMNS=10000` so that `nw` does not wrap a line in the middle of the expected text;
- `nw` means the runner's own nightwright (`sys.executable -P -m nightwright`), never one found in
  the checkout;
- it is ended after `timeout_s`; stdout and stderr go to files in the run folder, and at most
  1 MiB of stdout is read.

A command that is malformed or refused is never run. Its check becomes `stopped` with the reason,
is not handed to an agent and uses no attempt.

### Deciding

The rules are applied in this order:

1. **Could not run** → `error`: the program did not start, timed out or was killed; exit 126, 127
   or 128 and above; exit 2 (usage error) unless `exit 2` is expected; for `uv run pytest`, any
   exit but 0 and 1 unless that code is expected.
2. **No entries** → `not_yet`, in all three forms and whatever the exit code: stdout is
   `-- No entries --`, or the command is `journalctl` and stdout is empty (`-q` hides that line).
3. **Match** → `passed`. `exit N`: the exit code is N. `output contains`: exit 0 and stdout holds
   the text. `value`: exit 0, stdout is JSON and the value at the path equals the expected one.
4. **No data yet** → `not_yet`. `output contains` and `value`: a non-zero exit, empty stdout, or
   stdout cut at the size limit. `value`: also stdout that is not JSON, a missing path, or `null`,
   `""`, `[]` or `{}` at the path.
5. **Anything else** → `failed`.

`error` and `not_yet` stay `pending` and use attempts and the retry delay exactly as in SPEC-0827.

The evidence of a `passed` or `failed` result is one line: the command, the exit code, the
expectation and the line of stdout that matched or the first 300 characters of stdout, cut to
`MAX_EVIDENCE`. It takes the same path as an agent's verdict: `check.result` with state
`recording`, then the commit on the base branch or the pull request of
[SPEC-0852](./0852-post-merge-checks-for-projects-that-merge-by-pull.md). The journal entry
`postmerge_check` says `form: command` or `form: agent`.

### Lint

`PM.audit` reports a problem for an unticked `(post-merge)` criterion whose `Check:` text starts
with ``command ` `` and is malformed or names a refused command. `tools/spec_lint.py` and
`nw spec verify` already report the problems of `PM.audit`. `nw spec lint`
(`src/nightwright/outbox_lint.py`) does not call it today: it gains a check, built on
`parse_command` and `command_problem`, that reports as an error a malformed or refused command
check on an unticked `(post-merge)` criterion of an outbound spec.

### Notes for writers and reviewers

The *Post-merge checks* section of `docs/specs/SCHEMA.md`, the comment in
`docs/specs/TEMPLATE.md`, `personas/spec_writer.md` and `personas/spec_reviewer.md` say:

- use the command form whenever a command can decide the check, and the agent form only when
  something must be looked at or judged;
- the three forms and the allowed commands;
- use it only when "not happened yet" shows as no data and not as a mismatch: a command that
  prints nothing or `-- No entries --` until there is something to judge (a filtered journal
  query, or `nw queue events --text` with `--type`), or a `value` form whose path is missing until
  then. `nw queue events` without `--text` prints a JSON document even with no events, so do not
  use `output contains` on it;
- use `expects exit N` only when the exit code itself answers the question and nothing has to
  happen first (for example a test run of the merged code), never for a query that exits 0 with
  nothing found.

The reviewer's note also asks for a finding when an agent-form check could be a command, and when
a command check would read "not yet" as `failed`.

## Alternatives considered

- **Give the agent the command and let it run it** — still costs a model run and still lets a
  model decide.
- **Run the command through a shell** — pipes would help, but a prefix allow list cannot bound a
  shell line.
- **Hand a refused command to the agent** — the author asked for a fixed rule, and lint already
  reports the line before merge.
- **A new front matter field for checks** — the `Check:` text already travels to the pending line
  and the queue's record.

## Acceptance criteria

- [x] `parse_command` reads the three forms, returns `None` for any `Check:` text that does not
      start with ``command ` ``, and returns a problem for a malformed one.
- [x] A command on the built-in list is allowed. A command off the list, a refused option or an
      abbreviation of one, a lone shell operator, a `..` in a pytest run and a command allowed
      only by `allowed_tools` are refused, and none of them is run.
- [x] A due command check runs with no backend and no shell, records `passed` or `failed` through
      the same state, commit and ledger path as an agent check, and costs 0.
- [x] A command check starts when `daily_usd` is used up or `check_usd` is 0, also behind an
      older agent check that the money cap blocks, and after `not_yet` it stays retryable until
      its attempts are used up. It does not start while a queued item wants a slot, usage is
      paused, another check runs or the project has the feature off.
- [x] Each row of *Deciding* gives the outcome named there (`expects exit 0` with stdout
      `-- No entries --` gives `not_yet`); `error` and `not_yet` leave the line `pending`, count
      one attempt, set `next_at`, and end in `stopped` when attempts are used up.
- [x] A command that exceeds `timeout_s` is ended; a runner stop ends it and counts no attempt.
- [x] A malformed or refused command in a record makes the check `stopped` with the reason, with
      no agent run.
- [x] A `Check:` text without the command form, such as those already pending, goes to the checker
      agent with the same request as before, and no spec line is rewritten.
- [x] `tools/spec_lint.py` (internal specs) and `nw spec lint` (outbound specs) report a
      malformed or refused command check on an unticked post-merge criterion, and accept a valid
      one.
- [x] The template, `SCHEMA.md` and the writer's and reviewer's notes ask for the command form as
      described above.

## Test plan

- **Automated tests**, extending modules that keep their one speed-tier marker:
  - `tests/test_postmerge_checks.py` (`fast`): `parse_command` on each form and on malformed
    texts; `command_problem` on a table of allowed and refused commands; the audit problem in
    `tools/spec_lint.py`; every row of *Deciding* as a pure function of command, exit code and
    stdout, including `expects exit 0` with `-- No entries --`; the template, schema and persona
    notes name the command form.
  - `tests/test_outbox_lint.py` (`fast`): `nw spec lint` on an outbound spec with a malformed and
    a refused command check reports an error, and accepts a valid one.
  - `tests/test_postmerge_run_e2e.py` (`integration`): in a temporary repository, command checks
    that pass and fail are recorded on the base branch with a runner that fails the test if
    called; no data and a missing program stay `pending` with a counted attempt; `daily_usd` used
    up; `check_usd: 0`, where the check starts and after `not_yet` is retried until its attempts
    are used up; a queued item waiting; timeout; runner stop; a refused command; a prose check still calls
    the fake agent. Waits use `tests/waits.py`.
  - `tests/test_agentic_personas.py`: passes with the changed notes.
- `python3 tools/test_tiers.py --check` exits 0 and `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** none; the queue path is covered by the end-to-end tests.
- **Regression guard:** the existing tests of the post-merge and outbox lint modules pass, including those of
  the agent checker's request and allow list; the project's gates pass.

### Test record (2026-12-28)

- `uv run pytest -q -n 4 tests/test_postmerge_run_e2e.py tests/test_postmerge_checks.py
  tests/test_outbox_lint.py tests/test_agentic_personas.py`: 597 passed.
- `python3 tools/spec_lint.py` and `python3 tools/test_tiers.py --check` exit 0.
- After review (loop 1): `uv run pytest -q -n 4 tests/test_postmerge_checks.py
  tests/test_postmerge_run_e2e.py tests/test_outbox_lint.py tests/test_agentic_personas.py`
  passed, and `::test_spec_lint_reports_a_bad_command_check` fails with the `PM.audit` loop of
  `tools/spec_lint.py` removed.
- The affected tests and the other suites were left to gating.

Tests by criterion (`checks` = `tests/test_postmerge_checks.py`, `e2e` =
`tests/test_postmerge_run_e2e.py`):

- AC1: `checks::test_parse_command_reads_the_three_forms`,
  `::test_parse_command_leaves_the_agent_form`, `::test_parse_command_reports_a_malformed_text`
- AC2: `checks::test_a_listed_command_is_allowed`,
  `::test_an_unlisted_or_writing_command_is_refused`,
  `e2e::test_a_bad_command_stops_the_check_and_runs_nothing`
- AC3: `e2e::test_a_passing_command_is_recorded_on_the_base`,
  `::test_a_failing_command_is_recorded_and_files_a_bug`,
  `::test_the_process_has_no_shell_no_stdin_and_its_own_group`,
  `::test_words_reach_the_program_unexpanded`, `::test_nw_is_the_runners_own_not_the_checkouts`
- AC4: `e2e::test_money_limits_never_hold_a_command_check`,
  `::test_a_command_check_starts_behind_a_blocked_agent_check`,
  `::test_what_still_holds_a_command_check`
- AC5: `checks::test_deciding`,
  `::test_deciding_a_run_that_did_not_finish_or_was_cut_short`,
  `e2e::test_no_data_stays_pending_until_the_attempts_are_used`,
  `::test_a_missing_program_counts_an_attempt`
- AC6: `e2e::test_a_command_that_runs_too_long_is_ended`,
  `::test_a_stopping_runner_ends_the_command_and_counts_nothing`,
  `::test_a_stop_kills_a_command_that_ignores_term`
- AC7: `e2e::test_a_bad_command_stops_the_check_and_runs_nothing`
- AC8: `e2e::test_an_agent_check_journals_its_form_and_request`
- AC9: `checks::test_audit_reports_a_bad_command_check`,
  `::test_spec_lint_reports_a_bad_command_check`,
  `tests/test_outbox_lint.py::test_command_checks_of_post_merge_criteria`
- AC10: `checks::test_documents_ask_for_the_command_form`

### As shipped

Built to the Design, with these additions and choices:

- `nw idea list` is refused in the command form, though it stays on the agent's list: it is not a
  subcommand, so a direct run is refused as an idea capture (and `--force` would capture one).
- An abbreviation is judged by the name before `=`, with at least one character after `--`; a
  lone `--` is allowed. `-o` is refused for `nw` also with the value attached, and `-f` for
  `journalctl` also inside a cluster such as `-fn` or `-If`.
- A command check's run folder holds `command.json`, `stdout.log`, `stderr.log`, `child.json`
  and, when the runner ended it, `term.json`.
- A worktree that cannot be made is an `error` with a counted attempt.
- A refused or malformed command is journalled as `postmerge_check` with outcome `stopped`.
- The writer's and reviewer's notes also say that the start of the output is committed, so a
  command must not print secrets.

## Rollout / migration

Nothing to migrate. The form is used by specs written after this lands; checks already pending
stay in the agent form. Projects with post-merge checks enabled get command checks with no new
setting.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
