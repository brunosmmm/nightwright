---
id: SPEC-0987
title: Cut the other git process starts of the queue tick and the merge path
short_title: "Fewer worktree, diff and ref git calls"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
kind: feature
source_idea: IDEA-2405
parent: none
depends_on: [SPEC-0985]
---

## Context

[SPEC-0985](./0985-cut-the-git-rev-parse-process-starts-of-the.md) answers ref and marker lookups
from the repository's files (`agentic/gitrefs.py`) and cut most `git rev-parse` starts. Five other
subcommands remain frequent.

Measured at `e27b3b53` inside the test processes of `tests/test_agentic_queue.py`,
`tests/test_agentic_queue_merge.py` and `tests/test_agentic_spec_writer.py` (439 tests):

| Command | Starts | Main callers (starts) | What they ask |
|---|---|---|---|
| `worktree` | 1,832 | `gitops.worktree_for_branch` (about 760), `gitops.main_checkout` (324), `spec_numbers._worktree_paths` (369), `idea_link` (about 50); `worktree add` and `remove` (about 240) | which checkouts exist and what each has checked out |
| `diff` | 1,034 | `ordering_facts._diff` (466), `spec_write.changed_paths` (444), `spec_write.commit_staged` (66) | changed paths |
| `symbolic-ref` | 749 | `gitops.current_branch` and `head_ref` (about 570), `spec_numbers._own_refs` (123), `idea_link._symbolic_head` (45) | the branch `HEAD` is on |
| `ls-tree` | 697 | `ordering_facts._base_files` (679) | the files of the base commit |
| `for-each-ref` | 696 | `spec_numbers._scan_refs` (651), `spec_numbers.unmerged_heads` (28) | every local and remote-tracking ref |

In the same run:

- of 466 `ordering_facts._diff` diffs, 305 compared a commit with itself, and only 101 distinct
  pairs of different commits existed;
- the 679 base listings asked about 243 distinct combinations of repository and commit;
- half of the `changed_paths` diffs compare `head_before` with `HEAD`, which is empty whenever the
  writer did not commit.

## Goals / Non-goals

**Goals**

- The list of worktrees, the branch of `HEAD` and the list of local and remote-tracking refs are
  answered without starting git, when the repository has the ordinary layout.
- A diff or file listing whose answer is fixed by commit ids is not asked of git again, and a diff
  of a commit with itself is not asked at all.
- The queue does the same things as before.

**Non-goals**

- Keeping an answer that a ref, a worktree or a file can change. Those are read on every call.
- Reading git objects. A diff between different commits and a tree listing still come from git the
  first time.
- Diffs of the working tree or the index (the rest of `changed_paths`, `commit_staged`,
  `commit_all`): only git knows them exactly.
- `git worktree add` and `remove`, and `idea_link`'s `ls-tree` that builds a commit: they change the
  repository or feed a change to it.
- `for-each-ref --no-merged` (`spec_numbers.unmerged_heads`), which needs the commit graph, and the
  few starts of `remote_personas.prune_refs` and the persona context.
- A long-lived git helper process.

## Decision

The reader of SPEC-0985 also answers which branch `HEAD` is on, which local and remote-tracking refs
exist and which worktrees there are. It declines whenever it cannot answer exactly as git would, and
the caller then runs the same command as today. The ordering facts keep the base's file list and a
branch's changed paths under the commit ids they were computed from, and two diffs that are empty
because both sides are one commit are skipped.

```nw-picture
part: Queue
picture: none
```

## Design

### Three more reader functions (`src/nightwright/agentic/gitrefs.py`)

Each reads on every call, starts no process and returns `UNKNOWN` under the conditions of SPEC-0985
(git environment variables, no `.git` of its own, reftable, an unreadable or unexpected file, a
symbolic link).

- `head_ref(repo) -> str | None | UNKNOWN`: the full ref `HEAD` names, None when detached. An unborn
  branch answers its ref, as `git symbolic-ref -q HEAD` does. `UNKNOWN` when `HEAD` names something
  outside `refs/heads/` or that branch is itself a symbolic ref.
- `refs(repo) -> list[tuple[str, str]] | UNKNOWN`: `(refname, id)` of `refs/heads/` and
  `refs/remotes/`, sorted by name as `for-each-ref` sorts them. Loose files are read before
  `packed-refs`, a loose ref wins over its packed line, `*.lock` files are ignored and symbolic
  `…/HEAD` refs are left out (the one caller drops them). Any other symbolic ref, or a name git
  refuses, is `UNKNOWN`.
- `worktrees(repo) -> list[dict] | UNKNOWN`: the same dicts as `gitops.worktree_list` (`path`,
  `head`, `branch`, `bare`, `detached`, `locked`, `prunable`). The main checkout comes first (the
  parent of the common folder), then the folders of `worktrees/` sorted by path. `path` comes from
  the entry's `gitdir` file (a relative one is relative to the entry), `branch` and `detached` from
  its `HEAD`, `locked` from its `locked` file; `prunable` is set for an unlocked entry whose `.git`
  target does not exist. `UNKNOWN` when the common folder is not named `.git`, has a
  `config.worktree`, or has a `config` that sets `core.bare` to true, sets `core.worktree` or
  includes another file; when an entry lacks a readable `gitdir` or `HEAD`; or when a `HEAD` does
  not resolve to a commit.

### Users of the reader

Each asks the reader first and keeps its own git command, with its error handling, for `UNKNOWN`:

- `gitops.worktree_list`, and `gitops.worktree_for_branch`, which then uses it;
- `gitops.head_ref` and `gitops.current_branch`. The short name is taken from the reader only when
  none of `<name>`, `refs/<name>`, `refs/tags/<name>`, `refs/remotes/<name>` and
  `refs/remotes/<name>/HEAD` exists, because git then prints a longer one;
- `spec_numbers._worktree_paths`, `_scan_refs` and the branch half of `_own_refs` (the import of
  the reader is lazy, as the other `agentic` imports there are);
- `idea_link._symbolic_head`, `_repo_worktree_roots` and `_nw_backlog_checked_out`.

### Answers fixed by commit ids

- `ordering_facts._base_files`: when `gitrefs.known` gives the base's id, list that id and keep the
  successful result under `(repo, id)`, at most 64 entries. A failed listing is not kept.
- `ordering_facts._diff`: when the reader gives both ids, equal ids answer `[]`. Otherwise diff the
  two ids (not the names) and keep the successful result under `(repo, base id, branch id)`, at most
  256 entries. A failure is not kept.
- `spec_write.changed_paths`: skip the `head_before`..`HEAD` diff when the reader's `HEAD` equals
  `head_before`.

When the reader has no id, each runs exactly as today. The kept values live in the process only.
A caller's change to a returned list or set must not change the kept value.

Known differences: a kept diff or listing does not follow a later change of `diff.orderFile` or
`diff.ignoreSubmodules`, a replace ref or graft, or the deepening of a shallow clone, until the
process restarts. The queue does none of these.

A test that fakes or counts one of these commands is moved to the helper. Its assertion about what
the queue does is not weakened.

## Alternatives considered

- **Keep each command's output for one tick** - a merge or a new worktree in the same tick would
  make it wrong.
- **Compare trees by reading git objects in Python** - it would need pack and delta decoding to save
  the roughly 100 distinct diffs that remain.
- **Only the reader, no kept values** - leaves about 1,100 `diff` and `ls-tree` starts, most of them
  asking the same question again.

## Acceptance criteria

- [x] For each repository state listed in the Test plan, `gitrefs.head_ref`, `refs` and `worktrees`
      give what `symbolic-ref`, `for-each-ref` (without its symbolic `…/HEAD`
      lines) and `worktree list --porcelain` give, or `UNKNOWN`.
- [x] In a plain repository and in a linked worktree, `gitops.worktree_list`,
      `worktree_for_branch`, `main_checkout`, `head_ref` and `current_branch`,
      `spec_numbers._worktree_paths`, `_scan_refs` and the branch half of `_own_refs`, and the three
      `idea_link` helpers start no `worktree`, `symbolic-ref` or `for-each-ref` process.
- [x] Where the reader declines, those helpers return what git returns, and they fail as before when
      git fails.
- [x] A branch switched, a ref created or deleted and a worktree added, locked, removed or deleted
      from disk by git is seen by the next call in the same process.
- [x] `ordering_facts` starts no diff for a branch at the base's commit, one diff and one listing
      for repeated calls on the same commits, and new ones after the base or the branch moves. A
      failed command is asked again by the next call.
- [x] `spec_write.changed_paths` reports the same paths as before both when the writer committed and
      when it did not, and starts no `head_before`..`HEAD` diff in the second case.
- [x] Over the three test files of Context, the `worktree`, `diff`, `symbolic-ref`, `ls-tree` and
      `for-each-ref` processes together are at most half of the count the same command gave before
      the change, and those files pass with no assertion about queue behavior removed or weakened.

## Test plan

**Automated tests**

- Extend `tests/test_agentic_gitrefs.py` (it keeps its one `fast` marker), on temporary
  repositories:
  - equivalence with git, from the main checkout and from a linked worktree, for: attached,
    detached and unborn `HEAD`; a tag and a remote ref named like the branch; loose, packed and
    remote-tracking refs, a loose ref newer than its packed line, a symbolic `origin/HEAD` and
    another symbolic ref; worktrees that are locked, deleted from disk (prunable), detached and in
    a conflicted rebase; a bare repository, a separate git folder, `core.worktree`, `GIT_DIR` set
    and a reftable repository (skipped when the installed git cannot create one);
  - no process of the three commands for the helpers of the second criterion (process starts made
    to fail);
  - the fallback and the error of the third criterion, and the changes between two calls of the
    fourth;
  - the process counts of the fifth and sixth criteria, including a failed command asked again and
    a mutated result not changing the next one.
- Unchanged behavior: `tests/test_agentic_queue.py`, `tests/test_agentic_queue_merge.py`,
  `tests/test_agentic_spec_writer.py`, `tests/test_agentic_gitops.py`,
  `tests/test_agentic_idea_link.py`, `tests/test_idea_link.py`, `tests/test_spec_numbers.py`,
  `tests/test_order_scout_integration.py` and `tests/test_order_history.py` pass.
- `python3 tools/test_tiers.py --check` exits 0.

**Manual verification** (the count of the last criterion)

Run once before editing any source file and once after, and record both counts per command under
`### Test record`:

```bash
t=$(mktemp -d)
GIT_TRACE2_EVENT="$t" uv run pytest -q -n 8 tests/test_agentic_queue.py \
  tests/test_agentic_queue_merge.py tests/test_agentic_spec_writer.py
python3 -I -c 'import os, sys
d = sys.argv[1]
data = [open(os.path.join(d, x), "rb").read() for x in os.listdir(d)]
c = {n: sum(b"\"name\":\"%s\"" % n.encode() in x for x in data)
     for n in ("worktree", "diff", "symbolic-ref", "ls-tree", "for-each-ref")}
print(c, "sum", sum(c.values()))' "$t"
```

**Regression guard:** the existing test files above; the queue's gates run the rest.

### Test record (2026-12-29)

Counts of the last criterion (439 tests of the three files of Context, all passing each time):

| Command | Before | After |
|---|---|---|
| `worktree` | 1,832 | 323 |
| `diff` | 1,035 | 449 |
| `symbolic-ref` | 749 | 0 |
| `ls-tree` | 697 | 255 |
| `for-each-ref` | 696 | 45 |
| sum | 5,009 | 1,072 (21%) |

A second run after the change gave 1,082. The three files were not edited.

Passed:

- `uv run pytest -q tests/test_agentic_gitrefs.py` (160);
- with `-n 8`: `tests/test_agentic_gitrefs.py`, `test_agentic_gitops.py`,
  `test_agentic_idea_link.py`, `test_idea_link.py`, `test_spec_numbers.py`,
  `test_order_scout_integration.py`, `test_order_history.py`, `test_agentic_queue_gc.py`,
  `test_backlog.py` (471, before the last 4 cases were added to the first file);
- `python3 tools/test_tiers.py --check` (exit 0).

The affected tests and the other suites were left to gating.

Tests by criterion, all in `tests/test_agentic_gitrefs.py`:

- AC1: `::test_the_readers_answer_as_git`, `::test_worktrees_states_are_the_expected_ones`,
  `::test_an_unborn_branch`, `::test_head_on_a_symbolic_branch_or_outside_heads`,
  `::test_repositories_the_readers_decline`,
  `::test_a_reftable_repository_declines_the_new_readers`,
  `::test_a_configuration_that_can_change_the_worktree_list`,
  `::test_a_core_bare_that_is_false`, `::test_a_worktree_entry_that_cannot_be_read`,
  `::test_a_relative_worktree_entry`, `::test_a_ref_that_cannot_be_listed`,
  `::test_a_symlinked_head_or_worktree_link`
- AC2: `::test_the_helpers_start_no_worktree_or_ref_process`,
  `::test_a_checked_out_backlog_branch_is_seen_without_git`
- AC3: `::test_the_helpers_ask_git_where_the_reader_declines`,
  `::test_the_helpers_fail_as_before_outside_git`, `::test_a_short_name_git_lengthens`
- AC4: `::test_changes_between_two_calls_are_seen`
- AC5: `::test_a_branch_at_the_base_starts_no_diff`,
  `::test_a_diff_and_a_listing_are_asked_once_for_the_same_commits`,
  `::test_a_failed_diff_or_listing_is_asked_again`,
  `::test_a_base_without_an_id_is_asked_every_time`
- AC6: `::test_changed_paths_diffs_head_only_when_it_moved`
- AC7: the counts above

### As shipped

- `gitrefs` has a fourth function, `short_branch(repo)`, for `gitops.current_branch`: the rule
  about longer short names lives beside the ref lookups it needs.
- A repository `config` with a line ending in a backslash is declined too, since a continued value
  could hide a section header.
- `changed_paths` with `head_before="HEAD"` (two callers in the queue) still runs its second diff,
  as the Design compares the reader's commit id with `head_before`.
- Two existing tests moved to the helpers: `tests/test_spec_numbers.py` counts `_scan_refs` calls
  instead of `for-each-ref`, and the publish-refusal test of `tests/test_idea_link.py` makes the
  reader decline so that its failing `worktree list` is still reached.

## Rollout / migration

No stored data changes. The queue picks the code up at its next restart.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass; the two counts are recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
