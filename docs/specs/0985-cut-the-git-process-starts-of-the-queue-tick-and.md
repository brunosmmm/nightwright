---
id: SPEC-0985
title: Cut the git rev-parse process starts of the queue tick and the merge path
short_title: "Fewer git starts in the queue"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
kind: feature
source_idea: IDEA-2402
parent: none
---

## Context

`git rev-parse` is about half of the git processes that the queue's tests start. The idea's sample
(split from SPEC-0984) counted 19,746 `rev-parse` starts out of 40,040 subprocess starts, 25 to
30 s of 265 to 315 s.

Measured at `71bc452a` on `tests/test_agentic_queue.py`, `tests/test_agentic_queue_merge.py` and
`tests/test_agentic_spec_writer.py` (439 tests):

- with git's own trace (all git processes, test setup included): 19,507 git processes, 9,030 of
  them `rev-parse`;
- by caller, inside the test processes (8,789 `rev-parse` starts):

| Asks for | Main callers | Starts |
|---|---|---|
| does a local branch or the base exist, and at which commit (`--verify -q`) | `ordering_store._head` (1,802), `queue._campaign_spec_text` (1,094), `ordering_facts._diff` (695), `gitops.worktree_add` (226) | about 4,100 |
| where a rebase, merge or bisect marker would be (`--git-path`, one process per marker) | `gitops._git_path_exists` (960), `close._rebase_in_progress` (68) | about 1,030 |
| the commit of `HEAD` or of a branch (`--verify`, bare `HEAD`) | `queue` open, update and merge steps, `postcheck.step`, `codewatch.code_sha` / `code_changes`, `spec_write` | about 1,600 |
| the checkout's top and common folder, as two processes | `spec_numbers._resolve` | 1,008 |

Each of these answers is in a few small files of the repository.

## Goals / Non-goals

**Goals**

- The commit of `HEAD` or of a local branch, the existence of a local branch and the presence of
  an operation marker are answered without starting git, when the repository has the ordinary
  layout.
- Every answer is the one git would give at that moment. The queue does the same things as before.

**Non-goals**

- Caching an answer between calls or for the length of a tick. The queue moves refs inside a tick.
- A long-lived git helper process (`git cat-file --batch`).
- Object lookups (`<commit id>^{commit}`, `^{tree}`), upstream names and remote refs: git answers
  them as before.
- Speeding up the tests by other means (SPEC-0984 and the other parts of its split).

## Decision

A small reader reads HEAD, the loose ref files, `packed-refs` and the worktree's git folder
directly. It answers only what it can answer exactly as git would and otherwise declines, and the
caller then runs the same git command as today. Nothing is cached. The `gitops` helpers use it, and
the hot call sites that run `rev-parse` themselves use those helpers. `spec_numbers` asks git for
the top and the common folder in one process.

```nw-picture
part: Queue
picture: none
```

## Design

### The reader: `src/nightwright/agentic/gitrefs.py`

It imports nothing from nightwright and starts no process. `UNKNOWN` means "ask git".

- `dirs(repo) -> (gitdir, commondir) | UNKNOWN`. `repo/.git` is a folder, or a file
  `gitdir: <path>` (a linked worktree; a relative path is relative to `repo`). `commondir` is the
  content of `gitdir/commondir` when present, else `gitdir`. `gitdir/HEAD` must exist.
- `resolve(repo, ref) -> commit id | None | UNKNOWN`. `None` means the ref certainly does not
  exist. A `^{commit}` suffix is accepted and ignored for the forms below, which always name a
  commit.
  - `HEAD`: a detached id, or `ref: refs/heads/<name>` followed to that branch. An unborn branch or
    any other content is `UNKNOWN`.
  - `refs/heads/<name>`: the loose file in `commondir` first, then `packed-refs` (that order, so a
    concurrent `git pack-refs` cannot hide the ref). Absent from both is `None`.
  - a short name such as `main`: git tries `<name>`, `refs/<name>` and `refs/tags/<name>` before
    `refs/heads/<name>`. If any of the first three exists (loose or packed), or
    `refs/heads/<name>` does not, the answer is `UNKNOWN`.
- `marker(repo, name) -> Path | UNKNOWN`: `gitdir/<name>`, only for `rebase-merge`,
  `rebase-apply`, `CHERRY_PICK_HEAD`, `MERGE_HEAD`, `REVERT_HEAD`, `sequencer`, `BISECT_LOG` and
  `BISECT_START`.

It answers `UNKNOWN` when any of these holds:

- `GIT_DIR`, `GIT_COMMON_DIR`, `GIT_WORK_TREE` or `GIT_NAMESPACE` is set;
- `repo` has no `.git` of its own (a subfolder, a bare repository, no repository);
- `commondir/reftable` exists;
- the name is not a plain branch name (it holds a space, `~^:?*[` or a backslash, `..` or `@{`,
  is `@`, starts with `-` or `/`, ends with `/` or `.lock`), or a short name is 4 or more
  hexadecimal characters only (git could read it as a commit id);
- a file is a symbolic ref where an id is expected, holds neither 40 nor 64 hexadecimal
  characters, or cannot be read for a reason other than not existing.

Two differences from git remain, both only in a repository that other git commands already fail on
or that the queue never creates: the reader does not check that the object of a ref exists, and it
does not apply git's repository ownership check.

### `gitops`

- `branch_exists(repo, branch)`: the reader for `refs/heads/<branch>`; git on `UNKNOWN`.
- `ref_sha(repo, ref) -> str | None` (new): what `rev-parse --verify -q <ref>` prints, or None.
- `rev_parse(repo, ref)`: the reader's id when it has one. On `None` or `UNKNOWN` it runs git, so
  a missing ref raises the same `GitError` as today.
- `_git_path_exists`: the marker path from the reader; git on `UNKNOWN`.
- `worktree_add` uses `branch_exists`.

A timeout or a failure to start git can no longer happen for an answer the reader gives. Callers
keep their `GitError` handling for the fallback.

### Call sites

Those that already call `gitops.branch_exists` or `gitops.rev_parse` need no change; most of the
`queue` steps, `spec_write` and `suggest_check.base_for` are of this kind. The ones that run
`rev-parse` themselves for `HEAD` or a branch change as follows, keeping what each does on a miss:

- `ordering_store._head` uses `ref_sha` (`""` on a miss);
- `codewatch.code_sha` and `code_changes`, and `idea_link._ref_tip`, ask the reader first and keep
  their own git command, with its environment, timeout and error handling, for `UNKNOWN` (and for
  `None`, which is rare there);
- `close._rebase_in_progress` is replaced by `gitops.rebase_in_progress`;
- any other direct `rev-parse --verify` of `HEAD` or a local branch in the queue tick or the merge
  path that the implementer finds uses `ref_sha` or `rev_parse`.

`spec_numbers._resolve` runs one
`git rev-parse --show-toplevel --path-format=absolute --git-common-dir` and reads its two lines.

A test that fakes or counts a `rev-parse` call at one of these sites is moved to the helper. Its
assertion about what the queue does is not weakened.

## Alternatives considered

- **Cache `rev-parse` results per tick** - a commit or merge in the same tick would make the cache
  wrong, and every such place would need an invalidation.
- **One long-lived `git cat-file --batch-check` per repository** - it needs a lifecycle (restarts,
  removed worktrees, forks) to save less than reading two files.
- **One `git for-each-ref` per tick** - the same staleness, and it covers no `HEAD` or marker.

## Acceptance criteria

- [x] For each repository state listed in the Test plan, `gitrefs.resolve` gives what
      `git rev-parse --verify -q` gives, or `UNKNOWN`.
- [x] In a plain repository and in a linked worktree, `branch_exists` (present and missing branch),
      `ref_sha` and `rev_parse` of `HEAD` and of a present branch, and `rebase_in_progress`,
      `sequencer_in_progress`, `bisect_in_progress` and `operations_in_progress` start no git
      process, with loose and with packed refs.
- [x] With `GIT_DIR` set, from a subfolder, with a symbolic branch ref, with a tag of the base's
      name and in a reftable repository, the helpers return what git returns.
- [x] `rev_parse` of a missing ref raises `GitError` as before.
- [x] A ref moved, packed or deleted by git is seen by the next call in the same process.
- [x] `ordering_store._head`, `codewatch.code_sha`, `codewatch.code_changes`,
      `idea_link._ref_tip` and the close step's rebase check start no `git rev-parse` in a plain
      repository.
- [x] `spec_numbers._resolve` starts one `rev-parse` process and returns the same key, top and
      folder as before, in a repository, in a linked worktree and outside git.
- [x] Over the three test files of Context, the count of `git rev-parse` processes after the change
      is at most half of the count the same command gave before it (9,030 at `71bc452a`), and those
      files pass with no assertion about queue behavior removed or weakened.

## Test plan

**Automated tests**

- New `tests/test_agentic_gitrefs.py`, with `pytestmark = pytest.mark.fast`, on temporary
  repositories:
  - equivalence with git for: loose branch; packed branch; a loose ref newer than its packed line;
    missing branch; a branch and `HEAD` in a linked worktree, asked from both checkouts; detached
    `HEAD`; unborn `HEAD`; a tag named like the base; a symbolic branch ref; a hexadecimal branch
    name; a subfolder; a folder that is no repository; `GIT_DIR` set; a reftable repository
    (skipped when the installed git cannot create one);
  - no git process for the helpers and states of the second criterion (process starts made to
    fail);
  - markers during a conflicted rebase, merge, cherry-pick and a bisect, equal to the git-based
    answer;
  - refs moved, packed and deleted between two calls;
  - the call sites of the sixth criterion, and the one process of `spec_numbers._resolve`.
- Unchanged behavior: `tests/test_agentic_queue.py`, `tests/test_agentic_queue_merge.py`,
  `tests/test_agentic_spec_writer.py`, `tests/test_agentic_gitops.py`,
  `tests/test_agentic_codewatch.py`, `tests/test_agentic_close.py`,
  `tests/test_agentic_idea_link.py` and `tests/test_spec_numbers.py` pass.
- `python3 tools/test_tiers.py --check` exits 0.

**Manual verification** (the count of the last criterion)

Run once before editing any source file and once after, and record both totals (all git processes
and `rev-parse`) under `### Test record`:

```bash
t=$(mktemp -d)
GIT_TRACE2_EVENT="$t" uv run pytest -q -n 8 tests/test_agentic_queue.py \
  tests/test_agentic_queue_merge.py tests/test_agentic_spec_writer.py
python3 -I -c 'import os, sys
d = sys.argv[1]; f = os.listdir(d)
n = sum(b"\"name\":\"rev-parse\"" in open(os.path.join(d, x), "rb").read() for x in f)
print("git", len(f), "rev-parse", n)' "$t"
```

**Regression guard:** the existing test files above; the queue's gates run the rest.

### Test record (2026-12-29)

Manual count, same command before and after (439 passed both times):

| | all git processes | `rev-parse` |
|---|---|---|
| before any source edit | 19,477 | 9,000 |
| after | 11,612 | 1,136 |

Run and passing: the three files above; `tests/test_agentic_gitrefs.py`,
`tests/test_agentic_gitops.py`, `tests/test_agentic_codewatch.py`, `tests/test_agentic_close.py`,
`tests/test_agentic_idea_link.py` and `tests/test_spec_numbers.py`;
`python3 tools/test_tiers.py --check`. The affected tests of the tiers were left to gating.
The only change to an existing test moves `tests/test_agentic_close.py` from the removed
`close._rebase_in_progress` to `gitops.rebase_in_progress`, with the same assertion.

Tests by criterion, all in `tests/test_agentic_gitrefs.py` unless named:

- AC1: `::test_loose_branches`, `::test_packed_branches`,
  `::test_a_loose_ref_wins_over_its_older_packed_line`, `::test_a_missing_branch`,
  `::test_a_linked_worktree_from_both_checkouts`, `::test_detached_head`, `::test_unborn_head`,
  `::test_a_tag_named_like_the_base`, `::test_a_symbolic_branch_ref`,
  `::test_hexadecimal_branch_names`, `::test_a_subfolder_and_no_repository`,
  `::test_git_environment_variables`, `::test_a_reftable_repository`,
  `::test_a_ref_under_refs_comes_before_the_branch_of_its_name`,
  `::test_a_file_in_the_git_folder_comes_before_the_branch_of_its_name`
- AC2: `::test_the_helpers_start_no_git_process`, `::test_markers_during_an_operation`
- AC3: `::test_the_helpers_return_what_git_returns`
- AC4: `::test_rev_parse_of_a_missing_ref_raises_as_before`
- AC5: `::test_refs_moved_packed_and_deleted_between_calls`
- AC6: `::test_ordering_reads_the_base_head_without_git`,
  `::test_codewatch_reads_head_without_git`, `::test_idea_link_reads_a_ref_tip_without_git`,
  `::test_the_close_rebase_check_starts_no_rev_parse`
- AC7: `::test_spec_numbers_resolves_with_one_process`, `::test_spec_numbers_outside_git`
- AC8: the manual count above

### As shipped

- `gitrefs.known(repo, ref)` returns the id or None (ask git). `rev_parse` uses it, and so do the
  sites that keep their own git command for its error handling: `codewatch`, `idea_link._ref_tip`,
  the base and branch checks of `gate_jobs`, and the base lookup of `remote_gates`.
- `orders._done_commits`, `ordering_history._base_in` and `gitops.restore_branch` use `ref_sha`.
- The reader also answers `UNKNOWN` in cases the Design does not list: a missing
  `refs/heads/<name>` that git would find under another spelling (such as
  `refs/heads/refs/heads/<name>`), a symbolic link as a ref or `HEAD`, a `packed-refs` without its
  last newline, and more names git refuses (control characters, `//`, a part starting with `.`,
  a trailing `.`).
- Unchanged: plain `rev-parse HEAD` (no `--verify`) in `packet`, the code watcher and the runner
  start, and the `main_dirty` operator commands.

## Rollout / migration

No stored data changes. The queue picks the code up at its next restart.

## Split remainders

- IDEA-2405 — Cut the other git process starts of the queue tick and the merge path — `worktree list`, `diff`, `symbolic-ref`, `ls-tree` and `for-each-ref` were 1,833, 1,035, 749, 697 and 696 of the 17,986 git starts counted inside the test processes of three queue test files; lower the ones that can go without changing what the queue does (needs: this)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass; the two counts are recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
