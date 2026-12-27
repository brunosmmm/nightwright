---
id: SPEC-0774
title: "A correct conflict resolution is accepted when the campaign branch holds a merge commit"
short_title: "Resolver check handles merge commits"
status: proposed
owner: user
created: 2026-12-27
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
- Each changed path yields **items**:
  - a `+` line: a tree holds it when the line occurs in the file at least as often as in the
    merge's version;
  - a `-` line: a tree holds it when the line occurs no more often than in the merge's version.
    The conflict marker lines `merge-tree` wrote (`<<<<<<< <p1>`, `=======`, `>>>>>>> <p2>`) are
    not items.
  - Lines without a letter or digit are not items.
  - A path with no line item (binary, mode only, deletion, punctuation only) is one **entry item**:
    a tree holds it when the path has the merge's mode and blob, or is absent if the merge deleted
    it.
- A path whose mode and blob in a tree equal the merge's holds all its items. To follow a file that
  was renamed later, each path is looked up in a tree through the renames of
  `git diff -M --name-status <merge> <tree>`.
- It returns only the items `pre_head` holds. An item the branch itself rewrote after the merge is
  left out: the commit that rewrote it is checked in its own right.

A conflicted merge's own change is its conflict resolution, so it is covered. A choice that leaves
the automatic tree unchanged (for example keeping the modified file in a modify/delete conflict)
is not an own change, as with `--remerge-diff`.

### Verification

In the loop over `old_commits`, a commit with two or more parents takes this branch and never
reaches the pairing, empty, first-parent patch or revert-guard steps:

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

A commit that ports the change is an ordinary new commit (`extra`). A later commit that undoes it
is caught by the same check, since `HEAD` then lacks the items. `commit_files` returns the
own-change paths for a two-parent merge, so a declared merge reports its files.

### Resolver brief

`resolve_context` (`src/nightwright/agentic/personas.py:866`) adds `merge_changes`: for each merge
commit in `fork..pre_head` for which `merge_own_change` returns items, its sha, subject, files and
own-change diff, cut with `_cut` at `_RESOLVE_DIFF_MAX_LINES`. An octopus merge is listed by sha
and subject.

`personas/conflict_resolver.md` gets a section "Changes made by merge commits" with
`{{merge_changes}}`. It says that a rebase drops merge commits, that each listed change must be
ported onto the rebased branch (in a replayed commit or a new one), and that `dropped_commits` is
for a change the target made obsolete. The sentence "Every commit of the campaign must survive the
rebase" is qualified to match.

## Alternatives considered

- **Skip merge commits** — loses a real change silently, as BOARDWRIGHT-0007 would have.
- **Reverse-apply the own-change patch to `HEAD`** — rejects a correct port whenever a neighbouring
  line differs on the new base. Line items accept it. Their cost is that moved or duplicated lines
  are not told apart; the full gates still run on the result.
- **Parse `git show --remerge-diff`** — its output is documented as subject to change.
- **`git rebase --rebase-merges`** — re-creates the merge but not the change it made itself.

## Acceptance criteria

- [ ] A resolution of a branch holding a merge of main that added nothing of its own is verified,
      and the merge is listed in `absorbed`.
- [ ] A merge with its own change passes when the change is ported in a separate commit, also when
      the surrounding lines differ on the new base.
- [ ] The same resolution without the port fails; the message names the merge's sha, subject,
      every affected file and a lost line.
- [ ] A conflicted merge's resolution is checked the same way: kept passes, replaced by one side
      fails.
- [ ] A removal made by a merge fails when the removed line is back at `HEAD`.
- [ ] A change of a merge that a later campaign commit rewrote does not have to reappear.
- [ ] A merge's change to a file the target renamed passes when ported to the new path.
- [ ] A lost deletion or binary change made by a merge fails.
- [ ] A lost merge change declared in `dropped_commits` is accepted as `superseded` with its files
      when the close re-gates, and fails when it does not.
- [ ] An undeclared octopus merge fails with the parent count.
- [ ] The resolver prompt lists each merge commit with its own change, with files and diff, and
      lists no merge that added nothing.
- [ ] The existing checks of ordinary commits (dropped, swapped, reverting extra, absorbed) behave
      as before.

## Test plan

- **Automated tests:** extend `tests/test_agentic_resolver.py` (it keeps its one marker,
  `pytest.mark.integration`):
  - `verify_resolution` on real git repositories built from the `grepo` pattern, one case for each
    of: clean merge; ported change with drifted context; lost change (asserting the message);
    conflicted merge kept and replaced; restored removed line; rewritten by a later commit; renamed
    file; lost deletion and lost binary change; declared drop with and without re-gating; octopus.
  - `test_resolver_prompt_context` pattern: a campaign branch with one merge that has its own
    change and one that has none.
  - One campaign run: a branch with a merge, a conflict, a resolver that ports the change; it is
    verified and merges.
- **Manual verification:** in a clone of the boardwright repository, run `merge_own_change` on
  13512970a3 and confirm it reports the Unrouted toggle in the place test. If that commit is no
  longer reachable, record that here.
- **Regression guard:** the existing tests of `tests/test_agentic_resolver.py` pass unchanged.
  `python3 tools/test_tiers.py --check` exits 0.

## Rollout / migration

No data change. It applies to the next verification after the runner restarts on the new code. A
campaign already parked `rebase_conflict` for this reason is resumed by hand.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass (`uv run pytest`); manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
