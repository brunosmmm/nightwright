---
id: SPEC-0625
title: "Dashboard drilldown: gate pass/fail counts, timeout markers, and per-finding park rows with repeat badges"
status: done
owner: user
kind: feature
created: 2026-12-22
updated: 2026-12-22
source_idea: IDEA-1550
tags: [dashboard, flow]
depends_on: [SPEC-0619, SPEC-0620, SPEC-0624]
parent: none
---

## Context

The campaign drilldown draws the full flow graph
([SPEC-0611](./0611-flow-v3-campaign-flow-graph-in-the-drilldown.md)) with time, repetition and
cost marks ([SPEC-0622](./0622-dashboard-drilldown-queue-wait-segment-phase-time.md),
[SPEC-0623](./0623-dashboard-drilldown-repetition-encoding-on-nodes.md),
[SPEC-0624](./0624-dashboard-drilldown-cost-gauge-per-node-as-share.md)). Diagnosing a parked
campaign is still hard:

- `Gate run` does not say how many gate runs passed or failed.
- A timed-out gate or agent run leaves no mark in the graph.
- A node that never ran and a node whose figures are missing both look faded.
- The park text (`park.detail`) is one paragraph, sometimes about three screens long, and does
  not show which finding came back loop after loop.

The data is already recorded. `gate` ledger events carry `ok` and per-command `timed_out`; run
rows carry `status: "timeout"`; reviewers and the gate triager write one `finding` event per
finding; `followups.finding_key` fingerprints a finding (spec id, normalized title, files); a
reviewer's `run.end` event carries its `verdict.prior_status` (each prior finding `open` or
`fixed`); and `packet-loop-N.json` items mark `waived` findings.

## Goals / Non-goals

**Goals**
- `Gate run` shows its pass and fail counts.
- A node with a timeout has a dashed red outline and a clock line.
- "Never reached" (hollow, dashed) and "no data" (faint, solid) look different without colour.
- A parked campaign shows one row per finding, with a severity chip and the loops it was seen
  in; the full park text stays available, collapsed.
- A node with a finding seen in two or more loops carries an `R×N` badge.

**Non-goals**
- Flow cards, the home rows, the needs-you inbox, the aggregate view, the roadmap and the CLI.
- Any change to what the queue records, the park text it writes, or how it counts repeats
  (divergence detection is not changed).
- Parsing findings out of park prose, or fuzzy matching of reworded findings.
- `spec_review` findings (not `finding` events).
- New colour tokens.

## Decision

The server adds gate counts, timeout counts and grouped findings to the drilldown's `flow`
overlay; the drilldown page draws them.

Choices made here:

- **Rows come from the ledger**, not from splitting the park prose. The prose stays, collapsed
  under its first line.
- **Fingerprint** is `followups.finding_key`, the one the packet and follow-ups use. A finding a
  reviewer rewords is a second row.
- **Loop numbers are 1-based**: 1 is the first pass, plus one per fix transition
  (`history.is_fix_loop`) in the ledger. They do not reset when a retry re-arms the budget.
- **`R×N`**: N is the largest number of loops any one finding of that node was seen in. `×N`
  visits are already shown; this says the same complaint came back.
- **Clock glyph** is `◷`, because `⏱` already means "slower than the median" (SPEC-0622).
- **Timeouts are history**: the mark stays after a later run succeeds.
- **State marks win the outline**: current, parked, waiting and abandoned keep their box stroke;
  the node's `◷` line still reports the timeout.

## Design

### Server (`agentic/flow.py`, `agentic/flowread.py`)

`overlay()` keeps the schema id `nw.flow.overlay.v1` (keys are only added):

- `nodes.gate_run.gate_ok` / `gate_fail`: the numbers of `gate` events with `ok` true / false.
  An event that is not ok and has a result with `interrupted` is counted in neither.
- `nodes[id].timeouts`, on every node: the runs counted on the node whose `status` is
  `timeout` (a group counts its leaves' runs). `gate_run` and `gates` also count the `gate`
  events that have a required result that is not ok and `timed_out`.
- `finished`: true when the campaign's state is in `store.TERMINAL_STATES`.
- `findings`: the list returned by a new pure function
  `finding_groups(spec_id, ledger, leaf_of_persona, reports=())`.

`finding_groups`:

- Input events are `finding` events whose `severity` is not `info`. For the title
  `implementer blocker`, the first line of `detail` is used as the title, so that different
  blockers do not merge.
- Events are grouped by `finding_key(spec_id, title, files)`.
- Each group is `{key, title, severity, personas, node, files, detail, loops, status}`:
  - `title`, `files`, `detail` (cut to 1000 characters): from the latest event.
  - `severity`: the latest among the group's high severities (`blocker`, `critical`, `major`,
    `must_fix`), else the latest severity.
  - `node`: the leaf of the latest event's persona (persona `close` gives `close`), else null.
  - `loops`: the sorted distinct loops of its events, plus the loop of each `open` report.
  - `status`: `waived` if any report says so; else the status of the latest report, or
    `open` when an event is later than that report; null when there is no report.
- A report is `(key, persona, loop, status)`. A report for a key with no event is ignored.
  "Latest report" means the last in ledger order; a `waived` report has a null loop and adds no
  loop.
- Order: not resolved (`open` or null) before `fixed` and `waived`; then high severity first;
  then more loops first; then first appearance.

`finding_groups` takes `open` and `fixed` reports from the ledger itself: each `run.end` event
with `verdict_ok` true gives one report per `verdict.prior_status` entry (`id`, the event's
persona, the ledger loop of that event, `status`). `flowread.campaign_overlay` passes as
`reports` only the `waived` items of each readable `packet-loop-N.json`; their `status_loop` is
not used as a loop number. A missing or unreadable file is skipped. The aggregate document is
unchanged.

`counters.loops`, `status_loop` and packet file names are never a source of loop numbers: they
restart when a retry or auto-resume re-arms the budget.

### Node marks (`static/app.js`, `static/flow.js`)

A pure exported function `statusMarks(definition, flow)` returns `{nodes: {id: {cls, lines,
words}}}`. `renderDrillFlow` passes it as `opts.status`; without `opts.status` (cards,
aggregate) the output is unchanged. All its inputs are in the overlay, so they are already in
the redraw signature.

| Case | Class | Node lines | `aria-label` words |
|---|---|---|---|
| `gate_run` with `gate_ok + gate_fail > 0` | — | `✓ {ok} ✗ {fail}` | `{ok} gate runs passed, {fail} failed` |
| `timeouts > 0` | `is-timeout` | `◷ {n} timed out` | `{n} timed out` |
| largest `loops.length` of the node's findings ≥ 2 | `has-repeat-finding` | `R×{N}` | `a finding seen in {N} loops` |
| `visits` 0, `runs` 0, no timeout, no edge with a count in `flow.edges` starts or ends at the node, and (for `gate_run`) `gate_ok + gate_fail` 0; `flow.gaps` empty | `is-unreached` | `never reached` if `finished`, else `not reached yet` (replaces `none recorded`) | the same words |
| as above but `flow.gaps` not empty | `is-nodata` | `no data` (replaces `none recorded`) | `no data` |
| non-terminal node, visited or run, `time_s` and `cost_usd` both null | `is-nodata` | unchanged | unchanged |

A node with no visit and no run that does have a counted edge keeps `none recorded`.

- The added lines use the existing tag line style, so box height and layout follow them as they
  do for the SPEC-0624 lines. The `R×N` line also has the class `flow-rbadge`.
- With `opts.status`, `is-empty` is not set. `is-unreached` and `is-nodata` are not set on a
  selected node or a node with a state mark.

### Park block (`static/app.js`)

In `renderDrill`, the `park` row becomes:

- the reason and a headline: the whole `detail` when it has at most 200 characters; else its
  text before the first `": "` if that is within 200 characters; else its first 200 characters
  and `…`;
- when the detail was shortened, a `details` element "full park text" holding all of it;
- when `flow.findings` is a non-empty list, a list `.findings`, one row per group in the
  server's order: a severity chip (`sev sev-high` or `sev sev-low`, showing the severity word),
  the title, `seen in loop 1` or `seen in loops 1,2,3`, the status word when not null, the
  personas, and a `details` element with the finding's detail and files. Rows that are `fixed`
  or `waived` have the class `is-resolved`.

Open `details` elements stay open across live redraws: the page remembers them by finding key
(and one key for the full text) per campaign. All text is set as text, never as markup. When
`flow` is an error, the block shows the reason, headline and full text without rows. A campaign
that is not parked shows no park block, as today.

### Style (`static/app.css`, `static/index.html`)

| Selector | Style |
|---|---|
| `.flow-node.is-timeout:not(.is-current):not(.is-parked):not(.is-waiting):not(.is-abandoned):not(:focus-visible) .flow-box` | stroke `--c-fail`; `stroke-width: 2`; `stroke-dasharray: 8 4` |
| `.flow-node.is-unreached .flow-box` | fill `--bg`; stroke `--grey`; `stroke-dasharray: 3 4` |
| `.flow-node.is-nodata` | `opacity: 0.55`; solid outline |
| `.flow-rbadge` | `font-weight: 700` |
| `.sev` | 1px border, rounded, small text in `--fg` |
| `.sev-high` / `.sev-low` | border `--c-fail` / `--grey` |
| `.findings .is-resolved` | `opacity: 0.65` |

`#legend` gains four entries after the existing ones, in the existing markup: `◷` "timed out",
a hollow dashed swatch "never reached", a faint solid swatch "no data", and `R×N` "same finding
in N loops". The park rows wrap at 390 px without horizontal page overflow.

## Alternatives considered

- **Split the park text on the page** — the text is free prose from a model; a split would be
  wrong without saying so.
- **Have the queue record structured park findings** — changes the queue and leaves existing
  parked campaigns unreadable; the ledger already has the findings.
- **Use `findings-loop-N.json` (collator output) as the source** — it exists only when a
  collation ran and holds no gate findings.
- **`R×N` as a count of repeated findings** — does not say how stubborn the worst one is.

## Acceptance criteria

- [x] `gate_ok` and `gate_fail` match the ledger's `gate` events, and an interrupted non-ok
      event counts in neither; `Gate run` shows `✓ n ✗ m` only when their sum is above 0.
- [x] `timeouts` counts timed-out runs and, on `gate_run` and `gates`, timed-out gate events; a
      node with `timeouts > 0` has `is-timeout`, the `◷` line and the words.
- [x] A parked, current, waiting or abandoned node with a timeout keeps its state stroke, and a
      focused one keeps the focus outline.
- [x] An unreached node is `is-unreached` with `never reached` (finished) or `not reached yet`
      (live); with ledger gaps it is `no data` instead; a visited node with neither time nor
      cost is `is-nodata`; a node that a counted edge enters or leaves is never `is-unreached`.
- [x] Events with the same fingerprint give one group; a different title or file set gives
      another; `info` events give none; two different implementer blockers give two.
- [x] `loops` is 1-based, includes loops known only from an `open` report (`prior_status`
      of `run.end` events), and does not reset after a budget reset.
- [x] `status`, `severity`, `node` and the group order follow the Design rules.
- [x] A node gets `R×N` only when one of its findings was seen in 2 or more loops, with N the
      largest such number.
- [x] A parked campaign shows reason, headline, collapsed full text and one row per finding
      with chip, loops, status and detail; with a `flow` error it shows the text without rows.
- [x] An opened `details` element is still open after a live redraw.
- [x] Cards and the aggregate view render as before; the aggregate document is unchanged.
- [x] The four legend entries exist, and no colour token is added.

## Test plan

- **Automated tests (Python, existing modules, no new one):**
  - `tests/test_flow_node_metrics.py`: gate counts including an interrupted event; timeouts from
    runs, gate events and groups; `finished`; `finding_groups` grouping by fingerprint (same
    title and reordered files merge; different files split; `info` skipped; blockers split);
    loop numbering across fix transitions and a budget reset; `open` and `fixed` reports from
    `run.end` verdicts, including one after a budget reset where `counters.loops` restarted at 0;
    `waived` from packet items; status, severity, node and order; a missing or corrupt packet
    file.
  - `tests/test_dashboard_tokens.py`: the legend entry list and the Style table; the timeout
    outline rule excludes the four state classes and `:focus-visible`.
- **Automated tests (JS):** extend `tests/js/page_logic.test.js` (run by
  `tests/test_dashboard_page_logic.py`):
  - `statusMarks`: every row of the Node marks table, a selected and a parked node, missing
    `nodes` and `findings`, and a merged campaign with a passed review and no triager or marshal
    run (`review_triage` and `review_packet` are not `is-unreached` and do not say
    `never reached`).
  - drilldown graph: classes, lines, `aria-label` words, no overlap on the looped fixture, and
    none of the marks in cards or the aggregate view.
  - park block: short detail, long detail with and without `": "`, rows and their order,
    singular and plural loop text, flow error, markup in a title shown as text, and an opened
    `details` surviving a redraw.
- `python3 tools/test_tiers.py --check` exits 0 (when `tools/test_tiers.py` exists).
- **Manual verification (browser):** on `nw serve --dashboard`, open the drilldown of a parked
  campaign with review loops (preferably a `loop_exhausted` park; if none is parked, one built
  from the looped fixture), at 1280 and 390 px, light and dark. Expected: the park block shows
  one row per finding and matches `GET /api/campaigns/<cid>`; gate counts match the ledger; the
  timeout, unreached and no-data marks are distinct in greyscale; no clipped text, horizontal
  page overflow or console errors. Note the results in this spec.
- **Regression guard:** `python3 tools/affected_tests.py --run uv run pytest -q`;
  `python3 tools/dashboard_contrast.py` exits 0. Existing expectations may change only where
  they list exact overlay keys, legend lists, drilldown node texts, classes, `aria-label`s,
  element lists and coordinates that follow taller boxes, and the drilldown's former one-line
  park row.

### Test record (2026-12-22)

- `uv run pytest -q tests/test_flow_node_metrics.py tests/test_dashboard_tokens.py`: 73 passed.
- `uv run pytest -q tests/test_dashboard_page_logic.py` (runs `tests/js/page_logic.test.js`):
  7 passed.
- `python3 tools/dashboard_contrast.py` and `python3 tools/test_tiers.py --check`: exit 0.
- `python3 tools/affected_tests.py --run uv run pytest -q -n 6`: 2722 passed, 3 skipped,
  1 failed, `tests/test_flow.py::test_looping_campaign`, which lists a node row's exact keys.
  With `timeouts` added to it, `tests/test_flow.py` and `tests/test_flow_aggregate.py` pass.
  The looped-fixture overlap test was added after that run; the page-logic tests passed with
  it.
- Manual, headless Firefox over WebDriver BiDi against `nw serve --dashboard` on a temporary data
  dir, at 1280 and 390 px, light and dark: a copy of a real `loop_exhausted` park (14281-character
  detail), the seeded drilldown campaign, and a parked copy of it with a repeated finding and a
  timed-out gate. No horizontal page overflow, no node text outside its box, no console
  messages; an opened `details` was still open after a redraw. The real park's gate line
  `✓ 8 ✗ 0` matched its ledger, and its loop numbers ran to 7, past a budget re-arm. Timed out
  (long dashes), not reached (hollow, short dashes) and no data (faint, solid) were distinct in
  greyscale.
- The full suite was left to gating.

### Test record (2026-12-22, review loop 1)

- The group-order test now lists the one-loop low finding first, and fails when the loop-count
  sort key is removed. Added cases: the latest non-high severity, the latest of two high ones,
  a `waived` group sorting with the resolved ones, and the park headline's 200-character
  boundaries. Test files only.
- `uv run pytest -q tests/test_flow_node_metrics.py tests/test_dashboard_page_logic.py`:
  53 passed.

### As shipped

- "Latest report" is the last in ledger order, as the Design says, also for two reports in one
  loop. Reports passed in as `reports` rank before every ledger report.
- The waived items are read from the packet's `findings` list, and each item's `id` (already
  its `followups.finding_key`) is the report key.
- The legend glyphs for "never reached" and "no data" are `◌` and `○`. An unreached node's
  label halo uses `--bg`, like its fill.
- A live redraw of the header keeps the focus on an opened or closed `details` summary.
- Findings a reviewer reworded stay separate rows, so an old campaign can list many: the real
  park above has 136 rows, none seen in two loops.
- The collator has no counted edge, so a skipped collator reads "never reached".

## Rollout / migration

No data migration; everything is read from existing ledgers and campaign files, so it applies to
past campaigns. Restart the dashboard server to pick up the new overlay keys and static files.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
