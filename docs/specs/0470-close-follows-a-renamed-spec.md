---
id: SPEC-0470
title: Close follows a spec file the branch renamed
status: done
owner: user
created: 2026-11-08
updated: 2026-11-16
tags: [agentic]
depends_on: [SPEC-0186, SPEC-0175]
source_idea: none
parent: none
---

## Context

A campaign records `spec.rel_path` when it opens. An implementer may renumber the spec,
which git records as a rename, and the campaign still points at the old path. Close then
reads a file that is not there and diffs the accepted text against an empty document, so
a campaign that already passed review goes to triage instead of merging. IDEA-1024 did
this on 2026-11-08: SPEC-0458 was renamed to SPEC-0463, review had passed, and close
reported `spec text changed outside allowed sections` with the new side reduced to `{}`.

## Goals / Non-goals

**Goals**

- A campaign whose spec file the branch renamed (a renumber) closes against the renamed
  file instead of failing the spec-change guard on an empty document.
- A gate triage already in flight for the missing path returns to CLOSING instead of
  opening another implement round.

**Non-goals**

- Does not follow a rename chain (A→B→C) where the intermediate file is gone; that case
  still fails closed to triage.
- Does not follow copies (`C` status) or renames outside `docs/specs/`.
- Does not retarget a path that is still present in the worktree.
- Does not relax the spec-change guard for any field except the frontmatter `id` on a
  rename destination.

## Decision

When the recorded path is missing, close uses the newest `docs/specs/` rename of that
path whose destination is still in the worktree; a rename whose destination is gone is
skipped. Only a direct rename of the recorded path is followed. The campaign's
`spec.rel_path` follows it, and so do `spec.id` and `spec_id` when the new file has an
id. A path that is still on disk is never retargeted. Once the file is a rename
destination, the spec-change guard ignores the frontmatter `id` (the renumber) and still
rejects every other governing edit. A gate triage that is in flight for that missing path
goes back to CLOSING against the renamed file instead of opening another implement round.

## Design

`follow_renamed_spec` (`src/nightwright/agentic/close.py`) reads
`git log -M --diff-filter=R --name-status` for `docs/specs/`. It returns the destination of
the first (newest) `R` entry whose source equals the recorded path and whose destination is
a file in the worktree, else None. Because it matches only a source equal to the recorded
path, a chain A→B→C with B gone yields no match, returns None, and the guard fails closed
to triage, as the Non-goals state.

`adopt_renamed_spec` writes the new path onto the campaign: `spec.rel_path`, plus `spec.id`
and `state["spec_id"]` when the new file's frontmatter carries an id. It returns the new
path, or None when nothing changed.

`prepare_close` calls `adopt_renamed_spec` before the spec-change guard
(`close.py`, near line 974). The queue's gate-triage apply
(`src/nightwright/agentic/queue.py`, near line 4171) calls it before the triager's verdict
is routed; on a rename it records a note and finishes with `finish("CLOSING",
"spec_renamed")`, so a run that already started for the missing path spends no loop and
routes no triager verdict. The spec-change guard treats a rename destination as allowed to
differ from the accepted text in the frontmatter `id` only.

A missing path with no rename is unchanged, and the guard still fails closed.

## Alternatives considered

- **Have the implementer not renumber the spec** — a prompt rule cannot stop it, and
  renumbering is legitimate (`nw spec reserve` collisions), so close has to cope.
- **Record the new id on the campaign instead of following git history** — needs a new
  channel from the implementer to the queue; the rename is already in git and costs no
  extra protocol.
- **Follow rename chains** — extra cost for a case not seen; failing closed to triage is
  safe, so it is left out of scope.

## Acceptance criteria

- [x] A spec file that is present is not retargeted.
- [x] After the branch renames that file, the spec-change guard fails on the old path and
      passes once the campaign adopts the new path.
- [x] The adopted campaign records the new path in `spec.rel_path` and the id from the new
      file in `spec.id` and `spec_id`.
- [x] On a rename destination, changing the frontmatter `id` passes the spec-change guard,
      and any other governing edit (e.g. an Acceptance criteria line) still fails it.
- [x] When several renames of the path exist, the newest whose destination is still in the
      worktree wins; a rename whose destination is gone is skipped.
- [x] A rename chain A→B→C where B is gone is not followed: `follow_renamed_spec` returns
      None and the guard still fails.
- [x] A gate triage whose spec path was renamed returns to CLOSING (reason
      `spec_renamed`) without another implement round and without a triager verdict being
      routed.

## Test plan

All named tests are `pytest` tests run with the affected-tests runner. Both modules
already carry their one module-level speed-tier marker (`tests/test_agentic_close.py`:
`pytestmark = pytest.mark.fast`; `tests/test_agentic_queue.py`:
`pytestmark = pytest.mark.integration`), so no new marker is added. When
`tools/test_tiers.py` exists, `python3 tools/test_tiers.py --check` must exit 0.

- `tests/test_agentic_close.py::test_renamed_spec_is_what_close_checks` — a present file
  is not retargeted (`follow_renamed_spec` returns None); after the rename the guard fails
  on the old path, `adopt_renamed_spec` returns the new path and sets `spec.rel_path`,
  `spec.id` and `spec_id`, and the guard then passes (`ok and gate is None`).
- `tests/test_agentic_close.py::test_rename_destination_guard_ignores_only_the_id` — on a
  rename destination an `id` change passes `spec_guard`, while an edit to an Acceptance
  criteria line still fails it.
- `tests/test_agentic_close.py::test_newest_rename_with_a_live_destination_wins` — two
  renames of the same path: the newest whose destination exists is returned; when the
  newest destination is gone the older live one is returned.
- `tests/test_agentic_close.py::test_rename_chain_fails_closed` — rename A→B then B→C
  (B gone): `follow_renamed_spec` returns None and `spec_guard` still fails.
- `tests/test_agentic_queue.py::test_triage_on_a_renamed_spec_returns_to_closing` — drive
  gate-triage apply for a campaign whose `spec.rel_path` was renamed; assert the next
  state is CLOSING with reason `spec_renamed`, the implement-round counter is unchanged,
  and no triager verdict was routed.
- Regression guard: the rest of `tests/test_agentic_close.py` (spec-guard cases) and
  `tests/test_agentic_queue.py` triage cases pass unchanged. Tests are run with
  `python3 tools/affected_tests.py --run uv run pytest -q`.

### Test record (2026-11-16)

- `uv run pytest -q tests/test_agentic_close.py tests/test_agentic_queue.py`: 244 passed,
  including the five named tests (`test_renamed_spec_is_what_close_checks`,
  `test_rename_destination_guard_ignores_only_the_id`,
  `test_newest_rename_with_a_live_destination_wins`, `test_rename_chain_fails_closed`,
  `test_triage_on_a_renamed_spec_returns_to_closing`).
- `python3 tools/test_tiers.py --check` exits 0.
- The full suite was left to gating.

### As shipped

The code (`follow_renamed_spec`, `adopt_renamed_spec`, the `_is_rename_destination` id
exemption, the `prepare_close` and gate-triage hooks) was already on the branch; this
loop added the four missing tests and ticked the criteria. No deviation from Design.

## Rollout / migration

None. The change is code-only and takes effect on the next close or triage apply; no
state migration, config or data move. Campaigns already parked on the old path close
correctly when re-run.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed.
- [x] No regressions in the close tests that cover the spec guard.
- [x] Spec body matches what shipped.
- [x] `docs/LEDGER.md` regenerated.

## Open questions

None.
