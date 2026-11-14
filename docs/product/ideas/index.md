# Write a spec

The loop builds what the spec says, no more and no less. How good the result is depends on how
clearly the spec says what "done" means. A **spec** is a short document with a decision,
acceptance criteria and a test plan. An **idea** is the rougher thing before it: a plain-text
entry in an org file that you own, with a stable id such as `IDEA-042`.

```mermaid
flowchart LR
    T(("a thought")) --> C["Capture<br/>nw idea"]
    C --> X["Explore<br/>until clear"]
    X --> S["Write the spec<br/>decision, criteria, tests"]
    S --> R["Review<br/>nw spec review"]
    R -- "revise" --> S
    R -- "approve" --> Q["Queue<br/>nw queue add"]
```

## What makes a spec buildable

- **One campaign's worth.** A **campaign** is one spec's trip through the loop. Aim for up to ten
  acceptance criteria in one area of the code. If it is bigger, split it.
- **Decided, not discussed.** The Decision section names one approach.
- **Checkable criteria.** Each acceptance criterion can be proven by a test or a command. "Handle
  errors" is weak. "An empty title exits non-zero with the message `empty title` and writes nothing"
  is strong.
- **A test plan.** Name the tests that prove each criterion. Your gates (the commands the loop
  runs) are what actually checks them.
- **Non-goals.** Name the tempting extras you do not want.

## A complete example

```markdown
## Context
`acme export` writes a CSV but cannot write JSON, so scripts have to parse the CSV.

## Goals
- `acme export --format json` writes a JSON array to stdout.

## Non-goals
- No change to the default format. No new dependencies.

## Decision
Add a `--format` option (`csv` default, or `json`) to `acme export`, implemented in
`src/acme/export.py` with the standard `json` module.

## Design
`export_rows()` already returns a list of dicts. The json format dumps that list. An unknown
format value exits 2 with the message `unknown format: <value>`.

## Acceptance criteria
- [ ] `acme export --format json` prints a JSON array with one object per row and exits 0.
- [ ] `acme export` with no option prints the same CSV as before.
- [ ] `acme export --format xml` exits 2 and prints `unknown format: xml`.

## Test plan
- `tests/test_export.py::test_json_format` checks the array and the exit code.
- `tests/test_export.py::test_csv_default` checks the CSV is unchanged.
- `tests/test_export.py::test_unknown_format` checks the exit code and the message.
```

## The steps

1. **Capture** an idea in seconds: `nw idea "short thought" --project Acme`. See
   [Capture ideas](capture.md).
2. **Explore** it until someone with no context could build it. See
   [Explore until it is ready](explore.md).
3. **Write the spec** with `nw spec new --from-idea IDEA-042`, then fill in the sections. See the
   full field rules in [Write a spec the loop can build](spec.md).
4. **Review** it: `nw spec review SPEC-NNNN` answers approve, revise or split.
5. **Queue** it with `nw queue add SPEC-NNNN --yes`. See [Get started](../guides/get-started.md).

You can also queue an explored idea directly with `nw queue add IDEA-NNN --yes`. The loop then
writes the spec itself and has it reviewed before building. The idea is the only input it gets,
so explore it well first.

`nw next` prints the next command for every open idea, which is the quickest way to see what is
waiting on you.

![nw next](../assets/captures/cli-next.svg)
