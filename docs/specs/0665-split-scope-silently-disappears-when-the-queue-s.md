---
id: SPEC-0665
title: "Split remainders are accounted: an epic cannot close over open scope"
short_title: "Epics cannot close over open scope"
status: done
source_idea: IDEA-961
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
tags: [process, specs, epic]
parent: SPEC-0651
---

## Context

When the queue's spec writer narrows or splits a piece of work, the left-over scope survives only
as prose. SPEC-0403 became the inbox payload only, and SPEC-0404 listed the systemd unit under
Non-goals as "siblings to be captured". Nothing files or queues such text. Every written slice can
reach `done` while part of the human's plan was never built.

The epic gates cannot see that loss either:

- Left-over scope has no machine-read form.
- `tools/spec_lint.py` accepts a `done` epic with unticked `## Breakdown / sub-specs` boxes. Only
  `nw spec verify` refuses it.
- The ledger rollup counts written children only, so SPEC-0400 reads `(10/10 done)` with every
  Breakdown box unticked.

This spec is the first of three parts of IDEA-961: the form in which remainders are declared, and
the gates that account for them. The other two are listed under Split remainders.

## Goals / Non-goals

**Goals**
- Left-over scope can be declared in a spec in a machine-read form.
- An epic cannot be `done`, and is not reported as fully delivered, while declared remainders or
  Breakdown boxes are open.

**Non-goals**
- Making queue writers declare remainders, and checking what they write (part 2, see Split
  remainders).
- Filing declared remainders as ideas automatically, and `nw spec file-remainders` (part 3, see
  Split remainders).
- Queueing remainder ideas automatically. What gets built next stays a human priority decision.
- Matching Breakdown bullets to child specs by text, or detecting an omission that nobody declared.
- Backfilling remainders into existing specs (SPEC-0400's children included).
- Scope deferred by an implementer during a campaign. The acceptance criteria gates cover that.
- Outbound specs (`PROJ-NNNN`) and their linter.

## Decision

1. A spec declares left-over scope in a `## Split remainders` section, `None.` when nothing was
   left out.
2. A remainder is **accounted** when it was dropped, moved out of the epic, or its tracking idea or
   spec has been decided (`done`, `superseded` or `rejected`, as in
   [SPEC-0644](./0644-spec-lint-an-epic-with-a-rejected-child-can-never.md)).
3. Only a human drops a remainder or moves it out of an epic, by editing its line.
4. A `done` epic with an unaccounted remainder or an unticked Breakdown box fails the linter. The
   ledger, `nw spec verify`, the next hint and the Roadmap report the open scope.

## Design

### 1. Section grammar

The section body is either the single line `None.` or one bullet per remainder (indented lines
continue a bullet; no other text):

| Line | Meaning | Written by |
|---|---|---|
| `- TITLE — SCOPE` | unfiled | writer or human |
| `- IDEA-NNN — TITLE — SCOPE` | tracked by an idea | writer or human |
| `- SPEC-NNNN — TITLE` | tracked by a spec | writer or human |
| `- dropped: REASON — TITLE` | will not be built | human only |
| `- deferred: IDEA-NNN — REASON` | tracked, no longer part of this epic's plan | human only |

`src/nightwright/specmeta.py` gains `parse_remainders(body)` (returns entries `{kind, ref, title,
scope, reason, line}`, with `kind` one of `unfiled`, `idea`, `spec`, `dropped`, `deferred`, plus
the grammar problems) and `open_remainders(spec_id, specs)`, where `specs` maps id to
`(front matter, body)`.

A spec without the section has no remainders.

A human may edit a remainder line to `dropped:` or `deferred:` in an accepted or `done` spec on the
base branch without superseding it. The close drift check (`agentic/close.py` `spec_drift`) is
unchanged: a remainder edit inside a campaign's worktree is still a governing change and is
reported as drift like any other body edit, so an implementer cannot drop scope. The same applies
to any tool that rewrites a remainder line of a spec with a live campaign.

### 2. Accounting

`open_remainders` covers the spec and, for an epic, its `parent:` children, rejected ones
included. It returns the unaccounted `(spec id, line)` pairs, each once:

- `unfiled` is always unaccounted, as is a line that breaks the grammar (for example an empty
  `dropped:` reason, or a `deferred:` without an idea id).
- `dropped` and `deferred` are accounted.
- `spec` is accounted when the referenced spec is settled.
- `idea` is accounted when at least one spec has that `source_idea` and every such spec is settled.
- A spec is **settled** when it exists, its status is decided and, if it is `superseded`, its
  successors are settled too. A **successor** is a spec that names it in `supersedes`, or its
  `superseded_by`.
- A referenced spec's own remainders (by `SPEC-` reference or `source_idea`, and its successors')
  are followed the same way, with a visited set, even when that spec is not a child of the epic.
- A `superseded` spec's own line is skipped when a successor has a line with the same reference, or
  the same casefolded, whitespace-collapsed title: the successor carries it. Otherwise it counts,
  so a split or rewrite that omits a line does not lose it. A human clears it by editing that line.

`tools/spec_lint.py` stays standalone, so it keeps its own copy of the parser and the accounting.
A test holds the copy equal to `specmeta`, as SPEC-0644 does for `epic_tally`.

### 3. Epic gates and reporting

- **Linter** (`tools/spec_lint.py`): a `done` epic fails with one error naming its unticked
  Breakdown box count, and one naming each `open_remainders` pair. No existing `done` epic has an
  unticked box (checked 2026-12-25).
- **Ledger rollup:** the epic line adds `· B breakdown open` (unticked boxes) and
  `· U remainders open` when non-zero, for example `(10/10 done · 5 breakdown open)`.
  `docs/LEDGER.md` is regenerated.
- **`nw spec verify`** (`verify.py`): new check `epic_remainders`, `fail` for a `done` epic and
  `warn` otherwise, listing the pairs; `skip` for a non-epic. `epic_breakdown` is unchanged.
- **Next hint** (`workflow.py` `_epic_needs_extend`): true while `open_remainders` is non-empty.
- **Roadmap** (`agentic/roadmap_view.py`): an epic's `parts` gains `open_scope`, the number of open
  remainders. `closable` is false while it is non-zero, and `action_blocker` says
  `SPEC-NNNN has N open remainders`. Unticked boxes do not block the close offer, because they are
  ticked during closing and the close check refuses any left. `_closed_fields` also returns
  `source_idea`, `supersedes` and `superseded_by`, and the body is read in full for epics, their
  children and every spec `open_remainders` follows from them, so the Roadmap's count equals the
  linter's.

### 4. Docs

`docs/specs/TEMPLATE.md` and `TEMPLATE-epic.md` gain the section with `None.`. `SCHEMA.md`
documents the grammar, who may drop or defer, where such an edit may be made, and the new epic
rules.

## Alternatives considered

- **A `remainders` list in front matter** — a schema change for text people must read and edit.
- **Skip every line of a `superseded` spec** — loses scope when a successor does not carry it.
- **Let the close drift check ignore remainder edits** — an implementer could then drop scope.
- **Have the linter read idea states from org files** — the linter must run in a tree without the
  private ideas file.

## Acceptance criteria

- [x] `parse_remainders` reads each of the five line forms and `None.`, and reports malformed
      lines, with equal results in `specmeta` and the `tools/spec_lint.py` copy.
- [x] `open_remainders` returns the pairs of Design 2 for unfiled, malformed, dropped, deferred,
      idea and spec lines, including transitive and cyclic references.
- [x] It counts a rejected child's lines, counts a line of a `superseded` spec exactly once when a
      successor carries it and still once when none does, and does not treat a superseded
      reference as settled while a successor is undecided.
- [x] The linter fails a `done` epic with an unticked Breakdown box or an open remainder, and
      passes it once every box is ticked and every remainder accounted.
- [x] The ledger rollup (non-zero counts only), `nw spec verify` and the next hint report open
      scope as in Design 3.
- [x] The Roadmap's `open_scope` equals the linter's count, including with a `done` follow-on spec
      found by `source_idea` that is not a child; `closable` and the blocker words follow it.
- [x] `spec_drift` reports a remainder line changed to `dropped:` or `deferred:` in a worktree spec.
- [x] The templates and `SCHEMA.md` document the section as in Design 4, and `tools/spec_lint.py`
      exits 0 on the repo.

## Test plan

- **Automated tests:**
  - `tests/test_spec_remainders.py` (new, `pytestmark = pytest.mark.fast`): the grammar table, the
    accounting cases, parity of the standalone copy, the two linter rules, ledger labels,
    `epic_remainders`, the next hint and the `spec_drift` case.
  - `tests/test_roadmap_view.py` (extend): `open_scope` with the follow-on spec, `closable` and the
    blocker words.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** run `python3 tools/spec_lint.py --write-ledger` and
  `python3 tools/spec_lint.py`; confirm exit 0 and that SPEC-0400's rollup line shows its open
  Breakdown count.
- **Regression guard:** existing `tests/test_spec_lint_epic_children.py` and
  `tests/test_docs_epic_rejected.py` pass; specs without the section lint as before.

### Test record (2026-12-25)

- `uv run pytest -q -n 4 tests/test_spec_remainders.py tests/test_roadmap_view.py
  tests/test_dashboard_roadmap.py tests/test_spec_lint_epic_children.py
  tests/test_docs_epic_rejected.py tests/test_verify.py tests/test_workflow.py`: all passed.
- `python3 tools/test_tiers.py --check`: exit 0.
- Manual: `python3 tools/spec_lint.py --write-ledger` then `python3 tools/spec_lint.py`: exit 0;
  SPEC-0400 rolls up as `(10/10 done · 5 breakdown open)`.
- The affected tests were left to the queue's gates.
- After the first gate: `tests/test_agentic_close.py` now expects the third skipped epic check
  (`epic_remainders`); `uv run pytest -q -n 0 tests/test_agentic_close.py`: 55 passed.
- After review: added tests for the Roadmap's successor links on finished specs, malformed lines
  of superseded specs, successor chains and cycles, and an unfinished epic with open scope.
  `uv run pytest -q -n 4 tests/test_spec_remainders.py tests/test_roadmap_view.py`: 144 passed.

### As shipped (2026-12-25)

- `open_remainders` takes an optional `body_of(id)`, so the Roadmap reads a finished spec's body
  only when the accounting reaches that spec.
- Line parsing, where Design 1 is silent: unfiled and idea lines split at the first separators,
  `dropped:` at the last; a title cannot contain ` — `; a second line with the same normalized
  title and an empty section are grammar problems.
- A malformed line of a `superseded` spec is skipped only when a successor has the identical line.
- Every superseded spec reached is followed to its successors, children included, so a carried
  line is still counted when the successor is outside the epic.
- The dashboard page does not read `open_scope`; `closable` and the blocker words carry it.

## Rollout / migration

One change, no data migration. Specs already written have no section and no remainders. Until
parts 2 and 3 land, a queue writer may still narrow without declaring it, and nothing files an
unfiled line.

The two lines below are therefore tracked by hand: after this spec merges, capture each as an idea
and write its `IDEA-NNN` on the line, on the base branch. This spec has no parent epic, so no gate
forces that step.

## Split remainders

- Queue writers declare split remainders — The writer prompts for write, revise, split and amend
  require the section and put every left-out part there, not only under Non-goals.
  `_content_problems` and `snapshot` reject a missing or malformed section, a writer-added
  `dropped:` or `deferred:` line, a self-reference and a removed tracked line. Split mode carries
  every remainder line of the original into part 1 and rejects part 1 if one is missing. A revise
  after a split review needs at least N-1 lines that are new since the starting commit, for N
  suggested splits. Each unfiled line present at the starting commit and gone after a revise or
  amend run is a `major` `bookkeeping` finding naming its title. `spec_writer.md` states the rule,
  and `spec_reviewer.md` makes undeclared left-out scope a `major` finding. Depends on SPEC-0665.
- File declared remainders as tracked ideas — `file_remainders` adds one INCUBATE idea per unfiled
  line, under the spec's epic, with a `:REMAINDER:` identity so that retries file nothing twice,
  and stamps the id into the line. It runs in the accept, amend and split-finalize commits, records
  note events, and reports a failure or unknown idea id as a `bookkeeping` finding without blocking.
  `nw spec file-remainders` runs it by hand, within the live-campaign limit of SPEC-0665 Design 1.
  `nw queue add --epic` picks the ideas up. Depends on SPEC-0665.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass at the queue's gates; manual step performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated.

## Open questions

None.
