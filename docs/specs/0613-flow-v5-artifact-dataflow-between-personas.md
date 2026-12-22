---
id: SPEC-0613
title: "Flow V5a: per-loop artifact dataflow summary on the review edges"
status: done
owner: user
created: 2026-12-22
updated: 2026-12-22
milestone: "M9: agentic workflow"
kind: feature
tags: [agentic, dashboard, visualization, observability]
parent: SPEC-0608
source_idea: IDEA-1528
depends_on: [SPEC-0430, SPEC-0554, SPEC-0555, SPEC-0609, SPEC-0611]
---

## Context

[SPEC-0611](./0611-flow-v3-campaign-flow-graph-in-the-drilldown.md) draws the full flow of one
campaign in the dashboard drilldown, with review expanded into packet, reviewers, collator and
triage. The three edges inside `REVIEWING` carry no number, so the graph shows that the personas
ran but not what passed between them.

The data is on disk in the campaign directory, only as files:

- `packet-loop-N.json` (`nw.review_packet.v1`, `agentic/packet.py`): what the reviewers were given,
  with the acceptance criteria, the marshal's `ac_map` and the prior findings. Its diffs are
  `packet-loop-N.diff` and `packet-loop-N.delta.diff`.
- `findings-loop-N.json` (`nw.collated_findings.v1`, `agentic/collator.py`): every reviewer finding
  (`inputs`) and the merged, scoped records (`collated`). Status is `done`, `failed` or `skipped`.
- The ledger: reviewer `run.start` (with `loop`) and `run.end` (with `verdict`), `findings_collated`,
  and `followup` events naming the idea each finding was filed into.

`N` is `counters.loops + 1` when the file is written (`packet.loop_of`). It can skip values, and
it repeats after the loop counter is reset, in which case the newer file overwrites the older one.
The packet and collator flags are separate, and most campaigns ran with neither.

This is the first half of the fifth child (Flow V5) of
[SPEC-0608](./0608-flow-visualization-in-the-web-dashboard.md) and serves its goal G3 (dataflow):
which artifacts moved, with counts. Opening the artifacts is the second half, Flow V5b.

## Goals / Non-goals

**Goals**
- Per review loop, show on the review edges what moved: acceptance criteria covered, findings
  raised, merged, in scope and out of scope.
- Show each reviewer's verdict and findings, and the follow-up idea of out-of-scope findings.
- Say "not recorded" where there is no artifact, never zero.

**Non-goals**
- Backfilling or rebuilding artifacts for campaigns that ran without them.
- Keeping the overwritten files of a reused loop number, or changing what the queue writes.
- **Flow V5b, the read-only artifact viewer** (depends on this spec; it delivers the epic's "each
  artifact opens"): `artifacts.read` (`nw.flow.artifact.v1`) with a closed set of artifact names,
  symlink and reviewer-run checks and a size cap; `nw campaign artifacts CAMPAIGN NAME`;
  `GET /api/campaigns/<cid>/artifacts/<name>` with authentication; the `loops[].artifacts` and
  reviewer `artifact` keys; the panel buttons and the `#drill-artifact` card.
- Artifacts on the compact cards, the roadmap or the aggregate (V6).

## Decision

A new read-only module, `agentic/artifacts.py`, builds one per-loop summary from the artifact files
and the ledger. The drilldown document carries it, the CLI prints the same payload, and `flow.js`
labels the three review edges for the loop picked in a selector. The page only displays: all
counting and joining is done on the server side.

## Design

### Summary (`agentic/artifacts.py`, `nw.flow.artifacts.v1`)

`summary(cfg, cid, state, events) -> dict`, from the already-read ledger:

```
{schema, campaign, recorded: bool,
 loops: [{loop, overwritten: bool,
   packet: null | {mode, acs: [{id, coverage: covered|partial|none|null}],
                   covered|null, partial|null, none|null,
                   prior: {open, fixed, waived}},
   collation: null | {status: done|failed|skipped, raised, merged, in_scope, out_of_scope,
                      out: [{id, persona, title, tie, reason, idea_id|null}]},
   reviewers: [{persona, run_id, verdict|null, score|null, findings|null, in_scope|null,
                out_of_scope|null}],
   unreadable: [name]}]}
```

- **`recorded`** is true when the campaign directory has at least one `packet-loop-N.json` or
  `findings-loop-N.json`. When false, `loops` is empty.
- **A reviewer run's loop** is its `run.start` `loop` when present (packet flag on,
  `packet.run_marks`). Otherwise it is the `loop` of the first `findings_collated` or
  `collator_failed` event after that `run.start` in the ledger. A run with neither is not assigned
  to any loop.
- **Loops:** when `recorded`, one entry per `N` found in either file name or as a reviewer run's
  loop, ascending. A missing file gives `packet: null` or `collation: null`. A file that is not a
  regular file, cannot be parsed, is over 4 MiB or has the wrong schema also gives null and adds
  its name to `unreadable`; it never raises.
- **Packet:** `acs` follows the packet's `acs`; `coverage` comes from `ac_map`, null for a criterion
  the map lacks. When `ac_map` is null, every `coverage` and the three counts are null. `prior`
  counts the packet's `findings` by `status`.
- **Collation totals:** `raised = len(inputs)`; `merged` is the sum of `len(r.merged)` over
  `collated`; `in_scope` and `out_of_scope` count `collated` records by `scope`. So
  `raised == merged + in_scope + out_of_scope`. A `failed` file holds the fallback records (all in
  scope); a `skipped` one is all zeros, which are real zeros.
- **Out of scope:** one `out` row per member finding (canonical and merged ids,
  `collator.scope_map`), with persona, title and files from `inputs`. `idea_id` is that of the
  `followup` event whose `key` equals `followups.finding_key(spec_id, title, files)`, else null
  (capped or not filed).
- **Reviewers:** personas from `persona_defs.reviewer_names(root)` plus any persona in `inputs`.
  The run is the newest `run.start` of that persona whose loop is this one. When the loop has a
  findings file, only runs started before the latest `findings_collated` or `collator_failed` event
  of this loop count (this covers `skipped` and `failed` files, whose `run_id` can be null); with no
  such event in the ledger there is no cutoff. `verdict` and `score` come from its `run.end` when
  `verdict_ok`. `findings`, `in_scope` and `out_of_scope` count that persona's `inputs` by the scope
  of their record (merged findings inherit it), and are null without a collation.
- **`overwritten`** is true when the ledger has, for this loop number, either of:
  - more than one `findings_collated` or `collator_failed` event, counted together (a failed
    collation also writes `findings-loop-N.json`);
  - more than one packet build event: `review_packet` with `ok` true and no `ac_map` key. The
    marshal's result is a second `review_packet` event for the same build
    (`packet.apply_marshal`); it carries `ac_map` and does not count.

  The page then says that only the latest files are shown.

### CLI (`cli_campaign.py`)

`nw campaign artifacts CAMPAIGN [--json]` prints the summary. The text form prints one block per
loop, or `artifacts not recorded`. An unknown campaign exits non-zero with a message.

### Drilldown document

`nw.dashboard.campaign.v1` gains the key `artifacts` (the summary), built from the same ledger read
as `flow`. It fails alone (`{"error": ...}`). There is no new endpoint.

### Page (`flow.js`, `app.js`, `index.html`, `app.css`)

- **Loop selector:** buttons in the Flow card, one per entry of `loops`, the newest selected by
  default. The choice survives a refetch, falls back to the newest if it disappears and is cleared
  when another campaign opens.
- **Edge labels:** `renderFlow` takes `opts.edgeLabels = {edge id: [lines]}` and draws them beside
  the edge without changing its `is-internal` class. `flow.js` names no node or edge id;
  `app.js` builds the map:

| Edge | Lines | Without the data | File unreadable |
|---|---|---|---|
| `review_packet>reviewers` | `AC <covered>/<total>` | `AC not`, `recorded` | `AC`, `unreadable` |
| `reviewers>collator` | `raised <n>` | `not`, `recorded` | `unreadable` |
| `collator>review_triage` | `in <n>`, `merged <n>`, `out <n>` | `not`, `recorded` | `unreadable` |

- **Room for the labels:** the review nodes are stacked with `ROW_GAP` (14 units) between them,
  too little for several lines. `renderFull` enlarges the gap below a labelled edge's source node
  to hold its lines (12 units per line plus 4), so the graph grows taller only when labels are
  present. Lines are at most as wide as the space from the edge to the first lane right of the main
  column; that is why the table breaks its phrases into short lines. Text is at least 10 units, with
  no overlap or clipping at 360 px (SPEC-0611). The graph's `aria-label` stays the caption; the
  panel below is the text equivalent of the labels.
- **Loop panel,** under the graph: the totals; one row per reviewer (verdict, score, findings, in
  and out); the out-of-scope findings with their follow-up idea id or `follow-up not filed`; each
  criterion with its coverage (`covered`, `partial`, `none`, `not recorded`); and, where it
  applies, a `collation failed`, `overwritten` or `<name> unreadable` note. A part that is null and
  not unreadable reads `not recorded`.
- `recorded: false` shows `artifacts not recorded`, with no selector and no edge labels. An
  `artifacts` error or a missing key shows `artifacts not available`; the graph still draws.
- All text enters through `textContent`; the CSP does not change.

## Alternatives considered

- **Full per-reviewer figures on the edges** — unreadable at 360 px; the edges carry totals and the
  panel carries the detail.
- **Deriving loops from the ledger alone** — `findings_collated` has no titles, merges or coverage,
  and the epic requires numbers equal to the files.
- **Numbering review passes instead of using the file's `N`** — it would not match the file names,
  and the overwritten files are gone anyway.

## Acceptance criteria

- [x] For each loop with a findings file, `raised`, `merged`, `in_scope` and `out_of_scope` equal
      direct counts over that file, and `raised == merged + in_scope + out_of_scope`.
- [x] For each loop with a packet, the criterion list and coverage counts equal its `acs` and
      `ac_map`; a null `ac_map` shows as not recorded, not zero.
- [x] Each reviewer row shows the verdict and score of that persona's `run.end` for that loop, with
      or without `loop` on `run.start`, and finding counts equal to its `inputs` by scope. A run
      started after the loop's latest collation event is not shown beside that collation.
- [x] Each out-of-scope finding shows the idea id of its `followup` event, or `follow-up not filed`.
- [x] The three review edges show the selected loop's figures, the selector changes them, and no
      label overlaps or is clipped at 360 px.
- [x] A campaign without the files says `artifacts not recorded`; one with only the packet or only
      the findings shows the other part as not recorded.
- [x] A reused loop number (a repeated collation, done or failed, or a repeated packet build) shows
      the latest files and says earlier ones were overwritten; one packet build with its marshal
      result does not.
- [x] A corrupt artifact file shows as unreadable and blanks only its own part; the drilldown,
      graph and other loops work.
- [x] `nw campaign artifacts CAMPAIGN --json` equals the drilldown's `artifacts` for the same
      files, and building either writes nothing to the campaign directory.
- [x] No queue-side module imports `agentic/artifacts.py`; no new endpoint, dependency, build step,
      external request or CSP change.

## Test plan

- **Automated tests:**
  - `tests/test_agentic_artifacts.py` (new, `pytestmark = pytest.mark.fast`):
    - totals and the identity with merged and out-of-scope findings; `done`, `failed` and `skipped`
      files; null and partial `ac_map`; packet-only, findings-only and neither;
    - follow-up join including an unfiled finding;
    - a findings-only campaign whose `run.start` events carry no `loop` shows each reviewer's
      verdict and score;
    - reviewer run choice with a retry and with a later uncollated run, including a `skipped` file
      followed by a later reviewer run;
    - `overwritten`: failed after done, two failures, packet-only reuse, and false for one build
      plus its marshal event;
    - skipped loop numbers; corrupt, oversized and wrong-schema files; the CLI, text and `--json`.
  - `tests/fixtures/dashboard_data.py`: add a campaign with two loops of lean artifacts; the
    existing campaigns serve as the ones without.
  - `tests/test_dashboard_campaign.py`: the `artifacts` key, its isolated failure and CLI parity on
    the real server.
  - `tests/test_dashboard_flow_drill.py`: under node on that real output, edge labels (all three
    columns of the table), selector, selection kept across a redraw, panel texts and the
    "not recorded" and "not available" states; label geometry at the 360 px width.
  - Extend the read-only and import-graph dashboard tests to cover the new module.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** against the real data dir, in a desktop browser and on the phone, light
  and dark: open a lean campaign with at least two loops (for example `SPEC-0468-20261116-be57`)
  and compare each loop's numbers with `jq` over its files; open one older campaign and see
  `artifacts not recorded`. Record the results here.
- **Regression guard:** affected tests (`python3 tools/affected_tests.py --run uv run pytest -q`),
  including the existing flow, drilldown and page-logic tests unchanged in behavior;
  `python3 tools/spec_lint.py`.

### Test record (2026-12-22)

- `uv run pytest -q tests/test_agentic_artifacts.py`: 28 passed.
- After the review: the same file, 48 passed (the cutoff on a reused loop, personas without a run or
  declared by the repo, unusable packets, non-string values, ledger gaps, an unreadable ledger and
  the CLI's `overwritten` / `unreadable` lines). The affected tests again, with the two config
  tests the gate includes: 2201 passed, 6 skipped. The manual checks were not rerun.
- `python3 tools/affected_tests.py --guards --exclude-marks=integration,tui,remote,perf --run uv run
  pytest -q -n 6`: 2174 passed, 6 skipped. It includes the node page tests (labels, selector, panel
  and the label geometry) and the drilldown, import-graph and real-server tests.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0. The full suite was
  left to gating.
- **Manual verification, real data dir:**
  - `SPEC-0468-20261116-be57`, loops 1 and 2: totals, per-reviewer finding counts, coverage counts,
    prior counts, verdicts and scores equal `jq` over its files and ledger. Loop 2 reports
    `overwritten`, matching its three packet builds and collations.
  - `SPEC-0179-20261025-158c` says `artifacts not recorded`.
  - All 378 campaigns summed up without an error: 45 recorded, 70 loops, no unreadable file, the
    totals identity held in every collation and no reviewer row lacked a run.
  - Headless Chromium on loopback at 360 px and 1200 px, light and dark: both campaigns above, the
    selector switches the edge figures, the page does not scroll sideways, edge text is at least
    11 px, no console errors. In the 360 px screenshots the labels are clear of the boxes, the
    edge numbers and each other (the browser's text line boxes of consecutive label lines touch;
    the glyphs do not).
  - **Not done:** the check on a physical phone and in a desktop browser window; headless Chromium
    stood in for both, as in SPEC-0611 and SPEC-0612.

### As shipped

- Built to Design. The node tests of the page are in `tests/js/page_logic.test.js`, which holds the
  SPEC-0611 harness, fed the real drilldown of the new `seed_artifacts` fixture by
  `tests/test_dashboard_page_logic.py` (not in `tests/test_dashboard_flow_drill.py`).
- The read-only check of the new module (campaign directory unchanged by the CLI and the drilldown)
  is in `tests/test_agentic_artifacts.py`.
- The CLI's text form strips control characters from what it prints.
- The panel also notes a `skipped` collation.
- An edge's count number moves off the label lines when they would meet.
- Under the totals the panel says `counts cover the findings given to the collator; findings demoted
  to advisory are not included` (`collator.inputs` leaves them out).
- The summary also carries `gaps`, the gaps of its ledger read (`summary(..., gaps=)`): with a
  missing ledger or a skipped line, a follow-up, verdict or repeat may be unread. The CLI prints
  them as `gap:` lines and the panel as `ledger incomplete` notes. An unreadable ledger makes the
  CLI exit with a message.
- `mode`, `tie` and `reason` are null unless the file holds a string; `id` and `persona` of an
  out-of-scope row are always strings.

## Rollout / migration

No migration or flags: the summary is derived on read, and old campaigns show "not recorded".

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated.
