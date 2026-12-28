---
id: SPEC-0849
title: "An idea without a project is not nw's own work"
short_title: "No project is not nw"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2065
parent: SPEC-0844
kind: feature
---

## Context

An idea with no `:PROJECT:` is treated as nw's own (`Meta-Tools`). `specs.promote_idea`
(`project is None` means internal), `spec_scope.idea_project`, `queue.idea_queue_project` and
`nw spec reserve --from-idea` all fall back to it, so the spec of an outside user's idea is written
into nw's checkout. The pages disagree: the ideas page shows "(no project)" and the roadmap's ideas
list "No project", while the queue and the roadmap's open-ideas count treat the idea as
`Meta-Tools`.

`nw spec check-numbers` without `--specs-dir` reads nw's specs directory even when it is run inside
another project's checkout.

```nw-picture
part: Ideas and specs
picture: none
```

## Goals / Non-goals

**Goals**
- No spec or campaign is made from an idea without a project unless the user chose a project.
- The ideas page, the queue and the roadmap give the same project, or "no project", for an idea.
- Existing project-less ideas keep working, and none is rewritten on its own.
- `nw spec check-numbers` checks the project it is run in.

**Non-goals**
- Hiding nw's own work (IDEA-2064).
- Asking for a project when an idea is captured, an interactive prompt, or a project picker on the
  dashboard.
- Campaign states and spec files with no `project`: they are old records of nw's own store and keep
  meaning `Meta-Tools`.
- The directory that `nw spec reserve` without `--from-idea` allocates from.

## Decision

An idea has **no project** when its `:PROJECT:` is empty and no internal spec or campaign has been
made from it. Every page shows it as such. Making work from it (promote, reserve, queue add) needs a
project: one named in the command, else the new `default_project` setting, else the command refuses
and says how to set one. The project used is written onto the idea and reported. Nothing picks
`Meta-Tools` unless the user named it, with `--project`, `--target`, `--internal`, `:PROJECT:` or
`default_project`. `check-numbers` checks the registered project whose checkout it is run in.

## Design

### One rule

`spec_scope.idea_project(task)` returns:

1. `:PROJECT:` when set;
2. else `Meta-Tools` when the idea has a `:SPEC:` starting `SPEC-` or a `:CAMPAIGN:` (work was
   already made from it as nw's, so it stays where it is, and nothing is written);
3. else `""`, meaning no project.

`is_internal_idea` follows from it. `owns_idea` keeps its second path: an nw spec that names the
idea in `source_idea` still claims it.

Every place that reads an idea's project uses this function instead of its own `or Meta-Tools`:

- `ideas_board.build_board`: the spec-link `internal` flag, `project_key`, and the project field that
  `ideas_build` sends to the page. An idea under rule 2 is grouped under `Meta-Tools`, one under
  rule 3 under "(no project)".
- `agentic/roadmap_map.py` `_ideas`, and `identity._idea_record`: an idea's project is
  `idea_project(task)`; when that is empty the entry keeps the value `ID.UNKNOWN`, the page shows it
  as "No project" (as today), and it is counted in that entry and under no project.
- `agentic/roadmap_view.py` has no idea rows. Its `_open_ideas` count of internal ideas no longer
  includes rule-3 ideas, which follows from `is_internal_idea`.
- `agentic/orders.py`: the places that read an idea's `:PROJECT:` with a `Meta-Tools` fallback.
- `queue.unqueued_view` (`nw queue unqueued`): a rule-3 row has an empty project. Without a usable
  `default_project` it gets the reason code `no-project` ("idea has no project") and `next` is
  `nw idea project IDEA-N --set NAME`. `no-project` is added to `_UNQUEUED_ORDER`, before
  `no-spec`.
- `agentic/suggest.py` (`nw queue suggest`): a row with an empty project is not a work suggestion,
  with or without `default_project`; `nw queue unqueued` still lists it.

Looking an epic up by its bare id is not choosing a project. The callers that pass an idea's project
only to find its `:EPIC:` or Breakdown epic (`identity.py`, `links_repair.py`, `specs._idea_parent`)
pass `idea_project(task) or INTERNAL_PROJECT`, so a project-less idea's epic link still resolves.
Messages that print an idea's project print "no project" for `""`.

### Default project

`default_project` in `config.yaml`, default empty, added to the config defaults and documented
beside the other keys. A value that is not in `registered_projects(cfg)` is refused when it would be
used, with an error that names the key and the value. It is used only by the commands below, never to
display an idea.

One helper in `spec_scope` gives the project for new work: the named project, else
`idea_project(task)`, else `default_project`, else a `ValueError`:

> IDEA-N has no project. Set one with `nw idea project IDEA-N --set NAME`, name it in the command,
> or set `default_project` in config.yaml.

The "name it in the command" part names the command's own option (`--target` / `--internal` for
`nw spec new`, `--project` for `nw queue add`). `nw spec reserve` has no such option and omits that
part.

### Commands

- **`promote_idea`** (`nw spec new --from-idea`): `target`, else the helper. `--internal` is an
  explicit choice of `Meta-Tools`. When `:PROJECT:` was empty, the project used is written to the
  idea after the scaffold succeeds, and a line says so and where it came from. A refusal, including
  "no outbound target", writes nothing and reserves no number. The CLI's "routed" line uses the
  project that was actually used.
- **`nw spec reserve --from-idea`**: the project is the idea's (`idea_project`), else the registered
  project whose checkout or linked worktree holds `--specs-dir` (nw's own repository means
  `Meta-Tools`), else `default_project`; it is resolved before a number is allocated. Without
  `--specs-dir` the number comes from nw's directory, so a project other than `Meta-Tools` that was
  not already in the idea's `:PROJECT:` is refused, with a message that names the project,
  `--specs-dir` and `nw idea project`. With nothing to resolve from, the refusal is the message
  above without "name it in the command". When `:PROJECT:` was empty, the project used is written to
  the idea and reported on stderr. With `--specs-dir` the link check and the `parent:` line use the
  resolved project; without it they use `Meta-Tools`, as today.
- **`nw queue add IDEA-N`**: `idea_queue_project(cfg, task)` returns `idea_project(task)` or
  `default_project`; `plan_add_idea` refuses as above when both are empty. The plan says when the
  project came from `default_project`, and the dashboard's confirmation shows that line too. Apply
  writes `:PROJECT:` when it was empty, including when `--project` named it. A dry run writes
  nothing. A refusal from the dashboard's add action is shown as other refusals are.
- **Roadmap add action** (`roadmap_map.py`): not offered for an idea whose queue project is empty.

### `check-numbers`

Without `--specs-dir`, `spec_check_numbers_cmd` asks
`spec_scope.project_checkout_for_cwd(cfg, Path.cwd())`. On a match it checks `<toplevel>/docs/specs`
(main or linked worktree), prints the directory it checked (`--json` adds `specs_dir`), and its
renumber hint is `nw spec reserve --specs-dir <dir>`. A project without that directory reports no
collisions and names the directory. With no match (nw's checkout, an unregistered checkout, no git)
it behaves as today.

### Existing project-less ideas

Surveyed on 2026-12-28: 19 of 2083 ideas have no `:PROJECT:`, and none has a `:SPEC:` or
`:CAMPAIGN:`, so all fall under rule 3. None is edited.

| Ideas | State | Handling |
|---|---|---|
| IDEA-437 (`wt mailbox show`), IDEA-555 (conductor-launch refusal) | IDEA | Stay "no project"; asked for one when promoted or queued |
| IDEA-717, 718, 719, 720, 721, 722 (pipeline A3 to C1) | INCUBATE | Same |
| IDEA-367, 368, 369, 370, 371, 932, 933, 934, 1106, 1177, 1668 | DROPPED (archive) | Closed; left as they are |

The eight open ones read as nw work. The owner can assign them with
`nw idea project IDEA-N --set Meta-Tools`, or set `default_project: Meta-Tools`.

### Existing tests

Tests that promote or queue a project-less idea and expect `Meta-Tools` give the idea a project or
set `default_project` in their config (a shared fixture may do it). Tests of the refusal leave it
unset.

## Alternatives considered

- **Apply `default_project` when displaying too.** Changing the setting would move ideas between
  projects with nothing recorded.
- **Write `Meta-Tools` onto the existing project-less ideas.** That is the silent reassignment the
  idea rules out.
- **Prompt for a project.** Agents and runners call these commands with no terminal.

## Acceptance criteria

- [x] `idea_project` gives `:PROJECT:`; `Meta-Tools` for a project-less idea with a `SPEC-` `:SPEC:`
      or a `:CAMPAIGN:`; and `""` otherwise.
- [x] With `default_project` unset, `nw spec new --from-idea`, `nw spec reserve --from-idea` and
      `nw queue add` on a project-less idea exit non-zero with the message above (for `reserve`,
      without "name it in the command"), and leave the specs directory, the reservations, the
      campaign store and the idea unchanged.
- [x] With `default_project` naming an outbound project, `nw spec reserve --from-idea` on a
      project-less idea without `--specs-dir` is refused, naming `--specs-dir` and `nw idea project`,
      with the reservations and the idea unchanged; with `--specs-dir` in that project's checkout it
      reserves a number for that directory and writes `:PROJECT:`.
- [x] With `default_project` unset, `nw spec reserve --from-idea --specs-dir` in a registered
      project's checkout writes that project to a project-less idea.
- [x] With `default_project` naming an outbound project, promoting a project-less idea writes an
      outbound spec there, writes `:PROJECT:`, and says it used the default; nothing is written in
      nw's specs directory.
- [x] With `default_project: Meta-Tools`, or with `--internal`, the spec is internal and the idea
      gets `:PROJECT: Meta-Tools`.
- [x] A `default_project` that is not registered is refused by name, with nothing written.
- [x] `nw queue add` of a project-less idea with `--project`, or with a default, opens a campaign of
      that project and writes `:PROJECT:`; its dry run writes nothing.
- [x] For a project-less idea with no work and `default_project` unset: the ideas page data says
      "(no project)"; the roadmap's ideas list gives it `ID.UNKNOWN`, counts it there and not under
      `Meta-Tools`, and offers no add action; the roadmap's open-ideas count leaves it out; and the
      `nw queue unqueued` row has an empty project and the `no-project` reason.
- [x] `nw queue suggest` does not offer a project-less idea with no work, with `default_project`
      unset or set, and `nw queue unqueued` still lists it.
- [x] For a project-less idea with a `:CAMPAIGN:` and no spec, the ideas page data and the roadmap's
      ideas list both say `Meta-Tools`; with a `SPEC-` `:SPEC:` the ideas page data says
      `Meta-Tools`. Neither idea is edited.
- [x] A project-less idea's `:EPIC:` naming an nw epic still resolves to that epic.
- [x] `nw spec check-numbers` run in a registered project's checkout or linked worktree reports that
      project's collisions and not nw's; run in nw's checkout it behaves as before.

## Test plan

- **Automated tests:** new `tests/test_idea_no_project.py` with
  `pytestmark = pytest.mark.fast`, in an isolated config, ideas file and temporary git repositories:
  the rule's three cases; each command's refusal and its "nothing changed" state; the default
  (outbound, `Meta-Tools`, unregistered) and `--internal`; `reserve` with an outbound default with
  and without `--specs-dir`, and with `--specs-dir` and no default; queue add with `--project`, with
  a default and as a dry run; ideas board data, the roadmap's ideas list, project counts, open-ideas
  count and add action, and `nw queue unqueued` rows for both kinds of project-less idea;
  `nw queue suggest` leaving a project-less idea out, with and without a default; epic resolution; `check-numbers` from a second project's checkout and linked
  worktree, with a collision in that project only.
- **Existing tests:** run `tests/test_promote.py`, `tests/test_promote_guard.py`,
  `tests/test_spec_scope.py` and `tests/test_spec_numbers.py`, and any other test file changed for
  the new rule.
- **Tiers:** `python3 tools/test_tiers.py --check` exits 0.
- **Regression guard:** ideas with a `:PROJECT:` are covered by the existing tests above and the
  project's gates.
- **Manual verification:** none.

### Test record (2026-12-28)

- AC1: `tests/test_idea_no_project.py::test_idea_project`
- AC2: `tests/test_idea_no_project.py::test_refused_without_a_project_and_nothing_changes`
- AC3: `tests/test_idea_no_project.py::test_reserve_with_an_outbound_default`
- AC4: `tests/test_idea_no_project.py::test_reserve_takes_the_project_of_the_specs_dir`
- AC5: `tests/test_idea_no_project.py::test_promote_with_an_outbound_default`
- AC6: `tests/test_idea_no_project.py::test_promote_internal`
- AC7: `tests/test_idea_no_project.py::test_unregistered_default_is_refused_by_name`
- AC8: `tests/test_idea_no_project.py::test_queue_add_writes_the_project`
- AC9: `tests/test_idea_no_project.py::test_pages_show_no_project`
- AC10: `tests/test_idea_no_project.py::test_suggest_leaves_a_project_less_idea_out`
- AC11: `tests/test_idea_no_project.py::test_work_already_made_reads_as_meta_tools`
- AC12: `tests/test_idea_no_project.py::test_epic_of_a_project_less_idea_resolves`
- AC13: `tests/test_idea_no_project.py::test_check_numbers_checks_the_project_it_runs_in`

Passed: the new module; `test_promote.py`, `test_promote_guard.py`, `test_spec_scope.py`,
`test_spec_numbers.py`; and every other test file changed for the new rule. To find fixtures that
relied on the old fallback, the 51 test files that promote, reserve or queue ideas were also run.
All passed there except one timing assertion in `test_worker_jobs.py`, which passes run alone.
`test_tiers.py --check` and `spec_lint.py` exit 0. The affected tests are left to gating.

After the first gate: `test_filed_ideas_carry_an_epic` handed `followups._apply_group` a stand-in
with no `properties`; the stand-in now has them, and its assertions are unchanged. Passed (210
tests): `test_links_at_creation.py`, `test_identity.py`, `test_dashboard_identity.py`,
`test_queue_suggest_integration.py`, `test_queue_suggest_cleanup.py`, `test_idea_no_project.py`
and `test_ideas_group_followups.py`.

After the second gate: `test_links_check.py::test_every_code_json_and_writes_nothing` expected
`missing_project` for an idea with a `SPEC-` `:SPEC:`, which now reads as `Meta-Tools`. The fixture
gained `IDEA-010`, with no project and no work, which is reported instead; the test also asserts
that `IDEA-006` is not. Then passed, by file name: `test_links*.py`, `test_identity*.py`,
`test_work_names*.py`, `test_roadmap*.py`, `test_ideas*.py`, `test_queue*.py`, `test_orders*.py`
and `test_dashboard*.py` (`test_dashboard_layout.py` on a worker). Under the parallel run, two
ETag refresh tests and one 60 s subprocess call failed; all three passed run alone.

### As shipped (2026-12-28)

- `owns_idea` and the reconcile and spec-link guards in `specs.py` treat a project-less idea as
  wt's (`spec_scope.idea_namespace`): matching an idea to a bare spec id is a lookup, not a choice
  of project. Using `is_internal_idea` there refused `nw idea spec-link` and changed reconcile's
  findings for project-less ideas. `is_internal_idea` itself follows the rule, so the roadmap's
  open-ideas count leaves them out. For the same reason no message there can print an empty
  project, so none has a "no project" fallback.
- Automatic capture and queueing whose source has no project (follow-ups filed from a campaign,
  grouped follow-ups, repeats, post-merge check ideas and the bug filed for a failed check) pass
  `Meta-Tools`.
- Ideas seeded from one of nw's own epics (a bare `SPEC-` id) get `:PROJECT: Meta-Tools` when the
  Breakdown line names no project and the epic has no `target_project`.
- A wait on an idea in the identity records shows `idea_project` too.
- Existing tests: the shared `make_cfg` fixture and `suggest_support.idea` now name `Meta-Tools`.
  Changed assertions, each following the Decision: a project-less row of `nw queue unqueued` has an
  empty project and is not listed under `--project Meta-Tools`; the roadmap's open-ideas count
  leaves a project-less idea out; a group of project-less follow-ups gets `:PROJECT: Meta-Tools`
  (it was given the org file's name).

After review: `test_idea_no_project.py::test_post_merge_ideas_of_a_campaign_keep_its_project`
(a post-merge check idea and a failed-check bug, with and without a project on the campaign) and
`::test_seeding_one_of_nws_own_epics_gives_meta_tools` were added. Passed, by file name, with
them: `test_seed_children.py`, `test_links_at_creation.py`, `test_postmerge_checks.py`,
`test_followup_waits.py`, `test_idea_after.py`, `test_idea_ordering_e2e.py`,
`test_queue_suggest.py`, `test_work_names.py` and `test_completion.py`.

## Rollout / migration

No data is moved. After merge, promoting or queueing a project-less idea refuses until a project is
set. An owner who wants the old routing sets `default_project: Meta-Tools`; the implementation does
not edit anyone's config.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass and the project's gates pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
