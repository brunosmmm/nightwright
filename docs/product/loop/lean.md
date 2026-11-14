# Lean mode

Lean mode is an optional, lighter version of the review half of the loop. The loop still implements,
gates, reviews and merges the same way. Lean mode adds a few small steps that prepare the review, sort
the findings, and keep a session alive so that each step reads less. It is off by default, and you turn
it on per project or for one campaign.

```mermaid
flowchart LR
    SS["Spec sessions<br/>idea campaigns only"] --> I
    I["Implement<br/>resumed session"] --> G["Gates"]
    G --> P["Packet<br/>code builds the review packet"]
    P --> R["Review<br/>from loop 2, only the delta"]
    R --> CO["Collator<br/>scopes findings in or out"]
    CO -->|pass| M["Merge"]
    CO -->|fix| I
    classDef lean fill:#fff3bf,stroke:#b58900,color:#000
    class SS,I,P,CO lean
```

The yellow steps are the ones that exist only in lean mode:

- **Packet.** Before the reviewers run, code writes a packet with the acceptance criteria and the
  change, so reviewers start from it.
- **Collator.** After the reviewers finish, it merges duplicate findings and marks each one in scope or
  out of scope. Out-of-scope findings become follow-up ideas and do not send the change back.
- **Resumed sessions.** The implementer and the code reviewers continue their previous session instead
  of starting over.
- **Spec sessions.** In idea campaigns, the spec writer and spec reviewer keep their session too.

Turn it on with `nw queue add SPEC-NNNN --lean --yes` for one campaign, or set `agentic.lean` in the
config for every campaign. The five flags, the rules for each one, and the full standard and lean
flowcharts are in the reference: [Lean mode: detailed reference](lean-reference.md).
