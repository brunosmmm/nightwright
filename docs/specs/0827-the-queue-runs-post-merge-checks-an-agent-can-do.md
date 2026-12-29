---
id: SPEC-0827
title: "The queue runs the post-merge checks an agent can do"
short_title: "Queue runs post-merge checks"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2017
parent: SPEC-0552
kind: feature
tags: [agentic, queue]
---

## Context

A criterion marked `(post-merge)` is accepted at merge as a `pending` line under
`## Post-merge checks`, and the queue files an idea "Run post-merge check ACn of SPEC-n"
(`capture_followups`, `src/nightwright/agentic/auto_decisions.py`). Nothing runs these checks.
They pile up: 12 were pending on 2026-12-28.

The handling of a result already exists. `nw spec postmerge` records `passed` or `failed` on the
line (`record_result`, `src/nightwright/postmerge.py`). Once that line is committed on the base
branch, `settle_postmerge` closes the check's idea on a pass and files one unqueued `bug` idea on
a failure. What is missing is someone to carry out the check and commit the result.

The human ordered this on ESC-0110 (option 3, 2026-12-28): the queue runs the post-merge checks
an agent can do, and a failed check files a bug and blocks nothing.

## Goals / Non-goals

**Goals**
- The queue runs pending checks by itself, old and new, and records each result on the base
  branch without a person merging a branch.
- A check never blocks, delays or parks a campaign, an order or an idea.
- A check that cannot be decided yet, or only by a person, stays pending with a reason.
- Spending is limited per run, per check and per day. It is configured per project and on for
  Meta-Tools.

**Non-goals**
- Changing how minor review findings become ideas (the human did not choose that part).
- Restarting the runner or the dashboard for a check. A check waits until the code is live.
- Changing how a `passed` or `failed` line closes an idea or files a bug.
- Running checks on the Cursor or Pi backends. The checker uses the Claude backend, which
  enforces the allow list below.

```nw-picture
part: Queue
pictures:
  - type: design change
    title: The queue runs post-merge checks itself when no work wants a slot
    inside: system
    parts:
      - {name: Queue, mark: changed, says: "Starts a check after normal work", file: queue.py}
      - {name: Post-merge checks, mark: new, says: "Off unless a project turns it on", file: postcheck.py}
      - {name: Agent runs, says: "Carries out one check, edits no code"}
      - {name: Your repositories, says: "Main gets the result line"}
      - {name: Dashboard, mark: changed, says: "Shows each check's state and reason"}
    links:
      - [Queue, Post-merge checks, starts]
      - [Post-merge checks, Agent runs, runs checker]
      - [Post-merge checks, Your repositories, commits result]
      - [Dashboard, Queue, reads state]
```

## Decision

The queue gets a background seat for one post-merge check at a time. When no item wants a slot,
it picks the oldest due check, starts a checker agent that returns a verdict and changes
nothing, and then writes a `passed` or `failed` result itself: the same `record_result` that
`nw spec postmerge` uses, committed and merged into the base branch. The existing
`settle_postmerge` does the rest. Every other outcome leaves the line `pending`.

## Design

### Module and settings

A new module `src/nightwright/agentic/postcheck.py` holds selection, the run and the recording.
`queue.py` only calls it.

Settings, read per project like `auto_decisions.effective`:

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | run checks for this project |
| `attempts` | 5 | counted runs per check |
| `run_usd` | 1.0 | budget of one run |
| `check_usd` | 3.0 | total spend of one check |
| `daily_usd` | 10.0 | total spend of all checks of all projects in one day |
| `timeout_s` | 900 | wall time of one run |
| `retry_hours` | 6 | first retry delay |
| `allowed_tools` | `[]` | tool rules added to the built-in allow list |
| `model` | unset | else the Claude `judge` tier model |

The keys live in user config under `agentic.post_merge_checks`, with a per-project overlay
`agentic.project_post_merge_checks.<Project>`. `daily_usd` is the exception: it is read only
from `agentic.post_merge_checks`, and the overlay cannot set it. `.nw/project.yaml` accepts only
`post_merge_checks: {enabled: <bool>}`, because campaign agents can edit that file and must not
raise limits or tools. A value of `enabled` in user config wins over the project file. This
repo's `.nw/project.yaml` sets it to `true`, which turns the feature on for Meta-Tools. A bad
value is reported and counts as the default.

### Which check is due

The candidates are the `deferrals` records of `MERGED` campaigns, so checks already pending are
included. A record is due when all of these hold:

- the project is enabled and its merge policy is `merge`;
- the spec on the base branch has a `pending` line for this campaign and key, and the spec is not
  `superseded` or `rejected`;
- the campaign's merged commit is in the base branch. When the project's repository is the
  checkout the runner runs from, the commit is also an ancestor of the runner's `code_sha`;
- the check's idea has no live campaign;
- its check state is not `person_only` or `stopped`, and `next_at` is absent or past;
- it has attempts and `check_usd` left.

Due checks are ordered by `next_at`, or the merge time when never tried, then criterion number.
A record that cannot be read is skipped and journaled.

### When it starts

At the end of a tick the runner that owns the lease starts a check only if it admits new work,
no queued or waiting item was left wanting a slot, a slot is free, usage is not paused, no check
is already running and `daily_usd` leaves room for the run's budget. The run has its own seat in
`StepPool` and takes no campaign slot. A runner stop, drain or re-exec terminates it instead of
waiting for it; that run is not counted. Any exception in this step is journaled and never
reaches the rest of the tick.

### The checker run

The request follows the pattern of `ordering_scout.request`/`call`: a direct `RunRequest`, not a
campaign step.

- `cwd` is a throwaway detached worktree of the base branch, removed after the run.
- The prompt holds the spec path, the criterion text, its `Check:` wording, the merged commit,
  the runner's `code_sha` and the `code_sha` in the dashboard's server record (or that no
  dashboard runs).
- `permission_mode="dontAsk"`, `read_only=False` (no `--restricted`, which by itself removes
  Bash). The request
  limits the built-in tools to `Read`, `Grep`, `Glob` and `Bash` (`--tools`), loads no user or
  project settings that could add allow rules (`--setting-sources` with no source), and loads no
  MCP server (`--strict-mcp-config`). `RunRequest` (`runner.py`) gains the fields for this:
  `build_argv` turns them into those flags, they are saved and loaded with the other request
  fields, and their defaults leave every other run's argv unchanged.
- The allow list holds `Read`, `Grep`, `Glob` and these Bash rules: `git log|show|diff|status`,
  `git merge-base`, the `nw` commands that only read (`campaign show|list|export --stdout`,
  `queue list|events`, `idea show|list`, `spec lint`, `workers list`, `doctor`),
  `journalctl --user`, `systemctl --user status`, and `uv run pytest` on test files.
  `allowed_tools` adds to it. No edit or write tool exists in the run. Apart from these rules and
  the read-only commands Claude Code itself always permits, a command is denied without asking a
  person.
- The system text says: carry out the check as worded; change no file, record, service or
  repository; do not run `nw spec postmerge`; never report `failed` for something that has not
  happened yet, a denied command or your own error.

The verdict schema is `{outcome, evidence, reason, retry_after_hours?}`, with `outcome` one of:

| Outcome | Meaning | Effect |
|---|---|---|
| `passed`, `failed` | observed, with non-empty `evidence` | recorded on the base branch |
| `not_yet` | needs time, an event, newer live code or a command that was denied | stays `pending`, retried later |
| `person_only` | only a person can do it, or it needs a person's permission | stays `pending`, never retried |

### State and limits

Each record gains
`check: {state, reason, next_at, attempts, cost_usd, reserved_usd, run_dir, result}`, with
`state` one of `waiting`, `running`, `not_yet`, `error`, `person_only`, `stopped`, `recording`.
`reason` is one line.

- A timeout, an agent error or a verdict that does not fit the schema (a `passed` or `failed`
  without evidence included) is `error`, never a failed check.
- `not_yet` and `error` count one attempt. `next_at` is now plus the larger of
  `retry_hours * 2^(attempts-1)` and `retry_after_hours`, at most 720 hours.
- When attempts or `check_usd` are used up, the state is `stopped` with the last reason.
- A run cut by the runner, a usage limit or a backend that did not start counts no attempt.
  Any reported cost is still added.
- A record left `running` by a runner that died is reset to `waiting` with one attempt counted,
  and its `reserved_usd` is added to `check.cost_usd`.
- A run's budget is the smaller of `run_usd` and what is left of `check_usd`.
- Daily spend is kept per date in `<data_dir>/postcheck/spend.json`. `daily_usd` is one cap
  across all projects. The run's budget is reserved there (and in `check.reserved_usd`) before the
  run starts, and replaced by the reported cost afterwards. A run that started and reports no cost
  (a timeout or a kill included) keeps the reservation, and the same amount is added to
  `check.cost_usd`. A backend that did not start releases it.

Every run is journaled as `postmerge_check`, and the campaign gets one `note` event with the
outcome. No run writes a park, a finding, an escalation or a queued idea.

### Recording a result

The result is first saved as `check.result` with state `recording`. The queue then:

1. waits for a later tick while any campaign of that repository is `CLOSING`, so the commit
   never moves the base under a close;
2. applies the close step's main-checkout preconditions (on the base branch, no uncommitted
   tracked changes);
3. in a temporary worktree of the base, calls `record_result`, regenerates the ledger with the
   project's ledger command and commits `nw(<campaign>): post-merge check AC<n> <result>`;
4. merges it into the base fast-forward only, pushes when `push_after_merge` is on, and removes
   the worktree and its branch.

A step that cannot be done keeps `recording` and its reason, and a later tick retries without a
new agent run. When the line is already `passed` or `failed`, or is gone, the saved result is
dropped. A commit of this kind is not counted as a merge by the cadence.

### What people see

- `nw campaign show` prints each record's check state, reason, attempts, cost and next time
  (`show_lines`).
- The dashboard adds the same facts as `postmerge_check` to the idea document of a check idea
  (found by its `[postmerge <campaign> ACn]` marker) and to the merged campaign's document. The
  idea reader (`ideas_reader.js`) and the run page (`runpage.js`) print them as text lines inside
  existing areas. A pending check with no run yet shows `waiting` and why it is not due (not
  live, idea queued, feature off, merge policy). No panel or column is added.

### Map changes

- `Post-merge checks`: Runs pending checks and records the result (new part, `in: Queue`,
  `owns: src/nightwright/agentic/postcheck.py`).

`_records.yaml` is unchanged: the check state is part of the queue item, and `spend.json` is a
spending counter of the runner, not a kind of record.

## Alternatives considered

- **Queue each check idea as a normal campaign** — it pays for a spec, a review and a merge for
  something that changes no code, and competes with real work.
- **Let the agent run `nw spec postmerge` and commit** — the agent would need write access to
  the repository; with the queue recording the verdict it needs none.
- **A cadence job** — cadence jobs run commands per project, not an agent per pending record.

## Acceptance criteria

- [x] With the feature on, a pending check of a `MERGED` campaign, including one recorded before
      this change, is run, and a `passed` verdict ends as a `passed` line with evidence, a ticked
      box and a regenerated ledger committed on the base branch, with the check idea closed.
- [x] A `failed` verdict ends as a `failed` line on the base branch and exactly one unqueued
      `bug` idea.
- [x] A check starts only when no item wants a slot and a slot is free, takes no campaign slot,
      is terminated on runner stop, drain or re-exec, and at most one runs at a time.
- [x] No check outcome, error or exception parks, holds, delays or changes the state of any
      campaign, order or idea other than the check's own idea and the bug of a failure.
- [x] No result is committed while a campaign of the repository is `CLOSING`, or while the main
      checkout is off the base branch or has uncommitted tracked changes; it is recorded later
      without a second agent run.
- [x] A check is not run before its merged commit is in the base branch and, for the runner's
      own repository, in the runner's running code, nor while its idea has a live campaign.
- [x] The checker request uses `dontAsk`, has no `--restricted`, holds only `Read`, `Grep`,
      `Glob` and `Bash` with the listed rules, loads no user or project allow rules, and runs in a
      throwaway worktree that is removed afterwards.
- [x] `not_yet` leaves the line `pending` with a reason and a next time; `person_only` leaves it
      `pending`, marked, and never runs it again.
- [x] A timeout, agent error or invalid verdict records no failed check; attempts, `check_usd`
      and `daily_usd` (one cap across projects, stored per date) are enforced, a started run with
      no reported cost counts its reservation, and cut or usage-limited runs count no attempt.
- [x] Settings resolve per project as described, `.nw/project.yaml` can set only `enabled`, the
      default is off and this repo's file turns it on.
- [x] `nw campaign show`, the idea reader and the run page show each pending check's state and
      reason inside existing areas.
- [x] (post-merge) The live queue runs at least one real Meta-Tools pending check and records its
      outcome. Check: `nw campaign show` of a merged campaign with a pending or recorded check
      lists a counted run with its outcome and cost, a `postmerge_check` line is in the
      runner journal, and the run's log under its `run_dir` shows at least one allowed Bash command
      that ran.

## Test plan

- **Automated tests**, in the new `tests/test_postmerge_run_e2e.py`
  (`pytestmark = pytest.mark.integration`), with the fake runner and temporary git repositories:
  - `passed` and `failed` from a tick to the commit on the base branch, the closed idea and the
    single unqueued bug, starting from a record that has no `check` key;
  - no start while an item wants a slot, no slot is free, usage is paused, the code is not live,
    the idea has a live campaign or a check is running; the run is terminated on stop;
  - recording held during `CLOSING` and on a dirty or off-base checkout, then done without a
    second run;
  - `not_yet`, `person_only`, timeout, invalid verdict, empty evidence, backoff, attempt and
    spend limits, a `running` record left by a dead runner;
  - an exception inside the step leaves the rest of the tick and every campaign state unchanged;
  - the request's worktree removal, and the argv `runner.build_argv` makes of it: `dontAsk`, no
    `--restricted`, `--tools` with exactly `Read`, `Grep`, `Glob` and `Bash`, the listed
    `--allowedTools` rules, no setting source and `--strict-mcp-config`; also that the new fields
    survive saving and loading the request, and that a default request's argv has none of them;
  - the daily cap across two projects, the reservation, and a run that reports no cost;
  - settings precedence and the rejected extra keys in `.nw/project.yaml`;
  - the `show_lines` text, the `postmerge_check` field in the idea and campaign documents, and
    that `ideas_reader.js` and `runpage.js` read that field.
- **Regression guard:** `tests/test_postmerge_checks.py` passes unchanged, and the project's
  gates pass.
- `python3 tools/test_tiers.py --check` exits 0 and `python3 tools/spec_lint.py` reports no
  error for this spec or the map.

### Test record (2026-12-28)

- `uv run pytest -q tests/test_postmerge_run_e2e.py tests/test_postmerge_checks.py -n 4`: 167 passed;
  after the edge tests were added, `tests/test_postmerge_run_e2e.py` alone: 47 passed.
- After the first gate, the key pin in `tests/test_agentic_dogfood_config.py` was updated for
  `post_merge_checks`; that file, `tests/test_postmerge_run_e2e.py` and
  `tests/test_postmerge_checks.py`: 191 passed.
- After the second gate, the own-map pin in `tests/test_system_map.py` was updated for the
  `Post-merge checks` part; that file and `tests/test_picture_notes.py`: 234 passed;
  `tests/test_dashboard_layout.py` passed on a worker.
- After the review, with its fixes and tests: `tests/test_postmerge_run_e2e.py` with
  `tests/test_postmerge_checks.py`, then with `tests/test_agentic_lease.py`, all passed. A third
  haiku call of the real `claude`: `git log` ran, `git log --output=` was denied.
- After the second review: a starting runner clears the adopted `watched_sha`;
  `tests/test_postmerge_run_e2e.py` with `tests/test_agentic_lease.py` passed.
- After the next gate, the lease-write expectation in `tests/test_agentic_queue_restart.py` was
  updated for `watched_sha`; that file, `tests/test_postmerge_run_e2e.py` and
  `tests/test_agentic_lease.py`: 106 passed.
- `python3 tools/test_tiers.py --check`, `python3 tools/spec_lint.py` and
  `python3 tools/system_map.py` pass. The affected tests were left to gating.
- After the fourth review: `tests/test_postmerge_run_e2e.py`, `tests/test_postmerge_checks.py`,
  `tests/test_agentic_lease.py`, `tests/test_agentic_queue_restart.py`,
  `tests/test_agentic_dogfood_config.py` and `tests/test_agentic_project.py` pass. One case of
  `test_a_bad_value_is_reported_and_counts_as_the_default` changed from `run_usd: 0` to a
  negative value, because 0 is now a valid cap (As shipped). A haiku call of the real `claude`:
  `journalctl --cursor-file=` and `pytest -o log_file=` were denied and made no file.
- Two haiku calls of the real `claude` with the argv `build_argv` makes (a throwaway repository):
  `git log` ran under `dontAsk`; `touch` was denied and made no file.

Criteria (all in `tests/test_postmerge_run_e2e.py`):
- AC1: `test_passed_is_committed_on_base_and_closes_the_idea`
- AC2: `test_failed_files_one_unqueued_bug`
- AC3: `test_room_for_a_check`, `test_a_tick_that_may_not_start`,
  `test_a_stopping_runner_terminates_the_run`,
  `test_a_draining_runner_terminates_the_run_before_the_exec`,
  `test_two_due_records_start_one_run`, `test_no_check_starts_once_the_runners_code_has_moved`,
  `test_the_loop_starts_no_check_in_the_tick_that_moved_its_code`
- AC4: `test_an_error_records_no_result`, `test_failed_files_one_unqueued_bug`,
  `test_an_exception_in_the_step_costs_the_tick_nothing`
- AC5: `test_recording_waits_then_runs_no_second_agent`
- AC6: `test_due_rules`, `test_docs_only_commits_advance_the_running_code`,
  `test_the_view_uses_the_watched_code`
- AC7: `test_the_request_is_limited_and_its_worktree_removed`,
  `test_a_default_request_has_none_of_the_new_flags`
- AC8: `test_not_yet_backs_off_and_stops`, `test_person_only_never_runs_again`,
  `test_the_retry_delay_doubles`
- AC9: `test_an_error_records_no_result`, `test_an_unreported_cost_counts_the_reservation`,
  `test_runs_that_count_no_attempt`, `test_the_daily_cap_is_one_for_all_projects`,
  `test_a_running_record_of_a_dead_runner_is_reset`,
  `test_uncounted_runs_that_use_up_check_usd_stop_the_check`,
  `test_a_run_cut_before_claude_ran_costs_nothing`, `test_a_launched_run_that_vanished_is_charged`,
  `test_a_launched_run_that_raises_counts_and_keeps_the_reservation`,
  `test_the_record_holds_the_reservation_while_the_run_is_in_flight`,
  `test_a_money_cap_of_zero_spends_nothing`
- AC10: `test_settings_precedence`, `test_the_project_file_sets_only_enabled`,
  `test_this_repo_turns_it_on_and_the_default_is_off`,
  `test_a_bad_value_is_reported_and_counts_as_the_default`,
  `test_a_bad_overlay_value_keeps_the_base_value`,
  `test_config_problems_are_shown_and_journaled_once`
- AC11: `test_show_and_dashboard_carry_the_facts`, `test_the_pages_print_the_facts`,
  `test_the_view_shows_a_result_over_an_older_state`,
  `test_a_reexec_drops_the_old_images_watched_code`
- Order of due checks: `test_due_order_is_next_time_else_merge_time_then_number`; a record that
  cannot be read: `test_a_broken_record_is_skipped_and_journaled`

### As shipped (2026-12-28)

- A check whose result is on the base branch (or was dropped) has the state `recorded`, so its
  run, attempts and cost stay visible.
- A one-shot tick waits for its own check. A run that exits right after a tick (`--once`, the
  last of `max_ticks`) starts none there: it would end it at once and keep the reservation.
- A backend that did not start counts no attempt, releases the reservation and sets `next_at`
  `retry_hours` ahead, so it is not started again on every tick.
- The runner publishes `watched_sha` in its lease when its code advances without a restart;
  `nw campaign show` and the dashboard compare with it.
- The run page's lines are built in `runpage.js` and drawn by `app.js` in the header.
- The allow list also holds `uv run pytest -q tests/*`. Deny rules (`--disallowedTools`, a new
  `RunRequest` field) refuse the flags of the allowed commands that write or delete:
  `git ... --output`, `journalctl` `--vacuum-*`, `--rotate` and `--cursor-file`, pytest
  `--junitxml`, `--basetemp`, `--log-file`, `--debug`, `--pastebin` and the `log_file` and
  `cache_dir` overrides.
- A money cap (`run_usd`, `check_usd`, `daily_usd`) of 0 is a valid value and spends nothing.
- A bad value in the per-project overlay keeps the valid value of the base layer; without one it
  counts as the default.
- `nw campaign show` prints setting problems as `config problem:` lines, and a runner journals
  each once as `postmerge_check_config`.
- A backend that raises after `claude` started is an `error`: one attempt, and the reservation
  is kept.
- A usage-limited run also sets `next_at` `retry_hours` ahead. A check that cannot be started is
  journaled and the next due one starts. Committed evidence is cut at 1000 characters, and the
  run's `tmp` folder is removed.
- No check starts in a tick after which the runner's watched code has moved, or cannot be
  compared: the drain would end the run at once.
- A run cut before `claude` ran (no `child.json`) costs nothing and releases the reservation.
- `watched_sha` is one of the lease status keys.
- From the merge until the re-exec, the old runner does not know the `post_merge_checks` key in
  `.nw/project.yaml`: a Meta-Tools step in that time can park `config_invalid`, which resumes by
  itself once the new code loads it (SPEC-0194).

```nw-picture
part: Queue
pictures:
  - type: design change
    title: The queue runs post-merge checks itself when no work wants a slot
    inside: system
    parts:
      - {name: Queue, mark: changed, says: "Starts a check after normal work", file: queue.py}
      - {name: Post-merge checks, mark: new, says: "Off unless a project turns it on", file: postcheck.py}
      - {name: Agent runs, says: "Carries out one check, edits no code"}
      - {name: Your repositories, says: "Main gets the result line"}
      - {name: Dashboard, mark: changed, says: "Shows each check's state and reason"}
    links:
      - [Queue, Post-merge checks, starts]
      - [Post-merge checks, Agent runs, runs checker]
      - [Post-merge checks, Your repositories, commits result]
      - [Dashboard, Post-merge checks, reads state]
```

## Rollout / migration

Merging turns the feature on for Meta-Tools through `.nw/project.yaml`; the runner picks up the
new code by its own re-exec. Pending checks are then taken one at a time, oldest first, within
`daily_usd`. No data is migrated. To turn it off, set
`agentic.project_post_merge_checks.Meta-Tools.enabled: false` in user config.

## Split remainders

- IDEA-2079 — Post-merge checks for projects that merge by pull request — run and record checks where the queue may not commit to the base branch without a person (needs: this)

## Post-merge checks

- AC12 — passed 2026-12-29 — IDEA-2017-20261228-86c3 — `nw campaign show` of a merged campaign with a pending or recorded check lists a counted run with its outcome and cost, a `postmerge_check` line is in the runner journal, and the run's log under its `run_dir` shows at least one allowed Bash command that ran. — evidence: I checked the three parts against a real check on a merged Meta-Tools campaign, IDEA-1711-20261226-8dc3. (1) `nw campaign show IDEA-1711-20261226-8dc3` prints "check AC9: recorded — failed: …; attempts 1, cost $0.36". It also prints the note "post-merge check AC9: failed — The first `integration` run on main that includes SPEC-0703 took 613 s…". That is a counted run with an outcome and a cost. (2) The runner journal, `~/.local/share/nightwright/agentic/runner.jsonl`, line 30688, is dated 2026-12-28T13:48:13-05:00. It has kind "postmerge_check", campaign IDEA-1711-20261226-8dc3, key AC9, outcome "failed", cost_usd 0.3646, attempts 1 and run_dir `/home/bruno/.local/share/nightwright/postcheck/runs/2026-12-28-4150735-2f6e88fe`. The file holds at least 10 `postmerge_check` lines (the search output was capped at 10), for example IDEA-1797 AC11 "passed" at cost 0.143. (3) The log `2026-12-28-4150735-2f6e88fe/stream.jsonl` has 8 Bash tool_use matches. Some were denied (`permission_denied` at

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
