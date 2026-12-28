---
id: SPEC-0819
title: Count other-repo children in verify, next hints and the dashboard
short_title: "Other-repo children in verify and hints"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1991
parent: none
kind: feature
depends_on: [SPEC-0813]
---

## Context

[SPEC-0813](./0813-count-children-in-other-repos-when-an-epic-closes.md) added
`src/nightwright/spec_children.py` (`project_of`, `OtherRepos`), which reads the children and open
split remainders that an epic has in other projects' repos. Only `tools/spec_lint.py` uses it.
These readers still count same-repo children alone:

- `nw spec verify` (`src/nightwright/verify.py`, `verify_spec_file`): the `epic_children` and
  `epic_remainders` checks.
- The campaign close audit (`src/nightwright/agentic/close.py`, `spec_dod`), which calls
  `verify_spec_file` without a config.
- The next hints (`src/nightwright/workflow.py`, `_epic_needs_extend`).
- The Roadmap (`src/nightwright/agentic/roadmap_view.py`): the epic tally, progress bar, open scope
  and closable mark.

So an epic with an unfinished child in another repo can pass verify, be closed by a campaign, and
be offered for closing.

`roadmap_view._unbuilt_ideas` also looks up an idea's `:SPEC:` in the internal specs only. Spec
numbers are per project, so another project's idea can be judged by an unrelated internal spec
with the same number.

```nw-picture
part: Ideas and specs
picture: none
```

## Goals / Non-goals

**Goals**
- `nw spec verify`, the campaign close audit, the next hints and the Roadmap count an epic's
  children and open split remainders in other repos.
- A `done` epic with an unfinished other-repo child or an open remainder there fails
  `nw spec verify` and cannot be closed on a machine that can read that repo.
- An idea's spec is looked up in the specs of the project it belongs to.

**Non-goals**
- Changing `tools/spec_lint.py`, the ledger, or which findings the linter treats as errors.
- Outbound (`PROJ-NNNN`) epics, and Roadmap tallies for epics of other projects.
- How an idea is matched to an epic (`:EPIC:` or a Breakdown line).
- Which spec the next hints resolve for an idea's own `:SPEC:`.
- A new area or control on any dashboard page. Only the values in existing ones change.

## Decision

The three readers and the close audit use the `OtherRepos` reader of SPEC-0813 and add what it
returns to what they already count. `nw spec verify` and the close audit fail a `done` epic on an
unfinished other-repo child or open remainder. `nw spec verify` warns about what it could not read,
and a failing close audit names it. The close audit gets the config so that it can do this. The
Roadmap looks up a foreign idea's spec in that idea's project.

## Design

### `nw spec verify` (`verify.py`)

- `verify_spec_file(path, *, specs_dir=None, spec_id=None, cfg=None)`. `verify_spec` passes `cfg`
  on every path, the foreign-scope one included. `verify_spec_copy(path, spec_id, cfg=None)` passes
  it too, and `spec_verify_cmd` in `cli.py` gives it `cfg` (the `--file` form).
- Without `cfg`, for a spec that is not an epic, or without `specs_dir`, nothing changes.
- For an epic with `cfg` and `specs_dir`: `project = spec_children.project_of(cfg, specs_dir)`, and
  when it is not None, `repos = spec_children.OtherRepos.load(cfg, project)`. `project_of` maps a
  linked worktree to the main working tree, so a `--file` copy in a campaign worktree works.
- `epic_children` judges the local children and `repos.children(epic_id)` together: unfinished
  ones, the tally, `every child was rejected` and `no parent: children on disk`. An other-repo child
  is named `<Project>/<id>`. Severity is as today: `fail` when the epic is `done`, else `warn`.
- `epic_remainders` appends `repos.remainders(epic_id)`, already labelled `<Project>/<id>`, to the
  local pairs.
- A new check `epic_repos`, status `warn`, appears only when something could not be looked at:
  `repos.unreadable` is not empty (it names those projects), or `project` is None (it names
  `specs_dir` as no registered project's spec directory). It never makes `ok` false.
- `every child was rejected` is judged over the children that were read. Verify does not use the
  committed ledger lines that the linter falls back on, so a `done` epic whose only delivered child
  is in an unreadable repo fails here, next to the `epic_repos` warning that says why.

Unlike the linter, verify does not ask whether the change being looked at is the one that closes
the epic. It audits the spec as it stands.

### Campaign close audit (`agentic/close.py`)

`spec_dod(worktree, spec_rel_path, state=None, base_lines=(), cfg=None)` passes `cfg` to
`verify_spec_file`. The close step passes its `cfg` as the fifth positional argument (existing
tests replace `spec_dod` with a `*args` stub). A failing `epic_children` or `epic_remainders` check
goes the way of any other Definition-of-Done failure. When the audit fails, `spec_dod` also puts
the `epic_repos` detail in the gate's tail. When the audit passes, the close step does not report
it. The audit reads the checkouts of the machine that runs the close. `split_check` and
`auto_decisions._accepted` keep calling without `cfg`.

### Next hints (`workflow.py`)

`_epic_needs_extend`, for an internal epic, loads
`OtherRepos.load(cfg, rules.INTERNAL_PROJECT)` and counts its children and remainders with the
local ones: for "Breakdown ticked but no children", for the undecided and all-rejected tally, and
for open remainders. It loads only after the checks that already decide `True` from local facts
(an unticked Breakdown box, an undecided local child), so other repos are read only when they can
change the answer. Outbound epics are unchanged.

### Roadmap (`agentic/roadmap_view.py`)

- `_build` loads `OtherRepos.load(cfg, INTERNAL_PROJECT)` once, and only when a listed spec is an
  epic.
- For each epic, the other-repo children join the local ones in `finished`, `rejected`, `total`,
  `closable` and the progress bar. Such a child is `started` when the live campaign row of its
  `(project, spec id)` is. `repos.remainders(epic_id)` adds to `open_scope` and so blocks
  `closable`.
- `_unbuilt_ideas` also takes `repos`. For an idea with a `:SPEC:`, the status comes from:
  - the local spec map when `spec_scope.owns_idea(cfg, task)` is true (an internal idea, or a
    foreign one that an internal spec claims in `source_idea`), or when the idea's project
    (`spec_scope.idea_project`) is in `repos.own`;
  - otherwise `repos.status(project, spec_id)`.
- A spec in an unreadable or unread project has no status, so its idea counts as unfinished.

### The reader (`spec_children.py`)

Two additions to `OtherRepos`:

- `own`: the other project names whose spec directory is the epic project's own.
- `status(project, spec_id) -> str`: the `status` of that spec as read for `project`, under any of
  the names that share its directory; `""` when the project was not read or has no such spec.

`children`, `remainders`, `read` and `unreadable` are unchanged.

### Docs

`docs/specs/SCHEMA.md`, *Children in other repos*: replace "`nw spec verify`, the next hints and
the dashboard tallies still count same-repo children only." with: `nw spec verify`, the campaign
close audit, the next hints and the dashboard tallies count other-repo children and remainders too;
verify and the close audit fail a `done` epic on an unfinished one or an open remainder, whether or
not the change closes it; verify warns (`epic_repos`) about what it could not read, and a failing
close audit names it; and an idea's `:SPEC:` is looked up in the specs of the idea's own project.

## Alternatives considered

- **The linter's "only the closing change" rule in verify.** Verify has no merge base to compare
  with, and it is a report on the spec as it stands, not a gate on the whole repo.
- **Verify falls back on the committed ledger lines for unreadable projects.** It would move the
  linter's ledger parsing into the package to soften one rare case that the warning already
  explains.
- **Look up every idea outside the internal project in that project's specs.** An idea of another
  project that was promoted into an internal spec would count as unfinished for good.

## Acceptance criteria

- [x] With temporary registered repos, verify of a `done` epic fails `epic_children` for an
      unfinished other-repo child and `epic_remainders` for an open remainder there, both naming
      `<Project>/<id>`; for an epic that is not `done` the same are warnings.
- [x] Verify counts other-repo children in the tally and in `every child was rejected`, and an epic
      whose only children are in another repo gets no "no parent: children on disk" warning.
- [x] Verify of an epic adds an `epic_repos` warning naming each unreadable project, leaves `ok`
      unchanged by it, and adds no such check when everything was read.
- [x] `nw spec verify SPEC-NNNN` and `nw spec verify SPEC-NNNN --file PATH`, with PATH in a linked
      worktree, both report the other-repo findings.
- [x] The campaign close step does not pass an epic set to `done` while an other-repo child is
      unfinished or an other-repo remainder is open, and a failing close names each unreadable
      project.
- [x] The next hint for an idea whose epic is `done` or accepted with all local work finished is
      `/nw-rework` when an other-repo child is unfinished or has an open remainder, and not when the
      only children are delivered ones in another repo and the Breakdown is ticked.
- [x] The Roadmap counts other-repo children in an epic's tally and progress and their remainders
      in its open scope, and an unfinished one or an open remainder makes the epic not closable.
- [x] With equal spec numbers in both repos, the Roadmap judges another project's idea by that
      project's spec and an internal or locally claimed idea by the internal one.
- [x] An idea whose spec is in an unreadable project is listed in `open_ideas` and keeps its epic
      from being closable.
- [x] `docs/specs/SCHEMA.md` describes these readers and no longer says that they count same-repo
      children only.

## Test plan

- **Automated tests** (all modules exist and keep their one tier marker), with temporary repos and
  a project registry (`tests/identity_fixtures.py` where it fits):
  - `tests/test_verify.py`: failing and warning checks for other-repo children and remainders, the
    tally and all-rejected cases, other-repo children only, `epic_repos` for an unreadable project
    and its absence otherwise, `verify_spec` and `verify_spec_copy` from a linked worktree, and the
    CLI `--file` form passing the config.
  - `tests/test_agentic_close.py`: `spec_dod` with a config fails a `done` epic on an unfinished
    other-repo child and on an open remainder, a failing audit's tail names each unreadable project
    (a passing one reports nothing), and the close step passes its config to `spec_dod`.
  - `tests/test_workflow.py`: the next hint cases of the criteria.
  - `tests/test_roadmap_view.py`: tally, progress, open scope and closable; the idea lookup with
    equal spec numbers in both repos, a locally claimed foreign idea, and an unreadable project.
  - `tests/test_spec_children.py`: `own` and `status`, including a shared directory and a project
    that was not read.
  - `tests/test_spec_lint_epic_children.py`: update
    `test_schema_describes_counting_children_in_other_repos` to the new SCHEMA text.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.
- **Regression guard:** the existing tests of the named files and `tests/test_speed_caches.py`;
  `python3 tools/spec_lint.py` exits 0; the project's gates pass.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_spec_children.py tests/test_verify.py tests/test_agentic_close.py
  tests/test_workflow.py tests/test_roadmap_view.py tests/test_spec_lint_epic_children.py
  tests/test_speed_caches.py`: all passed.
- After the gate's listing-budget failure, the same files plus `tests/test_spec_repository.py`: all
  passed.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- The affected tests and the project's gates were left to gating.
- AC1: `tests/test_verify.py::test_verify_other_repo_unfinished_child_and_remainder`
- AC2: `tests/test_verify.py::test_verify_tally_counts_other_repo_children`,
  `::test_verify_epic_with_other_repo_children_only`
- AC3: `tests/test_verify.py::test_verify_epic_repos_names_what_was_not_read`
- AC4: `tests/test_verify.py::test_verify_from_a_linked_worktree_reads_other_repos` (the foreign-scope path of
  `verify_spec`: `::test_verify_in_another_projects_checkout_reads_other_repos`)
- AC5: `tests/test_agentic_close.py::test_spec_dod_counts_other_repos`,
  `::test_spec_dod_names_unreadable_projects_only_when_it_fails`,
  `::test_close_passes_its_config_to_spec_dod`
- AC6: `tests/test_workflow.py::test_next_epic_counts_other_repo_children` (once per pass:
  `::test_one_pass_loads_the_other_repos_once`)
- AC7: `tests/test_roadmap_view.py::test_other_repo_children_count_in_tally_progress_and_scope`,
  `::test_other_repo_children_decide_closable`
- AC8: `tests/test_roadmap_view.py::test_an_ideas_spec_is_looked_up_in_its_own_project`
- AC9: `tests/test_roadmap_view.py::test_an_idea_in_an_unreadable_project_stays_unfinished`
- AC10: `tests/test_spec_lint_epic_children.py::test_schema_describes_counting_children_in_other_repos`

### As shipped

- "Once per pass" is `workflow.one_other_repos`, a per-thread cache around `nw next`, `nw ideas`,
  their row collectors and the Ideas dashboard build (which computes a hint for every idea).
- `spec_children._directory` locates the internal specs directory without the listing probe of
  `spec_write._repo_specs`, to keep the one-listing budget of SPEC-0696. That directory is listed
  only when it is read, and it is then reported unreadable if the listing fails.

## Rollout / migration

No data moves. An epic already `done` with an unfinished child in another repo starts failing
`nw spec verify` and gets the `/nw-rework` hint; finishing or rejecting that child clears both.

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
