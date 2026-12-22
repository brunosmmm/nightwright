---
id: SPEC-0610
title: "Flow V2: run cards on the dashboard"
status: done
owner: user
created: 2026-12-21
updated: 2026-12-21
milestone: "M9: agentic workflow"
kind: feature
tags: [agentic, dashboard, visualization]
parent: SPEC-0608
source_idea: IDEA-1525
depends_on: [SPEC-0401, SPEC-0413, SPEC-0609]
---

## Context

[SPEC-0609](./0609-flow-v1-flow-definition-and-campaign-overlay.md) shipped the flow as data:
`agentic/flow.py` holds the `nw.flow.v1` definition and the pure `compact_overlay` builder of
`nw.flow.overlay.v1` (current node, badge, edge counts, loops, caption). Nothing draws it yet.

The web dashboard shows campaigns as lists. `dashboard/snapshot.py` builds `nw.dashboard.v1`
from `queue.dashboard_payload`, the server pushes it over SSE, and `static/app.js` renders the
"Needs you" inbox and an "Active" list of text rows. To know where each campaign is in the loop,
the human has to read and interpret state names.

This is the second child of
[SPEC-0608](./0608-flow-visualization-in-the-web-dashboard.md) and serves its
goal G1 (monitoring from the first screen).

## Goals / Non-goals

**Goals**
- One card per needs-you, active, conductor-parked, waiting and recently delivered campaign, each
  holding a small flow graph with the campaign's position on it.
- See on the card the loop count against its limit, and who must act on a parked campaign.
- Live over the existing SSE stream, readable on a phone, not dependent on color.

**Non-goals**
- Edge counts, time, cost or the full-level graph (V3), the roadmap (V4), artifacts (V5) and the
  aggregate (V6).
- Removing or changing the existing "Needs you", "Counts", "Active", "Health" and "Recent events"
  sections, or the drilldown.
- Cards for queued (backlog) campaigns, and filtering or client-side sorting of cards.
- Any write action, new endpoint, new runtime dependency, build step or CSP change.
- Any change to `queue.py` or to `nw.queue.dashboard.v1` (`nw queue watch`).

## Decision

The dashboard snapshot attaches the SPEC-0609 compact overlay to each campaign row and carries
the compact flow definition once. A new static file, `/flow.js`, draws them as hand-written SVG,
and `app.js` shows a card grid as the first section of the page: needs-you first, then active,
conductor-parked, waiting, and delivered dimmed. A card opens the existing drilldown.

## Design

### Snapshot (`nw.dashboard.v1`, additive)

The schema name does not change; only keys are added.

- **`flow_definition`** (new top-level key, added to `TOP_KEYS`): the result of a new pure
  function `flow.compact_definition()`: `{schema: "nw.flow.v1", id, nodes, edges,
  layout: {compact}}`, holding only the compact nodes and the edges whose both ends are in
  `layout.compact`. It returns a fresh copy. The page takes every node, label, edge and
  coordinate from it; `flow.js` names no node id.
- **`row["flow"]`** on every row of `needs_you`, `active`, `conductor_handling`, `waiting` and
  `delivered`: `flow.compact_overlay(state, ledger, loop_max=..., waiting=row.get("waiting_for"))`.
  `backlog` rows get none.

The decoration lives in a new module, `dashboard/flowcards.py`, called by `snapshot.build` on the
payload's rows. `queue.py` does not import it or `flow` (SPEC-0400 invariant 2, SPEC-0609). It
builds new row dicts and does not mutate the payload it was given.

- **Loop limit:** `resolve_profile(cfg, state["profile"], project_root=state["repo"]["root"])
  .get("loop_max")`, the same call `queue_payload` uses for the row's `loops` string, resolved
  once per `(profile, root)` per build. `ValueError`/`OSError` gives null.
- **Read cache:** `flowcards` keeps the parsed `(state, ledger)` of each campaign, keyed on the
  campaign directory and the `(size, mtime_ns)` of `state.json` and `ledger.jsonl`. The stat is
  taken before the read, so a write during the read is picked up by the next build. Unchanged
  files are not read again by the overlay. Entries for campaigns absent from the latest build are
  dropped, so the cache is bounded by the cards shown. `dashboard_payload`'s own reads are not
  changed here.
- **Failure:** an exception for one row sets `row["flow"] = {"error": "<Type>: <message>"}`; the
  other rows and the section are unaffected. A section that is itself `{"error": ...}` passes
  through unchanged.
- `rev` needs no new exclusion: the overlay and the definition hold no clock-derived value.

`nw dashboard snapshot --json` prints the same document, which gives CLI parity
(SPEC-0400 invariant 5).

### Renderer (`static/flow.js`)

A new static file, added to `assets.ROUTES` (`application/javascript`) and loaded by
`index.html` with a deferred script tag before `app.js`. It exposes
`renderFlow(doc, definition, overlay, stateName)` (`window.nwFlow` in the browser,
`module.exports` under node), which returns one `<svg>` element and reads nothing else. `app.js`
takes it from `env.flow`, defaulting to the browser global or the `require`d file.

- `flow.js` holds one URL literal, the SVG namespace `http://www.w3.org/2000/svg`, which
  `createElementNS` requires and which is never fetched. `test_no_external_urls_in_any_file`
  removes exactly that string from `flow.js` before its checks; every other `http://`,
  `https://` or protocol-relative reference stays forbidden, in that file and all others.
- Elements are made with `createElementNS`, text goes in through `textContent`, styling is by
  class in `app.css`. No `style` attribute, `<style>` element or `innerHTML`.
- Positions come from `layout.compact` `[col, row]`, scaled by constants; the SVG has a
  `viewBox` and `width="100%"`, so it fits a 360 px screen without horizontal scroll.
- **Labels:** node labels render at 10 CSS px or more in a card 320 px wide and do not overlap or
  clip. The `viewBox` is at most 270 units wide, so the scale factor at that card width (and in
  the full-width card of a 360 px screen) is at least 1, and labels are at least 10 units. Labels
  of even and odd columns sit on two baselines under the node row, and the outer column centres
  leave room for the first and last label. Edges are drawn before nodes and labels, and each
  label has a halo in the card's background colour, so an edge passing behind it does not strike
  it through.
- Edges: a forward edge between adjacent columns is a straight line, a longer forward edge arcs
  above, a `kind: loop` edge arcs below the lower label baseline. An edge with a count in `overlay.edges` has class
  `is-taken` (solid); one without has `is-untaken` (faint, dashed). No numbers on edges.
- The marked node is `overlay.current`, else `overlay.badge.node`. Each mark differs by shape as
  well as color:

| Case | Node class | Shape on the node | Badge text under the graph |
|---|---|---|---|
| `current` set | `is-current` | double outline, bold label | none |
| `badge.kind: parked`, `owner: human` | `is-parked` `owner-human` | dashed outline, `!` marker | `parked: needs you` |
| `badge.kind: parked`, `owner: conductor` | `is-parked` `owner-conductor` | dashed outline, `C` marker | `parked: conductor` |
| `badge.kind: waiting` | `is-waiting` | dotted outline, `…` marker | `waiting` |
| `badge.kind: abandoned` | whole graph `is-dim` | `×` marker | `abandoned` |

  A parked badge is followed by `badge.reason` when there is one. A null `badge.node` marks no
  node and still shows the badge text. With neither `current` nor a badge (`QUEUED`, `OPENING`)
  the graph is unlit and the card says `not started`. An unknown state gives an unlit graph and
  the state's name, never an error.
- The SVG has `role="img"` and an `aria-label` equal to the card's caption.
- Any motion on the current node is inside
  `@media (prefers-reduced-motion: no-preference)`.

### Card grid (`app.js`, `index.html`, `app.css`)

A new first section of `<main>`: `<section class="card"><h2>Flows</h2><div id="flow"></div>`.
The grid is CSS `repeat(auto-fill, minmax(min(20rem, 100%), 1fr))`, one column on a phone; a
card's side padding is at most 0.5rem.

- **Order:** `needs_you`, `active`, `conductor_handling`, `waiting`, `delivered`, each in the
  payload's own order. A campaign in more than one list gets one card, from the first of these
  that holds it (so a campaign with a pending park request shows as active).
- **Card:** a `<button type="button">` covering the whole card, whose click handler sets
  `location.hash` to `#/c/` + `encodeURIComponent(campaign)` and routes, as `link()` does; no
  `href` is written (SPEC-0413). Its contents are phrasing elements (`span`, `svg`) laid out as
  blocks by CSS: the title (row label and spec id, as in the Active list), the graph, the badge
  text, the loop text and the caption. Activating it opens the existing drilldown. A row without
  a campaign id is a plain `div`.
- **Loop text:** `loop N/M`; `loop N/M (at limit)` when `N >= M`; `loop N (limit not recorded)`
  when `loop_max` is null.
- **Caption:** the row's `why`, else `flow.caption`.
- **Delivered:** class `is-delivered` (muted) and the word `delivered`, `handed off` or
  `abandoned` from the row's state.
- A row whose `flow` is `{"error": ...}`, or a missing `flow_definition`, gives a card with title,
  state name, caption and "flow not available". A failed section adds one muted line naming it.
  With no cards and no failed section: "No campaigns to show."
- The grid is redrawn only when its input (definition, rows' shown fields and overlays) changes,
  so keyboard focus survives ticks. Updates arrive through the existing `render()`, so SSE and the
  polling fallback both drive it.

The grid sits above "Needs you" so that the first screen shows where everything is. The answer
controls move down the page; the order is tuned from use.

## Alternatives considered

- **A separate `/api/flow` endpoint** — a second payload, watermark and stream for data that
  changes exactly when the snapshot does.
- **Node layout hard-coded in `flow.js`** — a second copy of the definition that would drift
  (SPEC-0608 G6).
- **Attaching the overlay inside `dashboard_payload`** — makes the queue side import `flow`.
- **Replacing the Active list now** — the epic keeps the lists until the cards have been used.
- **Leaving out conductor-parked campaigns** — a parked campaign would vanish from the grid and
  the conductor badge would never appear.

## Acceptance criteria

- [x] The snapshot has `flow_definition` with exactly the compact nodes, edges and layout of
      `flow.definition()`.
- [x] Each `needs_you`, `active`, `conductor_handling`, `waiting` and `delivered` row has `flow`
      equal to `flow.compact_overlay` on that campaign's state and ledger with the profile's
      `loop_max` and the row's `waiting_for`; `backlog` rows have none.
- [x] A second build over unchanged campaign files reads no campaign state or ledger through the
      overlay cache; appending to one ledger re-reads that campaign only; a campaign that leaves
      the rows leaves the cache.
- [x] An overlay that raises for one campaign yields `{"error": ...}` on that row only.
- [x] `rev` is equal for two builds that differ only in `now`.
- [x] `nw dashboard snapshot --json` includes `flow_definition` and the rows' `flow`.
- [x] The page shows one card per campaign across the five lists, in the order needs-you, active,
      conductor, waiting, delivered, with delivered cards marked `is-delivered`.
- [x] Each card lights the node given by `current`, or marks `badge.node`, with the class, marker
      and badge text of the table above, including the human and conductor park cases.
- [x] A card shows the title, the loop text in its three forms and the caption, and its SVG's
      `aria-label` equals the caption.
- [x] Activating a card (a `button`) sets the location hash to `#/c/` +
      `encodeURIComponent(campaign)`; no `href` is set from data.
- [x] Node labels render at 10 CSS px or more in a 320 px card and at 360 px screen width, none
      overlapping or clipped.
- [x] A new snapshot from the stream updates the cards without a reload.
- [x] An unknown state, a row overlay error and a missing definition render without a script
      error.
- [x] `/flow.js` is served with the dashboard's CSP (unchanged) and authentication as `/app.js`
      is, ships in the wheel, and holds no `innerHTML`, no `style` attribute and no node id.
- [x] No queue-side module imports `flowcards`; building the snapshot writes nothing.
- [x] No new runtime dependency, build step or external request.

## Test plan

- **Automated tests:**
  - New `tests/test_dashboard_flow_cards.py`, with the single module marker
    `pytestmark = pytest.mark.fast`: `compact_definition` against `definition()`; overlays on real
    `SN.build` output (equality with `compact_overlay`, `flow.caption == row["why"]` for active
    and parked rows, no `flow` on backlog); cache reads counted by wrapping the store readers
    (unchanged, appended, removed); one-row failure; stable `rev`; CLI `--json`; no campaign file
    created or modified by a build. `python3 tools/test_tiers.py --check` exits 0.
  - `tests/fixtures/dashboard_data.py` gains `seed_flow(tmp_path)`, which calls `seed` and adds a
    looping campaign, a conductor-parked one and a waiting one, so existing fixtures' counts do
    not move. `seed` already has human-parked and merged campaigns.
  - `tests/js/page_logic.test.js`, with `createElementNS` added to `tests/js/fakedom.js`, run on
    real `seed_flow` snapshot output: card count and order, lit and badge classes, markers, badge,
    loop and caption text, `aria-label`, `viewBox` width, the two label baselines, hash on
    activation, redraw on a second snapshot, and the
    unknown-state, error-row, failed-section and no-definition cases.
    `tests/test_dashboard_page_logic.py` names `flow.js` as a page source, so that
    `tools/affected_tests.py` selects the node tests when it changes (asserted there).
  - `tests/test_dashboard_assets.py`, `test_dashboard_packaging.py`, `test_dashboard_page.py` and
    `test_dashboard_snapshot.py` are extended for the new route, file and keys (their one marker
    stays). In `test_dashboard_assets.py`, `flow.js` gets the forbidden-token checks of `app.js`,
    and the external-URL test allows only the SVG namespace string, in `flow.js` only. The existing read-only and import-graph tests cover `flowcards`.
- **Performance:** on the real data dir, time `SN.build` (median of 5, one process, so the cache
  is warm from the second) before and after the change, and the first cold build. Record the
  numbers and the snapshot size in bytes here.
- **Manual verification:** serve against the real data dir; in a desktop browser and at 360 px on
  the phone, in light and dark: compare five live or recent campaigns' cards with
  `nw campaign show`; at 360 px every node label is readable and none overlaps (also in the
  narrowest desktop card); open one card and return; watch one card change without reload; turn on
  reduced motion; check the browser console shows no CSP violation. Record the results here.
- **Regression guard:** the existing dashboard tests pass; the existing page sections and the
  drilldown are unchanged; `nw queue watch` output is untouched (`queue.py` is not edited).

### Test record (2026-12-21)

- **Automated:** `python3 tools/affected_tests.py --run uv run pytest -q -n 8`: 2806 passed, 3
  skipped (includes the node page tests and the new `tests/test_dashboard_flow_cards.py`).
  `python3 tools/test_tiers.py --check` exits 0. No separate full-suite run: left to gating.
- **Performance** (real data dir, one process, ms; "before" is the same tree with the
  decoration and the definition stubbed out): `SN.build` first 1121 → 1166, median of 5
  683 → 712 (between-run noise: the decoration alone is 9 ms cold and 1 ms warm). Snapshot
  41401 → 44906 bytes.
- **Manual, in headless Firefox:** not `nw dashboard serve` but a throwaway loopback server
  serving the shipped assets with the shipped CSP (plus `report-uri`) and a snapshot built
  from the real data dir, and the same with `seed_flow` output for the states the real data
  did not have. Widths 360, 700 and 1280, light and dark, reduced motion on (the feature adds
  no motion).
  - At 360 px: card 298 px, labels 10.6 px or more, no two label boxes overlap or leave the
    graph, no horizontal scroll. The same checks passed at 700 and 1280.
  - Real data had four cards, not five (IDEA-1525 implementing, IDEA-1160 parked conductor in
    review at loop 3/3, IDEA-1524 and a FIX campaign merged); state and loop count of each
    agree with `nw campaign show`.
  - Clicking a card set `#/c/<campaign>` and opened the drilldown; "all campaigns" returned.
    A changed snapshot at the next poll moved the lit node without a reload. No CSP violation
    was reported.
  - **Not done:** the check on a physical phone and the reading of a desktop browser console;
    the 360 px headless window and `report-uri` stood in for them.

### Test record (2026-12-21, after review loop 1)

Tests only, for gaps the review named: the label font size and graph width in `app.css`; a
`state.json`-only write and a write during a read both re-read that campaign; `loop_max` from
two repo roots' project profiles; the encoded card hash; a `flow_definition` error on the page.
Each of the first four was also seen to fail with the product code deliberately broken (then
restored).
`python3 tools/affected_tests.py --run uv run pytest -q -n 8` passed and
`python3 tools/test_tiers.py --check` exits 0.

### As shipped

- The signature is `renderFlow(doc, definition, overlay, caption)`, not `stateName`: the
  `aria-label` is the card's caption. `app.js` builds the badge text, `not started` and an
  unknown state's name as HTML under the graph.
- The cache reads through `flowcards._read(cfg, campaign_id)`, which the tests wrap to count
  reads (the store readers are also called by `dashboard_payload`).
- The inbox's park rows are built from the payload's rows and carry no `flow`.
- The two label baselines are 19 units apart: at 13 and 16 the label boxes overlapped in
  Firefox. The `viewBox` is 264 units wide.
- A delivered card whose badge already reads `abandoned` does not repeat the word.

## Rollout / migration

No flags, migrations or stored data: overlays are derived on read. The cards are added above the
existing sections. A running dashboard service serves them after a restart.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated and `python3 tools/spec_lint.py` exits 0.

## Open questions

None.
