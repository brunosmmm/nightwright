---
id: SPEC-0732
title: "nw spec status finds a spec that is only on a campaign branch"
short_title: "Spec status finds branch-only specs"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
source_idea: IDEA-1770
parent: SPEC-0676
tags: [cli, specs]
---

## Context

A spec written by a campaign exists only in that campaign's worktree and on its `nw/*` branch until
the merge. `nw spec status SPEC-NNNN` resolves the id with `resolve_in_scope`
(`src/nightwright/spec_scope.py`), which reads the registered specs directory, or the checkout of
the scoped project. So it answers "no spec file found" for a spec that the queue, the dashboard and
the roadmap already name. [SPEC-0677](./0677-one-checked-record-of-project-epic-idea-spec-and.md)
left this out as a split remainder.

## Goals / Non-goals

**Goals**
- `nw spec status` answers for a spec that is only in a live campaign worktree or on an `nw/*`
  branch of the same project, and says where it found it.
- It never writes to such a copy.

**Non-goals**
- Changing the answer for a spec that the present lookup finds, even when a campaign branch holds a
  newer status.
- Remote-tracking branches, and branches not named `nw/*`.
- Outbound ids (`PROJ-NNNN`).
- Any other command that takes a spec id.

## Decision

The present lookup runs first and is unchanged. Only when it fails for a bare `SPEC-NNNN`, the
command looks in the same project's live campaign worktrees and local `nw/*` branches. A hit reports
`branch` and `campaign`, and `--set` on it is refused.

## Design

### Lookup

In `spec_scope.py`:

`find_on_campaigns(cfg, spec_id, *, campaign=None, cwd=None) -> dict | None`, returning
`{"path", "text", "branch", "campaign"}`. It returns `None` for an id that is not bare.

**Project** — the same scope that `foreign_scope_path` applies: the project of a live non-internal
campaign named by `$NW_CAMPAIGN`; else the non-internal project whose checkout holds `cwd`; else
`INTERNAL_PROJECT`. No other project's campaigns or branches are read.

**Repository and specs directory** — for `INTERNAL_PROJECT`, the git checkout of the registered
specs directory and that directory's path relative to its top. For another project,
`project.project_root` and `SPEC_DIR_REL`. Outside git there are no branches to search, and only the
worktrees are searched.

**Places** — the file is matched by spec number, as `_find_spec` does.
- *Worktree:* `repo.worktree` of each non-terminal campaign of the project
  (`store.list_campaigns`). The working-tree copy is read, committed or not. A missing directory is
  skipped.
- *Branch:* each `refs/heads/nw/*` of the repository, newest commit first. File names come from
  `spec_numbers._read_trees`, the text from `git show <sha>:<rel path>`. No checkout, no fetch.

A campaign **owns** the id when its `spec_id`, `spec.id` or a `split.parts[].spec_id` equals it. A
branch belongs to the campaign of the project (terminal ones included) whose `repo.branch` is that
branch.

**Choice** — every worktree forked from a base that has the file also carries it, so the hits are
ranked: (1) the worktree of an owning campaign, (2) the branch of an owning campaign, (3) another
live worktree, (4) another branch. The first non-empty rank decides, and within it the first hit
(newest campaign for worktrees, newest commit for branches). If the hits of that rank have
different file names, the number is used twice: raise `ValueError` naming each file name with its
branch and campaign.

**Result** — `path` is the file's absolute path for a worktree hit and `<branch>:<rel path>` for a
branch hit. `branch` is the campaign's `repo.branch` or the ref's short name. `campaign` is the
campaign id, or `None` for a branch with no campaign record.

### Command

`spec_status_cmd` (`cli.py`):

1. `resolve_in_scope` as today. On success, nothing changes, `--set` included. This also covers the
   campaign-scoped path that `foreign_scope_path` already returns inside a project campaign.
2. On `ValueError`, call `find_on_campaigns`. If it returns `None`, raise the original error with
   `; not on a live campaign worktree or nw/* branch either` appended for a bare id.
3. On a hit with `--set`, exit non-zero and write nothing:
   `SPEC-NNNN is only on branch <branch> (campaign <id>|no campaign); --set does not write there`.
4. On a hit without `--set`, read `status` and `updated` from `text`. `specs.py` gains
   `spec_status_text(text)`, which `spec_status(path)` then calls.

Text output: `SPEC-NNNN  <status>  branch <branch> · campaign <id>` (`no campaign` when there is
none), printed without wrapping or markup interpretation.

`--json` stays `nw.spec.status.v1` and gains `branch` and `campaign`, always present, both `null`
when the present lookup found the spec.

The command's help text states the fallback and the `--set` refusal.

## Alternatives considered

- **Change `resolve_spec_path` or `resolve_in_scope`** — every command that writes to a spec would
  then reach into campaign worktrees.
- **Branches only** — a spec being written is not committed yet, and the worktree has the newer text.
- **Prefer a campaign's copy over the checkout's** — changes today's answers and `--set`.

## Acceptance criteria

- [x] A spec that is only in a live campaign's worktree, committed or not, is reported with its
      status, `updated`, the campaign's branch and the campaign id.
- [x] A spec that is only committed on an `nw/*` branch is reported with path
      `<branch>:docs/specs/…`, the branch, and the campaign id, or `no campaign` / `null` when no
      campaign record has that branch.
- [x] A spec that the present lookup finds gives the same status and path as before, `--set` still
      writes it, and `--json` has `branch: null` and `campaign: null`.
- [x] `--set` on a spec found by the fallback exits non-zero, names the branch and campaign, and
      leaves the worktree file and the branch unchanged.
- [x] A campaign or branch of another project holding the same number is never reported, both from
      the internal checkout and from a project checkout.
- [x] An owning campaign's copy wins over another live worktree or branch that also carries the
      file.
- [x] Different file names for one number in the deciding rank are refused, naming each with its
      branch and campaign.
- [x] A spec found nowhere still fails with the present message, plus the appended note.
- [x] `nw spec status --help` names the fallback and the refusal.

## Test plan

- **Automated tests:** extend `tests/test_spec_status.py` (its one marker stays
  `pytestmark = pytest.mark.fast`). The fixture is a temporary git repository as the specs
  repository, a second one registered as another project, campaign `state.json` files in a temporary
  data directory, and real `git worktree add` branches under `nw/`. `NW_CAMPAIGN` is unset. Cases,
  through `CliRunner`, text and `--json`:
  - live worktree hit, uncommitted and committed;
  - branch-only hit for a terminal campaign, and for a branch with no campaign record;
  - checkout hit with `null` fields and a working `--set`;
  - `--set` refused on a worktree hit and on a branch hit, with file bytes and branch head
    unchanged;
  - project separation in both directions;
  - the owner outranking a newer non-owning worktree and branch;
  - two owners with different file names refused;
  - not found anywhere, and `--help`.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** with a campaign whose new spec is not merged, run
  `uv run nw spec status SPEC-NNNN` and `--json` from the main checkout and compare the branch and
  id with `nw campaign show`. Run `--set in-progress` and see it refused.
- **Regression guard:** the present cases in `tests/test_spec_status.py` pass unchanged.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_spec_status.py tests/test_spec_scope.py tests/test_rich_output_guard.py
  tests/test_test_waits.py`: 76 passed. The earlier cases in `tests/test_spec_status.py` are unchanged.
- `python3 tools/test_tiers.py --check`: exit 0.
- Manual, against the live campaign `IDEA-1769-20261227-87cd` (unmerged SPEC-0729), with
  `NW_CAMPAIGN` unset: `uv run nw spec status SPEC-0729` and `--json` gave the branch and id that
  `nw campaign show` gives; `--set in-progress` exited 1 and the file's sha256 was unchanged. Run from
  this campaign's worktree, not from the main checkout, which a campaign run does not use.
- The affected tests and the no-regressions check were left to the queue's gates.
- After review, added cases for `$NW_CAMPAIGN` project selection, a lower-rank copy under another
  file name, the order within and between the non-owner ranks, a terminal campaign's leftover
  worktree and an outbound id: `uv run pytest -q tests/test_spec_status.py`, 34 passed.

### As shipped

As designed. One worktree or branch holding two files of the same number contributes the first by
name, as `_find_spec` does.

## Rollout / migration

One change to the command; no stored data moves.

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
