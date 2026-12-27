---
id: SPEC-0774
title: "A correct conflict resolution is accepted when the campaign branch holds a merge commit"
short_title: "Resolver check handles merge commits"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
source_idea: IDEA-1859
parent: SPEC-0651
tags: [agentic, queue, resolver]
---

## Context

`verify_resolution` (`src/nightwright/agentic/gitops.py:576`) requires every commit of
`git rev-list fork..pre_head` to be accounted for after the resolver's rebase. That list includes
merge commits. A rebase never replays a merge commit, and `range-diff` and `git cherry` ignore it.
The last test left is whether its diff against its first parent reverse-applies to `HEAD`. That
diff holds everything the merge brought in, so it often fails. The attempt is then rejected with
`campaign commit <sha> (Merge main into …) is missing after the resolution`.

On 2026-12-27, BOARDWRIGHT-0007-20261226-6a90 had two resolver runs (014, 015) rejected for merge
commit 13512970a3 and parked `rebase_conflict`. The second had re-applied the merge's own change in
commit 435bcf5. That merge held a real change (the Unrouted toggle in the place test) found nowhere
else, so merge commits cannot simply be skipped.

## Goals / Non-goals

**Goals**
- A merge commit that added nothing beyond the automatic merge is accounted for.
- A change a merge commit made itself must be in the result; a lost one is named with its files.
- The resolver is told about such changes before its first attempt.
- Ordinary commits are checked as before.

**Non-goals**
- Making branch updates rebase (IDEA-1858).
- Checking a rebase that no resolver performs (a conflict-free close or resume rebase). The idea
  concerns the rejected resolution.

## Decision

Verification treats a merge commit separately. Its **own change** is the difference between the
automatic merge of its two parents and the tree it committed. Only the part of that change the
branch still carried at `pre_head` has to be present at `HEAD`, compared line by line so that moved
context and a port in a separate commit both count. The resolver brief lists the same changes.

## Design

### Own change (`gitops.py`)

New `merge_own_change(worktree, merge, pre_head)`, for a commit with exactly two parents:

- The automatic tree is the first line of
  `git -c merge.conflictStyle=merge merge-tree --write-tree <p1> <p2>`, with full shas. Exit 0 and
  1 (conflicts) are both valid; any other exit raises `GitError` (fail closed). This is what
  `git show --remerge-diff` computes, through plumbing whose output is stable.
- The diff from that tree to the merge's tree is read with output options pinned as in
  `_commit_patch`, plus `--no-renames`. No difference means no own change.
- Each changed text path yields **line items**. For each distinct line of its diff, let `A` be the
  number of times it occurs in the automatic tree's version of the file and `M` the number in the
  merge's version. `M > A` is a `+` item, `M < A` a `-` item, and `M == A` no item. Two kinds of
  line never give an item:
  - a **marker line** `merge-tree` wrote: `<<<<<<< ` or `>>>>>>> ` followed by a parent sha,
    optionally followed by `:<path>` (rename conflicts), or `=======`;
  - a line without a letter or digit.
- **Entry items** exist only for a binary path (a tree holds it when the path has the merge's mode
  and blob), a deletion (the path is absent; a deleted file has no line items), a mode change (the
  path has the merge's mode; the blob is not compared) and an added empty file (the path exists). A
  text path whose only differences are marker lines, or lines without a letter or digit, has no
  item. A conflict resolved by keeping both sides therefore asks for nothing: each side is already
  covered, by the check of the campaign commits and by the target being an ancestor of `HEAD`.
- A path whose mode and blob in a tree equal the merge's holds all its items. To follow a file that
  was renamed later, each path is looked up in a tree through the renames of
  `git diff -M --name-status <merge> <tree>`.
- It returns only the items `pre_head` holds, each with its `A` and `M`: a `+` item when the line
  occurs at `pre_head` at least `M` times, a `-` item when at most `M` times. An item the branch
  itself rewrote after the merge is left out: the commit that rewrote it is checked in its own
  right.

A conflicted merge's own change is its conflict resolution, so it is covered. A choice that leaves
the automatic tree unchanged (for example keeping the modified file in a modify/delete conflict)
is not an own change, as with `--remerge-diff`.

### What `HEAD` must hold

The merge's version sits on the old base, so at `HEAD` a line item is judged against the rebase
target. `verify_resolution` passes `target_sha` to this check. With `T` the line's count in the
file at `target_sha` (0 if the file is absent) and `H` the count at `HEAD`:

- a `+` item holds when `H >= min(M, T + (M - A))`;
- a `-` item holds when `H <= max(M, T - (A - M))`.

So a copy of the same line that the target removed or added elsewhere in the file does not reject a
correct port. Entry items are tested at `HEAD` as defined above.

### Verification

In the loop over `old_commits`, a commit with two or more parents takes this branch and never
reaches the pairing, empty or first-parent patch steps, and is never added to the revert guard's
list:

1. Two parents, and `HEAD` holds every item (or there is none): it goes into `absorbed`.
2. Otherwise, if the resolver declared it in `dropped_commits` (only honored when the close
   re-gates, SPEC-0259): it goes into `superseded` with the reason.
3. Otherwise it fails with
   `merge commit <sha10> (<subject>) made changes of its own that are missing after the
   resolution: <path>: <+|-><line>; …`. Every file with a lost item is named, up to 10 and then a
   count. At most 3 lost lines are quoted, each cut at 80 characters; an entry item is quoted as
   `<path> (file content, mode or deletion)`.

A merge with more than two parents cannot be analysed: unless declared, it fails with
`merge commit <sha10> (<subject>) has <n> parents and cannot be checked`.

A commit that ports the change is a new commit (`extra`). A later commit that undoes it is caught
by the same check, since `HEAD` then lacks the items. `commit_files` returns the own-change paths
for a two-parent merge, so a declared merge reports its files.

A merge can have removed what an earlier campaign commit `c` added, for example by resolving a
conflict to main's side. The rebase replays `c`, and the port removes it again, which the revert
guard (`gitops.py:646`) would reject as `extra commit … reverts campaign commit …`. So the revert
guard skips campaign commit `c` when `c`'s own patch forward-applies to `pre_head` and does not
reverse-apply to it: the branch had already undone it, so undoing it again loses nothing. Every
other campaign commit stays guarded.

### Resolver brief

`resolve_context` (`src/nightwright/agentic/personas.py:866`) adds `merge_changes`: for each merge
commit in `fork..pre_head` for which `merge_own_change` returns items, its sha, subject, files and
own-change diff, cut with `_cut` at `_RESOLVE_DIFF_MAX_LINES`. An octopus merge is listed by sha
and subject.

`personas/conflict_resolver.md` gets a section "Changes made by merge commits" with
`{{merge_changes}}`. It says that a rebase drops merge commits, that each listed change must be
ported onto the rebased branch (in a replayed commit or a new one), and that `dropped_commits` is
for a change the target made obsolete. Where a merge removed what an earlier campaign commit added,
it says to replay that commit without emptying it and to remove the change in a later commit. The
sentence "Every commit of the campaign must survive the rebase" is qualified to match.

## Alternatives considered

- **Skip merge commits** — loses a real change silently, as BOARDWRIGHT-0007 would have.
- **Reverse-apply the own-change patch to `HEAD`** — rejects a correct port whenever a neighbouring
  line differs on the new base. Line items accept it. Their cost is that they count lines and do
  not place them. A change that only moves or re-punctuates lines is not checked. A lost `+` line
  can pass when the target brought another copy of it. A correct port is still rejected when the
  same resolution's other commits add or remove copies of the line; `dropped_commits` is the way
  out. The full gates still run on the result.
- **Compare line counts with the merge's version alone** — rejects a correct port when the target
  removed or added another copy of a common line.
- **Parse `git show --remerge-diff`** — its output is documented as subject to change.
- **`git rebase --rebase-merges`** — re-creates the merge but not the change it made itself.

## Acceptance criteria

- [x] A resolution of a branch holding a merge of main that added nothing of its own is verified,
      and the merge is listed in `absorbed`.
- [x] A merge with its own change passes when the change is ported in a separate commit, also when
      the surrounding lines differ on the new base, and when the target removed or added another
      copy of a changed line elsewhere in the same file.
- [x] The same resolution without the port fails; the message names the merge's sha, subject,
      every affected file and a lost line.
- [x] A conflicted merge's resolution that wrote a new line or took one side is checked the same
      way: kept passes; the new line lost, or the discarded side back, fails.
- [x] A conflicted merge's resolution that kept both sides passes after the target changed another
      part of the same file.
- [x] A removal made by a merge fails when the removed line is back at `HEAD`.
- [x] A merge that removed an earlier campaign commit's change passes when the removal is ported in
      a separate commit.
- [x] A change of a merge that a later campaign commit rewrote does not have to reappear.
- [x] A merge's change to a file the target renamed passes when ported to the new path.
- [x] A lost deletion or binary change made by a merge fails.
- [x] A lost merge change declared in `dropped_commits` is accepted as `superseded` with its files
      when the close re-gates, and fails when it does not.
- [x] An undeclared octopus merge fails with the parent count.
- [x] The resolver prompt lists each merge commit with its own change, with files and diff, and
      lists no merge that added nothing.
- [x] The existing checks of ordinary commits (dropped, swapped, reverting extra, absorbed) behave
      as before.

## Test plan

- **Automated tests:** extend `tests/test_agentic_resolver.py` (it keeps its one marker,
  `pytest.mark.integration`):
  - `verify_resolution` on real git repositories built from the `grepo` pattern, one case for each
    of: clean merge; ported change with drifted context; ported `+` line after the target removed
    another copy of it; ported removal after the target added another copy of the line; lost change
    (asserting the message); conflicted merge kept and replaced; conflicted merge that kept both
    sides, with the target changing another part of the same file; restored removed line; removal
    of an earlier campaign commit's change ported in a separate commit (passes the revert guard);
    rewritten by a later commit; renamed file; lost deletion and lost binary change; declared drop
    with and without re-gating; octopus.
  - `test_resolver_prompt_context` pattern: a campaign branch with one merge that has its own
    change and one that has none.
  - One campaign run: a branch with a merge, a conflict, a resolver that ports the change; it is
    verified and merges.
- **Manual verification:** in a clone of the boardwright repository, run `merge_own_change` on
  13512970a3 and confirm it reports the Unrouted toggle in the place test. If that commit is no
  longer reachable, record that here.
- **Regression guard:** the existing tests of `tests/test_agentic_resolver.py` pass unchanged.
  `python3 tools/test_tiers.py --check` exits 0.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_agentic_resolver.py`: 123 passed, the existing tests unchanged.
  The new cases build real repositories for every case listed above, plus: a conflicted merge that
  took the campaign's side, a merge that discarded only part of a commit (the revert guard still
  fires), the caps of the failure message, an added empty file, a mode change, a
  punctuation-only change, the brief on a git error, and one campaign run with a merge commit.
- `python3 tools/test_tiers.py --check`: exit 0.
- Manual: in a clone of boardwright, `merge_own_change` on 13512970a3 (with `pre_head` 87af8347bb,
  and with the merge itself) returns six `+` lines of `tests/layout.test.ts`: the Unrouted toggle
  in the place test.
- The affected tests and the no-regressions check are left to the queue's gates.
- After review (same day): added cases for the rendered prompt, the limits of the revert guard's
  second case, a failing `merge-tree`, generated files, the octopus entry of the brief and the
  marker line forms. `uv run pytest -q tests/test_agentic_resolver.py`: 137 passed.

### As shipped

- **Revert guard, a second case.** A conflict resolved to the other side leaves a campaign commit
  whose patch neither forward-applies nor reverse-applies to `pre_head`, so the rule in Design did
  not cover its own example. The guard also skips campaign commit `c` when `c`'s patch does not
  reverse-apply to `pre_head` and the own changes of later merges undid all of it, counted copy by
  copy: every line `c` added was discarded, and every line it removed was restored or, for a commit
  that also adds lines, removed by the merged side too (the merge's second parent holds no more
  copies than `c` left, and fewer than the merge base). A commit that only removes lines needs them
  restored. A commit with a binary, mode or deletion part, or one that a merge undid only partly,
  stays guarded.
- **Mode changes under either rule.** `git apply` does not check a file's old mode, so a commit
  whose lines were undone can forward-apply while its mode change is still on the branch. A commit
  whose mode change `pre_head` still holds stays guarded.
- **Generated files.** A merge's own change does not include the paths under `merge.regenerate`
  (with the implicit ledger entry, SPEC-0399): they are rebuilt after the rebase, so a correct
  resolution cannot reproduce the merge's version. Verification and the brief both skip them, whole
  file, so a hand-written edit a merge made in such a file is not checked. `commit_files` still
  reports them.
- **Brief.** A merge whose own change cannot be read is listed by sha and subject saying so, and
  building the prompt does not fail. With no merge to list the section renders as `(none)`.
- **`commit_files`** reports, for an octopus merge, the paths that differ from its first parent.
- `merge_own_change` returns the automatic tree with the items (`OwnChange`). Line items come from
  the line counts of the two blobs, not from parsing the patch. A submodule pointer is treated
  like a binary path.

## Rollout / migration

No data change. It applies to the next verification after the runner restarts on the new code. A
campaign already parked `rebase_conflict` for this reason is resumed by hand.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass (`uv run pytest`); manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
