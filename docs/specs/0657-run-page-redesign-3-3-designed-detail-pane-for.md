---
id: SPEC-0657
title: "Run page redesign 3/3: designed detail pane for findings and steps, with coloured diffs"
short_title: "Run page 3/3: designed detail pane"
status: done
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
tags: [dashboard]
depends_on: [SPEC-0647, SPEC-0650]
source_idea: IDEA-1606
parent: none
---

## Context

This is part 3 of 3 of the run page redesign approved on 2026-12-25. The reference is
`docs/design/run-page-mockup.html`: open it in a browser and click every kind of item.

[SPEC-0650](./0650-run-page-redesign-2b-time-chart-and-findings-pane.md) made the findings pane and
what a click opens in it, but an opened item is plain lines of text (`findingItem`, `barItem`,
`decisionItem`, `boxItem` and `loopPanel` in `dashboard/static/app.js`). The human's words: it must
not be "just dumped text". [SPEC-0647](./0647-run-page-redesign-1-3-one-line-dashboard-header.md)
already gives structured fields (`problem`, `fix`, `done_when`, `facts`).

## Goals / Non-goals

**Goals**
- A designed view for every item the pane opens, matching the mockup.
- A unified diff in a finding's text is shown as a coloured diff.
- Everything works by keyboard and touch, in both themes, and survives a live refresh.

**Non-goals**
- No layout change: the page grid, pane size, where items open and card removal belong to IDEA-1629,
  which is built in parallel.
- No change to the findings list rows, the time chart or the campaign drawing.
- No parsing of sentences or event text in page code.
- No change to what the ledger records, to verdict schemas or to prompts.

## Decision

A new script, `dashboard/static/runitems.js`, owns the renderers of an opened item: a pure model per
item type and a DOM builder that only creates elements and text nodes. The server does all text
splitting (diff blocks, first sentence) and serves the few missing facts as additive fields. The
whole scope ships in this one spec.

## Design

Paths are under `src/nightwright/agentic/`.

### 1. Files

- `dashboard/static/runitems.js` (new): `itemModel(doc, item)` returns plain data or null (the item
  is gone); `renderItem(document, model, ui)` builds the nodes. `ui` holds the fold state and the
  callbacks (open item, pick round). It loads after `runpanels.js` and before `app.js`, is in the
  asset table in `dashboard/assets.py` and is packaged.
- `app.js`: `itemNodes` calls it. `findingItem`, `barItem`, `decisionItem`, `boxItem` and `loopPanel`
  are removed where they have no other caller. Only these call sites change (IDEA-1629 edits the
  same file).
- `finding_blocks.py` (new, pure): the text splitting of section 2.
- `dashboard/static/app.css`: the item rules in one delimited block, using existing tokens (directly
  or through `color-mix`). No new colour literal. No `style` attribute in markup (CSP); bar widths
  are SVG attributes or set through CSSOM.

### 2. Server: text blocks

Each `flow.findings[]` item gains, computed from the already cut `problem` and `fix`:

- `lead`: the first sentence of the problem's prose, `rest`: the remaining prose (both strings,
  possibly empty). All prose outside the diffs is joined in order with a blank line; the sentence
  ends at the first `.`, `!` or `?` at least 20 characters in, followed by white space and a capital
  letter or a backtick. With no such end, all of it is `lead`.
- `diffs`: the diffs of the problem, a list of
  `{"files": [{"name", "added", "removed", "hunks": [[{"op", "old", "new", "text"}]]}]}`.
- `fix_blocks`: the fix as ordered `{"type": "prose", "text"}` and `{"type": "diff", "files": …}`.

Diff rules:

- A diff starts at a hunk header `@@ -a[,b] +c[,d] @@`, with any `diff --git`, `index`, `---` and
  `+++` lines and an opening code fence directly before it; those and the closing fence are not
  prose.
- A hunk's body is the following lines that start with `+`, `-`, a space or `\` (or are empty and
  followed by such a line). It ends when the header's two line counts are used up, or at the first
  other line. `\` lines are dropped. `old`/`new` count from the header; `op` is `+`, `-` or a space.
- The file name is the `+++` path without `b/` (the `---` path without `a/` when `+++` is
  `/dev/null`), else the finding's only file, else null (shown as `Change`).
- Consecutive hunks of one file are one file entry. A header that does not parse stays prose.

`detail`, `problem`, `fix` and `done_when` stay as they are.

### 3. Server: facts and artifacts (additive)

All text has control characters and ANSI escapes removed.

- `facts.gates[].checks[]` gains `error`: for a result other than `pass`, the last 4000 characters of
  the gate result's `tail`; else null.
- `facts.spec_reviews[]`: `seq, ts, round, verdict, run_id` from `spec_review` events.
- `facts.triages[]`: from `triage` events: `seq, ts, round, persona, run_id, kind` (`gate`,
  `review`, `divergence`), `disposition, routed_to, confidence, suspected_flaky`,
  `waive: [{key, reason}]`, `fix_keys`. Absent values are null or empty. `round` is the same count
  as a visit's.
- `facts.divergences[]`: from `loop_divergence` events: `seq, ts, round, signals` (names).
- `facts.closes[]`: from `close` events: `seq, ts, mode, merged_sha, pr_url`.
- `facts.followups[]`: from `followup` events: `seq, ts, idea_id`.
- The artifacts packet's `acs[]` gain `text` (string or null, at most 2000 characters).

### 4. Common rules

- A block with no content is left out, heading included. Nothing is shown as `none` or
  `not recorded`, except the sentences and `cost not recorded` / `no reason recorded` named here.
- All campaign text is inserted as text nodes (`textContent` / `createTextNode`), never `innerHTML`.
  In titles, prose, fix and done-when, a pair of backticks becomes a `code` element.
- **Head:** `← Findings`, the item's heading, and for a finding `‹`, `3 of 14`, `›`.
- **Big numbers:** a row of tiles (value and label), coloured by outcome with a word or icon too.
- **Bars:** name, bar scaled to the largest of its block, value as text. A **bar per round** block
  appears with two or more rounds, highlights the shown round, and picking a bar picks that round.
- **Agent bars:** one row per run: persona, a bar placed by its start and duration inside the
  block, duration and cost (or `cost not recorded`); a timed-out run is red and says so.
- **Finding rows** inside a view are the pane's rows (same title, mark, highlight); picking one opens
  that finding.
- Where a view needs a round's cost it is the sum of its runs' costs; with no run cost recorded it
  says `cost not recorded`, never `$0.00`.

### 5. Finding view

In this order: severity mark and title; severity, reviewers and status; the **life line** (one step
per round: `raised` in the first round of `loops`, `still there` in later ones, `fixed` in the round
after the highest one when `status` is `fixed`; picking a step picks the round; left out with one
round and for spec-review findings); `lead`; `rest` folded under `Why, in full`; the waiver block
(`Waived by the <who>` and the reason, or `no reason recorded`); the diffs; **Suggested fix** (its
prose cut to three lines, with `Show all` only when it overflows; its diffs are shown whole, outside
the cut); **Done when**, with a ✓ when `status` is `fixed` and an empty box otherwise; the files as
tags; and, when `detail_cut`, one line saying the text was cut.

A file tag shows the base name. The full path shows on hover and focus, and tap or Enter swaps the
tag to the full path and back (there is no tooltip at 820 px and below). The tags are left out when
the only file is already named in a diff header.

Previous and next walk the pane's list order (groups flattened), wrap around, and show `n of total`.

### 6. Diff

A header with the file name and `+added` `−removed`; a table with the line number from the hunk
header (the new one, the old one for a removed line), a `+` or `−` sign column, and the code in
monospace with `white-space: pre-wrap` and `overflow-wrap: anywhere`. Added and removed rows are
tinted `--c-ok` and `--c-fail` at 12%. A `⋯` gap row separates hunks. A diff is never folded.
`tools/dashboard_contrast.py` checks `--fg` and `--muted` on both tints at 4.5:1 in both themes.

### 7. Step views

A time bar of the Implement, Gates or Review row shows that visit; a box shows the shown round; Spec
and Closing (or Merged) show the whole stage. Box runs and bar runs are the ones SPEC-0650 lists.

**Several runs in one view.** The shown visits are the ones this view covers; "latest" is by `ts`
for events and by `started_at` for runs.

- **Gates** (and the checks of Closing): when the shown visits hold more than one gate run (a
  `facts.gates[]` item), the big result and the check list come from the last one (as the Gates box
  does). Each earlier run with a failed check follows under `Earlier runs`, with its failed checks
  and their error text. The big time is the shown visits' total.
- **Spec review** and **Gate triage:** the big numbers (verdict, and the time and cost of that run)
  and `What it found` come from the latest review or triage of the view (the campaign for Spec
  review, the round for Gate triage). With more than one, each is also listed as a step with its
  verdict and time.
- **Divergence** takes `disposition` and signals the same way. **Triage** shows every waived finding
  of the round's review triages; the last reason for a key wins.
- **Implement:** time and cost are totals, the timeout note appears when any run timed out, and the
  outcome tile comes from the latest implementer run.
- **Reviewer:** score and verdict come from `facts.rounds[]` (the persona's latest run); time and
  cost are the sums of its runs in the round.

| Item | Content |
|---|---|
| Implement | big time, cost or `cost not recorded`, and, when that run did not time out and reported a status, `✓ done`, `◐ partly done` or `✗ blocked` (the run's `verdict_status` `done`, `partial`, `blocked`; any other value gives no tile); when a run timed out, a note saying so and that the work went on to the next step; commits (short sha and subject) made in it; bar per round; the steps inside the visit |
| Gates | big result and time; failed checks first, each with its error text in a monospace block; then the other checks, each with its own bar; bar per round |
| Review | score against the pass mark (a gauge with the mark); score per round; agent bars |
| Reviewer box or mark-less reviewer | big score and verdict, time, cost; finding rows it raised in the round (or `Nothing raised`); its score per round |
| Packet | acceptance criteria as tiles (number and covered / partly / not / unknown, by icon and colour), the criterion text on hover, focus and tap when there is one; earlier findings handed over as a stacked bar of open, fixed, waived (or `None, this is the first review.`) |
| Collator | a bar splitting what came in into kept, merged and out of scope; the score gauge; finding rows that came in; out-of-scope titles with their follow-up idea |
| Spec | big time, cost and drafts (`spec_writer` runs); agent bars; criteria tiles of the latest packet; finding rows of the spec review |
| Spec review | big verdict, time, cost; `Raised` finding rows. With none recorded: `No spec review is recorded for this campaign.` |
| Gate triage | big verdict (`disposition`), time, cost; `What it found` (rows for its `fix_keys`, `waive` keys and `gate_triage` findings of the round); `What happened` (`routed_to`, then the round's later parks, resumes and closes as steps). Not run: `Runs when a gate fails, to work out why. No gate failed in this round.` When a gate did fail, only the first sentence and `No triage is recorded for this round.` |
| Triage | a bar of waived against left standing (collator's `in_scope`, else the round's review findings, less the waived); each waived finding row with its reason in its own block. Not run: `The triager can waive findings the spec does not ask for. It had nothing to waive in this round.` |
| Divergence | what it decided (`disposition`) and the signals. Not run: `Steps in when fix rounds keep raising new problems instead of settling. It was not needed here.` |
| Closing / Merged | big outcome (merged, handed off, parked, running) and time; checks; a sequence of steps with icons |
| Parked bar | big parked time and whether it resumed; a sequence of steps: parked and why (`reason`, `detail`), who resumed it (`by`, `to`, `note`) |
| Decision | kind as heading; who and when; the text in its own block |

Steps come from `facts.parks`, `resumes`, `commits`, `closes`, `followups` and `gates` inside the
item's time span, in `ts` order, each with an icon and words built from those fields. The park
detail and resume note are shown as given.

Where this spec and the mockup differ, this spec wins. Known differences: it says
`cost not recorded` (the mockup: `cost unknown`), the timeout note names no time limit, and earlier
gate runs, triages and reviews are listed as above.

Ledger-gap, `overwritten`, `unreadable` and collation-failed or -skipped notes that `loopPanel`
showed stay at the top of the Packet, Collator and reviewer views. Where a round has no artifacts
entry, those views show one line saying the artifacts are missing and what the box says as drawn.

### 8. Refresh, keyboard, touch, failures

- Every control is a button or `summary` with a stable `data-k`; tiles and tags are focusable.
  Escape and `← Findings` behave as in SPEC-0650.
- The open folds, `Show all`, expanded file tags, focus and the item's scroll position are kept in
  the page state, keyed by item and block, and restored after a live redraw. The item is redrawn only
  when its words change.
- A missing or errored `facts`, `flow` or artifacts leaves out the blocks that need it and keeps
  the rest; a view with nothing left says `not available`.
- At 390 px wide nothing in an item scrolls sideways.

## Alternatives considered

- **Parse diffs and sentences in the page** — the idea forbids parsing sentences in the page, and
  Python tests of a pure parser are cheaper and stricter.
- **Keep the renderers in `app.js`** — it collides with IDEA-1629, built in parallel.
- **Copy the mockup's code** — it uses `innerHTML` and reads event text, both ruled out.

## Acceptance criteria

- [x] Each item type (finding, waived finding, time bar, parked bar, decision, Spec, Spec review,
      Implement, Gates, Gate triage, Review, reviewer, Packet, Collator, Triage, Divergence, Closing)
      opens the view of sections 5 and 7, built by `runitems.js`.
- [x] A finding shows the blocks of section 5 in order; one with only a title shows head, severity
      line and no empty block or heading.
- [x] Previous and next walk the list order, wrap, and show the right `n of total`.
- [x] Suggested fix is cut to three lines, `Show all` appears only when it overflows and shows all.
- [x] A diff in a problem or fix is a coloured table with file name, added and removed counts, line
      numbers from the headers, `+`/`−` signs, gap rows between hunks and wrapped monospace lines; it
      is not folded and its lines are not part of `lead` or `rest`.
- [x] Campaign text containing `<img src=x onerror=…>` appears literally and creates no element;
      `runitems.js` has no `innerHTML`, `insertAdjacentHTML` or `style` attribute.
- [x] `tools/dashboard_contrast.py` checks the diff text on both tints in both themes and exits 0.
- [x] The additive fields of sections 2 and 3 are served; existing fields are unchanged.
- [x] A failed gate check comes first with its error text; each check has a bar.
- [x] With several gate runs in the shown visits, the big result and check list come from the last
      one, no check is listed twice there, and earlier failures are under `Earlier runs`; Gate triage
      and Spec review take their big numbers from the latest event and list each as a step.
- [x] The Implement view shows the outcome tile (only for a run that did not time out and reported a
      status) and the steps inside the visit.
- [x] Gate triage, Triage and Divergence show their exact sentence when they did not run.
- [x] A waived finding shows its reason in its own block, in its view and in the Triage view.
- [x] A round with no recorded cost says `cost not recorded`.
- [x] Criterion text and full file paths are reachable by hover, focus and tap.
- [x] A live refresh keeps the open item, folds, `Show all`, focus and scroll position.
- [x] Every control works by keyboard and touch, in both themes; no sideways scroll at 390x844.
- [x] `runitems.js` is served and packaged; page layout and pane size are unchanged.
- [x] The live views match the mockup's on SPEC-0643, SPEC-0520 and SPEC-0646; where this spec and
      the mockup differ, this spec wins, and each difference is recorded here.

## Test plan

- **Automated tests:**
  - `tests/test_finding_blocks.py` (new, `pytestmark = pytest.mark.fast`): two hunks with removals
    (counts, line numbers); text before and after; fenced diff; `--- /dev/null`; a `- ` prose bullet
    after a complete hunk stays prose; bad header stays prose; truncated hunk; lead/rest split,
    backtick case, no sentence end; several thousand characters; title only.
  - `tests/js/runitems.test.js` (new, on `fakedom.js`), run by
    `tests/test_dashboard_run_items.py` (new, `pytestmark = pytest.mark.fast`): each item type of
    the table from a fixture; omitted blocks; not-run sentences; failed check first; cost not
    recorded; previous/next; life line; markup text stays text; no `innerHTML` in the source; folds
    and `Show all` survive a re-render; a gone item returns null; one Gates visit with two gate runs
    (fail, then pass: the big result is passed, each check is listed once, the failure and its error
    text are under `Earlier runs`); two gate triages in a round and two spec reviews (latest in the
    big numbers, both as steps); the Implement outcome tile for `done`, `partial`, `blocked`, a
    timed-out run and no status, and its steps.
  - `tests/test_run_facts.py`: the new facts fields, `error` cut and cleaned.
  - `tests/test_agentic_artifacts.py`: `acs[].text`.
  - `tests/test_flow.py`: findings carry `lead`, `rest`, `diffs`, `fix_blocks`.
  - `tests/test_dashboard_tokens.py`, `tests/test_dashboard_assets.py`,
    `tests/test_dashboard_packaging.py`: new contrast pairs, the new asset served and packaged.
  - Existing page-logic, run-panel and drill tests updated where they asserted the old plain lines
    or `loopPanel`.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:**
  - In a real browser at 1440x900, 1280x680 and 390x844, in light and dark, open every item type by
    mouse, by keyboard and (390x844) by touch emulation. Include, from a seeded scratch data dir, a
    diff with removals and two hunks, a finding with only a title and one of several thousand
    characters; a hostile-markup title.
  - Open each type in the mockup, then the same on the live page for SPEC-0643, SPEC-0520 and
    SPEC-0646; compare screenshots of both and fix or record each difference.
  - Trigger a live refresh with a fold open and the item scrolled.
- **Regression guard:** `python3 tools/affected_tests.py --run uv run pytest -q` (in a campaign, the
  files above; the queue's gates run the rest) and `python3 tools/spec_lint.py`.

### Test record (2026-12-25)

- Run and passing: `tests/test_finding_blocks.py`, `tests/test_dashboard_run_items.py` (the node file
  `tests/js/runitems.test.js`), `tests/test_run_facts.py`, `tests/test_agentic_artifacts.py`,
  `tests/test_flow.py`, `tests/test_dashboard_tokens.py`, `tests/test_dashboard_assets.py`,
  `tests/test_dashboard_packaging.py`, `tests/test_dashboard_page_logic.py`; `tools/dashboard_contrast.py`,
  `tools/test_tiers.py --check` and `spec_lint.py`. `tests/test_dashboard_layout.py` passed with its
  browser cases skipped (no Chromium on this box). The affected-tests run is left to gating.
- **Browser run.** The worktree's `nw serve --dashboard` on a scratch data dir: copies of the
  SPEC-0643, SPEC-0520 and SPEC-0646 campaigns, and a seeded campaign with a diff of two hunks with
  removals (also inside the fix), a title-only finding, a finding of several thousand characters, a
  hostile-markup title and an earlier failed gate run with a coloured tail. Headless Firefox driven
  over WebDriver BiDi, so keys, mouse and touch pointers are real input events (touch is emulated, not
  a physical device).
  - 1440x900, 1280x680 and 390x844, light and dark, 24 items each (four findings; spec, implement,
    gate, review, close and queued bars; a decision; every box): each opened by keyboard, by touch and
    by mouse; Tab reached every control; Escape and `← Findings` closed it; the page and the item had
    no sideways scroll and no clipped descendant; at 390 px every button and summary was 44 px high.
  - At 390 px, in both themes, by touch and by keyboard: `Why, in full`, `Show all`, a file tag, a
    criterion tile, previous, next and a life-line step all worked.
  - Live refresh: with `Why` and `Show all` open, a file tag expanded, the item scrolled and the tag
    focused, a new ledger event redrew the item and all five were kept.
  - Narrowing an open item from 1440 px to 390 px brought `Show all`.
  - No parked bar is on screen for these copies beyond SPEC-0643's, opened in the comparison below.
- **Mockup comparison.** For each of SPEC-0643, SPEC-0520 and SPEC-0646, the same item was opened in
  `docs/design/run-page-mockup.html` (its last round) and on the live page, and the pane's text
  compared: Spec, Implement, Gates, Closing, Packet, Collator, Spec review, Gate triage, Triage,
  Divergence, a reviewer, a finding, the Review bar; a waived finding on SPEC-0646 (the other two
  have none); the Parked bar on SPEC-0643 (the other two have none). Styling was compared by
  screenshot on the Implement view. Differences are listed below; those fixed after the comparison:
  `Review packet` heading and the covered count under the criteria, `N findings came in` on the
  Collator, verdicts in words (`approved`, `asked for changes`, `asked for a fix`), capitalised
  reviewer and agent names, `Raised`, and the Parked tile's `then resumed`.

After the review of loop 2 (2026-12-25): `tests/test_finding_blocks.py`, `tests/test_dashboard_tokens.py`,
`tests/test_dashboard_run_items.py`, `tests/test_dashboard_page_logic.py` and `tests/test_flow.py` were
run for the fixes below. The browser run and the mockup comparison were not repeated. The affected-tests
run is left to gating.

### As shipped (2026-12-25)

Behaviour beyond the Design:

- The three lines of the Suggested fix are its first prose block's; prose after a diff is hidden
  until `Show all`. `Show all` is re-evaluated when the window is resized.
- A follow-up idea is one step however many `followup` events name it.
- A Gate triage or Divergence that ran but left no `triage` event shows its runs' time and cost
  (for Gate triage, with `No triage is recorded for this round.`).
- Spec, Spec review and Closing headings name no round, as they show the whole stage.
- `facts.spec_reviews[].round` is the event's own review round.
- In the Implement view a commit appears both under Commits and as a step, as the steps list is
  built from commits too.
- On hover, a criterion tile or file tag shows its full text as the browser's tooltip (`title`) and
  does not grow: a tile that grew wrapped away from the pointer and back, endlessly. Focus and tap
  still swap the text in place.
- "Redrawn only when its words change": the lengths and places of bars are not compared, as they
  move with the clock of an open visit.
- Text after the closing `@@` of a hunk header is served as `context` on the hunk's first row and
  shown in its gap row (also above the first hunk). A header with no body stays prose.
- A Spec view with no `spec_writer` run shows the time tile only.

Rebased onto [SPEC-0658](./0658-run-page-redesign-2c-one-screen-layout-without.md) (2026-12-25), which
landed first; its pane is kept:

- The designed views are drawn inside its stack of opened items. A finding row inside a view goes
  on top of the stack (`← Back` returns); previous, next and a round's bar swap the top item.
- Box and time-bar views also carry what SPEC-0658 asks for: the lines as drawn, the `about` text,
  the live output, run rows that open a run, and (boxes) total cost and typical durations.
- A decision's sub line also names its kind.
- Run, time, cost, gaps, notes and All events items are SPEC-0658's plain views.

Differences left from the mockup (this spec wins, or the data differs):

| Item | Live page | Mockup |
|---|---|---|
| Every view | tile labels `time`, `cost`, `result`, `verdict`, `outcome`, `score` | `working`, `spent`, `reviewing`, `with waiting` |
| Every view | times are whole units cut down (`2m`), and count the shown visits only | rounded (`3m`), some with waiting |
| Spec | cost, drafts and agent bars of the `spec_writer` runs; `From the spec review` | the spec reviewer's run too; `The spec review raised` |
| Implement | whole commit subjects, 7-character sha, every commit of the visit, a steps list; SPEC-0520 shows the cost and `done` its ledger has | prefix dropped (that needs parsing event text), 8-character sha, the run's commit, no steps; SPEC-0520 `cost not recorded` |
| Closing | `Merged`; `Final checks`; steps from the structured facts | `Closing`; `Final checks after the rebase`; lines from event text; SPEC-0646 was still running when drawn |
| Collator | a heading over the score gauge | the score alone |
| Spec review, none | `No spec review is recorded for this campaign.` | `The spec was accepted before this campaign started.` |
| Gate triage | `Routed to …`, then the later parks, resumes and closes | the conductor's note text |
| Triage | `Waived against left standing` heading; rows in the pane's order, each reason in its own block | no heading; the triager's order |
| Divergence | heading `Divergence, round N` | `Divergence check` |
| Reviewer | `Test reviewer, round N` | `Tests reviewer, round N` |
| Finding | `‹ 3 of 14 ›`; `nit · test reviewer · open` | `3 of 14 ‹ ›`; `nit, from Tests, open` |
| Review bar | a heading over the gauge; score per round as bars | no heading; score per round as columns |
| Parked bar | from and to; the park and resume from their fields | shortened event text |
| Decision | a view of its own | a tooltip only |

## Rollout / migration

No data migration: all fields are additive and derived at read time, so old campaigns get the new
views, with blocks left out where their data was never recorded. The dashboard serves the change
after its usual restart. If IDEA-1629 lands first, rebase onto it and keep its layout.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed and recorded here.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
