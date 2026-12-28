---
id: SPEC-0814
title: No other project has a spec linter to widen for a qualified parent
short_title: "Qualified parent in other repos"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1971
parent: none
kind: feature
depends_on: [SPEC-0807]
---

## Context

[SPEC-0807](./0807-a-child-idea-in-another-project-than-its-epic.md) lets a spec name an epic in
another project (`parent: <Project>/<id>`). It changed this repo's `docs/specs/spec.schema.json`
and `tools/spec_lint.py`. Its remainder IDEA-1971 asks for the same change in each other project
that carries its own copy of the two files, boardwright first if it has one by then.

On 2026-12-27 no other project has a copy. The local and remote-tracking branches of the other
registered projects were searched (nothing was fetched) for a file named `spec.schema.json` or
`spec_lint.py`:

| Project | Copy of either file |
|---|---|
| boardwright | none (it has specs with a `parent:` line, but no schema and no linter) |
| RatosBar | none |
| comfort-assistant | none |
| jerome | none |
| pwrctl | none |

So there is no file to widen. What keeps boardwright working is that the spec writer skips its
schema check when a repo has no schema file (`check_parent_schema` in
`src/nightwright/agentic/spec_write.py`). No test covers that case:
`tests/test_spec_write_cross_repo.py` always copies the schema into the child repo.

```nw-picture
part: Ideas and specs
picture: none
```

## Goals / Non-goals

**Goals**
- Settle IDEA-1971 with a record of which projects have a copy.
- A test holds the behavior a project without a copy depends on.

**Non-goals**
- Adding a spec schema or a spec linter to a project that has none.
- Changing this repo's schema, linter or spec writer. SPEC-0807 already did that.
- Making the writer's check read a repo's linter as well as its schema.

## Decision

No linter and no schema is changed, in this repo or another. The campaign adds one test: a child
repo with no `docs/specs/spec.schema.json` gets a qualified `parent` without parking. A project
that takes a copy later takes it from a revision that has SPEC-0807, which already accepts the
qualified form.

## Design

- `tests/test_spec_write_cross_repo.py`: one new test on the existing `store` fixture. It removes
  the child repo's `docs/specs/spec.schema.json`, then checks that `check_parent_schema` accepts
  the qualified value and that a spec with that `parent` passes `validate_spec_change`.
- No file under `src/` or `tools/` changes. If the new test fails, the fault is in the writer and
  is fixed there; that is the one case where `src/` changes.
- `tools/spec_lint.py` loads modules from `src/nightwright/` by path, so it cannot be copied into
  another project as a single file. A project that wants it needs a decision of its own.

## Alternatives considered

- **Close the idea with no spec.** The remainder line of SPEC-0807 would stay open until a human
  wrote `deferred:` on it, and boardwright's case would stay untested.
- **Give boardwright a copy of the schema and linter.** The idea asks to widen copies that exist,
  not to create one.

## Acceptance criteria

- [x] With no `docs/specs/spec.schema.json` in the child repo, the writer's schema check does not
      reject a qualified `parent`, and a spec with that value passes `validate_spec_change`.
- [x] This repo's schema and linter still accept the qualified value
      (`test_epic_in_another_repo_is_found_quoted_and_accepted` passes).
- [x] The campaign changes no file under `tools/` and not `docs/specs/spec.schema.json`, and none
      under `src/` unless the new test showed a fault there.

## Test plan

- **Automated tests:** `tests/test_spec_write_cross_repo.py`, which keeps its one `fast` marker:
  the new no-schema test and the existing tests of the module.
  `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.
- **Regression guard:** the existing tests of that module; `python3 tools/spec_lint.py` exits 0;
  the project's gates pass.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_spec_write_cross_repo.py`: 19 passed.
- `python3 tools/test_tiers.py --check`: exit 0.
- `python3 tools/spec_lint.py`: exit 0, after the ledger was regenerated.
- The affected tests and the no-regressions suites were left to gating.
- AC1: `tests/test_spec_write_cross_repo.py::test_a_repo_with_no_schema_takes_the_qualified_value`
- AC2: `tests/test_spec_write_cross_repo.py::test_epic_in_another_repo_is_found_quoted_and_accepted`
- AC3: no test; checked in the diff, which touches nothing under `src/` or `tools/`, nor
  `docs/specs/spec.schema.json`.

## Rollout / migration

None. No data moves and no behavior changes.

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
