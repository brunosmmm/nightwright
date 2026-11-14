# One campaign, step by step

A campaign is one spec moving through the loop. The loop implements the spec, runs your gates, has the
change reviewed, and then rebases, re-runs the gates and merges. A step that cannot finish parks the
campaign, and then you decide what happens next. This page shows the normal path.

```mermaid
flowchart LR
    Q["QUEUED"] --> I["IMPLEMENTING"]
    I --> G["GATING"]
    G --> R["REVIEWING"]
    R --> C["CLOSING"]
    C --> M(["MERGED"])
    G -- "gate fails" --> T["TRIAGING"]
    T -- "fix" --> I
    R -- "fixes needed" --> I
    I -. "any step can park" .-> P(["PARKED: you decide"])
```

The state names are the ones you see in `nw queue watch` and the ledger. The page on
[states](states.md) has the full machine, including the spec-writing states for ideas.

In plain words:

1. **Spec.** The spec must be `accepted` and admitted to the queue.
2. **Implement.** A fresh implementer run writes the change in the campaign's worktree. The runner
   commits what changed.
3. **Gates.** Every gate in `.nw/project.yaml` runs, in order. A failing gate does not stop the rest.
   If a required gate is red, a triager decides whether to fix, retry, waive or escalate.
4. **Review.** Reviewers read the diff against the spec's acceptance criteria. A `fix` verdict sends
   the change back to the implementer with the findings.
5. **Merge.** The branch is rebased onto the base, the gates run again, and the change is merged
   (or a pull request is opened, depending on the merge policy).
6. **Stuck.** When the loop runs out of retries or hits a problem it cannot resolve, it parks the
   campaign with a reason. The conductor resolves what its decision table covers, and you are asked
   only for the rest.

Everything above is written to the campaign's ledger as it happens. `nw campaign log CAMPAIGN` replays
it, and `nw queue watch` shows it live.

![nw queue watch](../assets/captures/cli-queue-watch.svg)

The state names, the park reasons and the exact transitions are in the reference:
[The state machine](states.md) and [Operating the loop](operate.md).
