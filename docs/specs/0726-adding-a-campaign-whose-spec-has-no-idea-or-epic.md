---
id: SPEC-0726
title: "Adding a campaign without its idea or epic link is refused or recorded"
short_title: "Queue add requires links"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
parent: SPEC-0676
source_idea: IDEA-1764
milestone: "M9: agentic workflow"
tags: [cli, queue, specs, ideas]
depends_on: [SPEC-0677, SPEC-0707]
---

## Context

[SPEC-0676](./0676-work-identity.md) requires that creating a spec or campaign without its links is
refused or recorded as a decision. [SPEC-0707](./0707-require-idea-and-epic-links-in-specs.md)
covers specs: lint fails a spec without `source_idea` or `parent`. Campaigns are not covered.
`nw queue add --yes` of a reviewed spec with neither key creates the campaign with no warning, and
an idea with no `:EPIC:` is queued the same way. The queue part of
[SPEC-0677](./0677-one-checked-record-of-project-epic-idea-spec-and.md)'s split remainder
(`--set-epic` / `--no-epic`) was never built. The dashboard's Add to queue uses the same planners.

## Goals / Non-goals

**Goals**
- A new item with a missing link does not become a campaign.
- An idea's missing epic can be recorded in the command that queues it.
- Items older than the rule still queue, with a warning that names the gap.

**Non-goals**
- Editing a spec file from `nw queue add`.
- An epic picker on the dashboard.
- Changing an `:EPIC:` that already has a value.
- Lint rules for conflicting links, or checking links on `queue merge`, resume or campaigns that
  already exist.

## Decision

The two queue planners, `queue.plan_add` (specs) and `queue.plan_add_idea` (ideas), check the links,
so every caller gets the check:

- **Spec:** `spec_links.missing_link_keys` must be empty. `none` counts as recorded.
- **Idea:** the idea must have an `:EPIC:` value, `none` included. `nw queue add` gains
  `--set-epic ID` and `--no-epic`, which write it.
- **Age:** an item created before `spec_links.LINKS_REQUIRED_FROM` (`"2026-12-28"`), or with no
  readable creation date, queues with a warning. Any other item is refused. `--force` does not
  bypass this.

## Design

### Rule (`spec_links.py`, `agentic/queue.py`)

`LINKS_REQUIRED_FROM` is an ISO date string in `spec_links.py` (which stays import-free), read at
call time. A spec's date is its front matter `created`; an idea's is `:CREATED:`
(`specs._idea_created`). An item dated on or after the constant is new.

`plan_add` checks the front matter it already reads for `status`, so split parts and `--force` adds
are included. The refusal names every missing key:

> `SPEC-NNNN is missing 'source_idea', 'parent': add the line(s) to its front matter (`none` records
> that there is none), commit, and queue again`

`plan_add_idea` gains `set_epic=None`. Its existing refusals come first. Then:

| `set_epic` | idea's `:EPIC:` | result |
|---|---|---|
| not given | present (`none` included) | unchanged behavior |
| not given | absent, new idea | refused |
| not given | absent, old idea | warning |
| given | absent | plan carries `set_epic` |
| given | same value | accepted, nothing to write |
| given | another value | refused, naming `nw idea epic` |

A `set_epic` other than `none` must be a spec of `kind: epic` in the idea's queue project, resolved
with `identity.Index`; anything else is refused. The refusal for an absent epic is:

> `IDEA-NNN has no epic link: pass --set-epic SPEC-NNNN or --no-epic (or nw idea epic IDEA-NNN --set
> SPEC-NNNN|none)`

A warning is a plan field `link_warnings` (list of strings, absent when empty), printed by the
single and batch outputs and present in their JSON documents. Schemas gain fields only.

`apply_add_idea` repeats the table against the live task inside `store.add_lock`, writes `:EPIC:`
with `org_write.set_idea_epic` when the plan carries `set_epic`, and re-reads the task before
building the campaign's `idea` record, so `idea["epic"]` (the spec writer's `parent`) has the new
value. A dry run writes nothing; its plan shows `set_epic`.

### CLI (`agentic/cli_queue.py`)

- `--set-epic ID` and `--no-epic` (same as `--set-epic none`). Giving both, or either with
  `--epic`, is a usage error. `--epic ID` keeps its meaning.
- Like `--after`, the value applies to every id of the command. A spec id in such a command is an
  error for that id: a spec's epic is its `parent:` line.
- `plan_add_batch` takes `set_epic`, keeps it in `params`, and `apply_add_batch` re-plans with it.
  A refused item is an item error, so `--skip-invalid` behaves as for other errors. Items expanded
  by `--epic` are checked like any other.
- The command help describes both flags.

### Other callers

- `agentic/remainders.py` queues ideas it filed itself, without an `:EPIC:` when the original has
  no epic or the part is in another project. It passes `set_epic="none"` when the idea has no
  `:EPIC:`, so the decision is recorded and the queue does not refuse its own items.
- Dashboard Add to queue (`idea_actions.py`, `roadmap_actions.py`) needs no change: each already
  turns a planner `ValueError` into a 409 with the message. The roadmap's add blocker
  (`roadmap_view.py`) shows the same text.

## Alternatives considered

- **Warn only, for every item** — the bug is that the gap goes unnoticed; a warning in an
  unattended command is not a record.
- **Check in the CLI** — the dashboard and the remainder filer would skip it.
- **A flag that writes the spec's keys** — queue add would have to edit and commit a repo file.
- **No age exception** — SPEC-0677 decided old items queue with a warning.

## Acceptance criteria

- [x] `nw queue add --yes` of a new accepted, reviewed spec with neither link key exits non-zero,
      names both keys and creates no campaign; the same holds with only one key missing and with
      `--force`.
- [x] A spec whose keys are `none`, or with `source_request` and `parent`, queues without a warning.
- [x] `nw queue add IDEA-n --yes` for a new idea without `:EPIC:` is refused, naming `--set-epic`
      and `--no-epic`, and leaves the idea unchanged.
- [x] `--no-epic` writes `:EPIC: none` and `--set-epic ID` writes the id; the campaign's
      `idea.epic` is `None` and the id respectively. Without `--yes` nothing is written.
- [x] `--set-epic` is refused for an unknown or non-epic id, for an idea with another `:EPIC:`
      value, for a spec id, and together with `--epic` or `--no-epic`.
- [x] A spec or idea dated before `LINKS_REQUIRED_FROM`, or undated, queues and reports
      `link_warnings` in text and JSON.
- [x] In a batch, a refused item blocks the write unless `--skip-invalid`; `--set-epic` reaches
      every idea in the batch, including on apply.
- [x] The dashboard's idea and spec add return 409 with the refusal for the same new items.
- [x] The remainder filer queues a part with no epic, and the idea then reads `:EPIC: none`.

## Test plan

- **Automated tests:** new `tests/test_queue_add_links.py` with
  `pytestmark = pytest.mark.fast`, on a temporary repo and idea store, with dates set explicitly on
  both sides of the constant. It covers each acceptance criterion through `CliRunner`
  (`queue add`, single, batch and `--epic`), calls the two dashboard planners directly, and runs the
  remainder filer for a part without an epic.
- **Existing fixtures:** an autouse fixture in `tests/conftest.py` sets
  `spec_links.LINKS_REQUIRED_FROM` to `"9999-12-31"`, so unrelated queue tests do not start failing
  when the wall clock passes the date. The new module sets the real value back.
- **Manual verification:** on the real checkout, dry runs only (no `--yes`): `nw queue add` of an
  open idea with no `:EPIC:`, with and without `--no-epic`, and confirm the ideas file is unchanged.
- **Regression guard:** `python3 tools/test_tiers.py --check` exits 0, `python3 tools/spec_lint.py`
  exits 0, and the existing queue add, remainder and dashboard action tests pass.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_queue_add_links.py`: 39 passed.
- The queue add, remainder, dashboard action, idea ordering, spec review and campaign e2e test
  files (17 files, 708 tests): 706 passed on the first run. `test_needs_across_projects` asserted
  the old behavior (see As shipped) and passes after the update;
  `test_reexec_drains_inflight_close` passed when run again alone.
- After that update: the remainder, spec remainder, completion and new test files, 215 passed.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- Manual, dry runs on the real ideas store: `nw queue add IDEA-437` with and without
  `--no-epic`; the ideas file's checksum did not change. No open idea is dated on or after
  2026-12-28 yet, so the real run showed the warning (and `set_epic: none`), not the refusal; the
  refusal is covered by the automated tests.
- The affected tests were left to gating.

### As shipped (2026-12-27)

- As designed. `tests/test_agentic_remainders.py::test_needs_across_projects` now expects
  `:EPIC: none` on a queued part of another project, where it expected no `:EPIC:`.

## Rollout / migration

No stored record is rewritten. Old items keep queueing with a warning.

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
