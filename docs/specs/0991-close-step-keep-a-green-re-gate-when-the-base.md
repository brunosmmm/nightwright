---
id: SPEC-0991
title: "Close step: keep a green re-gate when the base moved only by docs-only paths"
short_title: "Keep green re-gate on docs-only moves"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
kind: feature
source_idea: IDEA-2409
parent: SPEC-0552
tags: [agentic, close, cost]
---

## Context

The close step runs in two phases ([close.py](../../src/nightwright/agentic/close.py)).
`prepare_close` rebases the campaign branch onto the base and runs the close gates.
`finish_close` then merges. With `merge.policy: merge`, if the base tip is no longer the
`target_sha` that was gated, `finish_close` returns a retry, the queue records "base moved during
re-gate; redoing close", and every gate runs again. After the last attempt it parks
`base_moving`.

This happens for any commit, including one that no gate reads. On BOARDWRIGHT-0082
(2026-12-29 19:00) a green re-gate of 747 s was thrown away because a file under
`docs/research` was committed to main meanwhile, and the second gate run then hit an unrelated
flaky test.

Projects can already name the paths no gate reads: `merge.docs_only_paths`
([SPEC-0234](./0234-docs-only-merge-requests-and-conductor-skill-routing.md), default empty).
Today only `nw queue merge --docs-only` uses it.

```nw-picture
part: Merging
picture: none
```

## Goals / Non-goals

**Goals**
- A green close gate run is kept and merged when the base moved only in paths on
  `merge.docs_only_paths`.
- The close record shows that this happened: both base commits and the paths.
- Every other base move behaves as today.

**Non-goals**
- The `pr` and `draft-pr` policies: `finish_close` does not check for a moved base there.
- A `nw queue merge --docs-only` campaign: it has no gate run to keep, and its redo is cheap.
- A close job still running at a runner restart
  ([SPEC-0866](./0866-a-long-close-of-one-project-holds-every-other.md)): it has no green
  result yet, and a moved base drops it as today.
- Records that require the gate run to have run on exactly the merged commit (the check of
  main, cadence jobs counted as run, the close evidence for a red episode). They stay as they
  are and do not count a carried run.
- Changing any project's `merge.docs_only_paths`.

## Decision

When the base has moved at merge time and every changed path between the gated base and the new
base is on `merge.docs_only_paths`, `finish_close` rebases the campaign branch onto the new base
and merges on the existing green gate run. It does not use up a close attempt and it works on the
last attempt too. An empty list, which is the default, turns this off. Any other changed path, a
new base that does not descend from the gated one, a rebase that fails, or a campaign diff that
is not identical after the rebase re-gates as today.

This relaxes, for this case only, the rule that the merged commit is the gated commit
(SPEC-0600/0660 included): the merged tree differs from the gated tree only in paths the project
declared that no gate reads.

## Design

All changes are in `finish_close`
([close.py](../../src/nightwright/agentic/close.py)), in the `policy == "merge"` branch, plus
one git helper. `prepare_close` and `queue.py` need no change: a carried close returns `MERGED`,
not `retry`, so `close_campaign` and the queue's `_apply` handle it as any merge.

**Order inside `finish_close`.** The main-checkout checks and the `before_merge` hook stay
first. Then:

1. **Decide, read only.** Read the base tip. If it equals `target_sha`, nothing changes. If it
   differs, the move is *eligible* only when all of these hold, else `moved(...)` as today:
   - `gate_run` exists and is green;
   - `merge.docs_only_paths` is not empty;
   - `target_sha` is an ancestor of the new base (`git.is_ancestor`);
   - `git.docs_only_violations(git.changed_files(root, target_sha, new_base, renames=False),
     docs_only_paths)` is empty. Only `docs_only_paths` counts, not the `merge.regenerate`
     targets. A move with no changed path at all is eligible.
2. The existing checks run unchanged, with the worktree still at the gated head: worktree and
   branch at `prepared.head`, `_gate_binds_merge(gate_run, prepared.head)`, and `close_hold`.
   The hold must run before the rebase, because its area verdict
   ([red_area.py](../../src/nightwright/agentic/red_area.py) `matches`) is tied to the branch
   head. A held close leaves the branch unchanged.
3. **Carry, only for an eligible move.** Before the rebase, the carry is refused (`moved(...)`)
   unless `git.current_branch(worktree)` is the campaign branch, the worktree has no
   uncommitted tracked change (`git.is_clean(worktree, untracked=False)`) and no rebase is in
   progress (`git.rebase_in_progress`). The sha checks of step 2 cannot see these: in a merge
   request's own checkout the requester may have switched to another branch at the gated commit
   or started editing while the gates ran, and with `rebase.autoStash` set a dirty tree would
   not make the rebase fail. A gate that leaves a tracked file modified therefore also means no
   carry. Then rebase the campaign worktree onto the new base with
   `git.rebase` without a `regenerate` map, so any conflict aborts. Then run
   `_regenerate_after_rebase` as `prepare_close` does (same `own` flag, so nothing is reset or
   deleted in a requester's worktree). The carry is refused, and `moved(...)`
   is returned, if the rebase fails or raises, if regeneration reports a problem, or if the
   campaign diff changed: the raw diff (`git diff --raw --no-renames --no-abbrev -z A B`, new
   helper in [gitops.py](../../src/nightwright/agentic/gitops.py)) from `target_sha` to
   `prepared.head` must equal the one from `new_base` to the new head. It compares paths, modes
   and blob ids, so a file that both the base and the campaign changed re-gates even when the
   rebase was clean, and so does a regeneration that writes something new.
4. Merge as today, with the new head in place of `prepared.head` (the `ff_merge` result check)
   and the new base in place of `target_sha` (`close.target_sha`, `_record_cadence_merge`). The
   campaign's own change therefore stays `target_sha..merged_sha`. A base that moves again after
   step 1 makes `ff_merge` refuse, which retries or parks as today.

**Close record.** A carried merge adds to the `close` event (and so to `state.close`):

```json
"base_carry": {"gated_base": "<sha>", "base": "<sha>", "gated_head": "<sha>",
               "paths": ["docs/design/x.md"]}
```

`gate_head` stays the commit the gates ran on (`gated_head`), so it differs from `merged_sha`.
A merge without a carry has no `base_carry` key.

**Events.** A carried merge adds one `finding` (persona `close`, severity `info`, gate `base`)
titled "base moved by docs-only paths; kept the green gate run", with the paths in `files`.
When the base moved, the list is not empty and the carry is not taken, one `info` finding with
gate `base`, titled "base moved; the green gate run cannot be kept", gives the reason in
`detail` (the paths outside the list, not a descendant, worktree on another branch, dirty or
mid-rebase, rebase failed, regeneration failed, or campaign diff changed).

**Config text.** The `docs_only_paths` comment in the `STARTER` config of
[project.py](../../src/nightwright/agentic/project.py) also says that the list lets a close keep
its green gate run when the base moved only in these paths.

## Alternatives considered

- **A new config key for this** — the existing list already means "paths no gate reads", which
  is the exact condition needed, and it is off by default.
- **Run only the gates whose `paths` the base move touches** — more machinery, and gates without
  `paths` would still all run.
- **Merge the base into the branch instead of rebasing** — breaks the ff-only, linear history
  the close step produces.
- **Recompute the red-base area verdict after the rebase** — it runs the test selector, which
  never runs on the runner's main thread. Checking the hold before the rebase avoids it.

## Acceptance criteria

- [x] With `merge.docs_only_paths` set and a base commit touching only listed paths after the
      re-gate, the campaign reaches `MERGED` with exactly one close gate run, also with a close
      attempt limit of 1, and the base holds both the new commit and the campaign's change.
- [x] That merge's `close` record has `base_carry` with the gated base, the new base, the gated
      head and the changed paths; `target_sha` is the new base, `gate_head` is the gated head,
      the record passes `schemas.ledger_problems`, and the events hold the "kept the green gate
      run" finding.
- [x] With the list empty, a moved base retries and parks as before, and the close record of an
      unmoved base has no `base_carry`.
- [x] A base move touching any path outside the list, alone or together with listed paths,
      re-gates, and an info finding names the outside paths.
- [x] A new base that does not descend from the gated base re-gates.
- [x] A rebase conflict on a listed path does not merge: the close is redone and parks
      `rebase_conflict`, and the worktree is not left mid-rebase.
- [x] A clean rebase that changes the campaign's diff (the base edited a listed file the
      campaign also edits, or a `merge.regenerate` command writes something new) re-gates.
- [x] When the base moved only in listed paths but the worktree is on another branch at the
      gated head, or has an uncommitted tracked change, nothing is rebased, both branches keep
      their heads, the uncommitted change is still there, and the finding gives the reason.
- [x] A worker gate run that is not bound to the gated head is not carried, and a close held by
      a red base leaves the branch head unchanged.
- [x] The `STARTER` comment for `docs_only_paths` mentions keeping the green close gate run.

## Test plan

- **Automated tests:** extend
  [tests/test_agentic_close.py](../../tests/test_agentic_close.py) (its module marker is
  already `fast`), using its `world` fixture and the `before_merge` hook to commit on the base:
  - listed path only, `max_attempts=1`: `MERGED`, one gate event, both files on the base,
    `base_carry`, `target_sha`, `gate_head`, `ledger_problems` empty, the info finding;
  - path outside the list, and a mixed commit: two gate events, finding names the outside path;
  - base reset to a non-descendant commit: the close is redone;
  - same new file on both sides under a listed directory: `rebase_conflict`, nothing merged, no
    rebase in progress;
  - both sides edit different lines of one listed file: clean rebase, two gate events;
  - a `merge.regenerate` command whose output depends on a listed file: two gate events;
  - `prepare_close`, then in the worktree switch to a new branch at the gated head, commit a
    listed path on the base and call `finish_close`: a retry, both branch heads still the gated
    head, the reason in the finding;
  - the same with an uncommitted edit to a tracked file (worktree on the campaign branch) and
    `rebase.autoStash` set: a retry, the head unchanged, the edit still in the file;
  - `finish_close` on a `prepared` whose gate run is replaced by an unbound worker run, and one
    with `close_hold` patched to hold: not merged, and for the hold the branch head is unchanged;
  - `STARTER` contains the new comment text.
- **Regression guard:** the existing `test_base_moving_retries_then_parks` and
  `test_base_moving_once_succeeds_on_second_attempt` pass unchanged (empty list). The project's
  gates pass, and `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.

### Test record (2026-12-29)

- `uv run pytest -q tests/test_agentic_close.py`: 97 passed.
- `python3 tools/test_tiers.py --check`: exit 0.
- `python3 tools/spec_lint.py`: passes, with the ledger regenerated.
- The affected tests were left to gating.

All tests are in `tests/test_agentic_close.py`:

- AC1: `tests/test_agentic_close.py::test_docs_only_base_move_keeps_the_gate_run`,
  `::test_a_base_move_with_no_changed_path_keeps_the_gate_run`
- AC2: `::test_docs_only_base_move_keeps_the_gate_run`
- AC3: `::test_an_empty_list_regates_without_a_finding`, `::test_an_unmoved_base_has_no_base_carry`,
  `::test_base_moving_retries_then_parks`, `::test_base_moving_once_succeeds_on_second_attempt`
- AC4: `::test_a_base_move_outside_the_list_regates` (outside, mixed, renamed into a listed path),
  `::test_a_base_move_in_a_regenerate_target_regates`
- AC5: `::test_a_base_that_does_not_descend_from_the_gated_one_regates`
- AC6: `::test_a_conflict_on_a_listed_path_never_merges`, `::test_a_rebase_git_refuses_is_not_carried`
- AC7: `::test_a_clean_rebase_that_changes_the_campaign_diff_regates`,
  `::test_a_regeneration_that_writes_something_new_regates`,
  `::test_a_regeneration_problem_is_not_carried`
- AC8: `::test_a_disturbed_worktree_is_never_rebased` (switched, dirty, mid-rebase)
- AC9: `::test_an_eligible_move_still_passes_the_other_checks`
- AC10: `::test_the_starter_config_says_the_list_keeps_a_green_close_run`
- No finding without a gate run: `::test_a_base_move_without_a_gate_run_reports_nothing`
- A base that moves again after the carry:
  `::test_a_base_that_moves_again_after_the_carry_is_not_merged`

### As shipped (2026-12-29)

Built as designed, with these points made exact:

- The "cannot be kept" finding needs a green gate run, so a `--docs-only` merge request never
  reports it. It is also written when an eligible move is refused by a check of step 2: the
  worktree or branch head moved, an unbound worker run, or a red-base hold.
- A rebase conflict on a listed path parks `rebase_conflict` when a close attempt is left (in
  the queue this may dispatch the resolver first). On the last attempt it parks `base_moving`.
- The carry checks for a rebase in progress before the branch name, so that case is named as a
  rebase and not as a detached HEAD.

## Rollout / migration

No flag and no migration. It is on for every project whose `merge.docs_only_paths` is not empty,
which includes nightwright (`docs/design/`, `docs/WORKFLOW.md`), and off for all others. A
project that wants a directory such as `docs/research/` covered adds it to its own list.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; the project's gates pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
