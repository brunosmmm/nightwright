---
id: SPEC-0869
title: "The first dashboard says not started yet and shows the next step"
short_title: "First dashboard next step"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2068
parent: SPEC-0844
kind: feature
depends_on: [SPEC-0861]
milestone: "M9: agentic workflow"
tags: [dashboard, onboarding, cli]
---

## Context

A new user who has queued nothing opens the dashboard and sees a red "The runner is stopped" alarm.
`troubleModel` (`src/nightwright/agentic/dashboard/static/home.js`) calls the runner dead whenever no
lease is held, so "never started" and "stopped" look the same. The command it offers is the constant
`RESTART = "systemctl --user restart nw-runner"`, also when that unit was never installed. The
get-started guide uses `nw queue run --detach`.

Empty pages give no next step: "Nothing is queued.", "No ideas here.", "No unfinished work.".

After `nw spec export`, the idea moves to `EXPORTED`, which is a done state. `nw next` shows only
open ideas (`collect_next_tasks`, `report.py`), so the idea disappears from it, while the idea page
still shows a "Suggested next step" of `implement in <target>` (`next_step_for_idea`,
`workflow.py`). The two disagree, and neither says to review, commit and queue.

## Goals / Non-goals

**Goals**
- A runner that never ran reads as "not started yet", with no alarm.
- Every start or restart command shown works on this install.
- Empty home, ideas and roadmap pages and `nw next` show the next command.
- After export, `nw spec export`, `nw next` and the idea page give the same next step.

**Non-goals**
- A new layout: only text and lines inside existing areas change.
- Plain words and neutral defaults elsewhere (IDEA-2069).
- The terminal app's empty screens.
- Installing or starting the runner from the page.

## Decision

The server decides two things, and the pages and the command line only show them: whether the runner
ever ran (with the command that starts or restarts it on this install), and which first step a new
user is at. A runner that never ran is neutral, not dead. After export the next step is
"review, commit and push, then `nw queue add <SPEC>`" everywhere. This replaces `implement in
<target>` for an exported, accepted spec, also for a user who implements it by hand.

## Design

### Runner state

In the snapshot's runner section (`agentic/dashboard/snapshot.py`, `health.runner`):

- `ran`: true when a lease file exists, or `runner.jsonl` has a record of kind `start`. The lease
  is removed on a clean stop, so it is not enough alone. Stop reading at the first match. No new
  marker file, and existing installs need no migration.
- `command`: one string.

| State | `command` |
|---|---|
| no held lease (never ran, or stopped) | `nw queue run --detach` (goes through systemd when the unit is installed) |
| lease held but stale, unit installed (`runner_unit.installed()`) | `systemctl --user restart nw-runner` |
| lease held but stale, no unit | `nw queue restart --yes` |

`troubleModel` gets `notStarted`: the runner section is readable, no lease is held and `ran` is
false. Then `dead` is false, the message is "runner not started yet", and with nothing else wrong
the dot is the grey one. Other problems (a red main, parks) keep their own color and text. A missing
`ran` or a section in error counts as before.

When `notStarted`:

- No red alarm and no "runner stopped" fact; the header says "runner not started yet" and still
  opens the runner panel. This holds in the shared header of the other pages too (the
  `runner down` check in `app.js`).
- The runner panel reads "Not started yet" and "The queue starts nothing until the runner runs.",
  then "Start it", the command and the existing copy button.
- The "Nothing is running" panel says "The runner has not started yet." and shows the command. The
  text "The next item starts within 20 seconds." and "A slot is free. It starts on the next pass."
  are not shown.
- A queued row that would read "starts next" reads "runner not started", and its detail line reads
  "The runner has not started yet." (`queueWaits` in `home.js` takes `notStarted` besides `dead`).

The constant `RESTART` goes away: the panel and the copy button use `command`.

### First step

A new function `first_step(cfg)` (in `workflow.py`) returns `None` or
`{"stage", "text", "commands"}`. "Shown project" means a registered project that the pages show
under SPEC-0861. The first matching row wins:

| Condition | `stage` | `commands` |
|---|---|---|
| no shown project | `project` | `nw projects add NAME --repo PATH --yes`, `nw projects init NAME --yes` |
| no campaign of a shown project has ever existed, and no open idea belongs to a shown project | `idea` | `nw idea capture "TITLE" --project <first shown project>` |
| no campaign of a shown project has ever existed | `queue` | for the first open idea of a shown project, in `nw next` order (see below) |
| otherwise | `None` | |

"Open idea" means a row of `collect_next_tasks` without filters, so an exported idea whose spec is
accepted or in-progress counts (see *After export*). Stage `queue` shows `nw queue add <ID>` (a dry
run, `--yes` queues) only for an idea with no `:SPEC:`. For an idea with a spec it shows that idea's
own next step (`next_step_for_idea`), for example `nw spec export <SPEC>` or the after-export step.

`text` is one short line ("Register a project", "Capture an idea", "Queue it").

The snapshot carries `first_step`. Surfaces add `text` and `commands` only where they are already
empty:

- home: under "Nothing is queued.";
- ideas page: under the empty-list line;
- roadmap: under "Nothing running or queued." / "No unfinished work.", or under the heading of the
  box that lists projects with nothing running;
- `nw next`: one `Next step:` line after the table (also when it has no rows), only without filters.
  `--json` is unchanged.

With `None`, or a section in error, each surface reads as today. Commands are in `<code>` and wrap
on a narrow screen. A panel with a fixed height that would cut the lines off grows to fit them.

### After export

`next_step_for_idea`, for an outbound spec that is exported:

| Spec status and queue | Hint |
|---|---|
| `accepted`, no campaign for this idea or spec (abandoned ones do not count) | `review, commit and push, then nw queue add <SPEC>` |
| `accepted` or `in-progress`, a live campaign | `nw queue watch` |
| `accepted`, a campaign that finished | `nw spec pull-status <SPEC>` |
| `in-progress`, no campaign | unchanged (`nw spec pull-status/pull-clock <SPEC>`) |
| `done` | unchanged (empty) |

- `collect_next_tasks` also returns, without `--all` and without `--state`, `EXPORTED` ideas whose
  outbound spec is `accepted` or `in-progress`. Its other filters apply to them too. Older exported
  ideas in that state reappear in `nw next` until their status is pulled; that is intended.
- `nw spec export` prints `next: <hint>` after its `exported` line, from the same function (by
  spec id when there is no source idea).
- The idea page needs no new code: it already shows `next_step_for_idea`.

### Pictures

```nw-picture
part: Dashboard
picture: none
```

## Alternatives considered

- **Treat an empty queue as neutral** — a stopped runner that ran before would look fine.
- **A marker file written by the runner** — existing installs would read as never started until
  their next start; the journal already records starts.
- **Show both start commands and let the user pick** — a new user cannot tell which applies.

## Acceptance criteria

- [x] With no lease and no `start` record, the home data gives no alarm, `dead` false and "runner
      not started yet", also with items queued.
- [x] With a `start` record or a lease file and no held lease, the stopped alarm shows as today.
- [x] The command shown is the one in the Design's table for stopped, hung with the unit and hung
      without it; no page holds a fixed restart command.
- [x] When not started, the runner panel, the "Nothing is running" panel, the queued rows with
      their detail line and the shared header say so, and none says that an item starts next or will
      start.
- [x] `first_step` returns each of the four rows for a home in that condition, stage `queue` shows
      an idea's own next step when it has a spec, and a home whose only idea is exported and never
      queued gets stage `queue` with the after-export step, not stage `idea`.
- [x] Empty home, ideas and roadmap pages show the first step's text and commands, and show today's
      text when it is `None`.
- [x] `nw next` without filters prints the `Next step:` line when there is a first step, also with
      no rows, and prints none with a filter, with `--json` or when there is none.
- [x] After `nw spec export`, the export output, `nw next` and the idea page data give the same
      after-export hint, and it changes to `nw queue watch` once the item is queued.
- [x] At 390 px width the added lines are readable and the pages do not scroll sideways.

## Test plan

- **Automated tests:**
  - new `tests/test_first_run_steps.py` (`pytestmark = pytest.mark.fast`), in an isolated home:
    `ran` and `command` for each runner state (unit presence faked), the four `first_step` rows,
    stage `queue` for an idea without a spec, with a spec not yet exported and as the only, exported
    idea, `nw next` output, and the export → `nw next` → idea facts → queued sequence;
  - `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`): `troubleModel`
    for never ran, stopped, hung and a missing `ran`; the runner panel and empty-home text; a queued
    row with a free slot when not started (label and detail line);
  - `tests/js/ideas.test.js`, run by its Python wrapper, and `tests/test_dashboard_roadmap.py`:
    the empty lines with and without `first_step`;
  - `tests/test_dashboard_snapshot.py`, `tests/test_workflow.py`, `tests/test_export.py`: updated
    where the new fields, hints or output change what they expect.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** with an isolated home, serve the dashboard and look at the home, ideas
  and roadmap pages at desktop width and at 390 px, once with no project and once with one idea.
  Expected: no alarm, a readable command on each page, no sideways scrolling. Record the result
  under `### Test record`; if no browser is available, record that instead.
- **Regression guard:** the cases for a stopped and a hung runner keep the alarm; the project's
  gates pass.

### Test record (2026-12-28)

`NR` is `tests/test_first_run_steps.py`, `PL` is `tests/js/page_logic.test.js`.

- AC1: `PL::SPEC-0869 troubleModel: never ran, stopped, hung and a missing ran`,
  `PL::SPEC-0869 page: not started raises no alarm, names the command and promises no start`,
  `NR::test_ran_needs_a_lease_file_or_a_start_record`
- AC2: `NR::test_a_lease_file_alone_says_it_ran`, `NR::test_an_unreadable_journal_is_not_never_ran`,
  `PL::SPEC-0869 page: a stopped and a hung runner keep the alarm and show the server's command`
- AC3: `NR::test_the_command_for_each_runner_state` and the AC2 page test
- AC4: the AC1 page test and
  `PL::SPEC-0869 shared header: not started is grey and says so, other problems keep their level`
- AC5: `NR::test_no_shown_project_names_add_and_init`,
  `NR::test_a_project_without_a_config_names_init`,
  `NR::test_a_project_without_a_repo_names_add_and_init`,
  `NR::test_no_idea_of_a_shown_project_names_capture`, `NR::test_an_open_idea_names_queue_add`,
  `NR::test_an_idea_with_a_spec_shows_its_own_next_step`,
  `NR::test_an_exported_only_idea_is_still_open`,
  `NR::test_any_campaign_of_a_shown_project_ends_the_first_steps`,
  `NR::test_a_first_step_that_fails_is_a_section_error`
- AC6: `PL::SPEC-0869 page: the empty queue shows the first step, and today's text without one`,
  `tests/js/ideas.test.js::SPEC-0869: an empty list carries the first step, and today's text without one`,
  `PL::SPEC-0869 ideas page: the app hands it the snapshot's first step, also when it arrives later`,
  `PL::SPEC-0869 roadmap: the first step under the empty line, and today's text without one`,
  `PL::SPEC-0869 roadmap: the box of projects with nothing running has the step under its heading`
- AC7: `NR::test_next_prints_the_step_without_rows_and_with_them`,
  `NR::test_next_prints_no_step_with_a_filter_or_json`,
  `NR::test_next_prints_no_step_when_there_is_none_or_it_fails`
- AC8: `NR::test_export_next_and_the_idea_page_give_the_same_step_until_queued`,
  `NR::test_the_hint_by_spec_status_and_campaign`,
  `NR::test_a_campaign_of_the_idea_counts_without_a_spec_id`,
  `NR::test_next_filters_apply_to_exported_ideas_and_state_leaves_them_out`,
  `NR::test_export_without_a_source_idea_prints_the_step_by_spec_id`,
  `NR::test_an_export_stands_when_its_next_step_cannot_be_read`
- AC9: `tests/test_dashboard_assets.py::test_first_step_commands_wrap_and_their_panels_grow` and the
  manual check below

Run and passing: `tests/test_first_run_steps.py`, `tests/test_dashboard_page_logic.py`,
`tests/test_dashboard_roadmap.py`, `tests/test_dashboard_snapshot.py`, `tests/test_workflow.py`,
`tests/test_export.py`, `tests/test_dashboard_assets.py`; `python3 tools/test_tiers.py --check`.
In one parallel run `test_an_app_js_edit_selects_the_node_driving_tests[flow.js-drivers1]` hit its
60 s subprocess timeout; run alone, all its cases passed. The affected tests and the browser layout
tests were left to gating.

Manual check: `nw serve --dashboard` on an isolated home, headless Chromium at 1280 px and 390 px,
with no project and with one project and one idea. Home and roadmap showed the step, the ideas page
showed it with no project (with one idea its list is not empty). No alarm, the header read "runner
not started yet", commands were readable and no page scrolled sideways.

After the first gate run: `tests/test_dashboard_home_data.py`, `tests/test_idea_table_width.py` and
`tests/test_kind_glyphs.py` pass, as do the files above (`tests/test_dashboard_page_logic.py`: its
node and style tests).

### As shipped (2026-12-28)

Differences from the Design, most from the spec review's findings:

- Stage `queue` reads "Queue it (add --yes to write)" when its command is `nw queue add`, else
  "Queue it".
- Stage `project` also applies while no campaign has existed and no shown project has a
  `.nw/project.yaml`: it names `nw projects init <NAME> --yes` ("Set up the project"), or `add` then
  `init` when no shown project has a repo.
- `in-progress` with a finished campaign gives `nw spec pull-status <SPEC>`, as `accepted` does.
- `health.runner.ran` is null when the journal cannot be read, which counts as before.
- The ideas page shows the step only under "No ideas here.", not under a search with no match. The
  roadmap says it once, under its first empty line or the heading of the box.
- A pass that reads hints (`one_other_repos`) also scans the campaigns only once.
- The roadmap page's tests are in `tests/js/page_logic.test.js`, where its other page tests are.
- The dashboard reads its config when it starts, as before: a project registered while it runs
  changes the step after a restart.
- The `Next step:` line of `nw next` is one soft-wrapped line that can be wider than the terminal,
  so its commands copy whole. The width guards in `tests/test_idea_table_width.py` and
  `tests/test_kind_glyphs.py` are about the table and skip that line only.

## Rollout / migration

No data moves. An install whose runner has run before keeps today's alarm when it is stopped.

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
