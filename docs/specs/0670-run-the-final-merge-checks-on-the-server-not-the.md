---
id: SPEC-0670
title: "Run the final merge checks on the server, not the laptop: merge record, named check and docs (rest of SPEC-0600 part 2)"
short_title: "Merge record names the gating box"
status: done
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, remote, workers, gates]
depends_on: [SPEC-0600, SPEC-0660]
source_idea: IDEA-1641
parent: none
---

## Context

IDEA-1641 asks for part 2 of [SPEC-0600](./0600-run-merge-policy-close-gates-on-a-worker-box-not.md):
a close that merges locally should run its final checks on a worker, not on the coordinator (the
desk machine). The idea places the work in the scheduling epic
[SPEC-0651](./0651-nw-scheduling.md). Most of it shipped on 2026-12-25 as
[SPEC-0660](./0660-merge-gates-run-on-a-worker.md), and this spec does not build it again:

| Asked by IDEA-1641 | State |
|---|---|
| The close passes `bind_commit` and runs on a worker; `agentic.workers.close_on_worker`, on by default | shipped (SPEC-0660) |
| A merge-time check of the worker's run | shipped inline in `finish_close`; not a named `_gate_binds_merge` |
| `gate_head` and `gate_worker` on the merge event | **missing** |
| A bound job that cannot be placed or does not match runs on the coordinator, reason recorded | shipped (SPEC-0600) |
| pr and draft-pr, rebase, merge and push unchanged | shipped (SPEC-0660) |
| SPEC-0346 rule superseded, test updated, `close.py` comment rewritten | test and comment shipped; the supersession of the rule is only in SPEC-0660's prose |
| Workers docs | **missing**: no document outside `docs/specs/` names `close_on_worker` |
| Live check with times | measured by SPEC-0660, repeated below |

So today nobody can tell from a merge which box gated it without finding the matching `gate`
event, and the operator has no document saying that merge gates use a worker or how to stop it.

**Live check (from SPEC-0660, 2026-12-25).** Final merge checks on the server, all green with
`bound: true`, next to the coordinator runs IDEA-1641 measured the same day:

| Where | Campaign | Time |
|---|---|---|
| coordinator | IDEA-1604 | 402 s |
| coordinator | IDEA-1605 | 293 s |
| coordinator | FIX-Meta-Tools-20261225-c0b8 | 1274 s, red |
| server | IDEA-1606 | 146 s |
| server | IDEA-1635 | 441 s |
| server | IDEA-1646 | 244 s |
| server | red-main fix 30 | 871 s |
| server | IDEA-1645 | 215 s |

These are different campaigns, so the rows show the order of magnitude, not a like-for-like
speed-up.

## Goals / Non-goals

**Goals**
- A local merge records the commit its final checks ran on and the worker that ran them.
- The merge-time check is one named function, `_gate_binds_merge`.
- The workers documentation says that merge gates run on a worker, when they do not, and how to
  turn it off.

**Non-goals**
- Changing where or how the gates run, the fallback reasons, the `close_on_worker` default, or
  SPEC-0660's choice not to require the coordinator's build id.
- pr and draft-pr closes, the rebase, the merge and the push.
- Copying the fallback reason onto the merge record: it stays on the `gate` event
  (`placement.reason`).
- Showing the new fields in the TUI or in notification text, and filling them in for past merges.

## Decision

The `close` record of a `merge`-policy close gains `gate_head` and `gate_worker`, and the
`merged` queue event carries both. The inline check in `finish_close` becomes
`_gate_binds_merge`, with the same behaviour. The workers docs describe the switch.

This spec also records that the SPEC-0346 rule "the merge check is local" (its "credentials and
merge locality" case and "Close re-gate" notes in
[SPEC-0346](./0346-remote-workers-integration-suite.md)) is **superseded** by SPEC-0660: the
merge stays on the coordinator, its re-gate need not. Only that rule is replaced. The rest of
SPEC-0346 stands, so the front matter has no `supersedes` entry and SPEC-0346 is not edited.

## Design

**1. Merge check (`src/nightwright/agentic/close.py`).** Add
`_gate_binds_merge(gate_run, head: str) -> bool`. It is true when `gate_run` is `None`
(docs-only merge, no gates) or `gate_run.worker` is empty (a coordinator run), and otherwise
only when `gate_run.bound and gate_run.head == head`. `finish_close` calls it where the inline
condition is now, after the `moved` checks for the base, the worktree HEAD and the branch tip,
and on false returns the same `moved(...)` outcome (a retry, then a `base_moving` park). It
runs no gate (SPEC-0220). The tree is already covered: `remote_gates.check_bound` sets `bound`
only when the echoed commit and tree match.

**2. Close record.** In the `mode: merge` branch of `finish_close`, the `close` dict always has:

- `gate_head`: `gate_run.head`, the commit the final checks ran on; `None` when no gate ran.
- `gate_worker`: `gate_run.worker`, the box whose result was accepted; `None` for a coordinator
  run (including a fallback from a worker) and when no gate ran.

The dict is the `close` ledger event and `state["close"]`, so both get the fields with no other
change. pr, draft-pr and abandoned records do not get the keys.

**3. `merged` event (`src/nightwright/agentic/events.py`, `_project_ledger_event`).** The data
becomes `{"merged_sha", "gate_head", "gate_worker"}`, each read from `st["close"]` with `.get`,
so a state written before this spec gives `None`. The two keys are **not** added to
`EVENT_TYPES["merged"]`, which lists required keys: older events and other emitters that carry
only `merged_sha` stay valid.

**4. Docs.** In the "Remote workers" section of `docs/product/guides/agentic-workflow.md`, and
next to the dispatch paragraph in `docs/WORKFLOW.md`, state that:

- with a worker registered, a close that merges locally runs its final gates on a worker, bound
  to the commit that merges; the rebase, merge and push stay on the coordinator;
- the gates run on the coordinator when a bound job cannot be placed or its result does not
  match, with the reason in the `gate` event's `placement.reason`;
- `agentic.workers.close_on_worker: false` keeps merge gates on the coordinator (default on);
- the `merged` event's `gate_worker` names the box (empty means the coordinator).

### As shipped (2026-12-25)

Built as designed, with two clarifications from the spec review:

- When the close record has `reused` (SPEC-0359), `gate_head` and `gate_worker` describe the
  close gate run; the gates listed in `reused` were not run again in it.
- The draft-pr close is tested for the absence of both keys, as the pr close is.

## Alternatives considered

- **Close IDEA-1641 as already done by SPEC-0660.** The merge fields and the docs it asks for
  would be lost.
- **Restore SPEC-0600's build-id equality in `_gate_binds_merge`.** SPEC-0660 dropped it on
  purpose: the worker is behind after every merge that touches `src/`, so every close would
  fall back.
- **Mark SPEC-0346 `superseded`.** It is mostly an integration suite that still holds; one rule
  in it changed.

## Acceptance criteria

- [x] `close._gate_binds_merge` returns true for no gate run, for a coordinator run, and for a
      bound worker run whose `head` is the given commit; false for an unbound worker run and
      for a bound one with another `head`. `finish_close` uses it, and a false result never
      merges.
- [x] A merge close whose accepted gate run came from a worker has `gate_worker` equal to that
      worker and `gate_head == merged_sha` in both `state["close"]` and the `close` event.
- [x] A merge close gated on the coordinator has `gate_worker` `None` and
      `gate_head == merged_sha`; a docs-only merge has both `None`.
- [x] A pr or draft-pr close record has neither key.
- [x] The `merged` queue event carries `merged_sha`, `gate_head` and `gate_worker` from the close
      record, with `None` for a record that lacks them; an event with only `merged_sha` still
      validates.
- [x] Both documents named in Design 4 state the four points listed there, including the
      literal setting name `agentic.workers.close_on_worker`.
- [x] Gate placement is unchanged: the SPEC-0660 close tests and the bound-job tests pass
      without changes to their existing assertions; the no-workers golden passes with
      `no_workers_golden.json` unchanged (byte-identical); the only golden-helper change is
      that `with_kept_fields` adds `gate_head` and `gate_worker` to the merge close record; and
      `python3 tools/spec_lint.py` exits 0.

## Test plan

- **Automated tests** (no new test module, so no new speed-tier marker):
  - `tests/test_agentic_close.py`: a parametrized unit test of `_gate_binds_merge` over the five
    cases above; the close record of a coordinator-gated merge; a worker run bound to the merged
    head (the existing `_spy_run_all` with `worker="box"`, `bound=True`) giving
    `gate_worker == "box"`; a docs-only merge request with both `None`; a pr close without the
    keys. The existing unbound and other-head tests stay as the never-merges proof.
  - `tests/test_agentic_events.py`: the projection of a `MERGED` transition with and without the
    fields in `st["close"]`, and `validate("merged", {"merged_sha": ...})` still accepted.
  - `tests/test_remote_workers_integration.py`: in the case that already asserts the re-gate ran
    on a worker (SPEC-0660), also assert `close.gate_worker` equals that event's `worker` and
    `close.gate_head == close.merged_sha`.
  - `tests/remote_workers_golden.py`: `with_kept_fields` adds the two new keys to the golden's
    merge `close` event and to `final.close` (`gate_head: "<SHA>"`, `gate_worker: null`), so
    the no-workers comparison still checks their values.
    `tests/data/remote_workers/no_workers_golden.json` is not edited or re-recorded: it must
    keep matching the pinned pre-epic commit.
  - When `tools/test_tiers.py` exists, `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** read the two edited documents against Design 4. The live check
  IDEA-1641 asks for is the table in Context; no further live merge is needed to close.
- **Regression guard:** the existing tests of the three modules, `tests/test_remote_gates.py`
  and the docs tests (`tests/test_docs_product_guides.py`, `tests/test_gate_docs.py`) pass;
  `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-25)

- `uv run pytest -q -n auto tests/test_agentic_close.py tests/test_agentic_events.py
  tests/test_docs_product_guides.py tests/test_gate_docs.py`: 114 passed.
- `uv run pytest -q -n auto tests/test_remote_workers_integration.py
  tests/test_remote_gates.py`: 155 passed (includes both no-workers golden tests;
  `no_workers_golden.json` is unchanged).
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0.
- Manual: read the "Merge gates" text in `docs/product/guides/agentic-workflow.md` and
  `docs/WORKFLOW.md` against Design 4; both state the four points.
- The affected-test selection was left to gating (SPEC-0645).

### Test record (2026-12-25, after review)

- Added to `tests/test_gate_docs.py` a check of the merge-gate paragraph in both documents, and
  to `tests/test_agentic_close.py` a merge whose worker run fell back (`gate_worker` `None`).
- `uv run pytest -q -n auto tests/test_gate_docs.py tests/test_agentic_close.py`: passed.

## Rollout / migration

No migration. The fields are additive and take effect for merges closed by a runner on the new
code; older records and events read as `None`. No `nw workers update` is needed for this spec,
since the job protocol does not change.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected automated tests pass; manual step performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

- None.
