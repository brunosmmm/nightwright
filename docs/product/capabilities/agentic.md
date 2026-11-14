# Agentic loop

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

- [How it works](../loop/index.md): the parts of the loop, and one campaign end to end.
- [Personas](../loop/personas.md): every persona, the phase it runs in, its tier and model,
  what it reads and returns, and whether it edits the worktree.
- [Lean mode](../loop/lean.md): the five opt-in flags (`tiers`, `packet`, `collator`,
  `sessions`, `spec_sessions`), when they apply, and the standard and lean loop diagrams.
- [The state machine](../loop/states.md), [Convergence and escalation](../loop/convergence.md),
  [Operating the loop](../loop/operate.md) and [Principles](../loop/principles.md).
- [Agentic loop reference](agentic-reference.md): configuration, campaigns and the ledger,
  profiles, gates, personas, reviews, closing, the queue, gate slots, events, the mailbox,
  the conductor, escalations and stewards.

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

The full command list is in the [reference](agentic-reference.md).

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
and Pi setup are in the [reference](agentic-reference.md#backend-claude-cursor-or-pi).

## Configuration

Each repository declares what the loop needs in `<repo>/.nw/project.yaml`: its gates, merge
policy, worktrees and agent settings. Profiles, the size/tone matrix and the `agentic` keys in
`config.yaml` are documented in the reference. The resolved file for a project is printed by
`nw projects config`. The full key list is in the
[project configuration](agentic-reference.md#project-configuration) section.

## Mailbox and campaign stamps

The mailbox carries messages between the conductor, the human and each project's steward
(`nw mailbox send|follow|list|thread`). Each message can name a campaign, and the stamp is
inferred when the sender does not give one:

Campaign stamps: without `--campaign`, `nw mailbox send` stamps the campaign of
the `--re` message (found in any inbox), else the one existing campaign id its text names;
two or more, or none, leave `campaign` null. An inferred stamp adds `campaign_from`
(`"re"` or `"text"`) to the envelope; explicit and absent stamps carry none.
`--no-campaign` skips inference (and conflicts with `--campaign`). `nw queue decision`
infers the same way: without CAMPAIGN it uses the campaign of the `--event` queue event,
else the one campaign its rationale and `--action` name, recording `campaign_from`
(`"event"` or `"text"`) and treating the decision exactly like an explicit campaign (ledger
note, park coverage); it takes `--no-campaign` too. Old records are never rewritten.

The rest of the mailbox, the conductor and the stewards are in the
[reference](agentic-reference.md#mailbox).

## Checking the setup

`nw doctor` checks the agentic setup read-only: launch-model prices, the agentic and mailbox
dirs, the runner lease, the conductor session, the worker registry and each project's
`.nw/project.yaml` and profiles. When any live resolution is `cursor`, it imports `cursor-sdk`
and requires `CURSOR_API_KEY`. It does not run `cursor-agent --version`. When a resolution is
`pi`, it runs the `agentic.pi` check.
