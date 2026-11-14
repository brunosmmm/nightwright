# Quick tours: ideas, agents and hours

Three short paths that do not need the loop. To install nightwright and run the loop, start with
[Get started](get-started.md). The commands here assume `nw` is installed (`uv tool install --editable .`)
and `nw doctor` is clean.

Optional shell completion:

```bash
nw completion install --shell fish   # or bash / zsh
```

## Path A: capture and ship a thought

```bash
nw idea "short thought"
nw ideas
nw next
```

![ideas](../assets/captures/cli-ideas.svg)

![next](../assets/captures/cli-next.svg)

How the file looks: [Org-mode storage](org-storage.md). Full mini-spec loop:
[Idea → ship](idea-to-ship.md) (accept → build → **verify**). Another repo:
[Outbound](outbound.md).

## Path B: agent or automation

```bash
nw skills install
nw ideas --json
nw hub --json
nw next --json
```

![hub JSON](../assets/captures/cli-hub.svg)

Install skills, then use `/nw-orient` (or the skill that matches your step) in Cursor or Claude.
Claim done with `/nw-verify`. Full catalog: [Agent surface](agent-surface.md).
Humans can stay on the CLI or open `nw tui` ([Desk](../capabilities/tui.md)).

## Path C: see your hours

```bash
nw                                     # today + this week
nw report --week
nw topics --unmapped
nw map <base-topic> bucket=Acme
```

![Dashboard](../assets/captures/cli-nw-dashboard.svg)

![Weekly report](../assets/captures/cli-report-week.svg)

Deeper loop: [Track time](track-time.md) and [Weekly ops](weekly-ops.md).

## Day one habit

- [Idea → ship](idea-to-ship.md) / [Outbound](outbound.md): governing spec → verify
- [Daily ops](daily-ops.md): agenda → tasks → next/hub → light report
- [Weekly ops](weekly-ops.md): map unknowns → review → snapshot → close loops

Architecture overview: [Workflow architecture](../concepts/workflows.md).
