---
id: SPEC-0707
title: "Require idea and epic links in specs"
short_title: "Require spec links"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
milestone: "M9: agentic workflow"
tags: [cli, specs, ideas]
kind: feature
parent: SPEC-0676
depends_on: [SPEC-0683]
source_idea: IDEA-1697
---

## Context

[SPEC-0677](./0677-one-checked-record-of-project-epic-idea-spec-and.md) made `none` a recorded
value of `source_idea` and `parent`. [SPEC-0683](./0683-repair-old-records-that-lack-an-idea-epic-or.md)
added `nw links repair`, but left this repository's specs unrepaired and did not require the links.

Both keys are still optional, so new specs can lack them. Neither `tools/spec_lint.py` nor
`outbox_lint` reports it. On 2026-12-26, of 676 internal specs, 114 have neither `source_idea` nor
`source_request`, and 342 non-epic specs have no `parent`. The writers leave a key out when there
is no value (`specs.py`, `agentic/spec_write.py`), and the close step and amend mode treat adding
one later as a forbidden change.

## Goals / Non-goals

**Goals**
- A spec without its idea or epic link fails lint, at every status.
- Every writer of new specs writes both links.
- This repository's specs pass the rule in the same merge.
- Adding an absent link does not block a campaign or void a spec review.

**Non-goals**
- Requiring `source_request`, or a `source_idea` beside it.
- Changing a link that already has a value.
- Changing `spec.schema.json`, `nw links check` or the repair rules of SPEC-0683.
- New error codes for wrong (as opposed to missing) links.

## Decision

`spec_lint` and `outbox_lint` report a missing link as an error. `none` is a value. Every writer of
new specs writes `source_idea` and `parent`, except that a spec with `source_request` and no local
idea has no `source_idea` line. The close step and amend mode accept the addition of an absent link
key, and a spec review stays valid across such an addition. This repository's specs are repaired
with `nw links repair --only internal`, run against the campaign worktree, and land with the rule.

## Design

### The rule

A key is missing when `spec_links.raw_value` is empty: the line is absent or its value is empty.

| Key | Error when | Exempt |
|---|---|---|
| `source_idea` | missing | `source_request` has a value |
| `parent` | missing | `kind: epic` |

- `tools/spec_lint.py` `validate` appends one error per missing key, naming the key and saying that
  `none` records an absence. No status is exempt, `draft`, `rejected` and `superseded` included.
- `outbox_lint.lint_file` adds the same two rules with code `link-keys`, severity error. So
  `nw spec lint`, `spec_lint.py --outbox` and a non-forced `nw spec export` report them.
- `docs/specs/SCHEMA.md` states the rule in the `parent`, `source_idea` and `source_request` rows
  and in *Outbound specs*.

### Writers

| Writer | `source_idea` | `parent` |
|---|---|---|
| `TEMPLATE.md`, `TEMPLATE-epic.md` | `none` | `none` |
| `scaffold_from_idea` | the idea id | the idea's known `:EPIC:`, else `none` |
| `scaffold_outbound` with an idea | the idea id | the idea's known `:EPIC:`, else `none` |
| `scaffold_outbound` without an idea | `none` | `none` |
| spec write and revise | the idea id; no line for a request-only campaign | the idea's `:EPIC:`, else `none` |
| split | the original's id, else `none`; see below | the original's value, else `none` |
| amend | if missing: the idea id, else `none`; never added to a spec with `source_request` and no local idea | if missing: the idea's `:EPIC:`, else `none` |

- The scaffolders replace the template's line, or insert it when the configured template has none;
  there is never a second line for a key. "Known" is the existing `known_epics` test, now also
  applied by `scaffold_outbound`. An `:EPIC:` that fails it gives `parent: none` with the existing
  warning (reworded to say so); `nw links check` then reports the disagreement.
- No path leaves `source_idea: none` beside `source_request`: a substitution that writes
  `source_request` without a local idea removes the template's `source_idea` line.
- `spec_write.write_rules` states both keys in write and split mode, including "no `source_idea`
  line" for request-only. Revise mode says to keep or add `parent`. Amend mode says it may add an
  absent `source_idea` or `parent`, with the values of the table, and nothing else besides
  `updated`.
- `_front_matter_problems` requires `parent` to be the idea's `:EPIC:` or `none`, and for a
  request-only campaign rejects any `source_idea` line, `none` included.
- Split: when the original has `source_request`, each part carries it; when it also has no
  `source_idea` id, the parts have no `source_idea` line. `_split_problems` checks both keys, and
  reads an `expected_fm` without `parent` (recorded before this change) as `none`.

### Adding an absent link key

- `close.spec_drift` ignores `source_idea` and `parent` when the accepted copy's value of that key
  is missing. A change or removal of an existing value, `none` included, is still drift.
- `spec_write._amend_problems` allows the same addition and nothing more.
- Neither `spec_drift` nor `_amend_problems` allows adding `source_idea: none` to a spec that has
  `source_request`; `_amend_problems` also rejects an added value that differs from the amend row.
  It gets the campaign's `idea` from `_content_problems` for this.

### Spec review hashes

Adding a line changes `spec_review.review_hash`, which would void the approval of a spec that is
accepted and not yet built. `review_hash` itself does not change. A new
`spec_review.matching_shas(path)` returns the current hash first, then the hashes of the file
without its front matter `source_idea` line, without its `parent` line, and without both.
`check_admissible`, `show_payload` (the review it picks and `matches_current`),
`all_latest_reviews` (`matches_current`, so `nw spec reviews` and the revise-pending `stale` flag)
and the split review comparison in `queue.py` treat any of them as the current text. In
`check_admissible` this covers every verdict: the stored review and legacy sidecar for `approve`,
and the test for a stale `split` or an unapplied `revise`, so adding a key never counts as the
revision. A review of a text that already had the line never matches a different value, because
removing the line does not give back the reviewed text. Comparisons made between two states of one
campaign keep the exact hash.

### Exports

The `nw-native` export carries only `_PORTABLE_FM_KEYS`, which holds neither key, and
`source_content_hash` covers the id and body only. So adding the keys changes no exported byte.
The other effect is the `link-keys` error above: an outbox spec without its keys is refused by a
non-forced export until repaired. SPEC-0683's outbox repair fills them.

### Repairing this repository's specs

1. Copy the config directory to a temporary directory, set `specs_dir` to the campaign worktree's
   `docs/specs` in its `config.yaml`, and point `NW_CONFIG_DIR` at it. The user's config is not
   edited. Data directory unchanged.
2. From the worktree root, run `uv run nw links repair --only internal --json` (plan only). Check
   that every `changes[].path` resolves to a path under the worktree, and that no registered
   project's root resolves to the main checkout. If one does, remove that registration from the
   temporary config and plan again. Do not use `--include-checkouts`.
3. Run the same command with `--yes`. A refusal (unreadable source) is fixed in the temporary
   config, never bypassed by hand editing the planned files.
4. Fill by hand every spec that still lacks a key: the `reused_id`, `conflict`, `no_source`,
   `unexpressible` and `live_campaign` skips, and epics without `source_idea`. Take the value from
   an epic Breakdown line, the spec's own text, or the commits that added the spec; when these name
   nothing, write `none`. An idea whose id was reused is not evidence. A spec with `source_request`
   and no local idea gets no `source_idea`.
5. Record the hand-filled values under `### As shipped`: spec, key, value, skip reason and the
   evidence, grouping specs that share a reason and value.
6. Run `python3 tools/spec_lint.py --write-ledger`, then `python3 tools/spec_lint.py`. If a filled
   `parent` gives a `done` epic an unfinished child or an open remainder, the link stays and that
   epic is set back to `in-progress`, recorded under `### As shipped`.

Only front matter link lines of other specs change (plus such an epic's `status`). Specs that reach
the base branch before this merges are repaired the same way after the rebase. A campaign already
open whose spec lacks a key gets the lint error at its next gate and may add the key.

## Alternatives considered

- **Exempt old or closed specs:** the links would stay unreliable for every reader, and the idea
  asks for every status.
- **Require the keys in `spec.schema.json`:** the `source_request` and epic exemptions would need
  conditional schema rules, and outbox specs do not use the schema.
- **Drop the link lines inside `review_hash`:** it would change the hash of every reviewed spec
  that already has a `parent` or `source_idea`.
- **Leave the templates without the keys:** a hand copy would fail lint with nothing to fill in.
- **Empty template values:** the idea expects `none`, and an empty value fails the schema.

## Acceptance criteria

- [x] `spec_lint` reports an error for each missing key at every status, and none for a `none`
      value, a `source_request` spec without `source_idea`, or an epic without `parent`.
- [x] `outbox_lint` does the same with code `link-keys`.
- [x] `SCHEMA.md` states the rule for internal and outbound specs.
- [x] Both templates have both keys, and every scaffold variant (internal and outbound, feature and
      epic, with and without an idea) produces exactly one line per key with the table's value,
      also from a template without the lines.
- [x] No writer or template substitution produces `source_idea: none` beside `source_request`.
- [x] Spec write, revise and split are rejected when a key is missing or differs from the table,
      and their rules text states the expected values.
- [x] The close step and amend mode accept the addition of an absent `source_idea` or `parent`,
      and still reject a change or removal of an existing value. Both reject adding
      `source_idea: none` to a spec with `source_request`, and amend mode rejects an added value
      that differs from the amend row.
- [x] A spec approved without a link key stays admissible after the key is added; a changed
      existing value or any other edit makes the review stale. Adding a key does not turn an
      unapplied `revise` into an applied one.
- [x] After a key is added, `nw spec review --show`, `nw spec reviews`, the revise-pending `stale`
      flag and the split review comparison in `queue.py` still treat the review as current.
- [x] The `nw-native` export of an outbox spec is byte-identical before and after the keys are
      added.
- [x] `python3 tools/spec_lint.py` exits 0 on this repository; the diff to other specs holds only
      link lines (and any reopened epic's `status`); hand-filled values are recorded with reasons.
- [x] Every file in the repair's `changes[].path` is under the campaign worktree, and
      `git -C <main checkout> status --porcelain` shows nothing new; the only write outside the
      worktree is the repair's backup under `<data_dir>/link-repair/`.
- [x] (post-merge) The real outbox specs have no `link-keys` error. Check: run
      `nw links repair --only outbox --yes`, then `nw spec lint` reports no `link-keys` finding.

## Test plan

- **Automated tests:** new `tests/test_spec_link_keys.py`, with the module-level marker
  `pytestmark = pytest.mark.fast`:
  - `spec_lint` and `outbox_lint` over each key absent, empty, `none` and set, several statuses,
    both exemptions;
  - every scaffold variant, a template without the lines, an unknown `:EPIC:`;
  - `spec_drift` and `_amend_problems`: addition accepted, change and removal rejected; adding
    `source_idea: none` to a `source_request` spec rejected by each; `_amend_problems` rejects an
    added value that differs from the amend row;
  - `check_admissible`, `show_payload`, `all_latest_reviews` and the split review comparison
    (`queue.backlog_readiness`) after adding one and both keys, and after changing an existing
    value;
  - `nw-native` export bytes before and after adding the keys.
- Extend the existing spec-writer and split tests (`tests/test_agentic_spec_writer.py`,
  `tests/test_agentic_split.py`) for write, revise and split, including a request-only campaign and
  a split of a `source_request` spec; no second tier marker.
- Add the keys to spec fixtures in existing tests that lint them and would now fail.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- **Manual verification:** follow *Repairing this repository's specs*. Before committing, check
  with `git diff --stat` and `git diff -U0 docs/specs` that only the expected lines changed, and
  that `git -C <main checkout> status --porcelain` shows nothing new. Record the plan's counts
  against 114 and 342.
- **Regression guard:** the existing spec, close, spec-review, export, identity and links tests
  pass at the queue's gates.

### Test record (2026-12-26)

- New `tests/test_spec_link_keys.py`; extended `tests/test_agentic_spec_writer.py` (write,
  revise, amend and split, request-only and a split of a `source_request` spec). Final run of 16
  files (the new one, spec writer, split, split queue, review loop, spec review, close, close
  regenerate, identity, export, outbox lint, links repair, idea ordering, source request,
  post-merge, assoc): 887 passed.
- Fixtures that are linted got the two keys. Expectations changed with the rule: a request-only
  spec with `source_idea: none` is now rejected, and an unresolved `:EPIC:` writes `parent: none`.
- `tests/test_agentic_queue.py -k merge_reconcile`: 8 failures, the same 8 on an untouched copy of
  `HEAD`. Fixed after the first gate run (see *As shipped*); the file then passed (192).
- After the first gate run: `tests/test_completion.py` passed (47) and
  `tests/test_federation_mail.py::test_concurrent_sends_have_distinct_uids`, which that run also
  failed, passed 6 of 6 runs on its own. Nothing was changed for it.
- After the second gate run: the test in `tests/test_spec_source_idea_links.py` that required
  SPEC-0458 to have no `source_idea` key now requires `none`, the value the repair wrote. That
  file, `test_reconcile.py` and 13 files that copy the templates or read real specs passed
  (112 and 318 tests), as did the two `test_federation_mail.py` tests in that gate's log, unchanged.
- After the review: added queue-level split tests (an original with `source_request` and no
  `source_idea`, one with a real `parent` and `source_idea`, and parts that drop or change a
  value), amend tests on a spec campaign (one claiming idea, none, two) and a `SCHEMA.md` test.
  `test_spec_link_keys`, `test_agentic_split`, `test_agentic_spec_writer` and `test_identity`
  passed (373).
- `python3 tools/spec_lint.py` and `python3 tools/test_tiers.py --check` exit 0.
- The affected tests were left to gating.
- Manual: the repair plan had 114 `source_idea` and 303 `parent` changes and skipped 39 `parent`
  (303 + 39 = 342), matching the 114 and 342 in *Context*. Every `changes[].path` was under the
  worktree; `--yes` reported 0 failed, with its backup under `<data_dir>/link-repair/`. The main
  checkout's `git status --porcelain` showed the same single entry (`.nw-worktrees/`) before and
  after. The diff of the other specs is 342 `parent` lines and 114 `source_idea` lines.

### As shipped

Hand-filled values (one group: key `parent`, value `none`, skip reason `reused_id`):

  SPEC-0030, SPEC-0031, SPEC-0032, SPEC-0033, SPEC-0035, SPEC-0041, SPEC-0042, SPEC-0054,
  SPEC-0058, SPEC-0059, SPEC-0069, SPEC-0080, SPEC-0081, SPEC-0095, SPEC-0097, SPEC-0105,
  SPEC-0106, SPEC-0107, SPEC-0108, SPEC-0109, SPEC-0110, SPEC-0111, SPEC-0112, SPEC-0113,
  SPEC-0114, SPEC-0115, SPEC-0116, SPEC-0117, SPEC-0127, SPEC-0128, SPEC-0129, SPEC-0130,
  SPEC-0134, SPEC-0135, SPEC-0136, SPEC-0137, SPEC-0138, SPEC-0140, SPEC-0159

  Evidence: no epic's Breakdown names them, none of their texts claims a parent (SPEC-0105, 0106
  and 0107 say they are deliberately not children of SPEC-0098, SPEC-0127 that it is not one of
  SPEC-0123; SPEC-0405 only cites SPEC-0115 and 0129 as background), and the commits that added
  them (38b917d8, 510d4e39, 5d5e2731, 02ab522f, cb203087) name no epic.

No epic needed `source_idea` by hand (the repair wrote it) and none was reopened. The repair wrote
`source_idea: none` on SPEC-0351, 0373, 0390 and 0391 although the commits that added them name an
idea; they were not skips, so they were left as the repair rules decided.

Differences from the Design and points it left open:

- `spec_write.snapshot` records `refused_links`: a key the worktree's `spec.schema.json` does not
  know, or whose `none` it rejects, is neither required nor asked for by write, revise, amend or
  split (from the spec review).
- A split record made before this change requires no `source_request` on the parts.
- `check_admissible` and `show_payload` take the stored review of the exact hash, else the newest
  of the stripped hashes.
- The internal scaffolder writes `source_request` right after the `source_idea` line.
- `spec_links.missing_link_keys` holds the rule once for `spec_lint` and `outbox_lint`.

Amend mode's idea (review finding): a spec campaign has no `state["idea"]`, so the queue
resolves it for the amend (`_amend_link_idea`) and records `spec_write["link_idea"]`, which the
rules text and `_amend_problems` both read. It is the idea the spec's own `source_idea` names,
else the one idea of the campaign's project whose `:SPEC:` is this spec and that is not newer
than it. No such idea gives `none`. When several claim the spec, or the ideas cannot be read,
amend asks for neither line and rejects an added one, rather than recording a false `none`.

Two fixes outside this spec's scope, made for the gate:

- SPEC-0701's `nw order status|add|drop` had no shell completers, which failed
  `test_required_shell_complete_names_wired`.
- Eight `test_merge_reconcile_*` tests failed since SPEC-0702 added a merge step that reports the
  fixture's fake `merged_sha` as unreadable.

Both were also fixed on the base branch before this merged (`b5e442262a`). The rebase kept that
version, so this merge changes neither `cli_orders.py` nor those tests, and adds no
`completion.complete_order_ref`.

After the rebase, `nw links repair --only internal` wrote `parent: none` on SPEC-0704, which had
reached the base branch without it.

## Rollout / migration

The rule, writers, exceptions and repaired specs land in one merge. After it, run the post-merge
outbox check. Undo by reverting the merge (the repair backup holds worktree paths and is only
useful before merge).

## Split remainders

None.

## Post-merge checks

- AC13 — passed 2026-12-26 — IDEA-1697-20261226-4715 — run `nw links repair --only outbox --yes`, then `nw spec lint` reports no `link-keys` finding. — evidence: 2026-12-26 22:39: outbox repaired in the same run; nw spec lint then reported 53 specs, 0 errors, no link-keys finding

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
