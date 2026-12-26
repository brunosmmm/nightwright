---
id: SPEC-0622
title: "Dashboard drilldown: queue-wait segment, phase time-share bar, node time tint and slow flag"
status: done
owner: user
kind: feature
created: 2026-12-22
updated: 2026-12-22
source_idea: IDEA-1547
tags: [dashboard, flow]
depends_on: [SPEC-0614, SPEC-0619, SPEC-0620, SPEC-0621]
parent: none
---

## Context

The campaign drilldown draws the full flow graph
([SPEC-0611](./0611-flow-v3-campaign-flow-graph-in-the-drilldown.md)) and tags the node with the
largest `time_s` as `most time`. Queue wait belongs to no visible step, so the tag misleads. On
`IDEA-1535-20261222-272a` (wall 12972 s), `Implement` is crowned with about 12 minutes, while the
campaign sat in `QUEUED` for about 3 h 11 m.

[SPEC-0619](./0619-dashboard-flow-overlay-api-per-node-wait-work.md) added `work_s`, `wait_s` and
`time` to the overlay, and left role medians to a follow-up.
[SPEC-0620](./0620-dashboard-colour-tokens-one-meaning-per-hue-time.md) added the unused tokens
`--c-time-1`..`4` (time) and `--c-queue` (queue wait). No median data exists yet, so this spec
also adds the duration medians that its slow flag needs.

`time.wait_s` mixes queue wait with parked and other idle time. A segment labelled queue wait
needs its own figure.

## Goals / Non-goals

**Goals**
- A time-share bar in the drilldown header: queue wait, other wait and each phase's work.
- A blue tint on each node by its share of the campaign's work time.
- A clock flag on a node that runs slowly compared with the project's median.

**Non-goals**
- Cards, the in-flight rows, the aggregate view and the `nw campaign flow` table. Their
  `most time` tag and `time_s` stay as they are.
- Cost gauges and cost medians (IDEA-1549), repetition encoding (IDEA-1548), gate counts and
  findings (IDEA-1550).
- New ledger events, or any change to what the queue records or does.

## Decision

- The overlay gains one additive key, `time.queue_s`: the idle seconds spent in `QUEUED`.
- The drilldown header shows a bar with a hatched grey **Queue wait** segment, a solid grey
  **Other wait** segment and one blue segment per phase, each listed with its duration and share
  of wall time.
- In the drilldown graph, nodes are tinted by share of work time, and `most time` becomes
  `most work`, on the node with the most work seconds.
- The drilldown document gains a `flow_medians` section. A node is flagged slow when its own
  median duration is at least 1.5 times the project's and at least 60 s longer.

## Design

### Queue seconds (`agentic/flow.py`)

`_timing` sums the uncovered (idle) time of the visits whose state is `QUEUED`.
`time.queue_s` is that sum rounded and capped at `time.wait_s`. The overlay schema id stays.
`PARKED` and `WAITING` time is not queue wait.

### Medians

**Finished duration.** A sample is either an agent run with a numeric `duration_s` and a status
other than `running` (timed-out runs included), on its persona's leaf, or a `gate` event with a
numeric `duration_s`, on `gate_run`. A pure function
`node_durations(ledger, runs, leaf_of_persona) -> {leaf: [seconds]}` in `flow.py` collects them.

**Project median.** `flowread._summary` adds `durations` to each campaign summary (the aggregate
document does not change). `AggregateReader.medians(project, *, exclude, now)` takes the
campaigns of `project`, other than `exclude`, whose outcome is `merged` or `handed_off` and that
closed in the last 30 days (`history.filter_index`). Each campaign gives one sample per leaf, the
median of its durations there, so a looping campaign counts once. It returns
`{leaf: {"median_s", "samples"}}`. It uses the reader's existing lock and memo, summarizes only
the selected campaigns, skips an unreadable campaign and writes nothing.

**Comparison.** A pure function in `flow.py` returns, per leaf with both an own and a project
figure, `{"own_s", "median_s", "samples", "slow"}`. `own_s` is the median of this campaign's
durations. `slow` is true only when `samples >= 5`, `own_s >= 1.5 * median_s` and
`own_s - median_s >= 60`.

**Wiring.** `dashboard/campaign.build(cfg, cid, reader=None)` adds
`flow_medians: {"project", "window_days": 30, "nodes"}` when a reader is given, and no such key
otherwise. A campaign with no project has empty `nodes`. A failure gives `{"error": …}` for that
section alone. The server's campaign route passes `aggregate.beside(cfg, cache)`, so both
listeners share the memo.

### Time bar (`static/index.html`, `app.js`)

A new `<div id="drill-time">` follows `#drill-state` in the drilldown header card. It is cleared
on a route change and refilled on each load.

A pure function `timeShares(flow)`, exported with the other helpers, returns
`{ segments, tint, share, top }`.

Segments, in this order, each only when its seconds are above 0:

| Segment | Seconds | Style |
|---|---|---|
| Queue wait | `time.queue_s` | `--c-queue`, hatched |
| Other wait | `time.wait_s - time.queue_s` | `--c-queue`, solid |
| Spec, Implement, Gates, Review, Close | `work_s` of `spec`, `implement`, `gates`, `review`, `close` | `--c-time-4` |
| Other work | `time.off_node_work_s` | `--c-time-2` |
| Gate running | `time.pending_s` | `--c-time-2`, hatched |

- A segment's share is its seconds over `time.wall_s`, rounded to a whole percent; a non-zero
  share under 1% reads `<1%`. Phase work can overlap (SPEC-0619), so shares can add to slightly
  more than 100%.
- The bar is one `aria-hidden` flex row. Widths are proportional to seconds (`style.flexGrow`,
  set through the CSSOM because the CSP allows no style attribute), with a 2 px minimum and a
  2 px gap. A segment of 12% or more carries its name inside, in `--fg` on a solid `--card`
  label box (never directly on the grey or the hatching); a name that does not fit its segment is
  clipped with an ellipsis (`overflow: hidden; text-overflow: ellipsis; white-space: nowrap`),
  and the list below always gives it in full. The name never sets the segment's width
  (`flex-basis: 0`, `min-width: 2px`).
- Below it, a list gives every segment as swatch, name, duration and share, so nothing depends
  on colour.
- With `time.work_s` 0, only the wait and pending segments appear, with the line
  `No work time recorded.` With `time` absent or `wall_s` 0, the div says `No time recorded.`
  and draws no bar. No division by zero and no `NaN`.

### Node tint and tags (`static/flow.js`, `app.css`)

`share[leaf]` is `work_s / time.work_s`, at most 1, for leaves with `work_s > 0`. `tint[leaf]` is
1 for a share under 10%, 2 under 25%, 3 under 50%, else 4. `top` is the leaf with the largest
`work_s`, the first in definition order on a tie. When `time.work_s` is 0, `tint` and `share` are
empty and `top` is null.

`renderDrillFlow` passes `opts.time = {tint, share, top, slow}` to `renderFlow`. With
`opts.time`:

- a tinted leaf gets class `is-t1`..`is-t4`, which sets the `.flow-box` fill and the label halo
  to `--c-time-N`; group frames are not tinted;
- the leaf has a figure line `N% of work` (`<1% of work` below 1%);
- a slow leaf has class `is-slow`, a `⏱` glyph in `--fg` at the top left (the park marker keeps
  the top right) and a line `⏱ median <duration>`; its `aria-label` says
  `slow: typical run <own>, project median <median>`;
- `is-dominant` and the tag follow `top`, and the tag reads `most work`;
- box height counts the added lines.

Without `opts.time` (cards, aggregate view) the output is unchanged. `flow_medians` is part of
the redraw signature, so focus and scroll behave as before. If `flow_medians` is an error, no
flag is drawn and a muted line says `medians not available`.

### Legend

`#legend` gains four entries after the two existing ones. Each new entry uses the existing markup
(swatch span, glyph span, text span); the glyphs are `▨` for queue wait, `‖` for other wait, `◧`
for share of work and `⏱`.

| Swatch class | Swatch | Glyph | Text |
|---|---|---|---|
| `swatch-queue` | `--c-queue` hatching | `▨` | queue wait |
| `swatch-idle` | solid `--c-queue` | `‖` | other wait |
| `swatch-work` | solid `--c-time-4` | `◧` | share of work time |
| `swatch-slow` | `1px solid var(--fg)` border | `⏱` | slower than the project median |

### As shipped

Built to the Design, with these points settled from the spec review (`806c1d41cee1`):

- **A `gate_run` sample is one `GATING` visit**, not one `gate` event: the sum of the positive
  `duration_s` of its gates. A single event would mix a fast check with the test suite, and a
  zero-duration event adds nothing. A visit that has not ended yet gives no sample.
- The box lines are the label, the figure lines, `N% of work`, `⏱ median <duration>`, then
  `most work`. The `aria-label` carries the share line too, before the slow words.
- **Rollout, corrected:** the first drilldown after a restart reads the state and ledger of every
  campaign once to find the project's, then summarizes the recent ones, under the lock shared
  with the aggregate view; later loads use the memo.
- `timeShares` takes only the overlay, so the leaf order for the `top` tie is a list in
  `app.js`; a test pins it to the flow definition.

## Alternatives considered

- **Treat all of `wait_s` as queue wait** - calls time parked on a human "queue".
- **Count work and wait per phase** - the queue wait lands in Spec, which is the same
  misattribution under another name.
- **Leave the slow flag to a later spec** - the idea asks for it, and durations alone are a small
  server addition.
- **One median sample per run** - campaigns with many loops would set the typical value.
- **Change `dominant` in the overlay** - would also change the CLI and the cards.

## Acceptance criteria

- [x] `time.queue_s` is the idle time in `QUEUED` only, is at most `time.wait_s`, and is in both
      `nw campaign flow --json` and the drilldown's `flow`; parked and waiting time are not in it.
- [x] The drilldown header shows the segments of the table in order, with duration and share of
      wall time; queue wait is grey and hatched, other wait grey and solid.
- [x] With zero work time there are no phase segments, tints, share lines or `most work` tag, and
      the text says so; with zero or missing wall time no bar is drawn and no `NaN` appears.
- [x] Each leaf with work is tinted by the stated thresholds and says its percentage of work;
      `most work` is on the leaf with the most work seconds, and `most time` is not shown in the
      drilldown.
- [x] `flow_medians` samples only other `merged` or `handed_off` campaigns of the same project
      closed in the last 30 days, one sample per campaign and leaf, from finished durations.
- [x] A node is flagged only with 5 or more samples, at least 1.5 times and at least 60 s over
      the median; the flag is a glyph, a text line and words in the `aria-label`.
- [x] A failing or absent `flow_medians` leaves the rest of the drilldown working.
- [x] The server's campaign route returns `flow_medians`, and building it writes nothing.
- [x] Cards, the aggregate view and document, the CLI table and `dominant` are unchanged.
- [x] The legend has the two existing entries followed by the four new ones, each with the stated
      swatch, glyph and text, and `tools/dashboard_contrast.py` exits 0.
- [x] A segment of 12% or more shows its name in `--fg` on a solid `--card` box, clipped with an
      ellipsis when it does not fit; the list gives every name in full.

## Test plan

- **Automated tests (Python):**
  - extend `tests/test_flow_node_metrics.py`: `queue_s` for a queued campaign, a parked one
    (park time excluded), a live `QUEUED` one and one never queued (0).
  - new `tests/test_flow_medians.py`, with the module-level marker
    `pytestmark = pytest.mark.fast`: `node_durations` (running run excluded, timed-out and gate
    included); the thresholds at and just below 5 samples, 1.5 times and 60 s; sample selection
    (other project, abandoned, live, older than 30 days and the campaign itself excluded; one
    sample per campaign); no project; `build` with and without a reader; a failing reader; the
    server route returns the section; no file in the data dir changes.
- **Automated tests (JS):** extend `tests/js/page_logic.test.js` (run by
  `tests/test_dashboard_page_logic.py`): `timeShares` share maths, including zero work time, zero
  wall time, `time` absent, `<1%`, each tint threshold and the `top` tie; the header bar and
  list; tint classes, lines, `most work`, the slow flag and its `aria-label`; no change without
  `opts.time`.
- `python3 tools/test_tiers.py --check` exits 0 (when `tools/test_tiers.py` exists).
- **Regression guard:** `python3 tools/affected_tests.py --run uv run pytest -q`, including
  `tests/test_dashboard_tokens.py`, `tests/test_dashboard_assets.py`,
  `tests/test_dashboard_flow_drill.py` and `tests/test_dashboard_flow_aggregate.py`;
  `python3 tools/dashboard_contrast.py` exits 0. Only these expectations may be changed: those
  that list exact keys, drilldown `most time` text, and the legend entry list in
  `test_legend_is_outside_the_views_with_its_two_entries` (renamed, now listing the two existing
  entries followed by the four new ones).
- **Manual verification:** in a browser on `nw serve --dashboard`, open
  `#/c/IDEA-1535-20261222-272a`, at 1280 and 390 px, light and dark. Expected: a hatched queue
  wait of about 3h 11m and about 89% leading the bar; `Implement` near 6% of wall time, tinted at
  level 4 and tagged `most work`; no `most time`; labels readable on every tint; no horizontal
  page overflow. Compare any clock flag with `flow_medians` from
  `GET /api/campaigns/<cid>`. Note the results in this spec.

### Test record (2026-12-22)

- `python3 tools/affected_tests.py --run uv run pytest -q -n 4`: 2739 passed, 3 skipped. It
  includes `tests/test_flow_medians.py` (new), `tests/test_flow_node_metrics.py` and the JS
  tests through `tests/test_dashboard_page_logic.py`. The full suite was left to gating.
- `python3 tools/test_tiers.py --check` and `python3 tools/dashboard_contrast.py` exit 0.
- Changed expectations: the `time` keys (`queue_s`), the legend test (renamed
  `test_legend_is_outside_the_views_with_its_entries`), the drilldown's `most time` text, its
  figure lines and one `aria-label` (they gain the share line), the tagged node in that fixture
  (the most work, not the longest) and `aria-hidden` in the JS list of written attributes.
- Manual, headless Chromium against this worktree's dashboard server (`make_server` on loopback,
  the real data dir), `#/c/IDEA-1535-20261222-272a` at 1280 and 390 px, light and dark:
  hatched queue wait 3h 11m, 89%, leading the bar; `Implement` 12m, 6% of wall, level 4 tint,
  `most work`; no `most time`; labels readable on the tints; no horizontal page overflow; no
  console errors. No clock flag, which agrees with `flow_medians` (every node `slow: false`,
  e.g. `implement` 720 s against a median of 613 s over 18 samples). The slow flag is covered by
  the JS tests only. The first campaign request took 1.8 s, later ones 0.07 s.

### Test record (2026-12-22, after review loop 1)

Added what the review asked for: CSS assertions in `tests/test_dashboard_tokens.py` for the
in-bar name box and its ellipsis, the segment sizing and backgrounds and the eight node-tint
declarations; a JS case for a segment at 12% of wall time (named) and just under it (not named);
the aggregate document is now searched at every depth for `durations`. No product code changed.
`tests/test_dashboard_tokens.py`, `tests/test_dashboard_page_logic.py` and
`tests/test_flow_medians.py`: 45 passed; `python3 tools/test_tiers.py --check` exits 0.

## Rollout / migration

No data migration: every figure comes from existing records. A running dashboard needs a restart,
and an open page a reload. The first drilldown after a restart reads the project's recent
campaigns once; later loads use the memo.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual checks performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
