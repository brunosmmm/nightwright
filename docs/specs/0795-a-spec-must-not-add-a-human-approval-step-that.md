---
id: SPEC-0795
title: A spec must not add a human approval step that nobody asked for
short_title: "No unasked approval steps in specs"
status: proposed
owner: user
created: 2026-12-27
source_idea: IDEA-1908
parent: none
kind: feature
---

## Context

A spec can invent a step in which the human must approve something. SPEC-0781 (IDEA-1879) was split
off approved UI work as a `## Split remainders` line that said the work "starts with a mockup the
human approves". Its implementer stopped and asked the human to approve a mockup for two muted
hover lines, although the page's layout was approved and did not change. The wait held IDEA-1799,
IDEA-1792 and IDEA-1868 for over two hours.

Today no prompt says when a spec may ask for approval. A spec is written, split and reviewed by two
personas: `spec_writer` (`src/nightwright/agentic/personas/spec_writer.md`, also in split mode,
SPEC-0290) and `spec_reviewer` (`personas/spec_reviewer.md`, which also suggests splits).

```nw-picture
part: Agent runs
picture: none
```

## Goals / Non-goals

**Goals**
- The spec writer, the splitting step and the spec reviewer add a human approval step only when the
  human asked for one or an approved layout changes.
- The spec reviewer sends any other approval step back.

**Non-goals**
- nightwright's own gates: spec review, waivers, parks, escalations raised at run time and the
  human-only front matter keys.
- Changing specs that are already accepted or done, SPEC-0781 included.
- The implementer's and the other reviewers' prompts.
- The interactive skills a person drives (`/nw-new-work`, `/nw-rework`).
- A lint rule that searches spec text for approval words.

## Decision

One shared rules text, `personas/approval_rules.md`, is included in the `spec_writer` and
`spec_reviewer` prompts. It allows a human approval step in two cases only and makes the step state
which one. The reviewer reports any other approval step as `must_fix`, so the verdict cannot be
`approve` and the writer must remove it. The rule is applied by the two roles' judgment; no code
reads spec text for it.

## Design

### 1. The rules text

A new file `src/nightwright/agentic/personas/approval_rules.md` holds:

```markdown
## Human approval steps

A human approval step is anything in a spec that makes the work wait for a person to approve,
confirm, accept or sign off: a design step, an acceptance criterion, a Test plan step, a
`(post-merge)` check, an open question or a question the implementer is told to ask. A mockup the
human must approve before live files change is one. nightwright's own gates (spec review, waivers,
parks, human-only keys) are not steps of a spec and are not meant here.

A spec has such a step only in two cases:

1. **The human asked for it.** Their words are in the source idea, the epic, a human note of this
   campaign or the project's instructions. What a role wrote is not the human asking: a spec, a
   `## Split remainders` line, an idea filed from one (its summary has `Split from SPEC-NNNN`), a
   suggested split or a review finding. Such text counts only as far as it quotes the human.
2. **An approved layout changes.** A layout is approved when the human approved its page or mockup.
   It changes when something on it moves, is resized, removed or rearranged, or a new area (panel,
   section, column, card) is added. Text, values or lines added inside an existing area do not
   change it. A new page with no approved layout changes none.

A step that has a case says which, in the step itself: `Approval basis: the human asked: "WORDS"
(WHERE)` or `Approval basis: changes the approved layout of PAGE: WHAT`. Otherwise there is no
step: the work is built and checked without one. This holds for a spec you write or revise, a part
of a split, the scope of a `## Split remainders` line and the scope of a suggested split. A part of
a split keeps a step of the original only if the step passes this test.
```

### 2. The prompts

- `personas/spec_writer.md` gets the placeholder `{{approval_rules}}` once, after its `Always:`
  list. This covers every write mode, split mode included, because all use this template.
- `personas/spec_reviewer.md` gets `{{approval_rules}}` once, before `## Check`, and this bullet
  under `## Check`:

  ```markdown
  - **Approval steps** — a human approval step (see *Human approval steps*) with no `Approval basis:`
    line, or with one that does not hold, is a `must_fix` finding, also in the scope of a
    `## Split remainders` line. Its `suggested_fix` removes the step, or adds the basis line when
    one of the two cases holds. The verdict is then `revise` (or `split` when the spec is also too
    big), and no `suggested_splits` scope carries the step.
  ```

The verdict schema and the review flow do not change: a `revise` verdict already sends the finding
to the writer.

### 3. Filling the placeholder

- `agentic/personas.py`: add `approval_rules` to `PLACEHOLDERS`; `build_context` fills it from the
  file, as it does `test_rules` (SPEC-0779). One helper reads the file.
- `agentic/spec_review.py`: `review_context` fills the same key through that helper, so
  `nw spec review` outside a campaign gets the text too and not `(none)`.

## Alternatives considered

- **Copy the rule into both templates** — the two copies would drift.
- **A linter that rejects approval words** — it cannot tell whether the human asked or whether a
  layout changes, and it would flag specs that only mention approval, such as this one.
- **Forbid approval steps altogether** — the idea keeps the two cases.

## Acceptance criteria

- [ ] `personas/approval_rules.md` states what an approval step is, the two allowed cases (the human
      asked; an approved layout changes), that text a role wrote is not the human asking, that lines
      added inside an existing area do not change a layout, and the `Approval basis:` line.
- [ ] The rendered `spec_writer` prompt holds the rules text exactly once and no
      `{{approval_rules}}`.
- [ ] The rendered `spec_reviewer` prompt holds the rules text exactly once, both from a campaign's
      context and from `review_context` (`nw spec review`).
- [ ] The rules text says it applies to a part of a split, a `## Split remainders` scope and a
      suggested split's scope.
- [ ] `spec_reviewer.md` says that an approval step with no basis, or with one that does not hold,
      is a `must_fix` finding and that the verdict is then `revise` or `split`.

## Test plan

- **Automated tests:** a new `tests/test_approval_rules.py` with the one module marker
  `pytestmark = pytest.mark.fast`, building prompts as the SPEC-0779 tests in
  `tests/test_agentic_personas.py` do:
  - the rules file holds the phrases of criteria 1 and 4;
  - each of the two templates has `{{approval_rules}}` exactly once;
  - `build_context` plus `build_prompt` gives, for both personas, the rules text exactly once;
  - `spec_review.review_context` fills `approval_rules`, and the reviewer prompt built from it
    holds the text and no `(none)` in its place;
  - the reviewer template holds the **Approval steps** bullet with `must_fix`.
- **Regression guard:** `tests/test_agentic_personas.py`,
  `tests/test_agentic_persona_registry.py` and `tests/test_agentic_persona_defs.py` pass, and
  `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** N/A — the change is prompt text, which the automated tests read.

## Rollout / migration

No data moves. The next spec written or reviewed after the runner runs the merged code gets the
rules. Specs already accepted keep their steps.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; the named tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
