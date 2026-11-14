# Agentic loop

**Start with the pipeline: [What the agentic loop does](../loop/index.md), then
[One campaign, step by step](../loop/campaign.md).** Lean mode is on [its own page](../loop/lean.md).

The agentic loop takes an accepted spec and turns it into merged code without anyone at the
keyboard. A deterministic queue moves each spec, its **campaign**, through implementation,
gates, review, triage and merge. The judgment steps run as fresh headless personas (Claude by
default; Cursor and Pi are opt-in) with a budget and a timeout. Every transition, run, gate
result, finding and dollar lands in a per-campaign ledger. A human sees a campaign only when
the loop parks it.

```mermaid
flowchart LR
    S["Accepted spec<br/>or idea"] -->|"nw queue add"| Q["Queue<br/>backlog, slots, parks"]
    Q -->|"one tick at a time"| C["Campaign<br/>branch, worktree, ledger"]
    C --> P["Personas<br/>implementer, triagers, reviewers"]
    C --> G["Gates<br/>your tests and linters"]
    P --> C
    G --> C
    C -->|"review passes, rebase, re-gate"| M["main, or a PR"]
    Q -->|"events"| CO["Conductor<br/>decision table"]
    CO -->|"resume, park, abandon"| Q
    C -->|"stuck"| H(["You decide"])
    CO -->|"only when the table says so"| H
```

## Where to read next

The loop pages are split into a short front path and a detailed reference.

- **Front path:** [What the agentic loop does](../loop/index.md),
  [One campaign, step by step](../loop/campaign.md), [Personas](../loop/personas.md),
  [Lean mode](../loop/lean.md).
- **Detailed reference:** [Configuration, campaigns and the ledger](../loop/config.md),
  [Profiles and gates](../loop/profiles-and-gates.md),
  [Close-tier reuse and the sentinel](../loop/close-reuse-and-sentinel.md),
  [Persona runs, backends and declared personas](../loop/persona-runs.md),
  [Reviews, triage and follow-ups](../loop/reviews.md),
  [Closing, the queue and gate slots](../loop/closing-and-queue.md),
  [Events, mailbox, conductor, escalations and stewards](../loop/operations.md),
  [Architecture](../loop/architecture.md), [Full persona roster](../loop/personas-reference.md),
  [Lean mode: detailed reference](../loop/lean-reference.md), [Principles](../loop/principles.md),
  [The state machine](../loop/states.md), [Convergence and escalation](../loop/convergence.md),
  [Operating the loop](../loop/operate.md).

## Commands at a glance

```bash
nw spec review SPEC-NNNN          # the spec reviewer: approve, revise or split
nw queue add SPEC-NNNN --yes      # create the campaign in QUEUED
nw queue list                     # active slots and the backlog
nw queue run                      # the loop; nw queue tick runs one iteration
nw queue watch                    # the same, live
nw campaign show CAMPAIGN         # state and the last events
nw campaign log CAMPAIGN --tail 20   # the ledger
```

Each reference page lists the commands for its own topic.

## Backends

The default persona runner is `claude`. Cursor and Pi are opt-in persona runners, and the
conductor and steward launches stay `claude` or `cursor` (which starts `cursor-agent`). A queue
can pin one campaign or the whole host:

```bash
nw queue add SPEC-NNNN --runner cursor --yes     # pin this campaign (claude|cursor|pi)
nw queue backend CAMPAIGN cursor --yes           # pin or clear (`default`); pi is accepted too
nw queue backend --host cursor --yes             # write user agentic.runner (loop reloads)
nw queue backend --all cursor --yes              # pin every non-terminal campaign
nw queue backend --host --all cursor --yes       # full in-flight switch
```

`--host` and `--all` take the backend as the only argument. The resolution order and the Cursor
and Pi setup are in [Persona runs, backends and declared personas](../loop/persona-runs.md#backend-claude-cursor-or-pi).

## Configuration

Each repository declares what the loop needs in `<repo>/.nw/project.yaml`: its gates, merge
policy, worktrees and agent settings. The full key list is in
[Configuration, campaigns and the ledger](../loop/config.md#project-configuration). Profiles, the
size/tone matrix and the `agentic` keys in `config.yaml` are in
[Profiles and gates](../loop/profiles-and-gates.md). The resolved file for a project is printed by
`nw projects config`.

## Mailbox and campaign stamps

The mailbox carries messages between the conductor, the human and each project's steward
(`nw mailbox send|follow|list|thread`). Campaign stamps, and the rest of the mailbox, are in
[Events, mailbox, conductor, escalations and stewards](../loop/operations.md#mailbox).

## Checking the setup

`nw doctor` checks the agentic setup read-only: launch-model prices, the agentic and mailbox
dirs, the runner lease, the conductor session, the worker registry and each project's
`.nw/project.yaml` and profiles. When any live resolution is `cursor`, it imports `cursor-sdk`
and requires `CURSOR_API_KEY`. It does not run `cursor-agent --version`. When a resolution is
`pi`, it runs the `agentic.pi` check.
