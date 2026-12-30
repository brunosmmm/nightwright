---
id: SPEC-0992
title: "merge.docs_only_paths: allow a file name pattern such as docs/specs/BOARDWRIGHT-*.md"
short_title: "File name patterns in docs_only_paths"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
kind: feature
source_idea: IDEA-2423
parent: SPEC-0552
tags: [agentic, merge, close, config]
depends_on: [SPEC-0234, SPEC-0991]
---

## Context

`merge.docs_only_paths` names the paths of a project that no gate reads. Two things use it:
`nw queue merge --docs-only`
([SPEC-0234](./0234-docs-only-merge-requests-and-conductor-skill-routing.md)), and the close
step, which keeps a green gate run when the base moved only in these paths
([SPEC-0991](./0991-close-step-keep-a-green-re-gate-when-the-base.md)).

An entry is an exact path or a `dir/` prefix. `_check_docs_only_paths`
([project.py](../../src/nightwright/agentic/project.py)) refuses `*`, `?` and `[`, and
`docs_only_violations` ([gitops.py](../../src/nightwright/agentic/gitops.py)) compares entries
literally.

boardwright's most frequent docs commits are new specs, `docs/specs/BOARDWRIGHT-NNNN-*.md`.
It cannot list them: the only entry that covers future file names is `docs/specs/`, and that
also covers `docs/specs/map/`, which its system-map gate reads. So neither docs-only merges nor
SPEC-0991 help for its spec commits.

```nw-picture
part: Merging
picture: none
```

## Goals / Non-goals

**Goals**
- An entry of `merge.docs_only_paths` may use `*` to stand for part of one file or folder name.
- Docs-only merges and the close step match such entries the same way.
- Exact entries and `dir/` entries keep their meaning.

**Non-goals**
- `**`, `?` and `[...]`: they stay refused.
- Changing any project's `merge.docs_only_paths`, nightwright's or boardwright's. A project
  adds its own pattern.
- Checking that no gate reads the paths an entry covers. The list stays the project's own
  statement.
- Any other path list, such as a gate's `paths` or `merge.regenerate`.

## Decision

In `merge.docs_only_paths`, a single `*` matches zero or more characters of one path segment and
never a `/`. So `docs/specs/BOARDWRIGHT-*.md` covers the specs directly in `docs/specs/` and
nothing under `docs/specs/map/`. An entry that ends in `/` is still a directory prefix, and may
use `*` in the same way. `**`, `?` and `[` are still refused. This replaces the "no globs" rule
of SPEC-0234 for `*` only.

## Design

**Matching** (`docs_only_violations`, [gitops.py](../../src/nightwright/agentic/gitops.py)).
Each entry is matched against the whole repo-relative path, case-sensitively:

- The entry is split at each `*`, the pieces are taken literally (`re.escape`) and joined with
  `[^/]*`. Every other character, including `[` in a path, stands for itself.
- An entry not ending in `/` must match the whole path.
- An entry ending in `/` must match the start of the path, up to and including that `/`; any
  rest may follow.

`*` also matches a leading dot and an empty string. An entry without `*` behaves exactly as
today. `fnmatch` is not used, because its `*` matches `/`.

**Regenerate targets stay exact.** `plan_merge`
([queue.py](../../src/nightwright/agentic/queue.py)) and the docs-only check in
`prepare_close` ([close.py](../../src/nightwright/agentic/close.py)) pass
`docs_only_paths + merge.regenerate paths` as one list (SPEC-0255). A regenerate path is a file
name, not a pattern, so the function takes it apart:
`docs_only_violations(paths, allow, exact=())`, where a path in `exact` is covered only by
equality. Both callers pass the regenerate paths as `exact`. The carry check in `finish_close`
passes no `exact`, as today.

**Validation** (`_check_docs_only_paths`,
[project.py](../../src/nightwright/agentic/project.py)). An entry containing `**`, `?` or `[`
is refused with its key path, with the message
``only a single `*` within one path segment is supported``. The other checks (string, not
empty, not absolute, no `..`) stay.

**Config text.** The `docs_only_paths` comment in `STARTER` also says that `*` matches within
one file or folder name.

No other change: the three users of the list already go through `docs_only_violations`.

## Alternatives considered

- **`fnmatch` or a shell-style glob** — `*` crosses `/`, so `docs/specs/*.md` would also cover
  `docs/specs/map/`.
- **The pattern syntax of a gate's `paths`** (`*`, `?`, `**`) — more than is needed, and it
  would widen what a list that skips gates can cover.
- **An exclude list** (`docs/specs/` except `docs/specs/map/`) — a new key, and a folder added
  later would be covered without anyone saying so.

## Acceptance criteria

- [x] A project config whose `merge.docs_only_paths` holds `docs/specs/BOARDWRIGHT-*.md` or
      `docs/*/notes/` loads. An entry containing `**`, `?` or `[` is refused with its
      `merge.docs_only_paths[<i>]` key path, as are the entries refused today for other reasons.
- [x] `docs/specs/BOARDWRIGHT-*.md` covers `docs/specs/BOARDWRIGHT-0082-x.md` and
      `docs/specs/BOARDWRIGHT-.md`, and does not cover `docs/specs/map/_map.yaml`,
      `docs/specs/BOARDWRIGHT-1/x.md`, `docs/specs/OTHER-0001.md`,
      `docs/specs/BOARDWRIGHT-0082.md.bak` or `old/docs/specs/BOARDWRIGHT-0082.md`.
- [x] `docs/*/notes/` covers `docs/a/notes/x/y.md` and not `docs/a/b/notes/y.md`.
- [x] Entries without `*` cover the same paths as before, and a regenerate path containing `*`
      covers only the path equal to it.
- [x] `nw queue merge --docs-only` accepts a branch whose changed paths all match a pattern
      entry, and refuses one that also changes a file under `docs/specs/map/`.
- [x] The close of a docs-only merge request accepts a diff covered by a pattern entry, and
      parks `not_docs_only` for a path the pattern does not cover.
- [x] After a green close gate run, a base move that only adds a file matching a pattern entry
      is merged without a second gate run; a move that also adds a file under
      `docs/specs/map/` gates again.
- [x] The `STARTER` config text says what `*` matches in `docs_only_paths`.

## Test plan

- **Automated tests** (all four modules exist and keep their speed-tier marker):
  - `tests/test_agentic_gitops.py`: `docs_only_violations` with the covered and uncovered
    paths of the criteria above, a `*` directory prefix, literal `.` and `[` handling, and a
    regenerate path with `*` passed as `exact`. The existing exact-and-prefix test stays.
  - `tests/test_agentic_project.py`: pattern entries load; `**`, `?` and `[` are refused with
    their key path. The `docs/*.md` case moves from the refused list to the accepted one.
    `STARTER` mentions `*`.
  - `tests/test_agentic_queue_merge.py`: `--docs-only` plan with a pattern entry, accepted for
    matching paths and refused with a `docs/specs/map/` file.
  - `tests/test_agentic_close.py`: the carry after a base move (matching file carried, map file
    re-gates) and the docs-only merge request check with a pattern entry.
- **Manual verification:** none; the tests use real git repositories.
- **Regression guard:** the existing docs-only and base-carry tests in these modules pass, and
  the project's gates pass.

### Test record (2026-12-29)

`uv run pytest -q tests/test_agentic_gitops.py tests/test_agentic_project.py
tests/test_agentic_queue_merge.py tests/test_agentic_close.py
tests/test_agentic_close_regenerate.py -n 4`: 331 passed. The affected tests are left to gating.

- AC1: `tests/test_agentic_project.py::test_docs_only_paths_accepts_patterns`,
  `::test_docs_only_paths_names_the_only_supported_glob`, `::test_docs_only_paths_rejects_bad`
- AC2: `tests/test_agentic_gitops.py::test_docs_only_violations_star_stays_within_one_segment`
- AC3: `tests/test_agentic_gitops.py::test_docs_only_violations_star_in_a_directory_prefix`
- AC4: `tests/test_agentic_gitops.py::test_docs_only_violations_exact_and_prefix_only`,
  `::test_docs_only_violations_takes_every_other_character_literally`,
  `::test_docs_only_violations_exact_paths_are_not_patterns`,
  `tests/test_agentic_queue_merge.py::test_docs_only_plan_does_not_read_a_regenerate_path_as_a_pattern`,
  `tests/test_agentic_close.py::test_docs_only_close_does_not_read_a_regenerate_path_as_a_pattern`
- AC5: `tests/test_agentic_queue_merge.py::test_docs_only_accepts_paths_matching_a_pattern_entry`,
  `::test_docs_only_refuses_a_map_file_beside_a_pattern_entry`
- AC6: `tests/test_agentic_close.py::test_docs_only_close_with_a_pattern_entry`
- AC7: `tests/test_agentic_close.py::test_a_base_move_matching_a_pattern_keeps_the_gate_run`,
  `::test_a_base_move_the_pattern_does_not_cover_regates`
- AC8: `tests/test_agentic_project.py::test_docs_only_paths_default_valid_and_in_starter`

## Rollout / migration

No data moves and no default changes. An nw without this change refuses a config with a `*`
entry, so a project adds such an entry only once the nw that runs its campaigns has it.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named test files pass.
- [x] No regressions (the project's gates pass).
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
