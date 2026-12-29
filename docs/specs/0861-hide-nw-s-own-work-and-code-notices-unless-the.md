---
id: SPEC-0861
title: "Hide nw's own work and code notices unless the user develops nw"
short_title: "Hide nw's own work"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2064
parent: SPEC-0844
kind: feature
depends_on: [SPEC-0846]
tags: [dashboard, onboarding]
---

## Context

nw looks built for the people who develop it. A new user's empty roadmap shows nw's own epics and "748 finished". The
project `Meta-Tools` (`rules.INTERNAL_PROJECT`) is always registered (`rules.registered_projects`), and the README installs
from a clone, so nothing that exists today tells who develops nw.

The dashboard header and home page also show code notices that only an nw developer can use: "stale code", the `Code` and
`herdr watch` rows of the runner details, and an amber "draining" while the runner restarts onto new nw code.

The roadmap totals are also narrow: `roadmap_view` counts finished specs from nw's own specs folder only, and
`_open_ideas` counts only nw's ideas.

This is one part of [SPEC-0844](./0844-nw-ready-for-other-people.md).

## Goals / Non-goals

**Goals**
- Someone who uses nw on another project sees their projects, not nw's development.
- A developer of nw sees what they see today, after one line of config.
- The roadmap totals count every shown project.

**Non-goals**
- Problems with the running nw service (runner down, conductor down, stale lease, a section in error) still show to
  everyone.
- Routing and storage do not change: `Meta-Tools` stays registered, and queueing, specs, ideas, mail and main checks
  treat it as today.
- `nw queue status`, `nw dashboard status`, `nw conduct-status` and the terminal app keep their output.
- Machine names (IDEA-2066), neutral wording and defaults (IDEA-2069) and the first dashboard's next step (IDEA-2068).
  These are other parts of SPEC-0844.

## Decision

One setting, `develops_nw` in `config.yaml`, default `false`. No other signal is used. When it is false:

- `Meta-Tools` is not listed on the roadmap (the page and `nw queue roadmap`), the ideas page, the map switch, the home
  page's main card, `nw projects` or `nw doctor`.
- "stale code", the `Code` row and the `herdr watch` row are not shown.
- A drain caused by new nw code reads "nw is updating; new work starts shortly" and is not amber.

Work with a live campaign is never hidden: a running, queued, waiting or parked `Meta-Tools` campaign still shows on the
home page and the roadmap, so nothing that spends money or needs an answer is out of sight.

For everyone, the roadmap's "finished" and "open ideas" count all shown projects.

## Design

### Setting

- `config.DEFAULT_CONFIG["develops_nw"] = False`. The README's configuration text names the key.
- `rules.develops_nw(cfg)` is true only for the YAML boolean `true`. `rules.project_shown(cfg, name)` is false only for
  `INTERNAL_PROJECT` when `develops_nw` is false. These two are the only readers of the key.
- `registered_projects` and `projects_payload` are unchanged, because routing code reads them. The filter is applied
  where something is listed.

### Command line

- `nw projects`, text and `--json`: hidden projects are left out of the rows the command prints.
- `nw doctor`: `project_roots` results are filtered, so no `project.Meta-Tools.*` check and no error entry for it appears.
  The `install.checkout` detail does not name `Meta-Tools`. In `agentic.dashboard`, the problem that says the server's
  running code is not the checkout's is left out; its other problems stay, and with no other problem the check is `ok`.
  If `--project Meta-Tools` (or the equivalent limit passed as `only`) is given, that project is checked, because the
  user asked for it by name.

### Roadmap (`agentic/roadmap_view.py`, `agentic/roadmap_map.py`)

- Rows: a hidden project's row is kept only when it has a live campaign. Others are removed before dependencies,
  nesting and epic parts are worked out.
- Map: `map.items`, `map.epics` and `ideas` follow the same rule, so `projects` has no hidden project without live work.
- `summary.finished`: the specs of all shown projects whose status is `done` or `shipped`, taken from the
  `identity.Index` specs, one per `(project, id)`. A `branch_only` spec is not counted. One index is built and shared
  with the map. A project whose specs cannot be read adds nothing and does not fail the build.
- `summary.ideas`: the open ideas whose `spec_scope.idea_project` is shown, ideas with no project included (the page
  shows them). It stays `null` when an org source cannot be read.
- Both totals are computed the same way with `with_map=False`.

### Dashboard documents

- Ideas (`agentic/dashboard/ideas_build.py`): a hidden project's ideas are left out of `ideas`, `activity`, `projects`
  (its entry, and its share of the All entry and every other count), `project_slots` and `maps`. An idea's own page
  still opens from a direct link. The value of `develops_nw` is part of `ideas.watermark`, so a saved build made with
  the other value is rebuilt.
- Snapshot (`agentic/dashboard/snapshot.py`): `main.red` and `main.projects` leave out hidden projects. `health` gains
  `develops_nw` (boolean). `main_state.statuses` is unchanged.

A change of the setting applies after the dashboard restarts.

### Page (`static/app.js`, `static/home.js`)

A missing `health.develops_nw` counts as false. When false:

- The header (`assess`) and the home headline do not add "stale code".
- When `runner.draining.reason` is `code_changed`, they do not add "draining" and do not turn amber for it. The text
  says "nw is updating; new work starts shortly". With nothing else to report the state is green and that sentence
  replaces "all good"; with other warnings or failures, their level and words stay and the sentence follows them.
- A drain with any other reason reads "draining" and is amber, as today.
- The runner details have no `Code` and no `herdr watch` row. During a `code_changed` drain the `Draining` row is
  replaced by the sentence above.
- `errorSections` does not list `herdr watch`.
- An empty `main.projects` renders without an error.

When `develops_nw` is true the page reads exactly as today.

### Existing tests

Tests that expect `Meta-Tools` in a listing set `develops_nw: True` in their config. Their assertions do not change.

```nw-picture
part: Dashboard
picture: none
```

## Alternatives considered

- **Guess from the install (a clone, an editable install, a registered project)** — every new user has all of these.
- **Take `Meta-Tools` out of `registered_projects`** — queueing, main checks and spec lookup depend on it, and a
  developer setting must not change what work runs.
- **Filter in the page only** — `nw projects`, `nw doctor` and `nw queue roadmap` would still show it, and the totals
  would still be wrong.

## Acceptance criteria

- [x] With `develops_nw` unset, the roadmap document and `nw queue roadmap` list no `Meta-Tools` spec, idea, epic or
      project that has no live campaign.
- [x] With `develops_nw` unset, a `Meta-Tools` campaign that is running, queued, waiting or parked still appears on the
      roadmap and the home page.
- [x] With `develops_nw` unset, the ideas document has no `Meta-Tools` idea, project entry, activity line or map, and its
      All counts leave them out.
- [x] With `develops_nw` unset, the snapshot's `main` has no `Meta-Tools` entry, and an empty project list renders.
- [x] With `develops_nw` unset, `nw projects` (text and `--json`) and `nw doctor` do not name `Meta-Tools`, and
      `nw doctor` does not report stale code.
- [x] With `develops_nw` unset, the header, home headline and runner details show no "stale code", `Code` or
      `herdr watch`.
- [x] With `develops_nw` unset, a `code_changed` drain reads "nw is updating; new work starts shortly" and is not amber;
      a drain with another reason reads "draining" and is amber.
- [x] Runner down, conductor down and stale lease show the same with either value of the setting.
- [x] With `develops_nw: true`, every listing and notice above is as before this spec.
- [x] With either value, "finished" and "open ideas" count all shown projects: an outside project's done spec and open
      idea raise them.
- [x] `registered_projects` and `projects_payload` return `Meta-Tools` with either value.
- [x] At phone width the header and home page show the update sentence without horizontal scrolling.
- [ ] (post-merge) The owner's install has `develops_nw: true`, so their view is unchanged. Check: `nw projects --json`
      on the owner's main machine lists `Meta-Tools`.

## Test plan

- **Automated tests:**
  - New `tests/test_develops_nw_integration.py`, with the one module-level marker
    `pytestmark = pytest.mark.integration`. An isolated home with one outside project (a done spec, an open idea) and
    nw's own specs and ideas. It asserts, with the key unset and with it true: the roadmap document and text, the totals
    (also with `with_map=False`), a live `Meta-Tools` campaign, the ideas document (lists, counts, maps), the snapshot's
    `main` and `health.develops_nw`, `nw projects` in both forms, `nw doctor` (including a dashboard on old code), and
    that `registered_projects` is unchanged. `python3 tools/test_tiers.py --check` exits 0.
  - `tests/test_dashboard_page_logic.py`: header, home headline and runner details for stale code, a `code_changed`
    drain, another drain, runner down, `herdr watch` in error and an empty main list, each with the key false and true.
  - `tests/test_dashboard_layout.py`: the update sentence at phone width.
  - `tests/test_roadmap_view.py`, `tests/test_roadmap_map.py`, `tests/test_dashboard_snapshot.py`,
    `tests/test_doctor.py` and `tests/test_projects_json.py`: pass, with `develops_nw: True` where they expect nw's
    project.
- **Manual verification:** none. The epic's new-user walk covers the whole.
- **Regression guard:** the `develops_nw: true` cases above, and the project's gates pass.

### Test record (2026-12-28)

Ran, all passing: `uv run pytest -q` on `tests/test_develops_nw_integration.py`, `test_dashboard_page_logic.py` (with the
node tests), `test_dashboard_snapshot.py`, `test_roadmap_view.py`, `test_roadmap_map.py`, `test_doctor.py`,
`test_projects_json.py`, `test_project_registry.py` and `test_dashboard_ideas_integration.py`;
`test_dashboard_layout.py` on a worker (`nw gate test`); `python3 tools/test_tiers.py --check`. The two phone-width cases
fail without the wrap rule. The affected tests and the other tiers are left to the queue's gates.

`I` is `tests/test_develops_nw_integration.py`, `J` is `tests/js/page_logic.test.js` (run by
`test_dashboard_page_logic.py`), `L` is `tests/test_dashboard_layout.py`.

- AC1: `I::test_the_roadmap_lists_nw_to_its_developers_only`.
- AC2: `I::test_live_nw_work_is_never_hidden`, `I::test_a_live_idea_or_epic_campaign_stays_on_the_map`,
  `I::test_a_waiting_nw_campaign_is_not_nested_under_a_hidden_spec`.
- AC3: `I::test_the_ideas_document_leaves_nw_out_and_keeps_its_pages`,
  `I::test_the_ideas_document_never_loses_track_of_an_unlisted_idea`, and in `tests/js/ideas_reader.test.js`
  `"SPEC-0861: a wait for an unlisted idea links to its page ..."`.
- AC4: `I::test_the_snapshot_main_leaves_nw_out`,
  `I::test_a_failing_nw_main_stays_out_of_the_main_card_even_with_work_waiting`,
  `J::"SPEC-0861: a main list with no project renders"`.
- AC5: `I::test_nw_projects_lists_nw_to_its_developers_only`,
  `I::test_doctor_names_nw_and_its_stale_code_to_its_developers_only`,
  `I::test_doctor_keeps_the_dashboards_other_problems`, `I::test_doctors_missing_checkout_names_nw_to_its_developers_only`.
- AC6: `J::"SPEC-0861: stale code, Code and herdr watch ..."`, `J::"SPEC-0861: herdr watch in error ..."`.
- AC7: `J::"SPEC-0861: a drain onto new nw code ..."`, `J::"SPEC-0861: another drain, runner down ..."`.
- AC8: `J::"SPEC-0861: another drain, runner down and conductor down ..."`.
- AC9: the `true` cases of the `I` tests above and of the `J` tests.
- AC10: `I::test_the_totals_count_every_shown_project`, `I::test_a_project_with_unreadable_specs_adds_nothing`,
  `tests/test_roadmap_view.py::test_summary`; without the spec index the count is unknown, not 0:
  `I::test_the_roadmap_serves_without_its_spec_index`, `J::"roadmap: lanes, cards, counts ..."`.
- AC11: `I::test_nw_projects_lists_nw_to_its_developers_only`.
- AC12: `L::test_the_update_sentence_is_whole_on_a_phone`.
- Setting and rebuild: `I::test_the_setting_is_only_the_yaml_boolean`, `I::test_a_build_made_with_the_other_value_is_rebuilt`.

After the first gate run: `tests/test_assoc.py` (its `test_cli_projects_empty` expects nw's project, so it now sets
`develops_nw`), `test_docs_readme_front_door.py`, `test_docs_product_reference.py` and `test_get_started_guide_e2e.py`
passed. The README note is a comment in its config block, which keeps the file within its 120 lines. Other test files
were checked for the same pattern by reading them; the affected selection is left to the queue's gates.

After the second gate run, `tests/test_idea_no_project.py` and the `test_dashboard_*` files that read the roadmap, ideas
or snapshot documents or a project listing were run by name: 445 passed, 3 skipped, 2 failed. The two
(`test_dashboard_roadmap.py::test_a_spec_file_edit_shows_after_max_stale`,
`test_dashboard_server.py::test_snapshot_serves_full_inbox`) are intermittent 304 answers that the code without this
change also gives: in 20 runs each on this computer they failed 19 and 11 times there, 8 and 1 times here.

After the review, `tests/test_develops_nw_integration.py`, `test_dashboard_page_logic.py`, `test_roadmap_view.py`,
`test_dashboard_ideas_integration.py` and `test_dashboard_snapshot.py` were run again. All passed, except that some
`test_an_app_js_edit_selects_the_node_driving_tests` cases hit their 60 s limit while the computer's load average was
above 20; all of them and the node tests passed when run again at a lower load.

After the third gate run: `tests/test_identity_documents.py` stubs the spec index, so its stubs now take the index's new
keyword, and `test_a_raising_index_leaves_the_documents_as_they_were` expects `summary.finished` to be `null` without the
index (see As shipped) and every other value unchanged. It, `tests/test_links_at_creation.py` and
`tests/test_develops_nw_integration.py` passed: 74 tests.

After the fourth gate run: the new `_unlist` helper had been placed between `ideas_build.build` and its
`one_other_repos` decorator (SPEC-0819), so the ideas document loaded the other repositories twice. The decorator is on
`build` again. `tests/test_workflow.py` (unchanged, and the test that caught it),
`tests/test_develops_nw_integration.py` and `tests/test_dashboard_ideas_integration.py` passed: 138 tests.

### As shipped

- A spec review suggested showing a failing `Meta-Tools` main while the project has a live campaign or an open
  escalation. The accepted Decision, Design and criteria do not have that exception, so it is not built: the main card
  leaves the project out whatever its state. Its live campaigns and escalations still show. The exception would need a
  spec change.
- If the spec index cannot be built, `summary.finished` is `null` and reads "unknown", as `summary.ideas` does.
- On the pages of ideas, a wait for an unlisted idea carries `hidden: true` and reads "idea, not listed" with a link to
  its page, and no page says that an unlisted idea is held back.
- On the map, hidden pieces leave before waits are resolved: a wait on one is listed in `other_waits` as
  `not on the map`. A shown item may still name a hidden epic, which has no `map.epics` entry. A `Meta-Tools` idea with a
  live idea campaign stays.
- A shown roadmap row still names an unmet dependency by its id, and its parent epic, when those are hidden.
- The ideas search leaves out hidden ideas too. The document's `specs` lookup table is unchanged.
- After a change of the setting, a saved ideas build is served until the startup rebuild ends.
- The update sentence wraps in the header on a phone instead of being cut.
- `develops_nw: True` went into the shared test fixtures (`identity_fixtures.Store`, `dashboard_data.make_cfg`,
  `test_agentic_e2e.make_cfg`) and into the tests with their own config that expect nw's project. Two assertions changed with the behavior: `test_summary` counts 4 open ideas, not 2,
  because the total now covers every shown project; the snapshot's `health` keys include `develops_nw`.
  `test_pages_show_no_project` now counts 1 open idea, not 0, for the same reason.

## Rollout / migration

1. The owner's `config.yaml` needs `develops_nw: true` before the merge or with it. Code without this spec ignores the
   key, so it is safe to add early. The implementer does not edit that file, and nobody edits it for the owner: the
   conductor sends the owner a notice with the line to add. Nothing waits for an answer.
2. Merge. The runner and dashboard restart onto the new code.
3. If the line is missing, nw's project is hidden from the owner until it is added and the dashboard restarted. No data
   changes.

## Split remainders

None.

## Post-merge checks

- AC13 — pending — IDEA-2064-20261228-4813 — `nw projects --json` on the owner's main machine lists `Meta-Tools`.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
