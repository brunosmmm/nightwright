---
id: SPEC-0624
title: "Dashboard drilldown: cost gauge per node as share of the run cap, most-cost tag, header cost bar"
status: done
owner: user
kind: feature
created: 2026-12-22
updated: 2026-12-22
source_idea: IDEA-1549
tags: [dashboard, flow]
depends_on: [SPEC-0619, SPEC-0620, SPEC-0622, SPEC-0623]
parent: none
---

## Context

The campaign drilldown draws the full flow graph
([SPEC-0611](./0611-flow-v3-campaign-flow-graph-in-the-drilldown.md)). A node's cost is a dollar
line in its box, so a reader cannot tell which step costs most or whether a run came close to
being cut off by its budget. The header shows `$spent / $cap` with a `progress` element that is
green below 80% and red at the cap, with no sense of what a campaign usually costs.

The data mostly exists. Every run row of `history.campaign_run_rows` has `cost_usd`, `loop` (the
fix loop it ran in) and `budget_frac` (its cost over its own persona's `max_budget_usd`), but the
`flow` overlay ([SPEC-0619](./0619-dashboard-flow-overlay-api-per-node-wait-work.md)) carries
only the node's summed `cost_usd`. SPEC-0619 left the per-node budget fraction and the role
medians to a follow-up.

[SPEC-0620](./0620-dashboard-colour-tokens-one-meaning-per-hue-time.md) added the token
`--c-cost` for this encoding,
[SPEC-0622](./0622-dashboard-drilldown-queue-wait-segment-phase-time.md) added the "most work"
tag and the project's 30-day duration medians (`flow_medians`), and
[SPEC-0623](./0623-dashboard-drilldown-repetition-encoding-on-nodes.md) the repetition marks.

## Goals / Non-goals

**Goals**
- Each drilldown node with agent runs shows a gauge of the share of its own cap that its closest
  run used.
- The node with the highest cost is tagged "most cost".
- The drilldown header shows the campaign's cost against its cap, with the fix-loop part hatched
  and a tick at the typical campaign cost.
- Cost uses purple, and a warm colour only at 80% of a cap or more. Never red or green.

**Non-goals**
- Home rows, the queue lists, flow cards, the aggregate view, the roadmap and the CLI tables.
  Their `progress` cost bars are not changed.
- Any change to caps, budgets, cost recording, the ledger or the queue.
- Cost medians per node or per role.
- Gate counts and findings (IDEA-1550), failure and timeout marks.

## Decision

In the campaign drilldown only:

- **Node gauge.** A node's share is the highest `cost / max_budget_usd` among its agent runs.
  It is drawn as a short bar with the text `NN% of cap`.
- **Most cost.** The node with the highest summed `cost_usd` is tagged `most cost`.
- **Header bar.** Campaign cost over the campaign's cap. The cost of fix-loop runs is the
  hatched end of the fill. A tick marks the typical campaign cost.
- **Colour.** Fill is `--c-cost`. At a share of 0.8 or more it is a new token `--c-cost-near`,
  and the text gains a `▲`.

Choices made here:

- **"That run's own cap"** on a node is the agent run's persona cap (`max_budget_usd`), as
  IDEA-1544 defines the budget fraction. A node can hold several runs, so it shows the highest
  share: a mean or a sum of caps would hide the one run that nearly ran out.
- **The header's cap** is the campaign's `cap_usd`. The header keeps dollar figures; the
  "not dollars" rule is for the node gauge. The node's existing dollar line stays, because
  "most cost" is decided in dollars.
- **Typical campaign** is the median total cost of the project's other campaigns delivered in
  the last 30 days, the same population as SPEC-0622's duration medians. The idea's "$4.70 since
  December" is an observation, not a constant. Fewer than 5 samples give no tick.
- **Loop cost** is the cost of runs with `loop >= 1`. It is hatched in the header bar only; a
  node's gauge shows a single run and has no loop part.
- **The warm colour** is a new magenta token. `--c-fail` is excluded by the idea, and
  `--c-repeat` and `--c-wait` already mean repetition and waiting (SPEC-0620: one hue, one
  meaning).

## Design

### Server

`agentic/flow.py`, `overlay()`:

- Every node gains `budget_frac`: the maximum of the non-null `budget_frac` of the runs counted
  on it (a group counts its leaves' runs), else null.
- A top-level `loop_cost_usd`: the sum of the positive `cost_usd` of all runs (unplaced ones
  included) with `loop >= 1`, rounded to 6 places; 0 when there is none.

The schema id `nw.flow.overlay.v1` stays, since only keys are added.

`agentic/flowread.py`:

- `_summary` also returns `total_usd`, the state's `cost.total_usd`.
- `AggregateReader.references(project, *, exclude=None, now=None)` returns `(nodes, cost)` from
  one scan and one selection (today's `medians` selection). `nodes` is what `medians` returns;
  `medians` keeps its signature and returns it. `cost` is `{"median_usd", "samples"}` over the
  positive `total_usd` of the selected campaigns when there are at least 5, else null. No project
  gives `({}, None)`.
- `campaign_medians` adds `cost` to `flow_medians`.

The aggregate document is unchanged.

### Marks (`static/app.js`)

A pure function `costMarks(definition, flow)`, exported with the other helpers, returns
`{ frac, top }`:

- `frac[id]` is `flow.nodes[id].budget_frac` for each non-terminal node where it is a number.
- `top` is the non-terminal leaf node with the largest `cost_usd > 0`, the first in definition
  order on a tie, else null.
- A missing `flow.nodes` gives an empty map and null.

`renderDrillFlow` passes `opts.cost = costMarks(d.flow_definition, o)` to `renderFlow`.

### Node drawing (`static/flow.js`)

With `opts.cost`, `renderFull` does the following. Without it (the aggregate view) and for
cards, the output is unchanged.

- A node in `frac` gets two more line slots after its cost line: the text `NN% of cap`
  (`▲ NN% of cap` when near), then the gauge: `rect.flow-gauge-track`, 80 units wide and 6 high,
  and `rect.flow-gauge` of width `min(frac, 1) * 80` from the same left edge. The percent is
  formatted like the work share (`<1%` for a small positive value) and is not clamped.
- **Near** means `frac >= 0.8`. The node's group then gets `is-near-cap`.
- The `top` node gets the class `is-costliest` and the tag line `most cost`, after `most work`
  when it has both.
- Both tag lines get the class `flow-tag`.
- The `aria-label` gains, after the existing words and before the tags,
  `highest run NN percent of its cap` and, when near, `near cap`; `most cost` follows
  `most work`.
- The box height calculation counts the added slots and tag, so all boxes grow alike and pills,
  labels and frames follow.

### Header bar (`static/app.js`)

In `renderDrill`, a `costBar(state, flow, medians)` replaces `costNode(s1)`. `costNode` stays as
it is for the lists. With `cost` = `state.cost_usd` (null reads 0) and `cap` = `state.cap_usd`:

- **Line:** `$cost of $cap cap · NN%`, prefixed `▲ ` when `cost / cap >= 0.8`. With no cap (null
  or 0 or less): `$cost · no cap`, and no bar.
- **Bar:** `div.cost-bar` (`aria-hidden`), with `is-near` at 0.8 or more, holding
  `div.cost-first`, then `div.cost-loop` when the loop part is above 0, and `div.cost-tick` when
  there is a typical cost. The loop part is `min(flow.loop_cost_usd, cost)`; the first part is
  `cost` less that. Widths are shares of the cap, together at most 100%. The tick's left is
  `min(median / cap, 1)`. All are set through `element.style` (CSSOM; no `style` attribute).
- **Words** (a muted line, parts joined by ` · `): `fix loops $X` when the loop part is above 0;
  then `typical campaign $M (median of N delivered in 30 days)`, followed by `, above this cap`
  when `M > cap`; or `typical campaign: not enough data` when `flow_medians.cost` is null.
  When `flow_medians` is absent or an error, that part is left out. When `flow` is an error, the
  bar has no loop part.

### Style (`static/app.css`, `tools/dashboard_contrast.py`)

New token `--c-cost-near`: `#a3246f` light, `#ff7ac0` dark. The contrast script checks it at
4.5:1 on `--bg` and `--card`.

| Selector | Style |
|---|---|
| `.flow-gauge-track` | `fill: var(--card); stroke: var(--muted); stroke-width: 1` |
| `.flow-gauge` | `fill: var(--c-cost)` |
| `.is-near-cap .flow-gauge` | `fill: var(--c-cost-near)` |
| `.flow-tag` | `font-weight: 700` |
| `.cost-bar` | positioned, flex row, track with a `--muted` border |
| `.cost-first` | background `--c-cost` |
| `.cost-loop` | 135deg `repeating-linear-gradient` of `--c-cost` stripes |
| `.cost-bar.is-near .cost-first`, `.cost-bar.is-near .cost-loop` | the same in `--c-cost-near` |
| `.cost-tick` | absolute, 2px wide, `--fg`, taller than the bar |

No cost selector uses `--c-fail` or `--c-ok`.

### Legend (`static/index.html`)

`#legend` gains four entries after the existing ones, in the existing markup:

| Swatch class | Swatch | Glyph | Text |
|---|---|---|---|
| `swatch-cost` | `--c-cost` fill | `▬` | cost: highest run's share of its cap |
| `swatch-cost-near` | `--c-cost-near` fill | `▲` | 80% of cap or more |
| `swatch-loopcost` | `--c-cost` hatch | `▨` | cost of fix loops |
| `swatch-typical` | a 2px `--fg` vertical line | `│` | typical campaign cost |

## Alternatives considered

- **Node cost over the campaign cap** - answers which step is expensive, which "most cost"
  already does, and hides a run that nearly hit its own budget.
- **Summed cost over summed caps per node** - one run at 98% among seven cheap ones reads as low.
- **A fixed $4.70 tick** - goes stale and is wrong for other projects.
- **`--c-repeat` or `--c-wait` as the warm colour** - gives one hue two meanings.
- **Change `costNode` everywhere** - the idea is about the drilldown.

## Acceptance criteria

- [x] Every overlay node has `budget_frac`, equal to the highest run share on it or null, and
      the overlay has `loop_cost_usd`, the cost of runs with `loop >= 1`.
- [x] `flow_medians.cost` is the median total cost of the project's other campaigns delivered in
      the last 30 days with their sample count, and null with fewer than 5 or no project; the
      per-node medians are unchanged.
- [x] A drilldown node with a `budget_frac` shows `NN% of cap` and a gauge of that width, clamped
      to the track; a node without one shows neither.
- [x] At 0.8 or more the node has `is-near-cap`, a `▲` and `near cap` in its `aria-label`; below
      0.8 it has none of them.
- [x] Exactly the leaf with the highest `cost_usd` is tagged `most cost`, and none when no node
      has a cost; a node can carry both tags.
- [x] The header shows cost, cap and percent, a fill split into first-pass and hatched loop
      parts, and a tick at the typical cost, with the words of the Design in each case (near,
      no cap, median above the cap, not enough data, medians or flow unavailable).
- [x] No cost selector uses `--c-fail` or `--c-ok`; `--c-cost-near` is used only by the near
      states and its legend swatch; `tools/dashboard_contrast.py` exits 0.
- [x] The legend lists the earlier entries followed by the four new ones.
- [x] No pill or edge label overlaps a node box or repetition stack in the looped test fixture.
- [x] Flow cards, the aggregate view and document, the home rows and lists and the CLI tables are
      unchanged, and no `style` attribute is added.

## Test plan

- **Automated tests (Python, existing modules, no new one):**
  - `tests/test_flow_node_metrics.py`: `budget_frac` as the maximum over several runs, a group,
    runs with no cost or no cap, an unreached node; `loop_cost_usd` with no loop, with loop runs
    and with an unplaced loop run.
  - `tests/test_flow_medians.py`: `flow_medians.cost` median and samples; this campaign,
    other projects, undelivered, older than 30 days and costless campaigns excluded; 4 samples
    give null and 5 a figure; `medians()` returns what it did.
  - `tests/test_dashboard_tokens.py`: the new token's values, the Style table, the four swatches,
    where `--c-cost-near` is used, and the legend entry list.
- **Automated tests (JS):** extend `tests/js/page_logic.test.js` (run by
  `tests/test_dashboard_page_logic.py`):
  - `costMarks`: a terminal node, a group, a tie, no costs, missing `nodes`.
  - drilldown graph: gauge widths and texts at 0.79, 0.8 and 1.04, a node without a share, the
    classes, `aria-label` words, both tags on one node, no overlap on the looped fixture, and no
    gauge or tag in cards and the aggregate view.
  - header bar: part widths and tick position, loop cost above the total, no cap, median above
    the cap, null median, medians error, flow error.
- `python3 tools/test_tiers.py --check` exits 0 (when `tools/test_tiers.py` exists).
- **Manual verification (browser):** on `nw serve --dashboard`, open the drilldown of a looped
  campaign and of one with no loops, at 1280 and 390 px, light and dark. Expected: each node's
  percent equals the highest `cost_usd / max_budget_usd` of its runs; the tag is on the node with
  the largest dollar line; the header's figures, hatch and tick match
  `GET /api/campaigns/<cid>`; nothing is red or green in the cost marks; no clipped text, no
  horizontal page overflow and no console errors. Note the results in this spec.
- **Regression guard:** `python3 tools/affected_tests.py --run uv run pytest -q`;
  `python3 tools/dashboard_contrast.py` exits 0. Existing expectations may change only where they
  list exact overlay or `flow_medians` keys, token or legend lists, drilldown node texts,
  `aria-label`s, element lists and coordinates that follow the taller boxes, and the drilldown
  header's former cost line and `progress` element.

### Test record (2026-12-22)

- `python3 tools/affected_tests.py --run uv run pytest -q`: 2706 passed, 3 skipped, 1 failed
  (`tests/test_flow.py::test_looping_campaign`, an exact overlay node row without
  `budget_frac`). The expectation was updated; `tests/test_flow.py`, `test_flow_medians.py`,
  `test_flow_node_metrics.py`, `test_dashboard_tokens.py` and `test_dashboard_page_logic.py`
  (which runs the JS tests, none skipped) then passed: 116 tests. The full suite is left to
  gating.
- `python3 tools/test_tiers.py --check` and `python3 tools/dashboard_contrast.py` exit 0.
- Manual, in headless Chromium (Playwright) against the dashboard server over a temporary copy
  of recent nightwright campaigns, at 1280 and 390 px, light and dark:
  `IDEA-1529-20261222-27f8` (looped) and `IDEA-1548-20261222-fba2` (no loops). Node percents
  equal the highest `cost_usd / max_budget_usd` of the runs' `run.json`; the tag is on the
  costliest node; the header's figures, hatch and tick match `GET /api/campaigns/<cid>`
  ($4.28 of $15.00, fix loops $2.99, typical $3.59 of 20; $3.71 of $15.00, typical $3.75).
  No red or green in the cost marks, no text outside its box, no horizontal page overflow, no
  console errors. Neither came near a cap, so the copy of the second was edited (cap $4, an
  implementer budget giving 93%): node and header turned `--c-cost-near` with `▲`.

### As shipped (2026-12-22)

As designed, with these details:

- With no cap, the header's words line (fix loops, typical campaign) still shows; only the bar
  and the percent are left out.
- The bar's widths and tick position are rounded to four decimals of a percent.
- `tests/test_flow_medians.py`'s failing-reader stub now fails in `references`, which
  `campaign_medians` calls.

## Rollout / migration

No data migration: every figure comes from records that already exist. A run without a recorded
cost or cap has no share. A running dashboard needs a restart, and an open page a reload.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual checks performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
