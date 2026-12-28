---
id: SPEC-0861
title: "Hide nw's own work and code notices unless the user develops nw"
short_title: "Hide nw's own work"
status: accepted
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

- [ ] With `develops_nw` unset, the roadmap document and `nw queue roadmap` list no `Meta-Tools` spec, idea, epic or
      project that has no live campaign.
- [ ] With `develops_nw` unset, a `Meta-Tools` campaign that is running, queued, waiting or parked still appears on the
      roadmap and the home page.
- [ ] With `develops_nw` unset, the ideas document has no `Meta-Tools` idea, project entry, activity line or map, and its
      All counts leave them out.
- [ ] With `develops_nw` unset, the snapshot's `main` has no `Meta-Tools` entry, and an empty project list renders.
- [ ] With `develops_nw` unset, `nw projects` (text and `--json`) and `nw doctor` do not name `Meta-Tools`, and
      `nw doctor` does not report stale code.
- [ ] With `develops_nw` unset, the header, home headline and runner details show no "stale code", `Code` or
      `herdr watch`.
- [ ] With `develops_nw` unset, a `code_changed` drain reads "nw is updating; new work starts shortly" and is not amber;
      a drain with another reason reads "draining" and is amber.
- [ ] Runner down, conductor down and stale lease show the same with either value of the setting.
- [ ] With `develops_nw: true`, every listing and notice above is as before this spec.
- [ ] With either value, "finished" and "open ideas" count all shown projects: an outside project's done spec and open
      idea raise them.
- [ ] `registered_projects` and `projects_payload` return `Meta-Tools` with either value.
- [ ] At phone width the header and home page show the update sentence without horizontal scrolling.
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

## Rollout / migration

1. The owner's `config.yaml` needs `develops_nw: true` before the merge or with it. Code without this spec ignores the
   key, so it is safe to add early. The implementer does not edit that file, and nobody edits it for the owner: the
   conductor sends the owner a notice with the line to add. Nothing waits for an answer.
2. Merge. The runner and dashboard restart onto the new code.
3. If the line is missing, nw's project is hidden from the owner until it is added and the dashboard restarted. No data
   changes.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
