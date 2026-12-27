---
id: SPEC-0644
title: "Rejected epic children count as decided, not as delivered"
short_title: "Rejected epic children are decided"
status: done
owner: user
created: 2026-12-23
updated: 2026-12-23
kind: feature
tags: [specs, epic, lint, roadmap]
source_idea: IDEA-1589
parent: none
---

## Context

An epic with a rejected child can never be marked `done`. A rejected child is a closed
decision, but these places count only `done` and `superseded` as finished:

- `tools/spec_lint.py:194` (rule 8, refuses the `done` epic), `:295` (ledger count) and `:299`
  (ledger checkbox).
- `src/nightwright/verify.py:173` and `:190` (`epic_children` check).
- `src/nightwright/workflow.py:23` (`_CHILD_COMPLETE`, the `/nw-rework` next hint).

The Roadmap disagrees with them: `src/nightwright/agentic/roadmap_view.py:25` counts `rejected`
as finished in an epic's `parts`, so an epic whose children were all rejected is offered for
closing, and its words present rejected children as finished.

This blocks closing SPEC-0501, whose children SPEC-0516 and SPEC-0517 were rejected on
2026-12-23.

## Goals / Non-goals

**Goals**
- An epic whose children are each `done`, `superseded` or `rejected` can be marked `done`.
- One meaning of a decided child in the linter, `nw spec verify`, the next hint, the ledger and
  the Roadmap.
- Rejected children are shown as decided, never as delivered.
- An epic whose children were all rejected is still refused.

**Non-goals**
- Closing SPEC-0501, or editing it. It still has unfinished children.
- Changing `depends_on` satisfaction (`queue.DEPENDENCY_SATISFIED`): a rejected spec satisfies
  no dependency.
- Changing the TUI ideas board roll-up (`tui/ideas_board.py`). It already leaves superseded and
  rejected children out of both of its numbers.
- Changing how the outbound `shipped` status counts in an epic.

## Decision

A child is **delivered** when it is `done` or `superseded`, and **decided** when it is delivered
or `rejected`. An epic with children may be closed only when every child is decided and not
every child is `rejected`. An epic without children keeps today's behaviour in each place.

Rejected children are counted and labelled separately everywhere a count of finished children is
shown.

## Design

### Shared meaning

`src/nightwright/specmeta.py` gains:

- `DELIVERED_CHILD = frozenset({"done", "superseded"})`
- `DECIDED_CHILD = DELIVERED_CHILD | {"rejected"}`
- `epic_tally(statuses) -> dict`: statuses are compared lower-cased, a missing one is
  undecided. It returns `total`, `delivered`, `rejected`, `undecided` (counts) and
  `all_rejected` (`total > 0 and rejected == total`).

`tools/spec_lint.py` stays standalone (see the `specmeta` module docstring; it must run in a
tree without the package), so it keeps its own copy of the two sets and `epic_tally`. A test
holds the copy equal to `specmeta`.

### Linter and ledger (`tools/spec_lint.py`)

- Rule 8: a `done` epic fails when `undecided > 0`, with the existing "children not finished"
  message listing only the undecided ids. It fails when `all_rejected`, with
  `epic 'done' but every child was rejected`. The module docstring's rule 8 line says the same.
- Ledger count: `(D/T done)` where `D = delivered` and `T = total`. When `rejected > 0` it reads
  `(D/T done · R rejected)`.
- Ledger checkbox: `[x]` for a delivered child, `[-]` for a rejected one, `[ ]` otherwise. The
  status word after the dash stays.
- `docs/LEDGER.md` is regenerated, since SPEC-0501's lines change.

### `nw spec verify` (`verify.py`)

`epic_children` uses `epic_tally`:

- undecided children: `fail` when the epic is `done`, else `warn`; only undecided ids are listed.
- `all_rejected`: `fail` when the epic is `done`, else `warn`, message `every child was rejected`.
- otherwise `pass`: `N children decided (D delivered, R rejected)`.

The closing judgment line reads "All child specs are done, superseded or rejected, and not all
rejected".

### Next hint (`workflow.py`)

`_CHILD_COMPLETE` is removed. `_epic_needs_extend` returns true when a child is undecided or
when `all_rejected` (so the hint stays `/nw-rework`). Its Breakdown checkbox rule is unchanged.

### Breakdown checkboxes

The epic's `## Breakdown / sub-specs` boxes stay author-ticked and no code reads a child's
status into them: an unticked box still blocks. When closing, the author ticks the line of a
rejected child and writes "rejected" on it. `SCHEMA.md` states this.

### Roadmap (`agentic/roadmap_view.py`, `agentic/dashboard/static/app.js`)

This extends the `progress` contract of SPEC-0638.

- `parts` becomes `{"finished", "rejected", "total", "closable"}`. `finished` is `delivered`
  (rejected no longer included). `closable` is
  `total > 0 and undecided == 0 and not all_rejected`.
- `progress` gains `rejected`, the number of rejected direct children. Its other four keys and
  its bar segments are unchanged: rejected children are in neither `total` nor `finished`.
- `_section` (`to_close`) and `_actions` (the close action) read `parts["closable"]`. The page's
  `closable(r)` reads it too, instead of comparing numbers.
- The close refusal for an `all_rejected` epic is `every part of SPEC-NNNN was rejected`.
- Words, in the CLI text and on the page: `F/T parts finished`, followed by `, R rejected` when
  `R > 0`.
- Project lane counts and epic cards append `R rejected` when `progress.rejected > 0`: the lane
  as one more count, the card as `, R rejected` after its words. A card whose epic is
  `all_rejected` reads `All parts rejected`.
- The `CLOSED` tuple keeps its members (it also decides which specs are listed as unfinished)
  and is built from `DECIDED_CHILD`.

The schema name stays `nw.dashboard.roadmap.v1`: the CLI and the page, its consumers in this
repo, ship together.

### Docs

`docs/specs/SCHEMA.md` (the epic kind and linter paragraphs), the Definition of done line of
`docs/specs/TEMPLATE-epic.md` and `skills/nw-rework/SKILL.md` state the rule: children
`done`, `superseded` or `rejected`, not all rejected.

## Alternatives considered

- **Add `rejected` to each existing tuple** — repeats the rule in every place, lets an
  all-rejected epic close, and shows rejected children as done.
- **`tools/spec_lint.py` imports `specmeta`** — breaks the linter in a tree without the package.
- **Remove `parent:` from a rejected child** — rewrites a past decision and drops it from the
  epic's history.

## Acceptance criteria

- [x] The linter passes a `done` epic whose children are a mix of `done`, `superseded` and
      `rejected` with at least one not rejected.
- [x] The linter fails a `done` epic with an undecided child, naming only undecided ids, and one
      whose children are all `rejected`.
- [x] The ledger's epic line counts delivered children over all children, adds `· R rejected`
      when there are any, and marks a rejected child `[-]`.
- [x] `tools/spec_lint.py`'s sets and `epic_tally` give the same results as `specmeta`'s.
- [x] `epic_children` in `nw spec verify` passes the mixed case with the delivered and rejected
      numbers, and fails a `done` epic that is all rejected or has an undecided child.
- [x] The next hint for a ready or done epic with no open Breakdown box is not `/nw-rework` in
      the mixed case, and is `/nw-rework` when all children are rejected.
- [x] Roadmap `parts` reports delivered and rejected separately; an all-rejected epic is in
      `open_projects`, is not `closable`, and its close action is refused with the message above.
- [x] Roadmap `progress` reports `rejected` and leaves those children out of `finished` and
      `total`.
- [x] CLI text and page show the rejected number, the page offers closing by `parts.closable`,
      and an all-rejected card reads `All parts rejected`.
- [x] `SCHEMA.md`, `TEMPLATE-epic.md` and the nw-rework skill state the new rule, and `SCHEMA.md`
      states the Breakdown box convention.
- [x] `docs/LEDGER.md` is regenerated and `python3 tools/spec_lint.py` exits 0.

## Test plan

- **Automated tests:**
  - New `tests/test_spec_lint_epic_children.py`, with exactly one module-level marker
    `pytestmark = pytest.mark.fast`. It loads the linter as `tests/test_spec_lint_duplicates.py`
    does and asserts rule 8 (mixed passes, undecided fails, all rejected fails), the ledger
    count and boxes from `render_block`, and parity with `specmeta` over every status, a missing
    one and an empty list. `python3 tools/test_tiers.py --check` exits 0.
  - `tests/test_verify.py`: the mixed, all-rejected and undecided `epic_children` cases.
  - `tests/test_workflow.py`: the next hint for the mixed and all-rejected epics.
  - `tests/test_roadmap_view.py`: update the `parts` and `progress` assertions to the new keys;
    add an all-rejected epic (section, `closable`, refusal) and the CLI words.
  - `tests/test_dashboard_roadmap.py` and the fixtures in `tests/test_dashboard_page_logic.py`:
    the new `parts` shape.
  - `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`; needs `node`):
    lane counts and card words with rejected children, the all-rejected card, and `closable`.
- **Manual verification:** run `python3 tools/spec_lint.py --write-ledger`, then
  `python3 tools/spec_lint.py` (exits 0). SPEC-0501's line in `docs/LEDGER.md` reads
  `2 rejected`, and SPEC-0516 and SPEC-0517 are marked `[-]`.
- **Regression guard:** `python3 tools/affected_tests.py --run uv run pytest -q`.

### Test record (2026-12-23)

- `uv run pytest -q -n 4` on `test_spec_lint*.py`, `test_verify.py`, `test_workflow.py`,
  `test_roadmap_view.py`, `test_dashboard_roadmap.py`, `test_dashboard_page*.py` (which runs
  `tests/js/page_logic.test.js` under node), `test_specs.py` and `test_docs_*.py`: passed.
- `python3 tools/affected_tests.py --guards --exclude-marks integration,tui,remote,perf --run
  uv run pytest -q -n 4`: 4655 passed, 3 skipped. The full suite was left to gating.
- `python3 tools/test_tiers.py --check`: exit 0.
- Manual: `python3 tools/spec_lint.py --write-ledger`, then `python3 tools/spec_lint.py` exits 0.
  SPEC-0501's ledger line reads `(10/19 done · 2 rejected)`; SPEC-0516 and SPEC-0517 are `[-]`.
- After review: added `test_docs_epic_rejected.py` (the rule and box convention in the docs),
  the next hint and `epic_children` cases for an undecided child, and the page assertions for
  `F/T parts finished, R rejected` and for a rejected part beside an open sub-epic.

## Rollout / migration

No data moves. Code, docs and the regenerated ledger land in one change. No spec's status
changes.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated (status and date).

## Open questions

(none)
