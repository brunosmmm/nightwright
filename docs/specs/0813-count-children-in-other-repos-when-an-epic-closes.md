---
id: SPEC-0813
title: Count other-repo children in the epic done rule and ledger
short_title: "Other-repo children in lint and ledger"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1970
parent: none
kind: feature
depends_on: [SPEC-0807]
---

## Context

[SPEC-0807](./0807-a-child-idea-in-another-project-than-its-epic.md) lets a spec name an epic in
another project's repo with `parent: <Project>/<id>`. Nothing that judges the epic counts such a
child:

- `tools/spec_lint.py`: the done rule (rules 8 and 12) and the ledger rollup (`render_block`).
- `src/nightwright/agentic/roadmap_view.py`: the epic tally, its progress bar, the open scope and
  the closable mark.
- `src/nightwright/verify.py`: the `epic_children` and `epic_remainders` checks of
  `nw spec verify`.
- `src/nightwright/workflow.py`: `_epic_needs_extend`, behind the next hints.

So an epic can be marked `done`, or offered for closing, while a child in another repo is
unfinished or has open split remainders. This spec adds the shared reader and covers the linter. The
other three readers follow (see *Split remainders*).

```nw-picture
part: Ideas and specs
picture: none
```

## Goals / Non-goals

**Goals**
- The done rule and the ledger rollup count a child with a qualified `parent`, and its open split
  remainders, whenever the child's repo can be read.
- A repo that cannot be read never turns a passing lint run into a failing one and never removes
  what the committed ledger already says about it.
- A change of status in another repo never makes this repo's lint or ledger check fail, except for
  the change that closes the epic.
- A closing change that could not look at the other repos says so.

**Non-goals**
- `nw spec verify`, the campaign close audit, the next hints and the dashboard. They are left to the
  line under *Split remainders*.
- Changing the `parent:` value, how the spec writer resolves it, or `specmeta.open_remainders`.
- Outbox (outbound) specs as children, and `nw spec lint`.
- The linter copies that other repos carry.
- Counting a spec that exists only on another repo's unmerged branch.

## Decision

One new module reads the specs of every other registered project's checkout and returns the
children and open remainders of an epic. `tools/spec_lint.py` adds that result to its done rule and
ledger rollup.

What comes from another repo is an error only when the change being linted is the one that closes
the epic. Otherwise it is a warning. In the ledger, other repos get their own lines, which the
freshness check ignores and which are replaced only for a project that was read.

## Design

### The reader

New `src/nightwright/spec_children.py`:

- `project_of(cfg, specs_dir) -> str | None`: the registered project (`rules.registered_projects`)
  whose spec directory (`spec_write._repo_specs`) is the one `specs_dir` stands for. `project_of`
  maps both the given `specs_dir` and each project's `_repo_specs` directory to the main working
  tree (via `git rev-parse --git-common-dir`) before comparing. Both sides need it: with no
  `specs_dir` or `nw_checkout` configured, `specs._specs_dir` is relative to the imported module,
  so in a worktree the internal project's directory is the worktree's own `docs/specs`. None when
  no project matches, and then no other repo is read.
- `OtherRepos.load(cfg, project)`: reads each other registered project once, from its main working
  tree (the same mapping). Directories are compared resolved: one shared by two project names is
  read once, and the epic's own directory is skipped.
  - `children(epic_id)`: `(project, spec id, front matter)` of each spec whose `parent` is exactly
    `<epic project>/<epic_id>`.
  - `remainders(epic_id)`: `specmeta.open_remainders("<epic project>/<epic_id>", specs)` run once
    per other project over that project's specs, so equal spec numbers in two repos never mix. The
    owner in each pair is labelled `<Project>/<id>`. A remainder line is settled by specs of the
    child's repo only, as a same-repo line is today.
  - `read`: the project names whose spec directory exists and was read in full, including names
    that share a read directory or the epic's own.
  - `unreadable`: the projects whose directory or spec file could not be read.

The reader raises nothing for a bad file or config; it lists the project in `unreadable`. It fits
the existing `Ideas and specs` part of the system map (`src/nightwright/spec*.py`).

### `tools/spec_lint.py`

The linter stays usable alone. It imports `nightwright` optionally (from the checkout's `src/` when
that holds the package, else the installed one). When the import or the config fails, or
`project_of` returns None, it reads no other repo. It still keeps every committed other-repo line in
`--write-ledger`, and still counts those lines for `every child was rejected`. Apart from that
judgement it raises no new finding. Parsing and keeping the lines needs no `nightwright` import.

A *committed line* is an other-repo ledger line (below) as `docs/LEDGER.md` holds it under that
epic when the run starts. A project is *not read* when it is not in `read`: unreadable,
unregistered, without a repo or spec directory on this machine, or because no other repo could be
consulted.

**Done rule.** For an epic whose status is `done`:

- *Closing change*: there is a merge base (the one link conflicts use) and it has no `done` status
  for this epic.
- An unfinished other-repo child, and an open remainder from another repo, are errors in a closing
  change and warnings otherwise, including when there is no merge base. Each names
  `<Project>/<id>`.
- `every child was rejected` is judged over the local children, the children of read projects and
  the committed lines of projects not read. When the epic has an other-repo child, or an other-repo
  line on disk or in the merge base's ledger, the finding is an error only in a closing change and
  a warning otherwise. A judgement over local children alone is unchanged.

**Warnings.**

- When a change closes an epic and other repos cannot be consulted (import, config or
  `project_of`), the linter prints one warning with the reason.
- An unreadable project gives one warning that names it, when any epic is `done`.
- A closing change also warns about each project that has a committed line under that epic and was
  not read.

**Ledger rollup.** The epic's line and its local children are rendered as today. After them comes
one line per other project that has a child, ordered by project name:

    - _In boardwright:_ 1/2 done · 1 rejected · 1 remainders open — SPEC-0012 (done), SPEC-0013 (proposed), SPEC-0014 (rejected)

It is indented two spaces, like a child line. It holds ids, statuses and counts only, never titles.
`done` counts as `epic_tally` does; the `rejected` and `remainders open` parts appear only when
non-zero.

- The freshness check removes these lines, and the `_(no child specs yet)_` placeholder, from both
  the committed and the rendered block before comparing. Every other line is compared as today.
- `--write-ledger` writes the current lines of each read project. It keeps the committed line of
  every project it did not read successfully, including one that is unreadable, unregistered or
  without a repo on this machine.
- An epic with an other-repo line gets no `_(no child specs yet)_` placeholder.

### Docs

`docs/specs/SCHEMA.md`, *Epics & sub-specs*: replace "The done rule, the ledger rollup and the epic
tallies count same-repo children only." with the rules above for the done rule and the ledger (what
is counted, error against warning, the other-repo ledger lines), and say that `nw spec verify`, the
next hints and the dashboard tallies count same-repo children only.

## Alternatives considered

- **Always an error for an unfinished other-repo child.** A child added or reopened in another repo
  would turn this repo's gates red with nothing here to fix.
- **Add other-repo children to the epic line's own tally.** The committed ledger would depend on
  the state of other checkouts, and the freshness check would fail whenever one of them moved.
- **Use `identity.epic_members`.** It builds the whole identity index, which the linter does not
  need, and also counts ideas, which are not children in the done rule.

## Acceptance criteria

- [x] With temporary registered repos, the reader returns the child whose `parent` is the qualified
      value of the epic, with its open remainders, and nothing for a bare or differently qualified
      `parent` or an equal spec number in the other repo. It reads a directory shared by two project
      names once, and lists an unreadable project in `unreadable`, not in `read`, without raising.
- [x] `project_of` names the project from a linked git worktree, including when no `specs_dir` is
      configured and the internal spec directory is found module-relatively from the worktree's own
      `src/`.
- [x] `tools/spec_lint.py` fails a change that sets an epic `done` while an other-repo child is
      unfinished or has an open remainder, or while every judged child, other repos' included, is
      rejected. The first two findings name `<Project>/<id>`.
- [x] For an epic already `done` at the merge base, or without a merge base, those findings are
      warnings and the run passes, including when the only delivered other-repo child of such an
      epic becomes rejected.
- [x] A `done` epic whose local children were all rejected and which has a delivered child in
      another repo passes with that repo readable, and with only the committed line, also when the
      config cannot be loaded.
- [x] `--write-ledger` writes one line per other project with a child, holding ids, statuses and
      counts and no titles, with no "no child specs yet" placeholder for that epic.
- [x] The freshness check passes after a child's status changes in the other repo, and still fails
      when a local line of the block is stale.
- [x] `--write-ledger` keeps a committed other-repo line when its project is unreadable,
      unregistered or without a repo on this machine, when `nightwright` or its config cannot be
      loaded, and when the checkout is no registered project.
- [x] When other repos cannot be consulted, lint raises no new error apart from the
      `every child was rejected` judgement over committed lines, and a closing change prints one
      warning with the reason. A closing change also warns about a committed line whose project was
      not read.
- [x] `docs/specs/SCHEMA.md` describes the done rule and ledger counting, and says that only
      `nw spec verify`, the next hints and the dashboard still count same-repo children alone.

## Test plan

- **Automated tests:**
  - New `tests/test_spec_children.py` (`pytestmark = pytest.mark.fast`), with temporary repos and a
    project registry (`tests/identity_fixtures.py` where it fits): children and remainders by exact
    qualified value, equal numbers in both repos, a shared directory, an unreadable project, and
    `project_of` from a linked worktree. One worktree case has no configured `specs_dir` and imports
    `nightwright` from the worktree's own `src/` in a subprocess.
  - `tests/test_spec_lint_epic_children.py`: closing change against already-done and no-base; an
    already-done epic whose only delivered other-repo child becomes rejected; all-rejected local
    children with a delivered other-repo child, readable and from the committed line; the written
    lines; freshness after an other-repo change and with a stale local line; `--write-ledger` with
    the config failing to load, with the line's project unregistered, unreadable and without a repo,
    and with the checkout unregistered; the warnings of a closing change.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.
- **Regression guard:** the existing tests of the named files; `python3 tools/spec_lint.py` exits 0;
  the project's gates pass.

### Test record (2026-12-27)

`uv run pytest -q` over `tests/test_spec_children.py`, `tests/test_spec_lint_epic_children.py`,
`tests/test_specs.py`, `tests/test_specs_dir.py`, `tests/test_nw_checkout.py`,
`tests/test_reconcile.py` and `tests/test_spec_link_keys.py`: 357 passed. After the first build,
`tests/test_spec_lint_duplicates.py`, `tests/test_spec_remainders.py` and
`tests/test_postmerge_checks.py` passed too. `tools/spec_lint.py`'s lookup, run with the system
`python3`, read the registered repos of this machine.
`python3 tools/test_tiers.py --check`, `python3 tools/spec_lint.py` and `python3 tools/system_map.py`
exit 0. The affected tests were left to gating.

`C` is `tests/test_spec_children.py`, `L` is `tests/test_spec_lint_epic_children.py`.

- AC1: `C::test_children_and_remainders_by_exact_qualified_parent`,
  `C::test_a_shared_directory_is_read_once_and_the_epics_own_is_skipped`,
  `C::test_an_unreadable_project_is_listed_and_nothing_is_raised`
- AC2: `C::test_linked_worktrees_stand_for_the_main_working_tree`,
  `C::test_project_of_a_worktree_with_no_configured_specs_dir`
- AC3: `L::test_closing_change_fails_on_other_repo_children`,
  `L::test_the_linter_checks_other_repos_without_orgparse`,
  `C::test_other_repos_are_read_without_orgparse`,
  `L::test_closing_change_fails_when_every_child_of_every_repo_is_rejected`
- AC4: `L::test_without_a_closing_change_other_repos_only_warn`,
  `L::test_done_epic_losing_its_only_delivered_other_repo_child_warns`
- AC5: `L::test_delivered_other_repo_child_beside_rejected_local_ones`
- AC6: `L::test_write_ledger_lines_hold_ids_statuses_and_counts`
- AC7: `L::test_freshness_ignores_other_repos_and_not_local_lines`
- AC8: `L::test_write_ledger_keeps_the_line_of_a_project_it_did_not_read`
- AC9: `L::test_closing_change_without_other_repos_warns_and_raises_nothing`,
  `L::test_committed_lines_alone_can_reject_every_child`,
  `L::test_delivered_other_repo_child_beside_rejected_local_ones`
- AC10: `L::test_schema_describes_counting_children_in_other_repos`

### As shipped

Built to the Design.

- The gate runs `python3 tools/spec_lint.py`, and that `python3` may have no `orgparse`.
  `nightwright.specs`, where the reader gets the internal spec directory, therefore imports without
  it, so the gate reads the other repos too. Only the org file operations need `orgparse`.
- A directory that two registered names share is read under one of them, `Meta-Tools` first, and
  `project_of` names that one.
- A project whose configured repo does not exist on this machine is listed in `unreadable`, as
  `spec_write` reports it. One with no repo or no spec directory is neither read nor unreadable.

## Rollout / migration

No data moves. Existing ledger blocks stay valid: other-repo lines appear at the next
`--write-ledger` on a machine that can read those repos, and their absence is not a finding.

## Split remainders

- IDEA-1991 — Count other-repo children in verify, next hints and the dashboard — use `spec_children` in `nw spec verify` (with and without `--file`, failing a `done` epic on an unfinished other-repo child or open remainder, and warning about unreadable projects), in `workflow._epic_needs_extend` and in `roadmap_view` (tally, progress, open scope, closable); the campaign close audit (`close.spec_dod`) passes `cfg` to `verify_spec_file`, so closing an epic fails on an unfinished other-repo child or open remainder on the machine that runs the close; `_unbuilt_ideas` looks up an idea's `:SPEC:` in the specs of the idea's own project (the local map for internal ideas, `OtherRepos` otherwise), and a spec in an unreadable project has no status, so its idea counts as unfinished, tested with equal spec numbers in both repos; extend the `docs/specs/SCHEMA.md` text to these readers (needs: this)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
