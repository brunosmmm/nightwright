# What the agentic loop does

The agentic loop takes an accepted spec and turns it into merged, tested code without anyone at the
keyboard. You queue a spec, and the loop works on it in its own branch: it writes the code, runs your
tests, has it reviewed, and merges it. It comes back to you only when it gets stuck. Everything it does
is written to a ledger, so you can always see why it did what it did.

```mermaid
flowchart LR
    You(["You<br/>queue an accepted spec"]) --> Q["Queue<br/>runs one step at a time"]
    Q --> C["Campaign<br/>personas write code, gates test it"]
    C --> M["main<br/>merged when review and gates pass"]
    Q -->|events| K["Conductor<br/>decides most stops"]
    K -->|asks only when stuck| You
```

What the parts mean:

- **You** queue a spec with `nw queue add SPEC-NNNN --yes`. Nothing else is needed to start.
- **The queue** holds the backlog and runs one step at a time with `nw queue run`.
- **A campaign** is one spec's trip through the loop. It has its own branch, worktree and ledger.
- **Personas** are fresh headless runs (Claude by default; Cursor and Pi are opt-in) that write the
  code and judge it. **Gates** are your own test and lint commands from `.nw/project.yaml`.
- **The conductor** is an optional session that reacts to queue events and decides most stops. It
  never writes code.

Next: [One campaign, step by step](campaign.md) for the pipeline, [Personas](personas.md) for who does
the work, and [Lean mode](lean.md) for the optional lighter loop.

For the detailed reference, start at [Architecture](architecture.md). The rest of the reference is
listed under **Reference** in the navigation.
