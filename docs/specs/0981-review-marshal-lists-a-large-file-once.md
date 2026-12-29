---
id: SPEC-0981
title: The review marshal lists a file with many hunks once and gives its answer once
short_title: "Marshal: large files listed once"
status: done
owner: user
created: 2026-12-29
source_idea: IDEA-2388
parent: none
---

## Context

The review marshal ([SPEC-0554](./0554-marshal-review-packet-and-delta-reviews.md)) maps each
acceptance criterion to the diff hunks and tests that implement it. In a trial campaign
(2026-12-29, claude backend, haiku) it ended with `error_max_budget_usd` after 383 s and 134,923
output tokens, at 0.273 USD of its 0.25 USD budget, and the reviewers got no map. Three causes:

- One generated file (`.kicad_pcb`) supplied 384 of the 400 candidate hunk names, and the model
  repeated all of them under six criteria.
- The names are sorted by path and then cut at 400, so files after the generated one were dropped,
  real source files (`IsoIO.zen`, `Relays.zen`) among them.
- The model wrote the whole answer as text (126,380 characters), because the prompt says "Finish with
  ONE JSON object". The claude CLI takes a `--json-schema` answer only through its
  `StructuredOutput` tool, so it asked again and the model wrote the answer a second time.

The second answer was accepted by the CLI, and the budget error came after it, so the run had a
usable map that was thrown away.

## Goals / Non-goals

**Goals**
- A file with many hunks takes one line of the marshal's list and one string of its answer.
- One file can never push another file off the list.
- The marshal writes its answer once on every backend (claude, cursor, pi).
- Every reader of the map accepts the whole-file form.
- A map the CLI accepted before the budget ran out is kept.

**Non-goals**
- No new setting and no higher budget.
- The other personas' prompts and the shared queue invariants are unchanged.
- Recovering answers of other personas from a failed run.

## Decision

Code lists a file with many hunks (or tests) as one name that carries the count, and shortens the
list by collapsing the largest files, never by cutting files off while any file can still be
collapsed. The marshal may name a whole file. Its template asks for one answer, through the
`StructuredOutput` tool when there is one and as plain JSON otherwise. When a marshal run ends on
its budget after an accepted `StructuredOutput` call, the queue uses that call's answer.

## Design

**Candidates** (`src/nightwright/agentic/packet.py`). Names are grouped per file:

- A file with more than 20 hunks is listed once: `path (384 hunks)`. More than 50 tests:
  `path (57 tests)`. Twenty keeps line ranges for ordinary source files and bounds what one file can
  cost; tests are more useful by name, so their limit is higher.
- If the list is still over its cap (400 hunk names, 200 test names, as before), files are collapsed
  the same way, the one with the most names first, until it fits.
- Only when every file with more than one name is collapsed and there are still more files than the
  cap is the list cut, in path order. The packet then holds `candidates.hunks_cut` /
  `candidates.tests_cut` with the number of names left out, and the marshal's input carries it.

The limits are constants, not settings: they bound a prompt and nobody has a reason to tune them.

**The map** (`clean_map`). Entries stay strings, so `nw.review_packet.v1` and the marshal's output
schema do not change. An entry of the answer is kept as follows, duplicates removed:

- a listed name: as it is;
- a bare `path`, or `path (N hunks)` whatever N is, of a listed file: the listed whole-file name
  if the file is collapsed, else the bare path, which stands for all its listed hunks;
- a `path:range` or `path::test` of a collapsed file: the listed whole-file name, because the marshal
  can read the file and the code cannot say the range is wrong;
- anything else is dropped, as before.

**Readers.** Reviewers get the map inlined (`view`) and the collator gets it in its input; both
prompts now say that a path without line numbers stands for the whole file. In a delta review
"mapped hunks" of a whole file means any change to that file. The dashboard (`artifacts.py`) reads
only `ac` and `coverage`, and the map's strings are not parsed anywhere else.

**One answer.** The template no longer says "Finish with ONE JSON object". It says to give the answer
once: by calling `StructuredOutput` when that tool exists, writing none of the answer as text, else
as one JSON object and nothing else. The wording depends on the tool and not on the backend's name,
so one template serves all three. Cursor and Pi still get their schema footer ("Reply with a single
JSON object …"), which agrees with the second case. The shared invariant ("Finish by emitting the
JSON verdict") is left alone, since every persona uses it; the template says that the tool call is
that verdict.

**An answer before the budget error.** `runner.accepted_answer(run_dir, schema)` returns the input of
the last `StructuredOutput` call in `stream.jsonl` whose tool result is not an error, when the run's
result is `error_max_budget_usd` and the input fits the schema. `_apply_marshal` uses it when the run
has no verdict. This is safe here because the marshal is read-only, decides nothing, and its map is
cleaned against the candidates like any other. The run itself stays recorded as failed with its full
cost, and the `review_packet` event has `recovered: true`. It is not done in `parse_result`: there it
would apply to every persona, and an implementer or reviewer stopped by its budget may have been
stopped in the middle of its work.

## Alternatives considered

- **Raise the budget** — ruled out by the request, and it pays for the repetition.
- **Drop generated files by extension** — needs a list per project, and a criterion can be about one.
- **Give each file an equal share of the 400 names** — a partial list of a file still costs its
  share under every criterion, and the ranges left out look like they do not exist.
- **A template per backend** — three texts to keep in step for one sentence.
- **Take the first answer from the text block** — unverified text; the accepted tool call is the
  answer the CLI itself validated.

## Acceptance criteria

- [x] A file with more than 20 hunks (or 50 tests) is one entry with its count in the packet's
      candidates and in the marshal's prompt.
- [x] A file with any number of hunks or tests does not remove another file from the list, unless
      the number of files itself is over the cap; then the packet and the prompt say how many names were
      left out.
- [x] The map keeps a whole-file entry in each form listed in Design, once, and still drops names
      of files that are not listed.
- [x] The packet with a whole-file entry validates, and the prompts of the reviewers (full and
      delta) and of the collator explain the form.
- [x] The marshal's template asks for the answer once and serves claude, cursor and pi.
- [x] A marshal run that ends with `error_max_budget_usd` after an accepted `StructuredOutput` call
      gives the packet its map; a run whose call was rejected, or with another error, does not.
- [x] No setting is added and the marshal's budget is unchanged.

## Test plan

- **Automated tests:** `tests/test_agentic_packet.py`: the list for a repository with one large
  and several small files, collapsing to fit the cap, the cut count, the tests list, and each form in
  `clean_map`. `tests/test_agentic_personas.py`: the marshal's prompt, and the whole-file note in the
  reviewers' prompts. `tests/test_agentic_collator.py`: the note in the collator's prompt.
  `tests/test_agentic_stream.py`: `accepted_answer` on accepted, rejected, other-error and
  missing streams. `tests/test_agentic_packet_queue.py`: a marshal run through the queue that ends
  on its budget, with an accepted answer.
- **Manual verification:** build the candidate list from the trial's diff and compare its size
  with the trial's; run `accepted_answer` on the trial's own run directory; one marshal call on
  that input if it can be run alone for under 0.30 USD.
- **Regression guard:** the affected tests on the worker box; the existing packet tests keep their
  expected names for small files.

**Checks performed (2026-12-29)**

- Candidate list from the trial's saved diff (the trial's worktree is gone, so the hunks were rebuilt
  from the diff; the first 400 names equal the trial's 400): 850 hunks in all. Before: 400 names,
  19,098 characters. After: 22 names, 1,021 characters, nothing cut. The generated file is one line
  (`829 hunks`), and `IsoIO.zen`, `Relays.zen` and three small files that were cut are listed.
- `accepted_answer` on the trial's run directory returns its map of 10 criteria. Cleaned against the
  new list, AC2 to AC7 have one entry each instead of 384.
- One real claude call (haiku, medium, the trial's arguments and 0.25 USD limit) with the new template
  and list: success in 14 s, 0.0058 USD, 3,921 output tokens, one `StructuredOutput` call, no text, all
  10 criteria mapped. The persona could read only the files the diff creates. Cursor and Pi were not
  called; their schema footer and the template's text were checked by reading.
- Affected tests with guards on the worker box (GATEJOB-5794, the `integration`, `tui`, `remote` and
  `perf` tiers left out): 13,158 passed, 16 skipped.

## Rollout / migration

None. A packet written before this change has only hunk names, which `clean_map` still accepts.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
