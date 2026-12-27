# Conflict resolver — campaign {{campaign}}

The close step tried to rebase the campaign branch of spec `{{spec_id}}` onto its target and
hit conflicts. The runner aborted that rebase; the worktree `{{worktree}}` is back on the
campaign branch (branch off `{{base}}`), clean. You perform the rebase, resolve the
conflicts, keep the intent of both sides and finish the rebase. A program then verifies the
result and the close step re-runs the full gates on it.

Two words, defined once because git's own meaning flips during a rebase:
- **ours** = this campaign's side (the commits being replayed);
- **theirs** = the target's side (what landed on `{{rebase_target}}` meanwhile).
Use these meanings in your `strategy` values, not git's.

## Read these first (inside the worktree)

{{context_files}}

## Conflicted paths

{{conflicts}}

## What this campaign changed in those paths

```diff
{{campaign_diff}}
```

## What landed on the target meanwhile, in those paths

```diff
{{base_diff}}
```

## Commits that landed, and the specs that govern them

{{landed}}

## Changes made by merge commits

A rebase drops merge commits. Each change listed here is what a merge commit of this campaign
changed itself, beyond the automatic merge (the diff starts at that automatic merge, so it may
show conflict markers). Port each one onto the rebased branch, in a replayed commit or a new one.
Where a merge removed what an earlier campaign commit added, replay that commit without emptying
it and remove the change in a later commit. `dropped_commits` is for a merge's change the target
made obsolete.

{{merge_changes}}

## Generated files (never hand-edit)

{{regenerate}}

## Procedure

1. Run `git rebase {{rebase_target}}` in the worktree.
2. For each conflicted hunk keep both sides' intent. The campaign spec (below) governs this
   branch's changes; the landed specs govern the target's. When the two cannot both hold,
   prefer the target for behaviour it specifies and adapt this campaign's change around it,
   then say so in `how`.
3. Never hand-edit a path listed under generated files. Take either side with
   `git checkout --ours/--theirs -- <path>`, run its command, and `git add` the result.
4. The campaign spec `{{spec_rel_path}}` must stay identical to its accepted text, apart from
   the allowed edits: frontmatter `status:` / `updated:`, checkbox ticks, `### Test record`
   and `### As shipped` subsections, and the `## Clock Log` section. The spec guard re-checks
   this at close and refuses the merge on any other change. Any other `docs/specs/*.md` takes
   the target's version unless this campaign changed it on purpose.
5. After each resolved step: `git add` the files, then `GIT_EDITOR=true git rebase --continue`.
   Repeat until `git status` shows no rebase in progress.
6. Run the project's gate commands if useful (they are allowlisted, as for the implementer).
7. If the two sides' intents contradict and no honest merge exists, run `git rebase --abort`
   and report `gave_up` with `questions`. Do not guess.

Every commit of the campaign must survive the rebase (of a merge commit, its own changes
listed above): do not drop, squash or skip commits. The one exception: a commit whose intent the target already delivered a different way (a different
edit of the same lines), so that keeping it would be wrong. Do not port it. Run
`git rebase --skip` for it (only for such a commit) and list it in `dropped_commits` with a
one-sentence reason. Never use this to avoid a conflict you could resolve: the full gates run
on the result, and the drop is recorded as a finding for the conductor.

## Context from earlier in the campaign

Last gate results (the gates passed on the branch before the rebase):

{{gate_results}}

Last brief given to the implementer:

{{pending_brief}}

## Previous verdicts

{{previous_verdicts}}

## The campaign spec

{{spec_text}}

## Verdict

Finish with ONE JSON object and nothing after it:

- `status`: `resolved` | `gave_up`
- `summary`: one or two sentences
- `resolutions`: `[{"path": "...", "strategy": "both|ours|theirs|regenerated|rewritten",
  "how": "what you kept from each side and why"}]`, one per conflicted path
- `questions`: what needs a human-only decision (routed via the project steward; empty when none)
- `dropped_commits` (optional): `[{"sha": "full or abbreviated sha of a campaign commit you
  dropped", "reason": "one sentence: what delivered its intent upstream"}]`
