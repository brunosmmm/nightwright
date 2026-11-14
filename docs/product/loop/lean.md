# Lean mode

Lean mode is an optional setup for the review half of the loop. The loop still implements, runs
your tests, reviews and opens a pull request in the same order. Lean mode adds a few small steps
that prepare and sort the review, and it lets some personas continue an earlier session. It is off
by default.

!!! note "Not on day one"
    Run the standard loop first, so you know what a normal campaign looks like. Turn lean mode on
    once you want to try it on a project you already trust the loop with. This page makes no claim
    about cost or time: it only describes what changes.

## What changes

```mermaid
flowchart LR
    G["Gates green"] --> P["Packet<br/>code"]
    P --> M["Review marshal<br/>maps criteria"]
    M --> R["Reviewers<br/>from loop 2: only the delta"]
    R --> C["Findings collator<br/>in or out of scope"]
    C --> S{"Scoring<br/>code"}
    S -- "pass" --> CL["Close<br/>rebase, re-gate"]
    S -- "fix" --> I["Implementer<br/>resumed session"]
    I --> G
    classDef lean fill:#fff3bf,stroke:#b58900,color:#000
    class P,M,C lean
```

Yellow boxes exist only in lean mode.

- **The packet.** Before the reviewers run, code collects the spec's acceptance criteria, the
  change and the gate results into one file, and the **review marshal** maps each acceptance
  criterion to the code and tests that cover it. Reviewers start from that. From the second
  round, reviewers look only at what changed since the last round.
- **The collator.** After the reviewers finish, the **findings collator** merges duplicates and
  marks each finding in scope or out of scope for this spec. Out-of-scope findings become
  follow-up ideas and do not send the change back.
- **Resumed sessions.** The implementer and the three reviewers continue their earlier session
  instead of starting from nothing, when the backend can resume it.
- **Spec sessions.** When you queue an idea, the spec writer and spec reviewer keep their session
  across the write, review and revise steps.
- **Role tiers.** Each persona's model follows its role (a light, a standard and a deep tier)
  rather than the profile, so under tiers the reviewers run on Sonnet.

## How to turn it on

For one campaign:

```bash
nw queue add SPEC-NNNN --lean --yes
```

For every campaign, set `agentic.lean` in `config.yaml`, for example `agentic: {lean: {packet: true}}`.
A campaign copies its lean settings when it opens, so a config change affects only campaigns
opened afterwards. Each part is its own flag, so you can turn on a subset.

The five flags, their dependencies and the exact rules are in
[Lean mode: detailed reference](lean-reference.md).
