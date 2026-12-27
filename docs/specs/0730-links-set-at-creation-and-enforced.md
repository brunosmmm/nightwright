---
id: SPEC-0730
title: "Links set and enforced at creation"
short_title: "Links at creation"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
source_idea: IDEA-1768
parent: SPEC-0676
milestone: "M9: agentic workflow"
depends_on: [SPEC-0677, SPEC-0707, SPEC-0724, SPEC-0726]
tags: [cli, queue, specs, ideas]
---

## Context

[SPEC-0726](./0726-adding-a-campaign-whose-spec-has-no-idea-or-epic.md) makes `nw queue add` refuse a
new spec or idea with a *missing* link, and adds `--set-epic` and `--no-epic`. Four gaps remain:

- An epic that does not exist, or two records that name different epics, is queued without a word.
- An idea named by an epic's Breakdown has an epic, but the check only reads `:EPIC:`, and the
  spec made from the idea gets `parent: none`, which contradicts the Breakdown.
- `nw spec new` and `nw spec reserve` do not ask for the epic at all.
- Ideas the queue files itself often have no `:EPIC:`.

## Goals / Non-goals

**Goals**
- A new item whose epic is unknown or conflicting does not become a campaign or a spec.
- The same check runs when a spec is made from an idea.
- An idea and the spec made from it name the same epic.

**Non-goals** (the first four are the split remainder below)
- Reporting conflicting links in `spec_lint` or `nw spec lint`.
- A definition of a "changed" spec, and moving `close._normalize_spec` or
  `parse_breakdown_existing` to `spec_links.py`.
- Base-ref handling in `spec_lint`.
- Any change to the close step or its drift check.
- Any change to SPEC-0726's date, options, messages or refusals.
- An epic picker on the dashboard, or requiring an epic at idea capture.
- Repairing old records (SPEC-0683) or changing `nw links check`.

## Decision

Extend SPEC-0726's check instead of adding one. It gains two faults, *unknown epic* and
*conflicting epics*, and one more source, the Breakdown line. `nw spec new --from-idea` and
`nw spec reserve --from-idea` call the same function as `nw queue add`. The date rule stays
`spec_links.LINKS_REQUIRED_FROM`: a newer item is refused, an older or undated one gets a warning.

## Design

### The check (`agentic/queue.py`, `identity.py`)

The epic sources are the ones `identity.Index` already uses: a spec's `parent`, the Breakdown line
of an epic that names the idea, and the idea's `:EPIC:`.

| Fault | Applies to | New item | Old item |
|---|---|---|---|
| missing (SPEC-0726) | idea with neither `:EPIC:` nor a Breakdown line | refused | warning |
| unknown: a source names no `kind: epic` spec | idea, spec | refused | warning |
| conflicting: the sources differ, `none` included | idea, spec | refused | warning |

- `queue.check_idea_links` is the one entry for ideas. A `--set-epic` value is checked as if it were
  already written, so one that contradicts a Breakdown is a conflict. SPEC-0726's rule that
  `--set-epic` never replaces another `:EPIC:` stands, so the message for a conflicting or unknown
  `:EPIC:` names `nw idea epic` and the Breakdown line.
- For a spec, `plan_add` runs the epic check last, on the file it already resolved, and looks links
  up in that file's project, so equal `SPEC-NNNN` numbers in two projects do not mix.
- A `split_child` spec with an unknown or conflicting epic only gets the warning, because its links
  are copied from the original. A missing key is still refused, as SPEC-0726 decides.
- A spec whose `source_idea` cannot be found is not reported here. `nw links check` does that.

`identity.Index` reads every spec, campaign and ideas file. `identity.LinksIndex` builds one on
first use and is passed through a batch, a single add and a roadmap build, so each builds at most one.
It skips the pass over every Breakdown, which SPEC-0724 keeps out of the idea preview:
`Index._breakdowns_of` parses only the epics whose text holds the idea's id. The preview uses the same
index for this check and its own.

### `nw spec new` and `nw spec reserve`

- `nw spec new` gains `--set-epic ID` and `--no-epic`. They need `--from-idea` and cannot be combined
  with `--epic`. The check runs after the promotion's other refusals and before a number or a file is
  taken. Scaffolding an epic skips it.
- `nw spec reserve` gains `--from-idea IDEA`, and `--set-epic ID` / `--no-epic`, which need it. It
  checks, reserves, writes `:EPIC:` if asked, and prints the `source_idea:` and `parent:` lines on
  stderr. Stdout stays the bare id; `--json` gains `links: {source_idea, parent}`. Without
  `--from-idea` nothing changes.
- `--set-epic` must name an epic of the project the spec is for: the internal project, the outbound
  target, or with `--specs-dir` the idea's project.

### One epic for writers

For an idea with no `:EPIC:`, the scaffolders' `parent` and the `epic` of the campaign's idea record
are the one epic whose Breakdown names the idea. The spec writer follows that record, also after a
resume. If two epics name the idea, or the epic's id would mean something else in the spec's project,
the value is `none`. An idea with an `:EPIC:` behaves as before. The scaffolder also accepts an epic
that lives in the target project's own repository.

### Automatic idea filers

`remainders.py`, `followups.py` and `auto_decisions.py` write `:EPIC: none` when they know no epic.
An idea for a post-merge check now gets its spec's `parent`, which it did not record before.
When a split part's idea has no `:EPIC:` but an epic's Breakdown names it, the queue keeps that epic
instead of writing `none`.

### Dashboard and skill text

The add previews list the `link_warnings`. The skills that name `nw queue add`, `nw spec new` or
`nw spec reserve` say to record the epic. `nw-orient` and `SCHEMA.md` state the rule.

## Alternatives considered

- **A second check with its own date and codes** (the first version of this spec): two rules for one
  question, which could disagree.
- **Let `--set-epic` replace an `:EPIC:`:** SPEC-0726 refuses it, so that a queue command never
  silently changes a decision.
- **File an idea with `none` when its spec's epic is unknown:** it would hide a broken link.

## Acceptance criteria

- [x] `nw queue add` refuses a new idea with an unknown epic or conflicting epics, and a new spec
      with the same faults. An old item with the same fault is planned, with the warning in
      `link_warnings`.
- [x] A new idea named only by one epic's Breakdown is queued without `--set-epic`, and that epic is
      the `epic` of its campaign's idea record and the `parent` from the scaffolders.
- [x] A `--set-epic` or `--no-epic` that contradicts a Breakdown is refused for a new idea.
- [x] A bare `SPEC-NNNN` of a second project is checked from that project's file and links.
- [x] A `split_child` spec with conflicting epics is planned with a warning.
- [x] The check builds at most one `Index` per batch and per roadmap build.
- [x] The dashboard add actions show the refusal for a new item and the warning for an old one.
- [x] `nw spec new --from-idea` and `nw spec reserve --from-idea` apply the same rule, take no number
      or file when they refuse, write `:EPIC:` when asked, and never change a recorded one.
- [x] An old idea with conflicting links is queued with a warning, and a spec with its recorded epic
      as `parent` passes the spec-write front matter check and `spec_lint`.
- [x] Remainder, follow-up and post-merge ideas filed by the queue carry `:EPIC:`, an id or `none`.
- [x] The skills and `SCHEMA.md` state the rule.
- [x] SPEC-0726's tests pass unchanged.

## Test plan

- **Automated tests:** `tests/test_links_at_creation.py` (`pytestmark = pytest.mark.fast`), with a
  store of ideas, two epics and a second registered project, dated on both sides of the rule's day.
  It covers each criterion above.
- **Regression guard:** `tests/test_queue_add_links.py` unchanged; the remainder, follow-up, roadmap,
  dashboard action, identity, spec number, promote and split test files;
  `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- **Manual verification:** dry runs on the real ideas store: `nw queue add` of an open idea with no
  `:EPIC:`.

### Test record (2026-12-27)

- `tests/test_links_at_creation.py` and the unchanged `tests/test_queue_add_links.py`: 63 passed.
- The regression guard's test files (30 files with those two): 1109 passed.
- On the worker, at the commit rebased on `dab82f36`: fast tier 11557 passed, 86 skipped
  (GATEJOB-5223); integration tier 2063 passed, 7 skipped (GATEJOB-5224).
  After the rebase on `b39a0549`: integration tier 2069 passed, 7 skipped (GATEJOB-5225); fast tier
  11556 passed, 86 skipped, 1 failed (GATEJOB-5226). The failure,
  `test_dashboard_live.py::test_page_goes_live_updates_and_reopens_over_real_http`, passed in
  GATEJOB-5223 and in 6 local runs.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- Manual, dry runs on the real ideas store with IDEA-059 (no `:EPIC:`, in no Breakdown): with the
  rule's day moved to 2000-01-01 it was refused, and `--no-epic` and `--set-epic SPEC-0676` planned
  the write; with the real day it was planned with the warning. The ideas file did not change.
- SPEC-0724's preview budget (0.35 s, warm median) on the real corpus: 0.18 to 0.32 s, against 0.16 to
  0.25 s for main in alternating runs on a busy machine. For 50 ideas, 25 of them in a Breakdown,
  `_breakdowns_of` gave the same epics as the full pass.

## Rollout / migration

No stored record is rewritten. A live idea campaign keeps its idea record until it is resumed from a
park in its spec phase.

## Split remainders

- IDEA-1787 — Conflicting links reported by spec_lint and nw spec lint — Errors in new or changed specs,
  warnings in old ones. Conflicts seen from the repository: a `parent` (`none` included) against an
  epic whose Breakdown names the `source_idea`, and two epics naming one idea; `link-conflict` in
  `outbox_lint`, where only the ship date makes a spec new. `close._normalize_spec` and
  `parse_breakdown_existing` move to `spec_links.py`; a spec is changed when it differs from the
  merge base after that normalization, also ignoring `superseded_by`, `short_title`, `size`, `tone`
  and the idea id the close step stamps on an unfiled split remainder line (truncated titles too;
  `spec_drift` keeps its recorded-stamp rule). Without a base ref, findings only warn. So that no
  spec-write campaign blocks, `nw queue add` then refuses an idea of any age whose conflict would
  fail lint, naming `nw idea epic` or the Breakdown line to remove. Close-step drift tests stay
  unchanged, and `SCHEMA.md` states the rule. (needs: this)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
