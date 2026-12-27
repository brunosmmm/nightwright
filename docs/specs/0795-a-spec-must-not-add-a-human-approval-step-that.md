---
id: SPEC-0795
title: A spec must not add a human approval step that nobody asked for
short_title: "No unasked approval steps in specs"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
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

A human note (`nw queue resume --note`) lives only in `state['pending_brief']`, which a spec write
or revise clears before the review runs, and the reviewer's prompt does not show it. A reviewer
that checks who asked for a step could not see that the human did.

```nw-picture
part: Agent runs
picture: none
```

## Goals / Non-goals

**Goals**
- The spec writer, the splitting step and the spec reviewer add a human approval step only when the
  human asked for one or an approved layout changes.
- The spec reviewer sends any other approval step back.
- The spec writer and the spec reviewer of a campaign see every human note given to it.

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
which one. A campaign keeps its human notes and shows them to both roles. The reviewer reports any
other approval step as `must_fix`, so the verdict cannot be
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

1. **The human asked for it.** Their own words ask for it: in the source idea, the epic, a human
   note of this campaign or the project's instructions. What a role wrote is not the human asking,
   wherever it stands: a spec (an epic included), an exploring agent's summary, a
   `## Split remainders` line, an idea filed from one (its summary has `Split from SPEC-NNNN`), a
   suggested split or a review finding. Such text counts only as far as it quotes the human. In an
   idea or an epic, words are the human's only where the text quotes them or says that the human
   asked. A note marked `(human)` is the human's; a `(conductor)` note counts only as far as it
   quotes them.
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
- Both templates get `{{human_notes}}` once, under a heading `## Human notes of this campaign`. So
  do the two continued-session prompts in `agentic/sessions.py`, `SPEC_WRITER_CONTINUATION` and
  `SPEC_REVIEWER_CONTINUATION`, which show the whole list, not only what is new.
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

### 3. Keeping the human notes

A campaign keeps every human note in `state['human_notes']`, a list of `{by, text}` that a spec
write, a spec review or any other new brief does not clear. `apply_resume` in `agentic/queue.py`,
where it adds `plan['note']` to `pending_brief`, also appends to this list when `plan['by']` is
`human` or `conductor`. Notes that nightwright or a judge writes into the brief are not added.
`pending_brief['human_notes']` stays as it is.

### 4. Filling the placeholders

- `agentic/personas.py`: add `approval_rules` and `human_notes` to `PLACEHOLDERS`. `build_context`
  fills `approval_rules` from the file, as it does `test_rules` (SPEC-0779); one helper reads the
  file. It fills `human_notes` from the state's list, one `- (human) TEXT` or `- (conductor) TEXT`
  line per note in the order given (later lines of a note indented), or `(none)` when empty.
- `agentic/spec_review.py`: `review_context` fills `approval_rules` through that helper, and takes
  the notes text as an argument that defaults to `(none)`. So `nw spec review` outside a campaign
  shows the rules and `(none)`.
- `agentic/queue.py`: where the campaign's `spec_reviewer` calls `review_context`, it passes the
  rendered notes, because those values are merged over `build_context`'s.

## Alternatives considered

- **Copy the rule into both templates** — the two copies would drift.
- **A linter that rejects approval words** — it cannot tell whether the human asked or whether a
  layout changes, and it would flag specs that only mention approval, such as this one.
- **Forbid approval steps altogether** — the idea keeps the two cases.

## Acceptance criteria

- [x] `personas/approval_rules.md` states what an approval step is, the two allowed cases (the human
      asked; an approved layout changes), that text a role wrote is not the human asking (an epic,
      another spec and an exploring agent's summary included, unless it quotes the human or, for an
      idea or epic, says the human asked), that lines added inside an existing area do not change a
      layout, and the `Approval basis:` line.
- [x] The rendered `spec_writer` prompt holds the rules text exactly once and no
      `{{approval_rules}}`.
- [x] The rendered `spec_reviewer` prompt holds the rules text exactly once, both from a campaign's
      context and from `review_context` (`nw spec review`).
- [x] After a resume note and a spec write, the next `spec_reviewer` and `spec_writer` prompts of
      the campaign hold the note's text marked with who gave it, continued sessions included. With
      no note, and in `nw spec review` outside a campaign, the section says `(none)`.
- [x] The rules text says it applies to a part of a split, a `## Split remainders` scope and a
      suggested split's scope.
- [x] `spec_reviewer.md` says that an approval step with no basis, or with one that does not hold,
      is a `must_fix` finding and that the verdict is then `revise` or `split`.

## Test plan

- **Automated tests:** a new `tests/test_approval_rules.py` with the one module marker
  `pytestmark = pytest.mark.fast`, building prompts as the SPEC-0779 tests in
  `tests/test_agentic_personas.py` do:
  - the rules file holds the phrases of the first criterion and of the one that begins "The rules
    text says";
  - each of the two templates has `{{approval_rules}}` exactly once;
  - `build_context` plus `build_prompt` gives, for both personas, the rules text exactly once;
  - `spec_review.review_context` fills `approval_rules`, and the reviewer prompt built from it
    holds the text and no `(none)` in its place;
  - the reviewer template holds the **Approval steps** bullet with `must_fix`;
  - `review_context` without notes gives `(none)`, and `build_context` renders `human` and
    `conductor` notes with their marks.
- **Automated test, the flow:** added to `tests/test_agentic_spec_sessions.py`, which already runs
  writer and reviewer rounds: resume a campaign with a note, let a spec write apply, and find the
  note in the next `spec_reviewer` and `spec_writer` prompts, first and continued ones. A note
  from a resume by the queue is not in the list.
- **Regression guard:** `tests/test_agentic_personas.py`,
  `tests/test_agentic_persona_registry.py` and `tests/test_agentic_persona_defs.py` pass, and
  `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** N/A — the automated tests read the prompts and carry a note through them.

### Test record (2026-12-27)

`uv run pytest -q tests/test_approval_rules.py tests/test_agentic_spec_sessions.py
tests/test_park_apply.py tests/test_dashboard_parked.py tests/test_agentic_personas.py
tests/test_agentic_persona_registry.py tests/test_agentic_persona_defs.py` — 329 passed.
`python3 tools/test_tiers.py --check` exits 0. The affected tests are left to gating.

Loop 1: the loop gate found one stale assertion, the key set of `review_context` in
`tests/test_spec_review_store.py`, which now holds `approval_rules` and `human_notes` (Design §4).
`uv run pytest -q tests/test_spec_review_store.py` — 23 passed. That gate stopped at its first
failure; the affected tests it did not reach are left to gating.

Loop 2: review found that a remote resume's reason was kept as `(human)`.
`uv run pytest -q tests/test_federation_actions.py tests/test_approval_rules.py
tests/test_agentic_spec_sessions.py` — 78 passed. AC4 is also covered by
`tests/test_federation_actions.py::test_a_remote_resume_reason_is_kept_as_the_conductors`.

- AC1: `tests/test_approval_rules.py::test_rules_file_states_the_rule`
- AC2: `tests/test_approval_rules.py::test_a_campaign_prompt_holds_the_rules_exactly_once[spec_writer]`
- AC3: `tests/test_approval_rules.py::test_a_campaign_prompt_holds_the_rules_exactly_once[spec_reviewer]`,
  `::test_review_context_gives_the_rules_and_no_notes`,
  `tests/test_agentic_spec_sessions.py::test_a_resume_note_reaches_the_writer_and_reviewer_after_a_spec_write`
- AC4: `tests/test_agentic_spec_sessions.py::test_a_resume_note_reaches_the_writer_and_reviewer_after_a_spec_write`,
  `::test_a_continued_review_shows_a_note_given_since_its_first_run`,
  `::test_only_a_person_s_own_note_is_kept`,
  `::test_a_resume_without_a_note_keeps_earlier_notes_and_later_ones_append`;
  `tests/test_approval_rules.py::test_campaign_notes_are_marked_and_kept_in_order`,
  `::test_no_notes_render_as_none`, `::test_review_context_gives_the_rules_and_no_notes`
- AC5: `tests/test_approval_rules.py::test_rules_file_states_the_rule`
- AC6: `tests/test_approval_rules.py::test_the_reviewer_sends_an_unasked_approval_step_back`
  (checks `must_fix`, `revise` and `split`)

### As shipped

- Two callers of `apply_resume` put generated text in `plan['note']` while `by` is `human`. They set
  `plan['human_note']`, which `apply_resume` takes in place of `note` for `state['human_notes']`:
  the park judge's apply (`None`, the judge wrote the note) and the dashboard's resume (only the
  typed note, without the "What the campaign parked on" text nightwright adds).
  `pending_brief['human_notes']` is unchanged for both.
- A third caller, the remote resume (`federation_actions._resume`, SPEC-0533), plans with `by`
  `human`, but its `--reason` is written by the remote sender, normally the conductor. It sets
  `plan['human_note_by']` to `conductor`, which `apply_resume` takes in place of `by` for the list
  entry. `plan['by']` is unchanged, so SPEC-0533's decision exemption holds. The action line does
  not carry the sender, so a reason the human sends this way is marked `(conductor)` too.
- So `tests/test_dashboard_parked.py::test_an_action_leaves_what_the_cli_leaves` now compares the
  states without `human_notes` and asserts the dashboard's list itself: a CLI `--note` is the
  person's as a whole, the dashboard's is only the typed part.
- In `spec_reviewer.md`, `{{approval_rules}}` stands before the implementer-limits section rather
  than directly before `## Check`: the SPEC-0782 test holds that section equal in both templates.

## Rollout / migration

No data moves. The next spec written or reviewed after the runner runs the merged code gets the
rules. A campaign state without `human_notes` reads as an empty list, so a note given before the
merge and already cleared from the brief is not shown. Specs already accepted keep their steps.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
