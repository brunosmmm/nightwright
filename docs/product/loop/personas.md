# Personas

A persona is one judgment step of the loop: it writes code, triages a failing gate, or reviews a
change. Each persona is a fresh headless run with its own budget and timeout, and it returns one
verdict. Code decides what happens next, so a persona never moves the campaign by itself.

These are the personas you need to know about:

| Persona | What it does | When it runs |
|---|---|---|
| `implementer` | Writes the change in the campaign worktree | Every implement step |
| `gate_triager` | Reads a failing gate and decides: fix, retry the gate, waive, or escalate | After a required gate fails |
| `conformance_reviewer` | Checks each acceptance criterion against the code, and returns pass or fix | Every review |
| `test_reviewer` | Asks whether the tests would catch a regression | Every review in `balanced` and `thorough` |
| `adversarial_reviewer` | Attacks the code by reading it: bugs, injection, concurrency | Every review in `balanced` and `thorough` |
| `spec_writer` | Writes the spec for an idea campaign | Idea campaigns only |

The reviewers run in parallel, and the loop acts on their verdicts together.

The other personas (the review marshal, the findings collator, the review triager, the spec reviewer,
the conflict resolver and the divergence triager), the models each one uses, and how declared
personas work are in the reference: [Personas: full roster](personas-reference.md) and
[Persona runs, backends and declared personas](persona-runs.md).
