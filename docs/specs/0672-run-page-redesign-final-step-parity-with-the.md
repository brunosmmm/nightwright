---
id: SPEC-0672
title: "Run page redesign, final step: parity with the approved mockup, checked picture by picture"
short_title: "Run page: parity with the mockup"
status: in-progress
owner: user
kind: feature
created: 2026-12-25
updated: 2026-12-25
source_idea: IDEA-1634
tags: [dashboard]
depends_on: [SPEC-0658, SPEC-0657, SPEC-0662]
---

## Context

The human approved `docs/design/run-page-mockup.html` as the look of the campaign page
(`#/c/<cid>`). The redesign steps
([SPEC-0647](./0647-run-page-redesign-1-3-one-line-dashboard-header.md),
[SPEC-0648](./0648-run-page-redesign-2-3-one-screen-campaign-page.md),
[SPEC-0649](./0649-run-page-dataflow-drawing-corrections-line-widths.md),
[SPEC-0650](./0650-run-page-redesign-2b-time-chart-and-findings-pane.md),
[SPEC-0657](./0657-run-page-redesign-3-3-designed-detail-pane-for.md),
[SPEC-0658](./0658-run-page-redesign-2c-one-screen-layout-without.md),
[SPEC-0662](./0662-run-page-redesign-2c-2-one-screen-grid-no-page.md)) each met their own text,
and the page still does not look like the mockup. The human, 2026-12-25: "we NEED to get it to
parity with the mock".

The mockup holds real data of SPEC-0643 (four rounds), SPEC-0520 (two rounds) and SPEC-0646 (one
round, waivers), so both pages can be shown on the same campaigns.

One pair was compared while writing this spec (SPEC-0643, round 4, 1440x900, light). It already
differs in the identity line, the panel positions, the flow header, several boxes and lines, the
time chart and the findings list (table in Design section 3).

## Goals / Non-goals

**Goals**
- Someone who sees the mockup and the live page side by side, on the same campaign, sees the same
  page: layout, spacing, size, type, colour, wording, content and behaviour.
- Every difference is listed with `fix` or `keep` and a reason, and the pictures are taken again
  after the fixes.
- A layout test stops the panels from drifting away from the design again.

**Non-goals**
- Changes to the mockup file.
- The home, roadmap and "Across all campaigns" views, the ledger, queue behaviour and the CSP.
- Changing or removing existing API fields. Additive, read-only, cleaned fields in the run facts
  that a `fix` row needs are in scope.
- Committing screenshots to the repository.
- A layout without page scroll below 821 px width or below 620 px height.

## Decision

The mockup is the reference for the campaign page and wins over every earlier spec of this
redesign. A difference is `keep` only when the live data or accessibility forces it, or a later
decision of the human does; everything else is fixed. Parity is judged by looking at screenshot
pairs, taken by a committed capture script before and after the fixes. Passing unit tests are not
evidence of parity.

## Design

Paths are under `src/nightwright/agentic/dashboard/static/` unless they start with `docs/` or
`tests/`. New style and layout rules stay scoped to `body.is-run`.

### 1. Capture script

`tests/js/parity_shots.js` (node, headless Chromium over the DevTools protocol, no new
dependency, like `tests/js/browser_drive.js`):

`node tests/js/parity_shots.js <chromium> <dashboard url> <out dir>`

- It opens `docs/design/run-page-mockup.html` and the live page on the same campaign and writes a
  pair `<campaign>-<state>-<size>-<theme>-{mock,live}.png`, plus `index.html` showing each pair
  side by side.
- Campaigns: SPEC-0643 (`IDEA-1596-20261223-1caa`), SPEC-0520 (`SPEC-0520-20261223-299f`),
  SPEC-0646 (`IDEA-1602-20261225-75f9`). The mockup picks them with its `#pick` select.
- Sizes 1440x900, 1280x680 and 390x844 (device metrics override), each in light and dark.
- States: every round of each campaign; one opened item of every kind the mockup can open (the
  distinct prefixes of its `data-k` values, its time bars and decisions, and its identity-line
  items); a hover preview of every such kind; and a highlighted finding.
- It waits until the live page has drawn (`#drill svg text`), not for a fixed time: the first
  load of a campaign can take many seconds. A state it cannot reach on either page is printed as
  `missing` and listed in the table as a difference.
- It only reads: it submits no form and presses no action button.
- The output directory is outside the repository.

The live page is served by this worktree's code (`uv run nw dashboard` on a free loopback port),
never by the service already running from the main checkout. If a campaign above no longer
exists, use the newest campaign of the same spec id and record it.

### 2. The comparison

1. Take the pairs before changing any page code.
2. Open and look at every pair. Write the table under `### Test record` in the Test plan: copy
   the rows of section 3 and add a row for every other difference found, in layout, spacing,
   size, type, colour, wording, content and behaviour, each marked `fix` or `keep` with its
   reason. Section 3 itself is not edited. Behaviour (hover, click, highlight, what replaces what) is compared by
   reading the mockup's script beside the page's and trying both.
3. Fix every `fix` row. Where the mockup's script or CSS has a formula, size or wording, use it.
4. Take all pairs again and look at them. A new or remaining difference gets a row and is fixed or
   justified.

The final table (columns: difference, fix or keep, reason) and the list of pairs looked at go
under `### Test record` in the Test plan, the only place besides `### As shipped` where the
implementer may add text to this spec. It contains the rows of section 3 as well as the new ones.

`keep` reasons are only: **live data** (the mockup is static or lacks the fact, or the ledger does
not record it), **accessibility**, or a named **human decision** later than the mockup. A rule of
an earlier spec is not a reason. A fact that is only in event text is recorded: the server may
parse it (section 4), so that alone is not a reason to keep.

### 3. Differences already known

| Difference (live against mockup) | Decision | Reason |
|---|---|---|
| Identity line with its margins is about 61 px high, not 39 px; panels start about 22 px low | fix | mockup |
| Side margins are 10 px, not 14 px; bottom margin is not 12 px | fix | mockup |
| `←` before the campaign id | fix: remove | the header's `Campaigns` link does this |
| Campaign id is bold and large, not small and muted; state and total time are not bold | fix | mockup |
| Cost reads `$2.87 of $15.00` then the gauge, not bold `$2.87`, gauge, `of $15` | fix | mockup |
| `updated HH:MM:SS` on the identity line | fix: show only the failed-reload text | the header's `live` badge covers a healthy page |
| Header links are bold; the theme select is a bordered box | fix on the campaign page | mockup; the picker itself stays (SPEC-0646) |
| Header status text (`1 parked` against `all good`) | keep | live data |
| `Mockup data:` picker is absent | keep | live data |
| `Round` label before the round buttons | fix: remove the visible label, keep the accessible names | mockup |
| `Legend` button and its pane item | fix: remove | the mockup has none; the marks keep their previews and accessible names |
| Panel titles are muted, not the text colour | fix | mockup |
| Side steps and Divergence are about 40 px high, not the mockup's `sh` (39 to 50 px) | fix | mockup |
| Triage not run: dashed `not needed`, not the mockup's idle box `no waivers` / `all passed on` | fix | mockup |
| Triage to Merged line is blue, not grey; every line's colour follows the mockup's `flow()` | fix | mockup |
| Merged box says `checks ok`, not `final checks ok` | fix | mockup |
| Send-back line is thin, label lacks `↩` and `once` | fix (the count is the real one) | mockup |
| Chip `scored 64, needs 80 · let through` below the line into Merged | keep the fact, fix position and style to the mockup's chip | live data |
| Time header lacks `hover a bar for what happened, click it for the runs` | fix | mockup |
| Time axis has 30 minute ticks below the Decisions row, not the mockup's ticks above it | fix | mockup |
| Time rows, bar heights and which bars carry a label differ | fix | mockup |
| Spec bars lie left of the Round 1 band | fix | mockup |
| Durations differ by about a minute (`1h 33m` against `1h 34m`) | keep if the ledger values differ; fix if rounding or summing differs | live data |
| Findings rows have separator lines and larger text; group labels are larger and lack the comma (`Still open 6`) | fix | mockup |
| `All events` link in the Findings header | keep | live data: the only way to the event log, which the mockup's data lacks |

#### Opened-item views

The differences recorded in SPEC-0657, "Differences left from the mockup", are rows of this table.
Where a row says "the mockup's", its script (`stage`, `finding`, `side`) gives the exact words and
order.

| Difference (live against mockup) | Decision | Reason |
|---|---|---|
| Every view: tile labels `time`, `cost`, `result`, `verdict`, `outcome`, `score` | fix: each view's labels as the mockup's (`working`, `spent`, `reviewing`, `with waiting` and so on) | mockup |
| Every view: times are cut down (`2m`) | fix: round as the mockup's `dur`; the time is that of the shown visits, waiting included where the mockup includes it | mockup |
| Spec: cost, drafts and bars of the `spec_writer` runs only; `From the spec review` | fix: cost and agent bars include the spec reviewer's run, drafts still count writer runs; `The spec review raised` | mockup |
| Implement: whole commit subjects, 7-character sha | fix: 8 characters; subject without the `nw(…):` and `implementer run N —` prefixes and the co-author trailer, `work saved` when empty | mockup |
| Implement: a steps list, commits listed again in it | fix: commits under `Commit` / `Commits`; steps only for what the mockup's `steps` shows, never for runs or commits already listed | mockup |
| Implement: SPEC-0520 shows the cost and `done` its ledger has, not `cost not recorded` | keep | live data |
| `cost not recorded` in agent bars, the mockup's `cost unknown` | fix: the mockup's words in each place (`cost unknown` in agent bars, `cost not recorded` under the big Implement tile) | mockup |
| Timeout note names no time limit | fix: the mockup's sentence, the minutes being the timed-out run's duration | mockup |
| Closing: heading `Merged`; `Final checks` | fix: `Closing`; `Final checks after the rebase` | mockup |
| Closing: steps built from structured facts, not the event lines | fix: the mockup's wording, from cleaned text served by the run facts | mockup |
| Closing: SPEC-0646 has finished; the mockup drew it running | keep | live data |
| Earlier gate runs under `Earlier runs` | fix: one check block per gate run, headed as the mockup's, no `Earlier runs` heading | mockup |
| Error text of a failed check; a list of several triages or spec reviews of one view | keep, shown only when they exist | live data: the mockup's data has neither |
| Collator: a heading over the score gauge | fix: remove | mockup |
| Spec review, none: `No spec review is recorded for this campaign.` | fix: `The spec was accepted before this campaign started.` when no `spec_writer` ran; otherwise keep the present sentence | mockup; live data for the second case, where the mockup's sentence would be false |
| Gate triage: `Routed to …`, then parks, resumes and closes from fields | fix: no `Routed to` line; `What happened` as the mockup's, with the conductor's note text | mockup |
| Triage: heading `Waived against left standing`; rows in the pane's order | fix: no heading over the bar, `Waived, and why` over the rows, rows in the order of the triage's `waive` list, each reason under its row | mockup |
| Divergence: heading `Divergence, round N` | fix: `Divergence check`; what it decided and its signals stay when it ran | mockup; live data |
| Reviewer: `Test reviewer, round N` | fix: `Tests reviewer, round N` | mockup |
| Finding: `‹ 3 of 14 ›`; `nit · test reviewer · open` | fix: `3 of 14 ‹ ›`; `nit, from Tests, open` | mockup |
| Review bar: a heading over the gauge; score per round as bars | fix: no heading; score per round as columns | mockup |
| Parked bar: from and to; park and resume built from their fields | fix: the mockup's tiles and shortened event text, served cleaned; a park not yet resumed says so instead of `then resumed` | mockup; live data for the unresumed case |
| Decision: opens a view of its own | fix at 821 px and up: hover and focus show the mockup's tooltip, activating opens nothing. Keep the view at 820 px and below | mockup; accessibility (no hover on touch) |

States the mockup cannot show (running, parked with its decision card, `ledger incomplete`,
`Notes`, a failed reload, live output) stay, as live data, in the mockup's type, colour and
spacing. The 44 px phone targets and the focus outline stay, as accessibility.

This changes these earlier rules: SPEC-0662's `←` link, `Legend` button and line-colour rule,
and SPEC-0648's `Round` label and cost text. `#legend` stays hidden on the campaign page, and the
other views keep theirs.

### 4. Run facts

The fix rows above may need facts the page does not get today, such as a commit subject without its
prefixes or the shortened text of a park, resume, finding or note event. They are **additive**,
read-only fields in the run facts (`src/nightwright/agentic/runfacts.py`, `facts`), with control characters and ANSI escapes removed. No existing field changes and
nothing is written to the ledger. The server does the parsing of event text, with the patterns of
the mockup's `steps` and `commit`; text that no pattern matches is served as it is.

Two constraints of SPEC-0657 stay, as constraints of this spec: campaign text is inserted only as
text nodes, never `innerHTML`, and the page never parses event text. The mockup's script does both;
only what it shows is copied, not how.

### 5. Pinned geometry

Measured in the mockup (`x, y, width, height` in px, viewport coordinates):

| Box | 1440x900 | 1280x680 |
|---|---|---|
| header | 0, 0, 1440, 44 | 0, 0, 1280, 44 |
| identity line | 0, 44, 1440, 39 | 0, 44, 1280, 39 |
| flow panel | 14, 83, 1412, 387 | 14, 83, 1252, 292 |
| time panel | 14, 480, 840, 408 | 14, 386, 743, 282 |
| findings pane | 864, 480, 562, 408 | 767, 386, 499, 282 |
| flow header row | height 38 | height 38 |

The live page matches each number within 2 px. A header banner is outside this table.

## Alternatives considered

- **Automated pixel comparison** — the live data differs from the mockup's in places, so it would
  fail on noise or need a tolerance that hides real differences.
- **Serve the mockup's markup as the page** — it has no live reload, actions, parked state or CSP
  safety (inline script and `style`).
- **Another round of feature rules without pictures** — that is how the earlier steps passed and
  the page still differed.

## Acceptance criteria

- [ ] `tests/js/parity_shots.js` produces the pairs of section 1 (three campaigns, three sizes,
  light and dark, every round, every item kind, hover previews, highlighted finding) with no
  unexplained `missing` state.
- [ ] The test record has the final table with every difference seen, each `fix` or `keep`, and
  every `keep` names live data, accessibility or a dated human decision.
- [ ] The pairs taken after the fixes were all looked at, and they show no difference that is not
  a `keep` row.
- [ ] Every `fix` row of section 3 is true on the live page.
- [ ] At 1280x680 and 1440x900 the boxes of section 5 match within 2 px.
- [ ] The run facts only gain fields; each new text field is free of control characters and ANSI
  escapes, and the page script neither parses event text nor uses `innerHTML` for campaign text.
- [ ] At 1280x680 and larger there is no page scroll and nothing overflows sideways, for a
  running, a parked, a merged campaign and one with more than 20 findings, also with a long item
  open.
- [ ] At 390x844 there is no sideways page overflow, the `Campaigns` link is reachable and every
  target in `#drill` is at least 44 px high and wide.
- [ ] The page logs no CSP violation or console error in any captured state, in either theme.
- [ ] The home, roadmap and "Across all campaigns" views look as before.

## Test plan

No new `tests/test_*.py` module. The existing ones are extended and keep their speed-tier markers
(`tests/test_dashboard_layout.py` is `pytestmark = pytest.mark.fast`).
`python3 tools/test_tiers.py --check` exits 0.

**Automated tests**

- `tests/test_dashboard_layout.py`, headless Chromium:
  - the boxes of section 5 at 1280x680 and 1440x900, within 2 px, for the merged four-round, the
    running, the parked and the more-than-20-findings fixtures;
  - the same numbers measured on `docs/design/run-page-mockup.html` itself, so the table cannot
    drift from the mockup;
  - no page scroll or sideways overflow for those four at both sizes, also with a long item open;
    at 390x844 no sideways overflow and the 44 px targets;
  - existing assertions about `←`, `Legend`, the identity line height, gaps and margins updated
    to this spec.
- `tests/js/page_logic.test.js`, `runpage.test.js` and `runpanels.test.js` (and `runitems.test.js`
  if an item changes): identity line without `←`, with the cost order and no `updated` text on a
  successful load; no `Legend` button; Triage idle wording; line classes; send-back and Merged
  wording; time-panel hint; group labels. Each further `fix` row that changes page logic gets an
  assertion here.
- `tests/test_run_facts.py`: every new run-facts field, built from hand-made ledgers: the prefix
  and trailer removed from a commit subject, the shortened park, resume, finding and note texts,
  unmatched text passed through, control characters and ANSI escapes removed, existing fields
  unchanged.
- `tests/js/runitems.test.js` also covers the opened-item rows of section 3: tile labels, rounded
  times, headings, sha length, finding sub-line and nav order, and no decision view at desktop
  width.
- `tests/test_dashboard_assets.py`: the CSP and colour checks pass; the back-link assertion is
  updated.

The layout tests skip without a Chromium. They must be seen to run, not skip, before `done`: set
`NW_CHROMIUM` if it is not found (a Playwright copy is under `~/.cache/ms-playwright`).

**Manual verification**

1. Serve the worktree's page on a free loopback port with `uv run nw dashboard`.
2. Run `node tests/js/parity_shots.js <chromium> <url> <out dir>`; open every pair and fill the
   table (section 2). Fix, run it again, look again.
3. On the live page try hover, click, highlight, round switching and both themes beside the
   mockup, and watch the console for CSP and script errors.
4. Check a running campaign, a parked one (card and chart) and one with more than 20 findings at
   1280x680 and 390x844.
5. Write the final table and the pairs looked at under `### Test record`.

Expected: both pages look the same apart from the `keep` rows.

**Regression guard**

The affected tests pass at the queue's close gate; the home, roadmap and aggregate tests pass
without edits.

### Test record (2026-12-25)

**Ran and passed**

- `uv run pytest -q tests/test_run_facts.py tests/test_dashboard_page.py tests/test_dashboard_layout.py tests/test_dashboard_assets.py`; the layout tests ran in Chromium (no skip), including the section 5 boxes on the mockup and on four fixtures at both sizes.
- `node --test tests/js/*.test.js` for runpage, runpanels, runitems and page_logic.
- `python3 tools/test_tiers.py --check`.
- `node tests/js/parity_shots.js` against this worktree's `make_server` on a loopback port (`nw dashboard` has no serve or port option), with the real ledger.

**Pairs looked at** (1440x900 light): SPEC-0643 rounds 1 and 4, SPEC-0646 round 1; after the fixes SPEC-0643 round 4 and its opened Spec, Implement, Gates, Closing, Spec review, Gate triage, reviewer, finding, packet and Closing bar.

Also looked at: SPEC-0643 round 4 at 1280x680 dark and 390x844 light; home, roadmap and Across all campaigns at 1440x900 light, before against after (only live data differs).

**Script runs:** the full matrix hit a 10-minute limit after 237 pairs; a subset run (1280x680 dark, 390x844 light, other views; 79 pairs) finished with no console error or CSP violation, and `missing` only for the five bar views at 390 px, where the bars are not controls (44 px rows open them: accessibility).

**Not done:** most pairs after the fixes were not looked at (SPEC-0520, hover previews, highlight, divergence, triage, collator, decision and most bar views), the other views' dark and 390 px pictures were not compared, and the manual hover/click pass and running/parked checks by hand were not made. The table below is therefore complete only for what was looked at.

| Difference (live against mockup) | Decision | Reason |
|---|---|---|
| Identity line with its margins is about 61 px high, not 39 px; panels start about 22 px low | fix | mockup |
| Side margins are 10 px, not 14 px; bottom margin is not 12 px | fix | mockup |
| `←` before the campaign id | fix: remove | the header's `Campaigns` link does this |
| Campaign id is bold and large, not small and muted; state and total time are not bold | fix | mockup |
| Cost reads `$2.87 of $15.00` then the gauge, not bold `$2.87`, gauge, `of $15` | fix | mockup |
| `updated HH:MM:SS` on the identity line | fix: show only the failed-reload text | the header's `live` badge covers a healthy page |
| Header links are bold; the theme select is a bordered box | fix on the campaign page | mockup; the picker itself stays (SPEC-0646) |
| Header status text (`1 parked` against `all good`) | keep | live data |
| `Mockup data:` picker is absent | keep | live data |
| `Round` label before the round buttons | fix: remove the visible label, keep the accessible names | mockup |
| `Legend` button and its pane item | fix: remove | the mockup has none; the marks keep their previews and accessible names |
| Panel titles are muted, not the text colour | fix | mockup |
| Side steps and Divergence are about 40 px high, not the mockup's `sh` (39 to 50 px) | fix | mockup |
| Triage not run: dashed `not needed`, not the mockup's idle box `no waivers` / `all passed on` | fix | mockup |
| Triage to Merged line is blue, not grey; every line's colour follows the mockup's `flow()` | fix | mockup |
| Merged box says `checks ok`, not `final checks ok` | fix | mockup |
| Send-back line is thin, label lacks `↩` and `once` | fix (the count is the real one) | mockup |
| Chip `scored 64, needs 80 · let through` below the line into Merged | keep the fact, fix position and style to the mockup's chip | live data |
| Time header lacks `hover a bar for what happened, click it for the runs` | fix | mockup |
| Time axis has 30 minute ticks below the Decisions row, not the mockup's ticks above it | fix | mockup |
| Time rows, bar heights and which bars carry a label differ | fix | mockup |
| Spec bars lie left of the Round 1 band | fix | mockup |
| Durations differ by about a minute (`1h 33m` against `1h 34m`) | keep if the ledger values differ; fix if rounding or summing differs | live data |
| Findings rows have separator lines and larger text; group labels are larger and lack the comma (`Still open 6`) | fix | mockup |
| `All events` link in the Findings header | keep | live data: the only way to the event log, which the mockup's data lacks |
| Every view: tile labels `time`, `cost`, `result`, `verdict`, `outcome`, `score` | fix: each view's labels as the mockup's (`working`, `spent`, `reviewing`, `with waiting` and so on) | mockup |
| Every view: times are cut down (`2m`) | fix: round as the mockup's `dur`; the time is that of the shown visits, waiting included where the mockup includes it | mockup |
| Spec: cost, drafts and bars of the `spec_writer` runs only; `From the spec review` | fix: cost and agent bars include the spec reviewer's run, drafts still count writer runs; `The spec review raised` | mockup |
| Implement: whole commit subjects, 7-character sha | fix: 8 characters; subject without the `nw(…):` and `implementer run N —` prefixes and the co-author trailer, `work saved` when empty | mockup |
| Implement: a steps list, commits listed again in it | fix: commits under `Commit` / `Commits`; steps only for what the mockup's `steps` shows, never for runs or commits already listed | mockup |
| Implement: SPEC-0520 shows the cost and `done` its ledger has, not `cost not recorded` | keep | live data |
| `cost not recorded` in agent bars, the mockup's `cost unknown` | fix: the mockup's words in each place (`cost unknown` in agent bars, `cost not recorded` under the big Implement tile) | mockup |
| Timeout note names no time limit | fix: the mockup's sentence, the minutes being the timed-out run's duration | mockup |
| Closing: heading `Merged`; `Final checks` | fix: `Closing`; `Final checks after the rebase` | mockup |
| Closing: steps built from structured facts, not the event lines | fix: the mockup's wording, from cleaned text served by the run facts | mockup |
| Closing: SPEC-0646 has finished; the mockup drew it running | keep | live data |
| Earlier gate runs under `Earlier runs` | fix: one check block per gate run, headed as the mockup's, no `Earlier runs` heading | mockup |
| Error text of a failed check; a list of several triages or spec reviews of one view | keep, shown only when they exist | live data: the mockup's data has neither |
| Collator: a heading over the score gauge | fix: remove | mockup |
| Spec review, none: `No spec review is recorded for this campaign.` | fix: `The spec was accepted before this campaign started.` when no `spec_writer` ran; otherwise keep the present sentence | mockup; live data for the second case, where the mockup's sentence would be false |
| Gate triage: `Routed to …`, then parks, resumes and closes from fields | fix: no `Routed to` line; `What happened` as the mockup's, with the conductor's note text | mockup |
| Triage: heading `Waived against left standing`; rows in the pane's order | fix: no heading over the bar, `Waived, and why` over the rows, rows in the order of the triage's `waive` list, each reason under its row | mockup |
| Divergence: heading `Divergence, round N` | fix: `Divergence check`; what it decided and its signals stay when it ran | mockup; live data |
| Reviewer: `Test reviewer, round N` | fix: `Tests reviewer, round N` | mockup |
| Finding: `‹ 3 of 14 ›`; `nit · test reviewer · open` | fix: `3 of 14 ‹ ›`; `nit, from Tests, open` | mockup |
| Review bar: a heading over the gauge; score per round as bars | fix: no heading; score per round as columns | mockup |
| Parked bar: from and to; park and resume built from their fields | fix: the mockup's tiles and shortened event text, served cleaned; a park not yet resumed says so instead of `then resumed` | mockup; live data for the unresumed case |
| Decision: opens a view of its own | fix at 821 px and up: hover and focus show the mockup's tooltip, activating opens nothing. Keep the view at 820 px and below | mockup; accessibility (no hover on touch) |
| Time chart: visits of one stage were separate bars, the initial queue was drawn, a gate triage of the final checks sat on the Gates row | fix | mockup |
| Gates box, view and "with waiting" counted the triage of the final checks | fix | mockup |
| Durations in home, roadmap and aggregate still cut down | keep | not the campaign page (Non-goals) |
| Opened item: larger body type, darker tracks, small severity marks, outlined split bar, life line without dots, plain Suggested fix | fix | mockup |
| Opened item: finding status not bold; code in backticks shown raw in steps | fix | mockup |
| Opened time bar: from-to and persona lines above the tiles | fix: removed | mockup |
| Opened item: the runs and their cost under the view | keep, folded under "Runs and cost" | live data: the way to a run's record, which the static mockup lacks |
| At 390 px the time chart is drawn 900 px wide and swipes; the mockup fits it to the screen | fix, NOT DONE | mockup (SPEC-0650 tests pin the swiping chart) |
| At 390 px the campaign id sits on its own line above the title; header links wrap to a second row | fix, NOT DONE | mockup |
| At 390 px the identity title was cut off | fix: it wraps | mockup |
| Send-back label: "all reviewers passed" after the score when the score alone failed | keep | live data: the mockup's rounds lack the case |
| Failed-reload text and "ledger incomplete", "Notes" on the identity line and flow header | keep | live data |

## Rollout / migration

No data migration; the run facts gain fields only. Restarting the dashboard service picks up the page.

### As shipped (2026-12-25)

- The run facts gain `steps` (the story's lines, shortened and cleaned, built server-side) and `commits[].title`. The initial queue wait is left off the time chart and a later wait joins the bar before it.
- A step list is left out of the Implement view unless it has a note, finding, park or resume.
- A gate triage that ran after closing is counted with Closing, not Gates.
- An opened item's runs and cost are folded under "Runs and cost".

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] `### As shipped` records what shipped where it differs from this spec.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
