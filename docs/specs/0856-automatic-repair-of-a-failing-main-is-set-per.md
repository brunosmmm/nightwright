---
id: SPEC-0856
title: "Automatic repair of a failing main is set per project"
short_title: "Main repair is set per project"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2110
parent: SPEC-0844
kind: feature
milestone: "M9: agentic workflow"
tags: [dashboard, onboarding]
---

## Context

[SPEC-0847](./0847-check-every-project-s-main-once-a-day-when-it.md) checks the main of every
project. A failing main then starts the automatic repair of
[SPEC-0420](./0420-red-main-fix-forward-and-revert.md): fix campaigns, and an undo (revert) of the
breaking merge. Its switches under `agentic.red_main` (`enabled`, `fixforward_attempts`, `revert`)
are global, so a user who registers a project can find that nw changes it without being asked. The
human decided in ESC-0127 that other projects are report only.

## Goals / Non-goals

**Goals**

- Repair and undo are set per project and are off for every project until the user turns them on.
- With repair off, a failing main is still recorded and reported, and merges are still held.
- The dashboard and the escalation say that nobody is working on it because repair is off.
- With repair off, the user can ask for one repair attempt.

**Non-goals**

- Changing when main is checked, what opens or closes a red episode, or the merge hold.
- Making `fixforward_attempts`, `hold_merges` or `escalate_after_s` per project.
- Changing `agentic.red_main.enabled: false`, which still turns all red-main handling off.
- A dashboard control for the setting.
- How the main status names each project (IDEA-2062, SPEC-0846).

## Decision

Two new switches per project in `config.yaml`, both false unless set:

```yaml
agentic:
  red_main:
    projects:
      Meta-Tools: {repair: true, revert: true}
```

`repair` lets the queue open fix campaigns for that project. `revert` also lets it undo the breaking
merge after the fix attempts fail; it does nothing without `repair`. With `repair` off the queue
opens no fix or revert campaign and does not search for the breaking merge. It records the episode,
holds the merges, and escalates once, saying that repair is off and offering one repair attempt.

```nw-picture
part: Merging
picture: none
```

## Design

### The setting

- `redmain.settings(cfg)` returns `projects` from `agentic.red_main.projects`. A value that is not a
  mapping, an entry that is not a mapping and a switch that is not a boolean count as off.
- A new `redmain.repair_for(cfg, project)` returns `(repair, undo)`. `repair` is the project's
  `repair`. `undo` is `repair` and the project's `revert`, unless the global
  `agentic.red_main.revert` is `false`. A stored global `false` stays a veto; a global `true`, or
  none, turns nothing on.
- The key of an entry is the registered project name, matched exactly.
- `fixforward_attempts` stays global and applies to projects with repair on.

### The decision (`redmain.step`)

The check for a fix in flight stays as it is. With repair on, the checks for a pending fix and
`awaiting_refresh` do too. With repair off:

- A pending fix that can still be marked failed (merged with a `merged_sha`, or parked with an
  automatic resume) returns `none` and files no escalation, whatever the episode's age. The
  escalation follows once the fix is failed.
- A handed-off pull request fix (merged without a `merged_sha`) escalates after `escalate_after_s`
  as today, with the pull request text below.
- `awaiting_refresh` stays as it is.

Then, with repair off:

- `repair_once` set in `red.json`: `open_fixforward`, reason `one-time repair`, whatever the
  attempt count is. The usage-exhausted wait still applies.
- Else, with no escalation on the episode: `escalate`, without trying anything first.
- Else: `none`.

This holds for sentinel and cadence episodes. Every escalation filed while repair is off uses the
repair-off text below, including the one `step` files after `escalate_after_s` for an unconfirmed
red.

With repair on the flow is as today, with `undo` in place of the global `revert` for localizing and
reverting.

A fix or revert campaign that already exists when repair is turned off runs to its end. No new one
is opened.

### The escalation

`redmain.escalation_plan` with repair off:

- Question: `Red base on <project> (episode N, since T): automatic repair is off for this project,
  so nobody is working on it. Non-fix merges are held until it is green.` After a failed one-time
  repair it also names that campaign and says the attempt failed. It never says that automatic
  fixing is exhausted.
- Facts: the failing tests, the fix campaigns so far, and the setting that turns repair on
  (`agentic.red_main.projects.<project>.repair`).
- Options: (1) repair it once: `nw queue sentinel resume-fix --project <project> --yes`;
  (2) I will fix or revert it by hand (`nw queue merge <name> --fixes-red`), naming the newest
  suspect merge; (3) accept red for now: `nw queue sentinel clear --project <project>`.
- For a handed-off pull request fix, the question says that automatic repair is off and that the
  fix's pull request awaits a merge, in place of `so nobody is working on it`. Option 1 is left out.
- Topic `scope` and no recommendation, so only the human answers it and it never times out into a
  repair. With repair on, the record stays as today (recommendation 1, `recovery`).

`red.json` gains `escalation_repair_off`, true for such an escalation and absent or false for any
other. An escalation filed under the other setting does not stay:

- With repair off, an open episode whose `escalation` is set without `escalation_repair_off` (filed
  while repair was on, or before this change) has that record withdrawn by the next tick if it is
  still open, and `escalation` cleared, so `step` files the repair-off one.
- With repair on, an open episode whose escalation has `escalation_repair_off` has it withdrawn in
  the same way, and both fields cleared, so the normal flow can escalate again later.

A new `redmain.sync_escalation` does this. `queue._red_main_step` calls it for each open episode
before `step`, whether or not a fix is in flight.

### One-time repair

`nw queue sentinel resume-fix` keeps its name, dry run and `--yes`. With repair off,
`redmain.resume_fix` sets `repair_once` instead of adding to `resume_credit`, withdraws the
episode's escalation if it is still open, and clears `escalation`, so a failed attempt is reported
again. `redmain.open_fixforward` clears `repair_once`. An undo is never part of a one-time repair.
The command's output and help say which of the two it did. `repair_once` and
`escalation_repair_off` do not carry over to another episode.

### What is shown

- A new `redmain.nobody_working(...)` is true for an open episode when repair is off, `repair_once`
  is not set, no fix is in flight (`fix_in_flight`, which counts a `--fixes-red` merge) and no
  merged fix awaits its check.
- `hold_info` carries it, and `hold_cause` then ends with `nobody is working on it` in place of
  `no fix in flight` or of the promise that a fix opens after the re-run. The hold reason on the
  command line and the dashboard follows from this.
- `dashboard/snapshot.py` `_main_red` adds `nobody` to each row.
- `dashboard/static/home.js`: in the Main panel, a row with `nobody` says `Nobody is working on it`
  where it now says `Not running yet`. The main status in the top strip adds
  `nobody is working on it` when every open episode has `nobody`. Both are text in existing areas.
  If the main status names each project when this is built, the text goes on that project's entry.
- `nw queue sentinel status` adds `repair` and `revert` (the effective values) to its JSON and
  prints them.

### Documentation

`docs/product/loop/operate-reference.md` (*When the base turns red*) describes the two switches,
the default and the one-time repair. Shipped skill text that says a red main is repaired
automatically says that this needs the project's `repair` switch.

With repair off for a project, the conductor neither fixes its red main through a sub-agent nor runs
`resume-fix` unless the human answered so. This includes a recommendation that timed out before the
record was withdrawn. `skills/nw-conduct/SKILL.md` (the `red_main` rows, `escalation.red_main`, the
`--fixes-red` sentence and the late-order rows) and the `red_main` and `merge_held` actions in
`agentic/order_late.py` say this. A late order for such a red is recorded with `nw order act` as
waiting for the human, without `--queue-owns`. A human's or steward's own `--fixes-red` request is
unchanged.

## Alternatives considered

- **The switch in the project's `.nw/project.yaml`** — a cloned repository could then turn repair on
  for a new user, and campaigns can edit that file.
- **A global default with per-project overrides** — one line would turn repair on for every project,
  including ones registered later.
- **Turning `enabled` into the per-project switch** — it also turns off the episode and the merge
  hold, which stay.
- **A new command for the one-time repair** — `resume-fix` already means one more attempt.

## Acceptance criteria

- [x] With no `agentic.red_main.projects` entry, a red run opens an episode and holds non-fix merges,
      and no fix campaign, revert campaign or culprit search starts, for sentinel and cadence reds.
- [x] With `repair: true` for one project, that project gets fix campaigns and another red project
      gets none.
- [x] Undo runs only with `repair: true` and `revert: true` for the project, and never with a global
      `revert: false`.
- [x] A value of the wrong type turns nothing on.
- [x] With repair off, at most one escalation is open per episode, and a new one follows only a
      failed one-time repair or a change of the setting. It says repair is off and nobody is working
      on it, does not say fixing is exhausted, offers the one-time repair, and is human-only, so it
      is never auto-applied.
- [x] With repair off, a merged fix that awaits its run files no escalation, however old the episode
      is; a later red run of it files the failure escalation. A handed-off pull request fix
      escalates after `escalate_after_s`, saying the pull request awaits a merge and not that nobody
      is working on it.
- [x] `resume-fix --yes` with repair off opens exactly one fix campaign; if it fails, no second one
      opens and a new escalation says so. No undo follows.
- [x] Turning repair on or off during an open episode withdraws the escalation filed under the other
      setting, one filed before this change included. No escalation with a recommendation stays open
      for a project with repair off, and with repair on the normal flow starts.
- [x] With repair off and nothing working on it, the merge hold reason, the dashboard's main status
      and its Main panel say `nobody is working on it`; with a fix in flight they do not.
- [x] On a 390 px wide dashboard the added text causes no sideways scrolling.
- [x] `agentic.red_main.enabled: false` behaves as before.
- [x] The documentation states the default and how to turn repair on, and the shipped conductor
      instructions say not to repair a project with repair off.

## Test plan

- **Automated tests:** new `tests/test_red_main_repair_setting.py` with the module-level marker
  `pytestmark = pytest.mark.fast`, on temporary repositories and an isolated data directory:
  - `repair_for` with no entry, each switch, wrong types and the global veto;
  - `step` and the tick for two red projects, one with repair on, for a sentinel and a cadence red;
  - the repair-off escalation: text, options, human-only, at most one open per episode, also for an
    unconfirmed red and a handed-off pull request fix;
  - the one-time repair: dry run, one campaign, its failure, the new escalation, no undo;
  - a one-time fix that merges on an episode older than `escalate_after_s` files nothing until its
    run is red, then files the failure escalation;
  - repair turned on and off during an episode, including an open record with a recommendation and
    no `escalation_repair_off`;
  - `hold_cause` and the `_main_red` rows, with and without a fix or a `--fixes-red` merge;
  - `enabled: false`.
- **Conductor instructions:** `tests/test_order_late.py` asserts that the `red_main` and
  `merge_held` actions name the repair-off rule, and `tests/test_skills.py` that the conductor skill
  does.
- **Dashboard:** `tests/test_dashboard_layout.py` gains a case at 390 and 1280 px with a repair-off
  red: the strip and the Main panel show the text and nothing scrolls sideways.
  `tests/test_dashboard_home_data.py` covers the row field if it asserts the `main` rows.
- **Changed tests:** tests that expect automatic repair turn it on in their config. These include
  `tests/test_redmain.py`, `tests/test_redmain_e2e.py`, `tests/test_agentic_cadence_run.py`,
  `tests/test_agentic_reexec.py`, `tests/test_campaign_limit_integration.py`,
  `tests/test_daily_main_check.py`, `tests/test_order_actions.py`,
  `tests/test_order_provenance.py`, `tests/test_thrash_brakes.py` and `tests/test_skills.py`.
  These files, the new one, `tests/test_order_late.py` and the two dashboard files pass.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none before merge.
- **Regression guard:** the project's gates pass.

### Test record (2026-12-28)

- AC1: `tests/test_red_main_repair_setting.py::test_without_an_entry_a_red_holds_merges_and_starts_nothing`
- AC2: `tests/test_red_main_repair_setting.py::test_only_the_project_with_repair_on_gets_fix_campaigns`
- AC3: `tests/test_red_main_repair_setting.py::test_undo_needs_repair_revert_and_no_global_veto`, `tests/test_red_main_repair_setting.py::test_repair_for`
- AC4: `tests/test_red_main_repair_setting.py::test_repair_for`
- AC5: `tests/test_red_main_repair_setting.py::test_the_repair_off_escalation_is_human_only_and_filed_once`,
  `tests/test_red_main_repair_setting.py::test_an_unconfirmed_red_escalates_late_with_the_repair_off_text`,
  `tests/test_red_main_repair_setting.py::test_resume_fix_on_an_unconfirmed_red_does_not_refile_and_reports_the_failure`
- AC6: `tests/test_red_main_repair_setting.py::test_a_fix_that_can_still_fail_files_nothing_however_old`,
  `tests/test_red_main_repair_setting.py::test_a_merged_one_time_fix_files_nothing_until_its_run_is_red`,
  `tests/test_red_main_repair_setting.py::test_a_handed_off_fix_escalates_late_saying_the_pull_request_awaits_a_merge`,
  `tests/test_red_main_repair_setting.py::test_a_request_overtaken_by_a_pull_request_still_escalates_the_hand_off`
- AC7: `tests/test_red_main_repair_setting.py::test_one_time_repair_opens_one_campaign_and_reports_its_failure`,
  `tests/test_red_main_repair_setting.py::test_resume_fix_on_an_unconfirmed_red_does_not_refile_and_reports_the_failure`,
  `tests/test_red_main_repair_setting.py::test_an_escalation_filed_while_resume_fix_ran_does_not_hide_the_failure`,
  `tests/test_red_main_repair_setting.py::test_asking_twice_before_the_tick_is_one_repair`,
  `tests/test_red_main_repair_setting.py::test_asking_again_while_the_one_time_fix_runs_is_one_more_request`,
  `tests/test_red_main_repair_setting.py::test_resume_fix_refuses_while_a_pull_request_awaits_a_merge`
- AC8: `tests/test_red_main_repair_setting.py::test_turning_repair_off_and_on_replaces_the_escalation`,
  `tests/test_red_main_repair_setting.py::test_turning_repair_off_withdraws_while_a_fix_is_in_flight`
- AC9: `tests/test_red_main_repair_setting.py::test_nobody_is_working_on_it_until_something_is`, `tests/test_red_main_repair_setting.py::test_a_fix_in_flight_is_somebody`,
  `tests/test_dashboard_layout.py::test_a_red_main_nobody_works_on_says_so_and_fits`,
  `tests/test_dashboard_home_data.py::test_red_entries_carry_recheck`
- AC10: `tests/test_dashboard_layout.py::test_a_red_main_nobody_works_on_says_so_and_fits` (390 px)
- AC11: `tests/test_red_main_repair_setting.py::test_red_main_off_behaves_as_before`
- AC12: `tests/test_skills.py::test_operator_docs_state_the_repair_default_and_switch_spec_0856`,
  `tests/test_skills.py::test_conduct_skill_says_not_to_repair_with_repair_off_spec_0856`,
  `tests/test_order_late.py::test_red_base_actions_name_the_repair_off_rule_spec_0856`

Ran and passed: the new file; `test_redmain`, `test_redmain_e2e`, `test_agentic_cadence_run`,
`test_agentic_reexec`, `test_campaign_limit_integration`, `test_daily_main_check`,
`test_order_actions`, `test_order_provenance`, `test_order_late`, `test_thrash_brakes`,
`test_skills`, `test_dashboard_home_data`; `test_dashboard_layout.py` on a worker
(GATEJOB-5421); `tools/test_tiers.py --check`; `tools/spec_lint.py`. The affected tests were left
to gating.

After the first gate: `tests/test_work_names_messages.py::test_red_base_escalation_facts` expects
the repair-on facts, so it now turns repair on; its assertions are unchanged. The gate had stopped at
that failure, so these then ran without `-x` and passed on a worker: every test file that mentions
red-main handling, with `test_agentic_dogfood_config` and `test_agentic_project` (GATEJOB-5424),
and the dashboard, docs, queue CLI and conductor files near the change (GATEJOB-5430).

After the review: the new and extended tests passed with `test_redmain`, `test_thrash_brakes`,
`test_work_names_messages`, `test_order_late` and `test_skills`, and every test file that mentions
red-main handling passed again on a worker.

After the second review: `test_a_handed_off_fix_is_not_escalated_over_a_pending_request`, added in
this campaign, asserted that such a hand-off is never reported, against AC6. The test named for it
under AC6 replaces it.

### As shipped

Built to Design, with these additions:

- With repair on, a tick also drops a one-time request that no campaign has used, so turning repair
  off again cannot open a repair nobody has just asked for.
- If withdrawing an escalation fails to write, it stays on the episode and the next tick retries.
- A handed-off pull request fix counts as awaiting a merge: its project is not shown as
  `nobody is working on it`.
- While an unconfirmed red waits for its run, the hold reason ends
  `re-runs at the tip; nobody is working on it`.
- The conductor's `repeat_test` row also excludes a red main with repair off.
- `nw queue sentinel status` prints `repair` and `revert` with no episode too.
- While a one-time repair is asked for, no escalation is filed for the age of the episode. When its
  campaign starts, any escalation still on the episode is withdrawn, so that a failure is reported.
  A fix's pull request that awaits a merge is escalated all the same: the request cannot start then.
- With repair off, `resume-fix` refuses and changes nothing while a fix's pull request awaits a
  merge (no repair could start), or when the open escalation cannot be withdrawn.
- When the repair cannot start on the next tick, `resume-fix` says that it has to wait, and why.
- Each `resume-fix` asks for one attempt. Asking again while a one-time fix runs asks for one more.
- SPEC-0846 names each project in the main status, so the text is on the project's entry: the top
  strip adds it when the project it names has `nobody`, and that project's row in the Main panel
  says `Nobody is working on it` in place of `no fix yet`, before any escalation it waits on. The
  rows of `main.projects` carry `nobody` too.

## Rollout / migration

No data moves. A `red.json` without the new fields reads as unset. From the merge on, no project is
repaired automatically until its switches are set, nw's own included; fix campaigns already open run
to their end.

After the merge, steward:Meta-Tools removes the global off switch from the human's `config.yaml` and
sets `repair: true` and `revert: true` for Meta-Tools only. No campaign agent edits that file, and
this spec's completion does not wait for it.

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
