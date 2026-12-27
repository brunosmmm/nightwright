# When it stops

Sometimes the loop cannot finish a campaign (one spec's trip through the loop). It then **parks**
the campaign: it stops, records a reason and waits for a decision. Nothing is lost, and the work
stays on its branch. Run `nw queue list` to see parked campaigns and `nw campaign show CAMPAIGN`
for the reason and the recent ledger events.

```mermaid
flowchart LR
    P(["Parked<br/>with a reason"]) --> R["Read the reason<br/>nw campaign show"]
    R --> F{"Fixable?"}
    F -- "yes" --> U["Fix it, then<br/>nw queue resume CAMPAIGN --yes"]
    F -- "the spec is the problem" --> A["nw queue abandon CAMPAIGN --yes<br/>then rework the spec"]
    U --> L(["Loop continues"])
```

## The eight most common stops

| Reason | What it means | What to do |
|---|---|---|
| `cost_cap` | The next step would pass the campaign's dollar cap. | Check why it is expensive. If the work is legitimate, resume once with `--raise-cap`. |
| `loop_exhausted` | The fix rounds ran out and the review or gates still fail. | Do not buy more rounds. Rework the spec, or abandon. |
| `triage_escalated` | The gate triager could not decide on a red gate, twice, or chose to escalate. | Read the gate log. If the test was flaky, resume. If it is a real failure, fix it and resume with a note. |
| `implementer_blocked` | The implementer reported that the spec cannot be built as written. | Read its blockers. Usually the spec needs a fix: rework it. |
| `review_escalated` | The conformance reviewer gave no usable verdict twice. | Resume to run the review again, or read the diff yourself. |
| `rebase_conflict` | The base branch moved and the branch no longer rebases cleanly. | Resolve the conflict on the branch, then resume. |
| `main_dirty` | Someone left uncommitted changes in your main checkout. | Commit or stash them, then resume. Do not edit the main checkout while the loop runs. |
| `gh_failed` | Opening the pull request failed. | Check `gh auth login`, then resume. |

Every `nw queue` command that changes something is a dry run until you add `--yes`.

Four parks limit where a resume can go; every other target is rejected, and abandon always works:
`diverging_rework` (the spec is the problem) resumes only to `SPEC_WRITING`; `round_budget` (a
cursor campaign spent its review rounds) resumes only to `SPEC_WRITING`, which starts a fresh
budget; `spec_status` (close failed only because the spec is not `done`) resumes only to `CLOSING`;
`judgement_undone` (you undid an applied park judgement and work had changed since) resumes only to
`GATING`, so the change is gated and reviewed before close.

## Applying a park judgement

When the park judge suggests `defer`, `implement` or `rework` for a `spec_status` park
(`nw queue auto-decisions` shows it), you can carry it out, once per choice, and take it back.

`agentic.auto_decisions.mode` says who else may:

- `off` (the default): no judge runs. A suggestion recorded earlier is yours alone to apply.
- `suggest`: the judge records a suggestion for each such park; only you apply it.
- `auto`: as `suggest`, and the queue applies a current suggestion whose choice is listed in
  `apply`, once. The conductor may apply under the same limits.

```yaml
agentic:
  auto_decisions: {mode: auto, apply: [defer, implement]}
```

`apply` takes `defer`, `implement` and `rework` and is empty by default. A list with any other
item reads as empty and is reported as a config problem. Three more reasons block the queue and
the conductor, and only `--by human` skips them:

- `mode`: the mode is not `auto`.
- `not_listed`: the choice is not in `apply`.
- `auto_stopped`: a judgement was undone on this campaign. Any undo stops all automatic applying
  on it.

Every other reason binds you as well. A criterion with no `(post-merge)` marker is never
deferred, and a scope or product question is never answered for you. The campaign page lists each
applied judgement with who applied it, its reason and how to undo it.

```
nw queue apply-judgement <id>          # preview; add --yes to apply
nw queue undo-judgement <id>           # preview; add --yes to undo
```

Undo stays a person's in every mode. It returns the campaign to the park it replaced, or parks it
`judgement_undone` when anything but the ledger changed since. After a pull request was opened it
only records the undo: close the PR or edit its branch yourself.

`rework` rewrites the criteria the judge named, for a spec that is not yet on the base branch.
Until the rewrite is accepted the campaign stays in the spec phase (`SPEC_WRITING`,
`SPEC_REVIEW`):

- **Applying.** The spec writer gets the judge's reason and the old text of the named criteria.
- **Reviewing.** The reviewer sees the old text and the diff. Only an `approve` with no `must_fix`
  finding accepts, and only if a code check finds nothing else got weaker. A `revise` leads to
  another rewrite and review. A split, or a second review that does not accept, parks
  `spec_review_exhausted`; each resume to `SPEC_WRITING` then allows one more round.
- **Waiving.** At the review limit, or after an unchanged rewrite, you (never the conductor) can
  waive `minor` and `nit` findings: `nw queue waive-advisory <id> --by human`, then `--yes`.
- **Undoing.** `nw queue undo-judgement <id>` restores the old spec text, whether or not the
  rewrite was accepted. It refuses (`worktree_dirty`) while the worktree has uncommitted or staged
  changes to tracked files.

The full table (more than thirty reasons), the red-base procedure, escalations, cost handling and
how the optional conductor resolves stops are in the reference:
[Operating the loop (full manual)](operate-reference.md).
