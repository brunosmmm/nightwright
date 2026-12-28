---
id: SPEC-0793
title: "Turn pictures on by default"
short_title: "Pictures on by default"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1910
parent: SPEC-0785
kind: feature
depends_on: [SPEC-0791]
tags: [specs, agents, prompts]
---

## Context

[SPEC-0791](./0791-pictures-in-specs-step-4-agents-write-check-and.md) made the spec writer, spec reviewer, implementer and
conformance reviewer write, check and correct pictures, but only in a project whose system map says `pictures: true`
(`system_map.pictures_on`, `src/nightwright/system_map.py`). It kept this off by default so that the test of how often a
picture needs correction could be repeated first. That test is its post-merge criterion AC8 (at least 8 of the first 10 specs
with pictures need no correction after review), which is `pending` when this spec is written. The human has decided that
this spec is built without waiting for it.

A project that keeps a map has to know about the extra key to get pictures.

```nw-picture
part: Ideas and specs
picture: none
```

## Goals / Non-goals

**Goals**
- A project with a system map gets the picture notes without setting anything.
- `pictures: false` turns them off.
- The default changes now, without waiting for the repeated test (IDEA-1912).

**Non-goals**
- Running or recording SPEC-0791's post-merge check (IDEA-1912).
- Writing a map for a project that has none (IDEA-1896 for boardwright). A project without a map behaves as before.
- Drawing pictures or the map (IDEA-1894).
- Making the queue hold a campaign until a post-merge check passes.
- Changing what the notes ask of a role.

## Decision

Pictures are on for every project with a system map unless its `_map.yaml` says `pictures: false`. This replaces one part of
SPEC-0791's decision, "off by default". The rest of SPEC-0791 stands, so this spec does not supersede it and does not edit it.

This is built now. It does not wait for SPEC-0791's AC8 (the repeated picture test, IDEA-1912): the human decided that this
change must not be held back by a follow-up idea. The test still runs on its own; if it later records `failed`, a new spec
turns the default back off.

## Design

### The default

`system_map.pictures_on(root)` is true when `_map.yaml` can be read as a mapping and its `pictures` key is absent or `true`.
It stays false, and never raises, for:

- no root, or a project with no `_map.yaml`;
- a `_map.yaml` that is unreadable or not a mapping;
- `pictures: false`;
- any other value, including an empty one. This stays a map format problem, so a mistyped `false` does not turn pictures on.

The callers (`picture_notes.note`, and through it `build_request` and `run_spec_review`) do not change.

### Texts that assumed "off"

- `agentic/personas/picture_rules.md`: another project's `docs/specs/SCHEMA.md` may have no "Picture blocks" section, so the
  rules must be enough alone. The sentence that points there says that the format is shown in the rules and that the
  `"Picture blocks" section of `docs/specs/SCHEMA.md`` says more where the project has one. The rules also state the limits
  they lack today: `part`, `inside` and each name at most 40 characters; a link label at most 40 characters; `where` and each
  field at most 60; at most 6 `fields`; `file` at most 120; at most 20 `links`.
- `docs/specs/SCHEMA.md`: *Picture blocks* ("Who writes and checks it") and *System map* (the `pictures` line of the example
  and the sentence below it) say that the default is on and `false` turns it off.
- `skills/nw-explore/SKILL.md`: the optional sketch applies to a project with a `docs/specs/map/_map.yaml` that does not say
  `pictures: false`.

nightwright's own `_map.yaml` keeps its `pictures: true` line. No part is added and no part's `does` changes.

## Alternatives considered

- **Build now and let the check follow**: the idea asks for the test to pass first.
- **Treat any value other than `false` as on**: a typing error would turn pictures on for a project that meant to turn them
  off.
- **On for projects without a map**: the notes name parts of the map, and the epic excludes a map nobody asked for.

## Acceptance criteria

- [x] `pictures_on` is true for a map whose `_map.yaml` has no `pictures` key or has `true`. It is false for no map, `false`,
      a non-boolean value, an empty value and a `_map.yaml` that is unreadable or not YAML.
- [x] A missing key is no map format problem; a non-boolean or empty value still is one.
- [x] For a map with no `pictures` key, the prompts of `build_request` for the four personas and of `run_spec_review` hold the
      role's note and the shared rules. With no map or with `pictures: false` they hold neither.
- [x] `picture_rules.md` shows the format without requiring a "Picture blocks" section in the project's `SCHEMA.md`, and states
      the limits listed in the Design.
- [x] The `nw-explore` skill offers the sketch for a map that does not say `pictures: false`, and its example block still
      passes `pictures.read` and `pictures.sketch_problems` with no problem.
- [x] `docs/specs/SCHEMA.md` says that `pictures` is on by default and that `false` turns it off.

## Test plan

- **Automated tests:**
  - `tests/test_system_map.py`: in `test_pictures_switch` the case without a key becomes on, and the other cases stay;
    `test_pictures_switch_never_raises` still passes; `test_nightwrights_own_map_turns_pictures_on` checks the new `SCHEMA.md`
    wording.
  - `tests/test_picture_notes.py`: the case without a key moves from `test_note_is_empty_when_the_switch_is_off` to a test that
    a map with no key gives all four notes, and gives them through `build_request` and `run_spec_review`; `false` and no map
    give none; `picture_rules.md` states the limits.
  - `tests/test_skills.py`: `test_explore_skill_describes_the_sketch_and_its_example_is_valid` checks the new condition.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none beyond the automated tests.
- **Regression guard:** `tests/test_agentic_personas.py`, `tests/test_agentic_spec_review.py`,
  `tests/test_agentic_spec_writer.py` and `tests/test_pictures.py` pass, and the project's gates pass.

### Test record (2026-12-27)

`uv run pytest -q tests/test_picture_notes.py tests/test_system_map.py tests/test_skills.py tests/test_agentic_personas.py
tests/test_agentic_spec_review.py tests/test_agentic_spec_writer.py tests/test_pictures.py`: 791 passed.
`python3 tools/test_tiers.py --check` exits 0. The affected tests and the other suites were left to gating.

- AC1: `tests/test_system_map.py::test_pictures_switch`, `::test_pictures_switch_never_raises`,
  `::test_pictures_stay_off_for_a_map_file_that_is_not_a_mapping`,
  `::test_pictures_stay_off_without_a_map_file_or_with_bad_bytes`
- AC2: `tests/test_system_map.py::test_pictures_switch`
- AC3: `tests/test_picture_notes.py::test_a_map_without_the_key_gives_the_note_and_the_prompt`,
  `::test_nw_spec_review_adds_the_reviewers_note_only_when_on`, `::test_note_is_empty_when_the_switch_is_off`,
  `::test_build_request_adds_the_note_only_when_on`, `::test_a_project_without_a_map_gets_no_note_in_the_prompt`
- AC4: `tests/test_picture_notes.py::test_the_shared_rules_stand_alone_and_state_the_limits`
- AC5: `tests/test_skills.py::test_explore_skill_describes_the_sketch_and_its_example_is_valid`
- AC6: `tests/test_system_map.py::test_nightwrights_own_map_turns_pictures_on`

## Rollout / migration

No data moves. This is built without waiting for SPEC-0791's AC8 (IDEA-1912); an earlier `blocked` stop on that line no
longer applies.

After merge, every project with a map and no `pictures` key gets the notes on its next run. A project that does not want them
adds `pictures: false`. An older `nw` keeps the old default.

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
