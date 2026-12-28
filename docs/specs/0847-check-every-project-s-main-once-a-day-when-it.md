---
id: SPEC-0847
title: "Check every project's main once a day when it changed"
short_title: "Daily check of every main"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2063
parent: SPEC-0844
kind: feature
milestone: "M9: agentic workflow"
---

## Context

The sentinel ([SPEC-0359](./0359-close-tier-reuse-of-a-green-loop-gate-with-a-full.md)) runs a
project's close gates on its base branch, and
[SPEC-0379](./0379-time-based-sentinel-on-worker-slots.md) added a clock. Neither reaches every
project:

- The runner only considers projects with a `gate_reuse.json` (`sentinel.projects`) or with
  `cadence:` in `.nw/project.yaml`. A project that never merged through nw, or merges by pull
  request, is never checked.
- A project with no close gate passes: `sentinel._outcome` sets `ok` to true when there are no
  results, and a run whose gates are all optional passes too.
- The check reads the local base branch. A project that merges by pull request changes on the
  remote, so the local branch can stay old.
- A red or failed run at an unmoved base is repeated every hour (`sentinel.RETRY_S`).
- Finding the breaking merge (`redmain.localize`) runs `uv run pytest` on the failing test ids. In
  a project without pytest there are no ids, and it gives up when two or more merges are suspects.

## Goals / Non-goals

**Goals**

- Every registered project with close gates has its changed main checked within a day.
- A project with no tests never passes.
- The check of a project that merges by pull request is about the remote's main.
- A main that stays red is run twice, then left until it changes. One more run is made only to
  confirm a red episode that is awaiting refresh.
- The breaking merge is found in a project that does not use pytest.

**Non-goals**

- How main state is shown on the dashboard and the command line, including the words "not set up"
  there: IDEA-2062 (SPEC-0846).
- Guessing whether a gate command really runs tests. "Tests" means a required close gate.
- Updating the local base branch or the human's checkout. A fetch updates remote-tracking refs
  only.
- Changing how red-main fix campaigns are branched, or what a red episode holds.
- Changing the reuse triggers (`after_reuses`, `max_age_s`) or the cadence triggers.

## Decision

The sentinel becomes the daily check of every registered project that has a required close gate and
no `cadence:`. It runs when main has moved since the last result and that result is at least 24
hours old. A merge whose full close gates passed on the commit counts as a result.

A project without a required close gate is not set up: nothing runs and nothing is recorded as
passing. For projects that merge by pull request the check fetches first and tests the remote
branch. A red commit is run once more and then waits for main to move, apart from one run that
confirms a red episode. The search for the breaking
merge re-runs the failed gates unless they report pytest results.

```nw-picture
part: Tests
pictures:
  - type: stored data
    title: A merge whose gates all ran and passed now counts as a check of main
    records:
      - {name: Queue item, where: campaign folder}
      - {name: Main check, where: project folder, fields: [commit that passed, when], mark: new}
    links:
      - [Queue item, Main check, may leave]
```

## Design

### Which projects are candidates

`sentinel.candidates(cfg)` returns the union of `sentinel.projects(cfg)` and the registered
projects whose `.nw/project.yaml` loads. Projects whose last result is oldest come first, never
checked before all. `queue._sentinel_step` walks it instead of `SN.projects`. `_awaited_start`
keeps its own rules. A project whose repository or config cannot be read is skipped, with the
existing once-per-reason journal line, and does not stop the others.

`sentinel.enabled: false` in the project turns every automatic sentinel run of it off, as today.

### Set up

`sentinel.set_up(project_cfg)` is true when `gates_for(project_cfg, "close")` holds at least one
gate with `required` not false.

- The runner starts no sentinel run for a project that is not set up, whether the reason is the
  clock, reuses or a red episode.
- `sentinel.run` on such a project returns `ok: None` and `not_set_up: True`. It does not call
  `settle` and writes no `.last.json`. With `confirm_episode`, the cadence job of an open cadence
  episode still runs.
- `nw queue sentinel run` prints `sentinel NAME: not set up (no required close gate)` and exits 1.
  Its JSON carries `ok: null` and `not_set_up: true`. When a cadence episode job ran, its result
  is printed too, as today.
- The `results`-empty pass in `_outcome` is removed.

### Once a day

The **last result** of a project is the newest of these, each a commit and a time:

- the sentinel's record: `result` in `.last.json` (see *One retry of a red commit*), or, in an
  old file without it, the top-level fields when `ok` is true or false;
- `last_green_sha` / `last_green_at` in `gate_reuse.json`;
- the merge record (below).

A run that did not finish (`ok` None) or was interrupted is no result.

For a project that is set up, has no `cadence:` and has the clock on, the daily check is due when
the tip of the checked ref is the commit of none of the three records, and there is no last result
or it is at least `interval_hours` old. `sentinel.time_due` implements this.

`agentic.sentinel.interval_hours` keeps its name and meaning. Its default changes from 6 to 24. A
stored value is not changed, and 0, `false` or null still turns the clock off. Documentation that
states the old default is updated.

The reuse triggers, `redmain` due reasons and the `base_moved` rule for held merges stay as they
are and need no day to pass. The runner still starts one sentinel or cadence run at a time, and
only when no campaign waits for a gate slot (unless a red episode waits on it).

### A merge counts

The merge record is the one SPEC-0846 defines:
`<agentic>/projects/<project>/main_check.json`, `{"sha": <merged commit>, "at": <iso>}`. `close.py`
writes it atomically when the gate run was not interrupted, `gate_run.head == merged`, and every
close-tier gate has a result that ran and passed in this run (none reused, skipped or missing),
with at least one of them required. A write error is a minor finding, never a park.

If the writer already exists when this spec is built, it is reused and gains only the "at least
one required gate" condition. If it does not, this spec adds it in that shape, and SPEC-0846 reuses
it.

### Projects that merge by pull request

`sentinel.check_ref(project_cfg)` returns `<merge.remote>/<base>` when `merge.policy` is `pr` or
`draft-pr`, else the local base. The sentinel's due check, backoff and run, and the cadence jobs'
due check and run, resolve their commit through it. The name passed to gates as `NW_BASE` stays the
base branch name. Wherever red-main resolves the base tip, for sentinel and cadence runs, it
resolves `check_ref`, never the local branch of a `pr` or `draft-pr` project:

- `redmain.on_red` receives `check_ref` as `base` from `sentinel._outcome` (through `settle`) and
  from `cadence._finished`;
- `_promote` through `on_green` takes its tip from the green run, which tested `check_ref`;
- the `base_sha` that `queue` gives to `redmain.base_moved` is resolved from `check_ref`.

Any code that reads "the commit the sentinel tests" (such as `main_state`, when present) calls
`check_ref`.

Fetching is `git fetch <remote> <base>` with a 60 s timeout:

- The runner fetches on a background thread, one project at a time, so a slow remote does not stop
  the tick. It takes no gate slot and no run lock.
- It fetches when a check could become due: the daily check when the last result is at least
  `interval_hours` old (at any age with no result); a cadence or retry run when its time has come;
  and at any age while a red episode waits on the project's sentinel or cadence job, or `redmain`
  or reuse state marks a sentinel run due. At most one fetch per project per hour.
- The due check uses the remote ref only after a fetch of that project succeeded within the last
  hour. Until then nothing is due for it.
- A failed fetch is journalled `sentinel_failed` once per reason. The old local branch is never
  checked in its place.
- `nw queue sentinel run` and a manual cadence run fetch first in the foreground, and fail with
  git's error when the fetch fails.

### One retry of a red commit

`.last.json` gains `red_tries` (the number of finished red runs at one commit), `red_sha` (that
commit) and `result` (`{sha, at, ok}` of the last finished run). A finished red run at `red_sha`
adds 1; a finished red run at another commit sets `red_sha` to it and the count to 1; a green run
sets 0. A run that did not finish changes none of the three. The limit applies only when the
checked tip is `red_sha`.

`sentinel.backoff` when the checked tip is `red_sha`:

- `red_tries` 1: a red run is retried after `RETRY_S`;
- `red_tries` 2 or more: no automatic run until the commit changes. The reason reads
  `red twice at <sha>; waiting for the base to move`. This holds for awaited runs too.

The retry is its own due reason in `_sentinel_due`, separate from the daily check: the tip is
`red_sha` and `red_tries` is 1. It applies to every set-up, enabled project without `cadence:`,
whether or not a reuse or a red episode asks for a run, and whether or not the clock is on. A
manual `nw queue sentinel run` ignores the backoff, so an environment fault that was repaired can
be re-checked without a new commit.

The limit does not block the run that confirms an episode. While the open episode of that source
is `awaiting_refresh` and no run of that source has finished (red or green) at the checked tip
since the episode opened, one awaited run is allowed, whatever `red_tries` says. It is a due reason
of its own, for the sentinel and for a cadence job.

A run that did not finish (infrastructure or setup error) is not a failing main and keeps today's
retry (`RETRY_S`, or `AWAITED_RETRY_S` when awaited), except at a `red_sha` already run twice.

Cadence rows follow the same rules: `red_tries` and `red_sha` in the row, maintained by
`cadence._consume`; `cadence.due` and `_due_awaited` start no retry when the tip is `red_sha` and
`red_tries` is 2 or more, apart from the confirming run. `forced` still wins.

### Finding the breaking merge without pytest

`redmain.on_red` also takes `gates`, the names of the required gates (or the cadence job) that
failed, and stores them in `red.json` (`gates`, and `pending_gates` / `deferred_reds` beside the
matching failing lists, so a promoted episode keeps them).

`redmain.localize` picks its probe:

- **pytest probe**, as today, when there are failing test ids and every gate in `gates` declares
  `results.format: pytest`. An episode written before this spec (no `gates`) with test ids also
  uses it.
- **gate probe** otherwise: at each probed commit, prepare the worktree and run the gates named in
  `gates` with `run_gate_with_retries`, placed like a sentinel run (a worker when one is
  placeable). The commit passes when every one passes; a non-zero exit or a timeout fails it.

`bisect` is unchanged, including its check that the culprit's base passes. With no test ids and no
known gate name, the result is `no failing gate to probe`. A gate that no longer exists in the
config, or a probe that cannot run, gives `probe failed: …` and names no culprit.

### Map changes

- `_records.yaml`, only if `Main check` is not yet in it: new record `Main check` (where:
  `project folder`; fields: `commit that passed`, `when`) and the link
  `[Queue item, Main check, may leave]`.

## Alternatives considered

- **A separate daily scheduler** — the sentinel already has the lock, placement, settling and red
  handling; a second path would need all of them again.
- **A check every 24 hours whether or not main moved** — spends worker time on an unchanged commit.
- **Pulling the local base branch** — changes the human's checkout.
- **Applying the retry limit to unfinished runs too** — a short worker outage would leave a project
  unchecked until its next commit.
- **A configured probe command per project for bisecting** — the gates that failed are already
  configured and are the thing to reproduce.

## Acceptance criteria

- [x] A registered project with a required close gate, no `cadence:` and no `gate_reuse.json` gets
      a sentinel run from the runner, and its last result is recorded.
- [x] No daily run starts while the tip equals the last result's commit, or while the last result is
      younger than 24 hours; both conditions met, one run starts.
- [x] With `interval_hours` unset the interval is 24; a stored value is used as is; 0, `false` and
      null start no daily run.
- [x] A close whose gates all ran and passed on the merged commit writes the merge record, and no
      daily run starts for that commit. A close with a reused or skipped gate writes none.
- [x] A project with `cadence:` gets no daily run, and `sentinel.enabled: false` gets no automatic
      run.
- [x] A project with no required close gate gets no run; a manual run reports `not set up`, exits 1
      and records no green result.
- [x] For `pr` and `draft-pr` policies the tested commit is the remote branch's after a fetch; a
      failed fetch records nothing and the local branch is unchanged throughout.
- [x] A `pr` project with an open red episode and a last result younger than 24 hours sees a commit
      pushed to the remote within an hour and runs it.
- [x] In a `pr` project whose local branch differs from the remote, a red episode compares against
      the remote branch: a red run at the remote tip opens an episode that is not awaiting refresh.
- [x] The runner retries a red commit once after `RETRY_S`, with no reuse or red episode asking
      for it, and then starts no further run of it, awaited or not; cadence jobs follow the same
      limit. A new commit or a manual run runs again. Unfinished runs keep today's retry.
- [x] An episode awaiting refresh at a commit already run red twice gets one confirming run, for
      the sentinel and for a cadence job.
- [x] A run that did not finish leaves the last result, its time and the red count as they were.
- [x] With two or more suspect merges and a failing gate without pytest results, `localize` names
      the first merge at which that gate fails.
- [x] A pytest episode is still localized with the pytest probe.
- [x] One unreadable or broken project does not stop the checks of the others.

## Test plan

- **Automated tests:** new `tests/test_daily_main_check.py` with the module-level marker
  `pytestmark = pytest.mark.fast`, on temporary repositories and an isolated data directory with an
  injected `now`:
  - candidates and their order; a project with no state is run; a broken project beside it;
  - the due table (moved or not, 23 h and 24 h, default and stored interval, off, cadence,
    disabled);
  - the merge record written or not by a close, and its effect on due;
  - no close gate and only optional gates, through the runner check, `sentinel.run` and the command;
  - a `pr` project with a local bare remote that is ahead: tested commit, local branch unchanged,
    removed remote records nothing; with an open red episode and a young last result, a pushed
    commit is fetched and run an hour later; a red run with a diverged local branch opens an
    episode that is not left awaiting refresh;
  - `red_tries` across red, unfinished, new commit, green and manual runs, awaited and not, and the
    cadence row:
    - exactly two runner runs of a red commit for a project with no reuse and no episode
      (red-main off), with the clock on and off, and still two with red-main on;
    - red, red, then an unfinished run at a new commit still retries that commit, and the
      unfinished run does not reset the 24 h wait;
    - a promoted episode at a commit already run red twice gets exactly one confirming run, for
      the sentinel and for a cadence job;
  - `localize` with a shell-script gate over three merges, and the probe choice for a pytest
    episode.
- **Changed tests:** existing assertions of the 6 h default, hourly repeat of a red run or a pass
  with no close gates are updated in `tests/test_agentic_sentinel.py`,
  `tests/test_agentic_cadence.py`, `tests/test_agentic_cadence_run.py`,
  `tests/test_redmain_localize.py` and `tests/test_redmain.py`; these five files and the new one
  pass.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none before merge; the temporary repositories cover the behavior.
- **Regression guard:** the queue's gates pass after the implementer returns.

### Test record (2026-12-28)

- `uv run pytest -q -n 8` on `tests/test_daily_main_check.py`, `tests/test_agentic_sentinel.py`,
  `tests/test_agentic_cadence.py`, `tests/test_agentic_cadence_run.py`,
  `tests/test_redmain_localize.py` and `tests/test_redmain.py`: all passed.
- `python3 tools/test_tiers.py --check`, `python3 tools/system_map.py` and
  `python3 tools/spec_lint.py`: passed.
- The affected tests and the full suites were left to gating.
- Tests per criterion, in the order of the list (all in `tests/test_daily_main_check.py`):
  - AC1: `tests/test_daily_main_check.py::test_a_project_with_no_state_is_run_and_recorded`
  - AC2: `tests/test_daily_main_check.py::test_the_runner_waits_a_day_and_for_a_moved_base`, `tests/test_daily_main_check.py::test_due_by_each_record`, `tests/test_daily_main_check.py::test_due_with_an_older_record_at_the_tip_is_not_due`
  - AC3: `tests/test_daily_main_check.py::test_interval`, `tests/test_daily_main_check.py::test_interval_off_starts_no_daily_run`
  - AC4: `tests/test_daily_main_check.py::test_a_close_writes_the_merge_record_and_no_daily_run_follows`, `tests/test_daily_main_check.py::test_no_merge_record_unless_every_close_gate_passed`
  - AC5: `tests/test_daily_main_check.py::test_cadence_or_disabled_gets_no_daily_run`, `tests/test_daily_main_check.py::test_disabled_gets_no_automatic_run_of_a_red_episode`
  - AC6: `tests/test_daily_main_check.py::test_not_set_up_runs_and_records_nothing`, `tests/test_daily_main_check.py::test_not_set_up_starts_nothing_in_the_runner_even_when_due`, `tests/test_daily_main_check.py::test_not_set_up_command`, `tests/test_daily_main_check.py::test_not_set_up_still_runs_the_job_of_an_open_cadence_episode`
  - AC7: `tests/test_daily_main_check.py::test_pr_project_tests_the_remote_base`, `tests/test_daily_main_check.py::test_pr_project_failed_fetch_records_nothing`, `tests/test_daily_main_check.py::test_manual_runs_of_a_pr_project_fetch_first`
  - AC8: `tests/test_daily_main_check.py::test_pr_project_red_episode_sees_a_pushed_commit_within_an_hour`
  - AC9: `tests/test_daily_main_check.py::test_pr_project_red_with_a_diverged_local_branch_is_not_awaiting_refresh`, `tests/test_daily_main_check.py::test_pr_cadence_red_with_a_diverged_local_branch_is_not_awaiting_refresh`
  - AC10: `tests/test_daily_main_check.py::test_the_runner_runs_a_red_commit_exactly_twice`, `tests/test_daily_main_check.py::test_red_count`, `tests/test_daily_main_check.py::test_cadence_row_limit`
  - AC11: `tests/test_daily_main_check.py::test_a_promoted_sentinel_episode_gets_one_confirming_run`, `tests/test_daily_main_check.py::test_a_promoted_cadence_episode_gets_one_confirming_run`, `tests/test_daily_main_check.py::test_an_unfinished_confirming_sentinel_run_waits_before_the_next`, `tests/test_daily_main_check.py::test_an_unfinished_confirming_cadence_run_waits_before_the_next`
  - AC12: `tests/test_daily_main_check.py::test_red_count`, `tests/test_daily_main_check.py::test_an_unfinished_run_at_a_new_commit_keeps_the_retry_and_the_wait`
  - AC13: `tests/test_daily_main_check.py::test_localize_with_a_shell_gate`, `tests/test_daily_main_check.py::test_the_gate_probe_on_a_worker`, `tests/test_daily_main_check.py::test_a_red_run_records_the_failed_gates_and_localize_uses_them`, `tests/test_daily_main_check.py::test_a_red_cadence_run_records_its_job_as_the_gate`, `tests/test_daily_main_check.py::test_test_ids_with_a_gate_that_is_not_pytest_use_the_gate_probe`
  - AC14: `tests/test_daily_main_check.py::test_a_pytest_episode_keeps_the_pytest_probe`
  - AC15: `tests/test_daily_main_check.py::test_broken_projects_do_not_stop_the_others`
- Existing tests changed: the 6 h default expectations are 24 h; the sentinel fixture registers no
  extra project (the internal project is otherwise a candidate); one remote cadence fake returns a
  gate result, since a run without one is no longer green.
- After the first gate run: the shared test configs (`make_cfg` in `tests/test_agentic_e2e.py` and
  `tests/fanout_support.py`) turn the clock off, since a test repo's main is often red by
  construction. In the spec-drift test the daily check found it red and the red-main fix-forward
  campaign merged, which is what moved `main`. Four fixtures that drive the sentinel were updated:
  the source assertion follows `gate_env`, two step tests stub `candidates` (one also writes the
  reuse state its "due" stub implies), and the signal test's fake project has a required close gate
  and reuse state.
- Also passed: `tests/test_agentic_gates.py`, `test_agentic_detach.py`, `test_agentic_reexec.py`,
  `test_agentic_logs.py`, `test_agentic_config_reload.py`, `test_agentic_spec_drift.py`,
  `test_agentic_e2e.py`, `test_agentic_remainders.py`, `test_redmain_e2e.py`,
  `test_gate_update_wait.py`, `test_remote_standalone_adopt.py`, `test_remote_gates_detached.py`,
  `test_worker_job_retry.py` and `test_remote_persona_limits.py`.
- Journal records: `test_every_sentinel_and_red_main_writer_matches_the_record_schema` and
  `test_a_red_daily_check_journals_valid_records`.
- After the second gate run: two tests pin this repository's own record list, so they now include
  `Main check` (`test_system_map.py::test_the_repositorys_own_list_of_records`; the box count in
  `test_dashboard_layout.py` follows the list). Both files passed whole on a worker box, geometry
  checks included, with the record placed automatically.
- After review: added the tests named above, plus `test_gate_names_survive_a_deferred_red` and a
  once-per-reason journal check in `test_broken_projects_do_not_stop_the_others`. No production
  code changed. `tests/test_daily_main_check.py` passed (74 tests), and removing each guarded
  behavior in turn made its test fail.

### As shipped

- Candidates are ordered by the newer of the last attempt and the last result, oldest first, so a
  project whose runs never finish does not always sort first. A registered project is a candidate
  when its `.nw/project.yaml` exists; one that does not load is journalled.
- `time_due` reads the three records without rebuilding or writing `gate_reuse.json` (an unreadable
  one is no record), and no longer takes `root`. Looking at a candidate creates no state file.
- A run with no gate result is `ok: null` ("no result"), neither green nor red.
- `sentinel.enabled: false` also stops the run for a moved base of a held merge.
- Fetch times are kept in `<agentic>/sentinel/<project>.fetch.json`, so they survive a runner
  restart. The manual cadence run that fetches is `nw gate cadence run`.
- The gate probe runs with the sentinel's environment; for a cadence episode the recorded name is
  that job's command; a later red of the same source adds its gate names.
- Gates of a `pr` or `draft-pr` project may see a local `NW_BASE` older than the tested commit.
- The runner record schema now lists the sentinel, cadence and red-main journal kinds. They were
  written before but not listed, and the daily check makes them routine.
- A project newly covered by the check whose main is red gets a red episode like any other, so the
  queue opens a fix-forward campaign for it.

## Rollout / migration

No data moves. `.last.json` files and cadence rows without `red_tries` read as 0, a `.last.json`
without `result` is read by its top-level fields, and `red.json` without `gates` keeps the pytest
probe. The first ticks after the runner reloads may find several
projects due; they run one at a time, behind waiting campaigns.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
