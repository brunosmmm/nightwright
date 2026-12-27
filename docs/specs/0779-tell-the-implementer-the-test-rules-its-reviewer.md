---
id: SPEC-0779
title: "Tell the implementer the test rules its reviewer applies, and have it check its diff against them before reporting done"
short_title: "Implementer gets the test rules"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
source_idea: IDEA-1870
parent: SPEC-0552
tags: [agentic, review, cost]
---

## Context

The test reviewer
([test_reviewer.md](../../src/nightwright/agentic/personas/test_reviewer.md), *Review*) requires,
for every acceptance criterion, a test that fails if the criterion is broken. It also enumerates
the change's edge and failure cases (empty input, boundaries, error paths, permission and
idempotency, concurrency) and rates an untested behavior-bearing one `major`.

The implementer
([implementer.md](../../src/nightwright/agentic/personas/implementer.md), step 4) is only told to
write or extend the tests named in the Test plan. It is judged by rules it was never given.

The boardwright steward reported (IDEA-1870, 2026-12-27; not re-checked here) that 8 of 11
started boardwright specs were sent back at first review, and that for 5 of them untested cases
were the only major findings. Each send-back costs an implementer run, a gate and a review.

## Goals / Non-goals

**Goals**
- The implementer gets the same test rules the test reviewer applies, from one shared text.
- The implementer checks its diff against those rules before it reports `done`.
- The effect is measured: the share of first reviews sent back only for untested cases.

**Non-goals**
- Making the review less strict. Severities and verdict rules do not change.
- Changing which tests an implementer runs
  ([SPEC-0645](./0645-coding-agents-run-out-of-their-45-minutes-waiting.md)).
- Giving the implementer the other reviewers' rules (conformance, adversarial).
- Criteria and test steps that the implementer is not allowed to carry out (IDEA-1871).
- A new field in the implementer's output schema.

## Decision

The test rules move out of `test_reviewer.md` into one file,
`src/nightwright/agentic/personas/test_rules.md`, which both the test reviewer's and the
implementer's prompts include through a `{{test_rules}}` placeholder. The implementer prompt
tells it to check its diff against these rules before reporting `done`, to write the missing
tests, and to name the test for each criterion in the Test record. There is no flag: the change
is prompt text only and applies to every builtin implementer run.

## Design

### The shared text

New file `personas/test_rules.md`, with no `{{…}}` placeholder in it (`render` substitutes in a
single pass):

```markdown
- Every acceptance criterion has a test that fails if the criterion is broken. A criterion with
  no such test is `must_fix`.
- A criterion whose only test would still pass with the behavior removed (tautology,
  over-mocking, asserting on the mock, no assertion) is `major`.
- Every edge and failure case of the change has a test: empty input, boundaries, error paths
  (every refusal the diff adds is one), permission and idempotency, and concurrency where the
  diff has any. An untested material one is `major` when it is behavior-bearing, `minor` when
  cosmetic.
- **Regression:** a removed test, or a visibly weakened assertion, without a justification in
  the spec is `must_fix`.
```

### Wiring (`agentic/personas.py`)

- `PLACEHOLDERS` gains `test_rules`; so do the `implementer` and `reviewer` sets of
  `ROLE_PLACEHOLDERS`, so a declared persona of those roles may use it.
- `build_context` always sets `test_rules` to the file's text with trailing newlines stripped.
  The file is read per call, like the templates, so nothing is read at import (SPEC-0698).
- `Persona.template` stays the raw file; the text appears only in the rendered prompt.

### `test_reviewer.md`

*Review* keeps what is the reviewer's own procedure and replaces the rules with the placeholder:

- it opens with `Judge the tests by these test rules (the implementer was given the same text):`
  followed by `{{test_rules}}`;
- it keeps the instruction to list, for every criterion, the tests that would fail (name, file,
  what is asserted), and to say in `ac` which criterion or `file:function` a case belongs to;
- it keeps the `minor` bullet for unrelated or flaky tests, the gates bullet, the truncated-diff
  bullet, the security-category bullet and the post-merge paragraph.

The three bullets that state the rules (missing test, tautological test, edge and failure cases)
and the *Regression* bullet are removed from the template, so each rule is stated once. The
listing instruction still refers to `removed` through the *Tests touched* section.

### `implementer.md`

- Step 4 becomes: `Write or extend the tests named in the spec's Test plan, and any other test
  the **Test rules** below call for.` No step is renumbered (the red-base paragraph names steps
  by number).
- A new paragraph before **Test tier marker**:

  ```markdown
  **Test rules (the reviewer's own).** The test reviewer judges your change by these rules:

  {{test_rules}}

  Before you report `done`, check your diff (`git diff {{base}}`, plus untracked files) against
  them. For every acceptance criterion, and for every refusal, error path and boundary the diff
  adds, find the test that would fail if it were broken, by reading the test's assertions; write
  the ones that are missing and run them as step 5 says. In the `### Test record`, name the
  test for each criterion (`AC<n>: path::name`). A `(post-merge)` criterion needs none. In a
  red-base fix there are no criteria and no Test record: the rules apply to the code your diff
  adds.
  ```

The check is a reading of the tests. It does not ask the implementer to break the code and rerun,
and it does not widen what may be run: only the test files SPEC-0645 allows, which include the
files the implementer added or changed.

### Resumed sessions (`agentic/sessions.py`)

A resumed implementer (SPEC-0556) gets `IMPLEMENTER_CONTINUATION`, not the template, and its
session may predate this change. The continuation gains, before its closing sentence, a
`## Test rules` section holding `{{test_rules}}` and the sentence `Before you report done, check
your whole diff against them again.` The reviewer continuation is unchanged.

## Alternatives considered

- **Put the rules in the project's CLAUDE.md or AGENTS.md** — the requester wants it in the nw
  workflow, for every project.
- **Copy the rules into both templates and test that they match** — two texts to edit; one
  included file cannot drift.
- **Expand the include inside `Persona.template`** — `template` would no longer be the file on
  disk, which the registry tests rely on.
- **A required `test_coverage` field in the implementer's verdict** — a schema change and a new
  way for a run to be rejected; the Test record line is enough to read back.

## Acceptance criteria

- [x] `personas/test_rules.md` exists with the four rules of Design, including their severities,
      and has no `{{` in it.
- [x] The rendered prompts of `implementer` and `test_reviewer` both contain the file's text
      verbatim, neither contains `{{test_rules}}` or renders it as `(none)`, and neither template
      file repeats a rule sentence of the shared file.
- [x] The test reviewer's prompt still requires the per-criterion list of tests and keeps its
      `minor`, gates, truncated-diff, security-category and post-merge rules.
- [x] The implementer prompt tells it to check its diff against the rules before reporting
      `done`, to write the missing tests, to name the test per criterion in the Test record, and
      how the check applies to `(post-merge)` criteria and to a red-base fix.
- [x] The implementer prompt's SPEC-0645 text about which tests to run is unchanged.
- [x] A resumed implementer's continuation prompt contains the shared text and the instruction to
      check the diff again.
- [x] A declared implementer or reviewer persona whose template uses `{{test_rules}}` is valid.
- [ ] (post-merge) The share of first reviews sent back only for untested cases is recorded in
      As shipped for at least 20 campaigns before and 20 after the merge. Check: run the script
      in Rollout / migration with the merge time.

## Test plan

- **Automated tests:**
  - `tests/test_agentic_personas.py` (existing module, tier already set):
    - build both prompts from `build_context`; assert the file's text is in each, no
      `{{test_rules}}` remains, each template file holds the placeholder exactly once and none of
      the file's bullet lines;
    - assert the file holds the four rules with `must_fix` / `major` / `minor`, "fails if the
      criterion is broken", "every refusal", "boundaries", and no `{{`;
    - assert the implementer prompt has the check paragraph's sentences (before `done`, write
      the missing ones, `AC<n>: path::name`, post-merge, red-base) and that the existing
      `test_implementer_prompt_targeted_tests` still passes unchanged;
    - assert the reviewer prompt keeps the list instruction and the retained bullets. Update
      `test_test_reviewer_registered_and_template` to check the severity and regression words on
      the rendered prompt, since "weakened" moves to the shared file.
  - `tests/test_agentic_sessions.py` (existing module): on the resumed loop, the implementer's
    continuation prompt contains the file's text and the check-again sentence.
  - `tests/test_agentic_persona_defs.py` (existing module): a declared implementer and a declared
    reviewer template using `{{test_rules}}` validate; the existing role-placeholder test passes.
- **Manual verification:** `uv run nw campaign prompt <campaign> implementer` and
  `uv run nw campaign prompt <campaign> test_reviewer` on any campaign (it prints the prompt
  without running it); both show the same rules.
- **Regression guard:** `tests/test_agentic_persona_registry.py` and
  `tests/test_agentic_persona_run_settings.py` pass unchanged; `python3 tools/spec_lint.py`
  exits 0.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_agentic_personas.py tests/test_agentic_sessions.py
  tests/test_agentic_persona_defs.py tests/test_agentic_persona_registry.py
  tests/test_agentic_persona_run_settings.py`: 279 passed. The registry and run-settings modules
  are unchanged.
- AC1: `tests/test_agentic_personas.py::test_rules_file_holds_the_four_rules`
- AC2: `tests/test_agentic_personas.py::test_both_prompts_include_the_rules_once`
- AC3: `tests/test_agentic_personas.py::test_test_reviewer_prompt_keeps_its_own_procedure`
- AC4: `tests/test_agentic_personas.py::test_implementer_prompt_checks_its_diff_against_the_test_rules`
- AC5: `tests/test_agentic_personas.py::test_implementer_prompt_targeted_tests` (unchanged)
- AC6: `tests/test_agentic_sessions.py::test_loop_two_implementer_and_reviewers_resume_their_sessions`
- AC7: `tests/test_agentic_persona_defs.py::test_declared_implementer_and_reviewer_may_use_test_rules`
- AC8 is post-merge and needs no test.
- Manual: `uv run nw campaign prompt IDEA-1870-20261227-d3fb implementer` and `… test_reviewer`
  both exit 0 and show the same rules.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- The affected tests were left to gating.

### As shipped

The spec review (857db1ef9417) was admitted after one revision; its findings that the text above
does not carry are applied as follows.

- `test_rules.md`, first bullet, also says: a `(post-merge)` criterion cannot be observed before
  merge and needs no test; the code it depends on is still covered by the other rules. The
  implementer paragraph does not repeat it, so both roles read the same exemption.
- `test_reviewer.md` keeps one line of its own: a test listed under `removed` in *Tests touched*
  is a removed test under the Regression rule.
- The implementer checks `git diff --merge-base {{base}}` plus untracked files, so changes that
  landed on the base after the branch point are not taken for its own.
- The continuation sentence reads: `Before you report done, check your whole diff against these
  rules, write the missing tests, and name the test for each criterion in the ### Test record
  (AC<n>: path::name).`, with `### Test record` and `AC<n>: path::name` as code.
- Measurement (AC8): a campaign open at `MERGE_TIME` may have run either prompt and is dropped.
  Add this to the script, before the `n = …` line:
  `if c["created_at"] < sys.argv[1] <= (c["ended_at"] or "9999"): continue`

## Rollout / migration

No data moves and no flag. The text takes effect for runs started after the runner is on the new
code.

Measurement, for the post-merge criterion. A first review is "sent back" when it has a
`must_fix` or `major` reviewer finding, and "only for untested cases" when all of those come from
`test_reviewer` (a proxy: it also counts tautological and removed tests; read a few of the
findings to confirm). Only campaigns with a `test_reviewer` run count. Only the code reviewers
count, the same set `first_review_must_fix` / `first_review_major` are computed from;
`spec_reviewer` findings are excluded.

```bash
for t in campaigns runs findings; do
  nw campaign export --since 2026-12-01 --table $t --stdout > $t.jsonl
done
python3 - MERGE_TIME <<'EOF'
import json, sys
load = lambda t: [json.loads(l) for l in open(t + ".jsonl")]
tested = {r["campaign"] for r in load("runs") if r["persona"] == "test_reviewer"}
blocking = {}
for f in sorted(load("findings"), key=lambda f: f["seq"]):
    if f["persona"] in ("conformance_reviewer", "test_reviewer", "adversarial_reviewer") and f["severity"] in ("must_fix", "major"):
        blocking.setdefault(f["campaign"], []).append(f["persona"])
rows = {"before": [], "after": []}
for c in load("campaigns"):
    if c["campaign"] not in tested:
        continue
    n = (c["first_review_must_fix"] or 0) + (c["first_review_major"] or 0)
    first = blocking.get(c["campaign"], [])[:n]
    side = "after" if c["created_at"] >= sys.argv[1] else "before"
    rows[side].append(bool(first) and set(first) == {"test_reviewer"})
for side, r in rows.items():
    print(side, len(r), sum(r), round(sum(r) / len(r), 3) if r else None)
EOF
```

`MERGE_TIME` is the merge's UTC time in the format of `created_at`.

## Split remainders

None.

## Post-merge checks

- AC8 — pending — IDEA-1870-20261227-d3fb — run the script in Rollout / migration with the merge time.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual step performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
