---
id: SPEC-0791
title: "Pictures in specs, step 4: agents write, check and correct the pictures"
short_title: "Agents write the pictures"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1895
parent: SPEC-0785
kind: feature
depends_on: [SPEC-0787, SPEC-0788]
tags: [specs, agents, prompts]
---

## Context

[SPEC-0787](./0787-pictures-in-specs-step-1-the-block-in-the-spec.md) added the `nw-picture` block and its reader
(`src/nightwright/pictures.py`). [SPEC-0788](./0788-pictures-in-specs-step-2-nightwright-s-system-map.md) added the system map
(`docs/specs/map/`) and a check for big gaps in it. No agent is told about either, so no spec gets a picture and nobody keeps
a part's description true.

The 2026-12-27 test (`docs/design/spec-pictures/README.md`) found the amount of pictures right, but no spec came through
without a correction. Common errors were titles that claim too much, missing marks and wrong files. The rules in
`writer-rules.md` carry those lessons and have not been tested.

```nw-picture
part: Agent runs
pictures:
  - type: design change
    title: Where a project's map turns it on, agents write and check pictures
    inside: system
    parts:
      - {name: Prompt builder, mark: changed, says: Adds the picture instructions to four roles, file: personas.py}
      - {name: Picture notes, mark: new, says: Writes what each role is told about pictures, file: picture_notes.py}
      - {name: Ideas and specs, mark: changed, says: Holds each project's switch for pictures, file: system_map.py}
    links:
      - [Prompt builder, Picture notes, asks]
      - [Picture notes, Ideas and specs, reads]
```

## Goals / Non-goals

**Goals**
- The spec writer writes the block by the tested rules, and the spec reviewer checks it.
- The implementer keeps the map and the picture true to what was built, and the conformance reviewer checks the result.
- nightwright compares a picture's files and marks with the files that changed.
- The exploring agent may add a sketch to an idea.
- Nothing changes for a project that has not turned pictures on.

**Non-goals**
- Drawing pictures or the map (IDEA-1894).
- A map for another project (IDEA-1896).
- A program that judges whether a picture is true or needed, or that stops a merge because of one. Reviewers judge.
- Checking part names against the map in code.
- Pictures for specs that already exist.

## Decision

A project turns pictures on with `pictures: true` in `docs/specs/map/_map.yaml`. It is off by default, and nightwright's own map
turns it on so that the test can be repeated through the normal steps. When it is on, the prompts of four roles (spec writer,
spec reviewer, implementer, conformance reviewer) get a picture note that includes one shared copy of the writer's rules. The
conformance reviewer's note also lists where the picture's files and marks disagree with the files that changed. The
`nw-explore` skill says an exploring agent may add a sketch.

The switch is in the map and not in `.nw/project.yaml` because an unknown key in the project config makes an older `nw`
refuse the whole config, which would stop campaigns. An unknown key in the map only warns unless a map file changed.

## Design

### The switch

`system_map.py` accepts an optional boolean `pictures` in `_map.yaml`; any other value is a format problem and counts as off.
`system_map.pictures_on(root) -> bool` is true only for a map whose `_map.yaml` holds `pictures: true`. It never raises: a
missing or unreadable map is off.

The root asked is the project's main checkout (`project_cfg["_root"]`) for a campaign run, and the review's `root` for
`nw spec review`.

### The notes

New module `src/nightwright/agentic/picture_notes.py`: `note(persona, root, *, worktree=None, base=None, spec_path=None) -> str`.
It returns `""` when the switch is off or the persona is not one of the four. Otherwise it returns the role's text followed by
the shared rules. The texts are markdown files beside the persona templates:

- `personas/picture_rules.md`: the rules and format of `docs/design/spec-pictures/writer-rules.md`, updated to point to the
  "Picture blocks" section of `SCHEMA.md` and the map in `docs/specs/map/`.
- `personas/pictures_spec_writer.md`: read the map; write the `part` and, by the test in the rules, the block or
  `picture: none`. When the work adds a main part or a part, or makes a part's `does` untrue, write a `### Map changes`
  subsection in `## Design` with one line per entry: `` - `<part name>`: <new does> `` (for a new part also the part it is `in`
  and its `owns` patterns).
- `personas/pictures_spec_reviewer.md`: check every fact in the block against the spec and the code; whether a picture was
  needed or is missing; and whether the `does` of each part the spec changes stays true. If it does not, the spec must hold
  the new wording under `### Map changes`. Each failure is a `major` finding with the corrected text as `suggested_fix`.
- `personas/pictures_implementer.md`: update `docs/specs/map/` in the same change (apply `### Map changes`; add new files to a
  part's `owns`; correct a `does` that is no longer true). If what was built differs from the effective picture, add a
  corrected block under `### As shipped`; never edit the block outside it.
- `personas/pictures_conformance_reviewer.md`: check the effective block and the map entries of the changed parts against the
  diff. A false fact in a picture, or a part description that is no longer true, is `must_fix`. Its `suggested_fix` is the
  corrected block under `### As shipped`, or the corrected map line. The comparison lines below are hints to verify, not
  findings by themselves.

`build_request` (`agentic/personas.py`) appends the note after `sessions.shape`, to the prompt that is sent and to
`fresh_prompt` when there is one, so a continued session gets it too. `run_spec_review` (`agentic/spec_review.py`) appends the
spec reviewer's note to its prompt. With an empty note both prompts are exactly as before.

### Files and marks against changed files

`pictures.compare(content, changed, files) -> list[str]` is pure. `changed` maps a path to `A`, `M` or `D`; `files` lists the
project's current files. It looks at each part with a `file` in each `design change` picture. A path matches `file` when it
equals it, ends with `/` + it, or lies under a folder of that path or name. It returns one sentence for each of:

- the part's `file` matches nothing in `files` or `changed`;
- the part has a mark and no changed path matches its `file`;
- the part has no mark and a changed path matches its `file`.

For the conformance reviewer, `picture_notes` reads the effective block of the spec in the worktree (so an As shipped block
wins). `changed` is the worktree against the merge base with `base` (committed, uncommitted and untracked files, renames
counted as a delete and an add). The note lists the sentences under "Picture against changed files", or says there is no
mismatch. With no block or no `design change` picture the list is left out. If git fails, the note says the files were not
compared, and the run goes on.

### The sketch

`skills/nw-explore/SKILL.md` gains an optional step: in a project whose map turns pictures on, the agent may put one
`nw-picture` block, fenced with exactly three backticks, in the Summary it writes. The step holds one valid example and says
this fence is the exception to the skill's "write org markup" rule.

### Documentation and nightwright's own map

`docs/specs/SCHEMA.md` documents the `pictures` key under *System map* and says under *Picture blocks* who writes and checks a
block. nightwright's `_map.yaml` gets `pictures: true`, and `prompt-builder.yaml` owns `agentic/picture_notes.py`.

### Map changes

- `Prompt builder`: Role, spec, earlier findings and picture rules

## Alternatives considered

- **Key in `.nw/project.yaml`**: an older `nw` rejects a config with an unknown key.
- **On for every project with a map**: the idea asks for the test to be repeated first.
- **Placeholders in the persona templates**: a template declared by a user or project would not have them, and an off switch
  would still change the prompt's blank lines.
- **A gate that fails on a mark mismatch**: a part may change through a file the picture does not name, so a program's answer
  is only a hint.

## Acceptance criteria

- [x] `pictures_on` is true for a map with `pictures: true` and false for no map, no key, `false` and a non-boolean value; the
      non-boolean is also a map format problem. nightwright's own map is on, owns `picture_notes.py` and has the new
      `Prompt builder` wording, and `SCHEMA.md` documents the key.
- [x] With the switch off, the prompts of `build_request` for the four personas and of `run_spec_review` hold neither a
      role's note text nor the shared rules of `picture_rules.md`, and equal the prompts built without the note (picture text
      that comes from the included `SCHEMA.md` stays).
- [x] With the switch on, the spec writer's and spec reviewer's prompts (the reviewer's in a campaign and from
      `nw spec review`) hold their note and the shared rules, with the `### Map changes` and need, fact and description
      checks of the Design.
- [x] With the switch on, the implementer's and conformance reviewer's prompts hold their note and the shared rules, also as
      the prompt of a continued session.
- [x] `compare` returns one sentence for each of the three mismatches and none for a matching picture, for a `file` given as a
      path, a file name or a folder.
- [x] The conformance reviewer's prompt lists the mismatches from committed, uncommitted and untracked changes against the
      base, using the As shipped block when there is one. A git failure yields the "not compared" line and no exception.
- [x] The `nw-explore` skill describes the optional sketch, and its example block passes `pictures.read` and
      `pictures.sketch_problems` with no problem.
- [ ] (post-merge) Of the first 10 specs with pictures written and reviewed through the normal steps, at least 8 need no
      correction after review. Check: a separate agent that did not write or review them checks every fact and the need for
      each picture against its spec and code; record the counts with `nw spec postmerge SPEC-0791 AC8 --passed|--failed
      --evidence "…"`.

## Test plan

- **Automated tests:**
  - New `tests/test_picture_notes.py`, with `pytestmark = pytest.mark.fast`: the notes per persona, switch on and off;
    `build_request` with a fresh and a continued session; `run_spec_review` with the fake runner; `compare` for each mismatch
    and match form; the changed-file list in a temporary git repository; the As shipped block; a git failure.
  - `tests/test_system_map.py`: `pictures_on`, the non-boolean problem, and nightwright's own map values.
  - `tests/test_skills.py`: the example block in `skills/nw-explore/SKILL.md` reads with no problem.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** N/A. The repeated test needs specs written after merge and is the post-merge criterion.
- **Regression guard:** `tests/test_agentic_personas.py`, `tests/test_agentic_spec_review.py`,
  `tests/test_agentic_spec_writer.py` and `tests/test_pictures.py` pass, and the project's gates pass.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_picture_notes.py tests/test_system_map.py tests/test_skills.py
  tests/test_agentic_personas.py tests/test_pictures.py`: passed.
- `uv run pytest -q -n auto tests/test_agentic_spec_review.py tests/test_agentic_spec_writer.py`: passed.
- `python3 tools/test_tiers.py --check`, `python3 tools/spec_lint.py`: exit 0.
- The affected tests were left to gating.
- AC1: `tests/test_system_map.py::test_pictures_switch`, `::test_pictures_switch_never_raises`,
  `::test_nightwrights_own_map_turns_pictures_on`
- AC2: `tests/test_picture_notes.py::test_build_request_adds_the_note_only_when_on`,
  `::test_nw_spec_review_adds_the_reviewers_note_only_when_on`,
  `::test_note_is_empty_when_the_switch_is_off`
- AC3: `tests/test_picture_notes.py::test_build_request_adds_the_note_only_when_on`,
  `::test_nw_spec_review_adds_the_reviewers_note_only_when_on`,
  `::test_the_role_texts_ask_for_what_the_design_says`
- AC4: `tests/test_picture_notes.py::test_a_continued_session_and_its_fallback_get_the_note`,
  `::test_the_role_texts_ask_for_what_the_design_says`
- AC5: `tests/test_picture_notes.py::test_compare_matches_a_path_a_name_and_a_folder` and the
  other `test_compare_*` tests
- AC6: `tests/test_picture_notes.py::test_the_conformance_prompt_lists_the_mismatches`,
  `::test_the_block_under_as_shipped_is_the_one_compared`,
  `::test_what_cannot_be_read_is_not_compared_and_does_not_raise`
- AC7: `tests/test_skills.py::test_explore_skill_describes_the_sketch_and_its_example_is_valid`
- AC8: post-merge, not checked.

After the first review: `test_the_conformance_prompt_lists_the_mismatches` now has `main` moved on
after the branch point (AC6), `tests/test_skills.py::test_explore_skill_passes_a_sketch_through_a_quoted_heredoc`
(AC7) and `tests/test_picture_notes.py::test_a_red_base_fix_has_no_comparison_section` were added,
and `uv run pytest -q tests/test_picture_notes.py tests/test_skills.py` passed.

### As shipped (2026-12-27)

- The picture in Context left out that a spec review run by hand (`spec_review.py`, part `Queue`)
  also asks for the note. The block below corrects it.
- A trailing `/` on a part's `file` is ignored. A `file` that matches nothing gets that sentence
  only, and the same sentence from two pictures is listed once.
- `note` never raises for the comparison: an unreadable or missing spec also yields the "not
  compared" line.
- The conformance note holds the role's text, then the comparison, then the shared rules.
- A campaign with no spec (a red-base fix) gets no comparison section, and the conformance
  reviewer is told not to ask it to edit `docs/specs/`.
- The `nw-explore` step has the agent pass a Summary with a sketch through a quoted heredoc,
  because bash runs a backtick fence inside double quotes as a command.

```nw-picture
part: Agent runs
pictures:
  - type: design change
    title: Where a project's map turns it on, agents write and check pictures
    inside: system
    parts:
      - {name: Prompt builder, mark: changed, says: Adds the picture instructions to four roles, file: personas.py}
      - {name: Picture notes, mark: new, says: Writes what each role is told about pictures, file: picture_notes.py}
      - {name: Ideas and specs, mark: changed, says: Holds each project's switch for pictures, file: system_map.py}
      - {name: Queue, mark: changed, says: Adds the note to a spec review run by hand, file: spec_review.py}
    links:
      - [Prompt builder, Picture notes, asks]
      - [Queue, Picture notes, asks]
      - [Picture notes, Ideas and specs, reads]
```

## Rollout / migration

No data moves. After merge, nightwright's campaigns get the notes; other projects are unchanged. The first 10 specs with
pictures are the repeated test. Removing the key from the map turns the notes off.

## Split remainders

- IDEA-1910 — Turn pictures on by default — a project with a map gets the picture notes unless it says `pictures: false`, built only once
  the post-merge check of SPEC-0791 is recorded as passed (needs: this)

## Post-merge checks

- AC8 — failed 2026-12-27 — IDEA-1895-20261227-a4ab — a separate agent that did not write or review them checks every fact and the need for each picture against its spec and code; record the counts with `nw spec postmerge SPEC-0791 AC8 --passed|--failed --evidence "…"`. — evidence: 2026-12-27: 7 of 10 specs need no correction (target 8). Three separate agents checked SPEC-0796, 0798, 0800, 0802, 0804, 0807, 0808, 0809, 0812, 0821 (the first ten with pictures written after the rules were merged; 0791 and 0792 are older) against spec and code: 179 facts, 176 right, 3 misleading, 0 wrong; all 10 pictures needed. Need correction: 0804 (arrow skips a part drawn in the picture), 0812 ('no other worker free' for 'in service', close call), 0798 ('own slots' for 'own limit', close call).

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
