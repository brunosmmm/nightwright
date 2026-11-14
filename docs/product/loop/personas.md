# Who does the work

A **persona** is one judgment step of the loop. Each is a fresh, headless Claude run (Cursor is an
option) with its own budget and time limit. It does its one job and returns one verdict, such as
"pass" or "fix". The persona never moves the campaign by itself: plain code reads the verdict and
decides what happens next. A **campaign** is one spec's trip through the loop.

## The four jobs you need to know

| Persona | What it does for you |
|---|---|
| **Implementer** | Reads the spec and writes the change in the campaign's worktree. It runs on every implement step, including each fix round. |
| **Gate triager** | Runs when a required gate (one of your test or lint commands) is red. It reads the log and decides: fix the code, retry the gate, waive the failure as unrelated, or escalate to you. |
| **Reviewers** | Three of them read the change in parallel. The conformance reviewer checks each acceptance criterion against the code. The test reviewer asks whether the tests would catch a regression. The adversarial reviewer reads for bugs, security holes and concurrency problems. |
| **Spec writer and spec reviewer** | Used when you queue an idea instead of a finished spec. The writer drafts the spec, and the reviewer approves it, asks for a revision, or says it is too big and should be split. |

The reviewers' findings are added up by code into a score. A borderline score may call a fifth
persona, the **review triager**, which can waive only minor findings.

## Models

The default profile (`balanced`) has Sonnet implement and triage and Opus review. Lean mode with
role tiers changes this: reviewers then run on Sonnet. The exact table is in the reference.

## Where to read more

The remaining personas (review marshal, findings collator, conflict resolver, divergence triager),
the models and budgets of each, and how a project can declare its own are in the reference:
[Personas: full roster](personas-reference.md) and
[Persona runs, backends and declared personas](persona-runs.md).
