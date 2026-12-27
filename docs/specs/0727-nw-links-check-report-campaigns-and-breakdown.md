---
id: SPEC-0727
title: "nw links check: report campaigns and Breakdown lines that name a missing spec or idea"
short_title: "Links check: missing targets"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1765
parent: SPEC-0676
kind: feature
tags: [cli, specs, ideas]
---

## Context

SPEC-0676 criterion 5 says no broken link is left unreported. Its check on 2026-12-27 found that
`nw links check` (`Index._check` in `src/nightwright/identity.py`) misses two kinds:

- **Campaigns.** `_check` reads specs and open ideas, never `self.campaigns` as items. A campaign
  whose `spec_id` or idea names nothing is silent. Ten ended campaigns in the live store have such a
  spec: seven abandoned ones whose spec never merged, and three merged `comfort-assistant` ones whose
  specs were later renumbered.
- **Epic Breakdown lines.** `_link_breakdowns` drops an `existing IDEA-NNN` line whose id no idea
  heading carries. There is none in the live store (tried on a fixture).

The same check counted six open split remainders among the children of SPEC-0676. Two in SPEC-0682
and one in SPEC-0683 were built by SPEC-0692, SPEC-0693 and SPEC-0707, but their lines do not name
those specs. Three in SPEC-0677 are not built and have no idea.

## Goals / Non-goals

**Goals**
- `nw links check` reports every campaign and Breakdown line that names a missing spec or idea.
- Each of the six split remainders names the spec that built it or that tracks it.

**Non-goals**
- Repairing the reported records. `nw links repair` is unchanged, and campaign states stay as written.
- Building the three unbuilt SPEC-0677 remainders. They are this spec's split remainders.
- Detecting a campaign spec number that another spec later took: the number resolves.
- Reporting Breakdown lines that are not of the `existing IDEA-NNN` form.
- Editing SPEC-0676's text or its test record.

## Decision

`nw links check` gains three finding codes: `unresolved_campaign_spec`, `unresolved_campaign_idea`
and `unresolved_breakdown`. They appear in the text and `nw.links.v1` output, count for `--strict`
and follow `--project`, like the other codes. The command stays read-only.

A campaign's missing spec is reported only once the campaign has ended, because a live campaign
reserves its number before the spec file exists. Abandoned campaigns are reported too, with their
state shown. A missing idea is reported for a campaign in any state.

The three built remainders are renamed to their specs. The three unbuilt ones move to this spec,
which the queue files as ideas (SPEC-0702), and SPEC-0677's lines name this spec.

## Design

### 1. Campaign findings

In `Index._check`, loop over `self.campaigns` (already loaded with `include_terminal=True`). The
campaign's project is `st.get("project") or INTERNAL_PROJECT`.

**`unresolved_campaign_spec`**, when all of these hold:

1. the campaign's state is in `TERMINAL_STATES`;
2. `spec_id` is set;
3. `_find_key(_canon(spec_id), project)` is None;
4. `repo.root` is a directory, so a checkout that is absent on this machine reports nothing;
5. `repo.root / spec.rel_path` is not a file, or there is no `rel_path`.

The worktree copy of an ended campaign does not count as the spec. Detail:
`<STATE>: spec_id <SPEC-ID> names no spec`.

**`unresolved_campaign_idea`**, when `(st.get("idea") or {}).get("id")` is set, the campaign's idea
is not `request_only` (`idea.request_only`, SPEC-0541: its id is a `REQ-` id, not an org idea), and
`self.ideas.get(_canon(id))` is empty (open or closed headings count). Detail:
`<STATE>: idea <IDEA-ID> names no idea`.

For both: `project` is the campaign's project, `id` is the campaign id and `source` is its
`state.json` path. A campaign with no `spec_id` or no idea gives no finding for that field, so
repair and merge campaigns need no special case. One campaign can have both findings.

### 2. Breakdown findings

`_link_breakdowns` already parses each epic's lines with `parse_breakdown_existing`. When an id has
no carrier in `self.ideas`, it records `(epic spec, idea id)`. `_check` turns each record into one
`unresolved_breakdown` finding: `project` and `id` are the epic's, `source` is the epic's file and
detail is `Breakdown names <IDEA-ID>, which is no idea`. The same id twice in one epic gives one
finding. Epics of every status are checked. An id with several carriers is not missing and is not
reported here.

`summary.items` and `summary.waits_not_recorded` keep their meaning: campaigns and Breakdown lines
are not counted as items. The `nw.links.v1` schema name is unchanged, since only new codes are
added. The display link map (`_Sources`, `link_map`) is not affected.

### 3. Split remainder lines

The implementer edits only the `## Split remainders` sections of three specs, to the
`- SPEC-NNNN — TITLE` form:

| Spec | Line now starts | Becomes |
|---|---|---|
| SPEC-0682 | Message and remaining terminal surfaces | `- SPEC-0693 — Message and remaining terminal surfaces` |
| SPEC-0682 | Dashboard project tag and both numbers | `- SPEC-0692 — Dashboard project tag and both numbers` |
| SPEC-0683 | Require idea and epic links in specs | `- SPEC-0707 — Require idea and epic links in specs` |
| SPEC-0677 | Links set at creation and enforced | `- SPEC-0727 — Links set at creation and enforced` |
| SPEC-0677 | Identity in machine documents | `- SPEC-0727 — Identity in machine documents` |
| SPEC-0677 | Spec status finds a spec on a campaign branch | `- SPEC-0727 — Spec status finds a spec on a campaign branch` |

These lines are neither `dropped:` nor `deferred:`, so no human-only edit is involved. SPEC-0677's
three items stay open in the ledger through this spec's own remainders, because the remainders of a
spec that a line leads to are accounted too (SPEC-0665).

## Alternatives considered

- **Skip abandoned campaigns** — a spec that never merged is expected there, but the idea asks for
  all ten to be reported. The state in the detail lets a reader tell them apart.
- **Report a live campaign's missing spec** — every campaign in spec writing would be a finding.
- **Count campaigns as items** — it would change the meaning of the waits count.
- **Build the three SPEC-0677 remainders here** — they are independent features.
- **Write the new idea ids on SPEC-0677's lines** — the ids are assigned by the queue while this
  campaign runs, so the edit would depend on timing.

## Acceptance criteria

- [x] An ended campaign (`MERGED`, `HANDED_OFF` or `ABANDONED`) whose `spec_id` names no spec and
      whose `rel_path` is not in its repo root gives one `unresolved_campaign_spec` finding that
      shows the campaign id, state, spec id and `state.json` path.
- [x] No `unresolved_campaign_spec` finding is given for a campaign that is not ended, has no
      `spec_id`, names a spec the index knows, has its `rel_path` file in the repo root, or whose
      repo root is not a directory.
- [x] A campaign in any state whose idea id names no idea gives one `unresolved_campaign_idea`
      finding; an open or closed idea gives none. A campaign whose `idea.request_only` is true gives
      no `unresolved_campaign_idea` finding.
- [x] An epic's `existing IDEA-NNN` Breakdown line naming no idea gives one `unresolved_breakdown`
      finding on that epic; a line naming an open or closed idea gives none.
- [x] The new codes appear in text and `--json` output, make `--strict` exit 1 when they are the only
      findings, follow `--project`, leave `summary.items` unchanged, and the command writes nothing.
- [x] The six lines in SPEC-0682, SPEC-0683 and SPEC-0677 read as in Design 3, and
      `python3 tools/spec_lint.py` exits 0.

## Test plan

- **Automated tests:** extend `tests/test_links_check.py`, which already has
  `pytestmark = pytest.mark.fast`, using `Store.campaign`, `Store.epic`, `Store.spec` and
  `Store.idea` from `tests/identity_fixtures.py`. No new test module.
  - Campaigns: one case for each of the three ended states; each exclusion in the second criterion;
    a missing and a closed idea; a request-only campaign with a `REQ-` idea id; a campaign with both
    findings; a non-internal project.
  - Breakdown: an unknown id, the same id twice, an open id and a closed id.
  - Output: JSON fields, text line, `--strict` with only the new codes, `--project`, `summary.items`,
    and no file changed.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** run `uv run nw links check --json` on the live store. Expect the ten
  `unresolved_campaign_spec` findings named in Context (seven `ABANDONED`, three `MERGED`), allowing
  for campaigns ended since 2026-12-27; read any `unresolved_campaign_idea` or
  `unresolved_breakdown` finding against its source. Record the counts in this spec. Then run
  `python3 tools/spec_lint.py`.
- **Regression guard:** the existing tests of `tests/test_links_check.py` and
  `tests/test_identity.py` pass unchanged.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_links_check.py tests/test_identity.py`: 52 passed. The tests that
  were in both files before this spec are unchanged.
- After review, three tests were added: `--project` for a project only a campaign names, the
  campaign spec looked up in its own project, and Breakdown findings per epic with a reused id.
  The first two fail when the code they cover is reverted.
- `python3 tools/test_tiers.py --check`: exit 0.
- `uv run nw links check --json` on the live store: 763 findings over 1520 items.
  `unresolved_campaign_spec` 10 (seven `ABANDONED`, three `MERGED`, as named in Context),
  `unresolved_campaign_idea` 0, `unresolved_breakdown` 0.
- `python3 tools/spec_lint.py`: exit 0.
- The affected tests and the suites were left to gating.

### As shipped

`Index.projects()` also counts a campaign's project, so `--project` accepts a project that only a
campaign names.

## Rollout / migration

No data moves. `nw links check` reports more findings as soon as this lands, and `--strict` fails on
the ten old campaigns until those records change.

## Split remainders

- IDEA-1768 — Links set at creation and enforced — the part of SPEC-0677's remainder that SPEC-0707 did not
  build. `nw queue add` checks an item's links and takes `--set-epic ID` or `--no-epic` to write an
  idea's epic (the existing `--epic ID` keeps its meaning, each item it expands to is checked, and
  `--set-epic` with `--epic` is refused); items created before the ship date queue with a warning;
  `nw spec new`, `nw spec reserve` and skill text set the links; `spec_lint` and `nw spec lint` report
  conflicting links in new or changed specs and warn on old ones, with a close-step exception. A
  spec counts as changed only if it differs from the base after `close._normalize_spec` (`status`,
  `updated`, checkbox ticks, `### Test record`, `### As shipped`, `## Clock Log`), also ignoring
  `superseded_by`, `short_title`, `size` and `tone`; the rule lives in `spec_links.py`, shared by
  linter and close step, and each case is tested. (needs: none)
- IDEA-1769 — Identity in machine documents — the record as a nested `identity` object in the snapshot, backlog,
  escalation, spec review, campaign and roadmap documents (existing keys unchanged), `members` on
  roadmap epic rows, one index per document, and a test that a request-sourced campaign's commits,
  branch and PR title carry no idea id. Check first what SPEC-0681, SPEC-0682 and SPEC-0692 already
  added. (needs: none)
- IDEA-1770 — Spec status finds a spec on a campaign branch — `nw spec status` looks in live campaign worktrees
  and `nw/*` branches of the same project, reports `branch` and `campaign`, and refuses `--set`.
  (needs: none)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual step performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
