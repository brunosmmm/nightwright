---
id: SPEC-0813
title: Count children in other repos when an epic closes
short_title: "Count children in other repos"
status: proposed
owner: user
created: 2026-12-27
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
unfinished or has open split remainders.

```nw-picture
part: Ideas and specs
picture: none
```

## Goals / Non-goals

**Goals**
- The four readers above count a child with a qualified `parent`, and its open split remainders,
  whenever the child's repo can be read.
- A repo that cannot be read never turns a passing lint run into a failing one and never removes
  what the committed ledger already says about it.
- A change of status in another repo never makes this repo's lint or ledger check fail.

**Non-goals**
- Changing the `parent:` value, how the spec writer resolves it, or `specmeta.open_remainders`.
- Outbox (outbound) specs as children, and `nw spec lint`.
- The linter copies that other repos carry.
- Counting a spec that exists only on another repo's unmerged branch. The unfinished idea behind it
  already keeps the epic from being closable
  ([SPEC-0737](./0737-epic-offered-for-closing-while-its-ideas-are.md)).

## Decision

One new module reads the specs of every other registered project's checkout and returns the
children and open remainders of an epic. The linter, `nw spec verify`, the next hints and the
dashboard add that result to what they count today. Repos that cannot be read are reported as such
where there is a place for it and otherwise count nothing.

In `tools/spec_lint.py`, what comes from another repo is an error only when the change being linted
is the one that closes the epic. Otherwise it is a warning. In the ledger, other repos get their own
lines, which the freshness check ignores.

## Design

### The reader

New `src/nightwright/spec_children.py`:

- `project_of(cfg, specs_dir) -> str | None`: the registered project (`rules.registered_projects`)
  whose spec directory (`spec_write._repo_specs`) is the one `specs_dir` stands for. For a linked
  git worktree the comparison uses the same relative directory in the main working tree (from
  `git rev-parse --git-common-dir`). None when no project matches, and then no other repo is read.
- `OtherRepos.load(cfg, project)`: reads each other registered project once, from the working tree
  of its main checkout. Directories are compared resolved: one shared by two project names is read
  once, and the epic's own directory is skipped.
  - `children(epic_id)`: `(project, spec id, front matter)` of each spec whose `parent` is exactly
    `<epic project>/<epic_id>`.
  - `remainders(epic_id)`: `specmeta.open_remainders("<epic project>/<epic_id>", specs)` run once
    per other project over that project's specs, so equal spec numbers in two repos never mix. The
    owner in each pair is labelled `<Project>/<id>`. A remainder line is settled by specs of the
    child's repo only, as a same-repo line is today.
  - `unreadable`: the projects whose directory or spec file could not be read. A project with no
    repo is not listed.

The reader raises nothing for a bad file or config; it lists the project in `unreadable`. It fits
the existing `Ideas and specs` part of the system map (`src/nightwright/spec*.py`).

### `tools/spec_lint.py`

The linter stays usable alone. It imports `nightwright` optionally (from the checkout's `src/` when
that holds the package, else the installed one). When the import or the config fails, or
`project_of` returns None, it behaves as today.

**Done rule.** For an epic whose status is `done`:

- *Closing change*: the merge base (the one link conflicts use) has no `done` status for this epic.
- An unfinished other-repo child, and an open remainder from another repo, are errors in a closing
  change and warnings otherwise, including when there is no merge base. Each names
  `<Project>/<id>`.
- `every child was rejected` is judged over local and other-repo children together. It is also not
  raised when an other-repo ledger line of that epic (below) counts a delivered child, so a machine
  without that repo does not fail an epic closed with it.
- An unreadable project gives one warning that names it, when any epic is `done`.

**Ledger rollup.** The epic's line and its local children are rendered as today. After them comes
one line per other project that has a child:

    - _In boardwright:_ 1/2 done · 1 rejected · 1 remainders open — SPEC-0012 (done), SPEC-0013 (proposed), SPEC-0014 (rejected)

It holds ids, statuses and counts only, never titles. `done` counts as `epic_tally` does; the
`rejected` and `remainders open` parts appear only when non-zero.

- The freshness check removes these lines, and the `_(no child specs yet)_` placeholder, from both
  the committed and the rendered block before comparing. Every other line is compared as today.
- `--write-ledger` writes the current lines. For an unreadable project, or for every project when no
  other repo can be read at all, it keeps the committed lines of each epic unchanged.
- An epic with an other-repo line gets no `_(no child specs yet)_` placeholder.

### `nw spec verify`

`verify_spec_file` and `verify_spec_copy` take an optional `cfg`; `verify_spec` and the CLI pass it.
With it, and a project from `project_of`:

- `epic_children` judges local and other-repo children together: an unfinished one is listed as
  `<Project>/<id>` and fails a `done` epic, and "epic has no parent: children on disk" appears only
  when there is neither kind.
- `epic_remainders` includes the other-repo pairs.
- A new `warn` check, `epic_other_repos`, names unreadable projects.

Callers that pass no `cfg` (the campaign close audit) are unchanged.

### Next hints

`workflow._epic_needs_extend` adds other-repo children to the tally and to the "Breakdown lines but
no children" test, and returns true when `remainders(epic_id)` is not empty.

### Dashboard

`roadmap_view` loads `OtherRepos` once per build. For each epic it adds the other-repo children to
`epic_tally` and `_progress` (such a child counts as started when its status is `in-progress`) and
their remainders to `open_scope`, so `parts`, `closable` and the section follow. No element of the
page is added or moved; only the existing numbers and marks change. An unreadable project does not
block `closable`: unfinished ideas of the epic still do (SPEC-0737).

### Docs

`docs/specs/SCHEMA.md`, *Epics & sub-specs*: replace "The done rule, the ledger rollup and the epic
tallies count same-repo children only." with the rules above: what is counted, error against
warning, and the other-repo ledger lines.

## Alternatives considered

- **Always an error for an unfinished other-repo child.** A child added or reopened in another repo
  would turn this repo's gates red with nothing here to fix.
- **Add other-repo children to the epic line's own tally.** The committed ledger would depend on
  the state of other checkouts, and the freshness check would fail whenever one of them moved.
- **Use `identity.epic_members`.** It builds the whole identity index, which the linter does not
  need, and also counts ideas, which are not children in the done rule.

## Acceptance criteria

- [ ] With two temporary registered repos, the reader returns the child whose `parent` is the
      qualified value of the epic, with its open remainders, and returns nothing for a bare or
      differently qualified `parent` or for an equal spec number in the other repo.
- [ ] The reader identifies the project of a linked git worktree, reads a directory shared by two
      project names once, and lists an unreadable project in `unreadable` without raising.
- [ ] `tools/spec_lint.py` fails a change that sets an epic `done` while an other-repo child is
      unfinished or has an open remainder, and names `<Project>/<id>`.
- [ ] For an epic already `done` at the merge base, or without a merge base, the same findings are
      warnings and the run passes.
- [ ] A `done` epic whose local children were all rejected and which has a delivered child in
      another repo passes, both with that repo readable and with only the committed ledger line.
- [ ] `--write-ledger` writes one line per other project with a child, holding ids, statuses and
      counts and no titles, with no "no child specs yet" placeholder for that epic.
- [ ] The freshness check passes after a child's status changes in the other repo, and still fails
      when a local line of the block is stale.
- [ ] `--write-ledger` keeps the committed other-repo lines of a project it cannot read, and all of
      them when no other repo can be read.
- [ ] When `nightwright` or its config cannot be loaded, or the checkout is no registered project,
      lint errors are the same as without this change.
- [ ] `nw spec verify` (with and without `--file`) fails a `done` epic with an unfinished other-repo
      child, includes other-repo remainders, and warns `epic_other_repos` for an unreadable project.
- [ ] The next hint treats an epic with an unfinished other-repo child or an open other-repo
      remainder as needing extension, and no longer does so for Breakdown lines whose only children
      are delivered ones in another repo.
- [ ] The roadmap's `parts` and `progress` include other-repo children and remainders, `closable` is
      false while one is unfinished or open, and an unreadable project alone does not make it false.
- [ ] `docs/specs/SCHEMA.md` describes the new counting and no longer says that only same-repo
      children count.

## Test plan

- **Automated tests:**
  - New `tests/test_spec_children.py` (`pytestmark = pytest.mark.fast`), with temporary repos and a
    project registry (`tests/identity_fixtures.py` where it fits): children and remainders by exact
    qualified value, equal numbers in both repos, a linked worktree, a shared directory, an
    unreadable project.
  - `tests/test_spec_lint_epic_children.py`: closing change against already-done and no-base;
    all-rejected local children with a delivered other-repo child, readable and from the ledger
    line; the written lines; freshness after an other-repo change and with a stale local line;
    preserved lines; the fallback when the config cannot be loaded.
  - `tests/test_verify.py`: both entry points, the failing child, the remainders and the
    `epic_other_repos` warning; a call without `cfg` is unchanged.
  - `tests/test_workflow.py`: the next hint for an unfinished other-repo child, an open remainder,
    and delivered other-repo children only.
  - `tests/test_roadmap_view.py`: `parts`, `progress`, `closable` and the section of an epic with an
    other-repo child, and with an unreadable project.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.
- **Regression guard:** the existing tests of the named files; `python3 tools/spec_lint.py` exits 0;
  the project's gates pass.

## Rollout / migration

No data moves. Existing ledger blocks stay valid: other-repo lines appear at the next
`--write-ledger` on a machine that can read those repos, and their absence is not a finding.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
