---
id: SPEC-0822
title: "Picture rules: arrows through the part that does the work, and exact words for conditions"
short_title: "Picture rules: arrows and words"
status: done
owner: user
kind: feature
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-2003
parent: SPEC-0785
milestone: "M9: agentic workflow"
tags: [specs, agentic]
---

## Context

The repeated picture test (IDEA-1912) gave 7 of 10 specs that needed no correction, and the target is 8. Of 179 facts,
176 were right, 3 misleading and none wrong. Before the picture rules it was 173 of 195 right, 15 misleading and 7 wrong.

The three misleading facts are of two kinds:

- **An arrow past the part that does the work.** SPEC-0804 draws "Worker clean-up trims Saved installs". The clean-up
  (`worker.gc`) calls `dep_cache.evict`, and the Dependency cache is drawn in the same picture.
- **A wider or different word than the condition.** SPEC-0812 says "no other worker free", but the condition is that no
  other worker is in service; a busy one counts as in service (`workers._update_waits`). SPEC-0798 says agents have "own
  slots", but agent jobs have their own limit and share the worker slots.

The shared rules (`src/nightwright/agentic/personas/picture_rules.md`, rules 6 and 7) already say that every fact comes
from the spec or the code and that an arrow is no shortcut. They do not say how to check either.

```nw-picture
part: Agent runs
picture: none
```

## Goals / Non-goals

**Goals**
- Whoever writes or checks a picture has two concrete checks: name the function behind each arrow, and compare each word
  for a condition or limit with its source.
- The three misleading pictures are correct.
- The picture test is repeated on the next ten specs with pictures.

**Non-goals**
- A program that checks arrows or words.
- Other pictures than the three named ones.
- The draft rules of the first test (`docs/design/spec-pictures/writer-rules.md`), which stay as the record of that test.
- A new picture type, limit or format key.

## Decision

Add the two checks to the shared picture rules, at most five lines longer in total, and to the picture notes of the two
reviewers (spec reviewer and conformance reviewer). Correct the three pictures with a block under each spec's As shipped.
Repeat the test after merge.

## Design

### Shared rules

In `personas/picture_rules.md`, which the spec writer, both reviewers and the implementer already receive:

- Rule 6 gains: "Compare each condition or limit in a title or text (free, available, own, all, always, only) with the
  one in the code or the spec: a busy worker is still in service, but not free."
- Rule 7 gains: "For each arrow, and each step from one actor to another, find the function that does the call, read or
  write (for unbuilt work, the one the spec's Design names). If it belongs to another box of the picture, the arrow goes
  through that box."

The wording may be tightened, but keeps: the six words, the function behind each arrow and step, and the route through
the box that owns it. The file is 82 lines today and stays at 87 or fewer, with lines no longer than its longest ones now.

### Reviewers' picture check

- `personas/pictures_spec_reviewer.md`: one bullet asking for both checks on every arrow and step and on every condition
  or limit. A failure is a `major` finding, as for the other bullets.
- `personas/pictures_conformance_reviewer.md`: the same two checks against the built code, in at most four lines. A false
  fact stays `must_fix`.

The writer's and implementer's notes do not change: the shared rules reach them.

### The three pictures

The three specs are `done`, so the block in their text is not edited. Each gets one complete `nw-picture` block at the end
of its As shipped section, a copy of the old block with only these changes. That block is then the effective one.

| Spec | Change |
|---|---|
| SPEC-0804 | Replace the link `[Worker clean-up, Saved installs, trims]` with `[Worker clean-up, Dependency cache, asks to trim]`. The link from Dependency cache to Saved installs gets the label `"reads, writes, trims"` (quoted, as it holds commas). `says` of Dependency cache: "Restores, saves and removes saved installs". `says` of Worker clean-up: "Also has old saved installs removed". |
| SPEC-0812 | The step "becomes due with no other worker free" says "becomes due with no other worker in service". The title says "With no other worker in service, gates wait out an update, to a limit". |
| SPEC-0798 | `says` of Tests: "Snapshots the files; agent jobs get a limit, share slots". |

Their other arrows already go to the part that does the work.

## Alternatives considered

- **A program that checks arrows against imports** — a box in a picture is a plain name and often no file, so a program
  cannot tell which function an arrow stands for.
- **Editing the old blocks in place** — a spec past `draft` is not silently rewritten; As shipped is how a picture is
  corrected.
- **Only the reviewer checks** — the writer would keep making the mistake and each one would cost a review round.

## Acceptance criteria

- [x] `picture_rules.md` tells the reader to find, for each arrow and each step between two actors, the function that does
      the call, read or write, and to route the arrow through the box of the picture that owns that function.
- [x] `picture_rules.md` tells the reader to compare each condition or limit in a title or text with the code or the spec,
      and names free, available, own, all, always and only.
- [x] `picture_rules.md` has at most 87 lines.
- [x] The spec reviewer's and the conformance reviewer's picture notes each ask for both checks.
- [x] The effective picture of SPEC-0804 has no arrow from Worker clean-up to Saved installs and has one from Worker
      clean-up to Dependency cache.
- [x] The effective picture of SPEC-0812 says "in service" in its title and in the step where the gate becomes due.
- [x] The effective picture of SPEC-0798 says that agent jobs get a limit and share the slots, not that they have own
      slots.
- [ ] (post-merge) Of the first 10 specs with pictures written and reviewed through the normal steps after this spec is
      merged, at least 8 need no correction after review. Check: a separate agent that did not write or review them checks
      every fact and the need for each picture against its spec and code, applying both new checks; record the counts of
      specs and of right, misleading and wrong facts with
      `nw spec postmerge SPEC-0822 AC8 --passed|--failed --evidence "…"`.

## Test plan

- **Automated tests:** in `tests/test_picture_notes.py`, which already has its one tier marker, a test asserting that the
  shared rules hold the function-behind-the-arrow check and the six words, and that both reviewer notes ask for both
  checks. `uv run pytest -q tests/test_picture_notes.py` passes.
- **Manual verification:**
  - `wc -l src/nightwright/agentic/personas/picture_rules.md` prints at most 87.
  - For each of the three specs, `nightwright.pictures.read` on the file's text returns no problem and the corrected
    content (run with `uv run python -c`).
  - `python3 tools/spec_lint.py` and `python3 tools/test_tiers.py --check` exit 0.
- **Regression guard:** the existing tests of `tests/test_picture_notes.py` pass unchanged, and the project's gates pass.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_picture_notes.py`: 61 passed, the earlier tests unchanged.
- `wc -l src/nightwright/agentic/personas/picture_rules.md`: 87. No line is longer than the longest one before.
- `nightwright.pictures.read` on SPEC-0798, SPEC-0804 and SPEC-0812: no problem, and each returns the corrected picture.
- `python3 tools/test_tiers.py --check`, `python3 tools/spec_lint.py --write-ledger` and
  `python3 tools/spec_lint.py`: exit 0.
- The affected tests were left to gating.
- Tests per criterion, all in `tests/test_picture_notes.py`:
  - AC1, AC2, AC3, AC4: `::test_the_rules_and_both_reviewers_ask_for_the_arrow_and_word_checks`
  - AC5: `::test_the_effective_picture_of_spec_0804_trims_through_the_dependency_cache`
  - AC6: `::test_the_effective_picture_of_spec_0812_says_in_service`
  - AC7: `::test_the_effective_picture_of_spec_0798_says_agent_jobs_share_the_slots`
  - AC8 is checked after merge.

## Rollout / migration

No data moves. After merge, the prompts of projects with pictures on hold the new text. The first 10 specs with pictures
after that are the repeated test.

## Split remainders

None.

## Post-merge checks

- AC8 — pending — IDEA-2003-20261227-115c — a separate agent that did not write or review them checks every fact and the need for each picture against its spec and code, applying both new checks; record the counts of specs and of right, misleading and wrong facts with `nw spec postmerge SPEC-0822 AC8 --passed|--failed --evidence "…"`.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
