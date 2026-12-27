---
id: SPEC-0649
title: "Run page: dataflow drawing corrections (line widths, triage steps always drawn)"
short_title: "Run page: dataflow drawing corrections"
status: done
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
tags: [dashboard]
depends_on: [SPEC-0648]
source_idea: IDEA-1627
parent: none
---

## Context

[SPEC-0648](./0648-run-page-redesign-2-3-one-screen-campaign-page.md) shipped the campaign page's
dataflow drawing (`static/runpage.js`). A comparison with the approved
[mockup](../design/run-page-mockup.html) found these faults:

- A reviewer's line width comes from `facts.rounds[].reviewers[].findings`, which counts only new
  findings. In campaign `IDEA-1596-20261223-1caa` (SPEC-0643) rounds 2 to 4 draw three
  minimum-width lines although the boxes show 1, 4 and 1 marks.
- Spec review, Gate triage, Triage and Divergence are drawn only where they ran, so the drawing
  jumps between rounds and the Review frame has an empty gap. The human asked for these blocks;
  SPEC-0648 missed that correction.
- The review's send-back line starts on the bare line after the Collator when Triage did not run.
- A failure of the final checks during closing that went to gate triage is not drawn.
- The page shows "Other transitions / none" when there is nothing to list.

This spec replaces SPEC-0648 on these points only: the line width count (section 5), the "Optional
boxes" rule and AC6, Spec review being limited to round 1, and where the send-back line starts. The
rest of SPEC-0648 stands.

## Goals / Non-goals

**Goals**
- Line widths show the findings present in the round, repeats included.
- Every step is drawn in every round, in the same place.
- The send-back and gate-triage paths are drawn as in the mockup.

**Non-goals**
- The time chart, the findings pane and the one-screen layout (separate ideas).
- Changes to the server API, the ledger, queue behaviour or the CSP.
- The "Across all campaigns" view, including its own "Other transitions" list.
- A change to which findings count as waived.

## Decision

Fix the drawing in the page: count line widths from the artifacts, draw all steps in every round
with words for those that did not run, start the review's send-back line at Triage, add a thin red
line from Closing to Gate triage, and drop the empty "Other transitions" text. Where SPEC-0648 and
the idea differ, the idea wins. Where the mockup and this spec differ, this spec wins.

## Design

Paths are under `src/nightwright/agentic/dashboard/`. The changes are in `static/runpage.js`
(model and drawing), `static/app.js` (`runDetail`, `flowNotes`) and `static/app.css`. No inline
style and no new colour literal.

### 1. Line widths

A reviewer box's `found` is, in this order:

1. `findings` of the same persona in the round's artifacts entry
   (`artifacts.loops[].reviewers[].findings`, matched to the round as today), when it is an integer;
2. otherwise the number of the box's marks, those hidden behind `+N` included (artifacts missing or
   errored, no matching entry, or `findings` null).

`facts.rounds[].reviewers[].findings` is no longer used for the width. The formula
`clamp(1.5, 3.2 × n, 26)` is unchanged.

### 2. Every step in every round

`runModel` always returns the boxes `spec_review` (below Spec), `gate_triage` (below Gates),
`review_triage`, titled Triage (between Collator and Closing), and `divergence` (above Triage). The
lines Collator → Triage → Closing and the three stems are always drawn. There is no direct
Collator → Closing line.

A step ran when the round's visits hold a run of its node. Spec review is a campaign step, like the
Spec box: it ran when any `spec` visit holds a `spec_review` run, and shows the same figures in
every round. A step that ran shows what it shows today (`N findings`; `asked for a fix` or the
triager's disposition; `N waived` or `no waivers`; the divergence disposition).

A step that did not run is faint and dashed (`off`) and its one line is the first that applies:

| Box | `not needed` | `not yet` | otherwise |
|---|---|---|---|
| Spec review | never | unfinished campaign with no build round | `not run here` |
| Gate triage | the round reached review or closing | unfinished campaign, newest or no round | `not run here` |
| Triage, Divergence | the round has a `close` visit | unfinished campaign, newest or no round | `not run here` |

"Unfinished" means `flow.finished` is false and the state is not `MERGED`, `HANDED_OFF` or
`ABANDONED`, so a parked campaign is unfinished. The box of the current leaf stays marked and not
faint, as today.

A step that did not run can still be opened, by click, tap or Enter/Space, like any box. It selects
its flow node, and below the drawing one line says what the step does:

- Spec review: "Reviews the spec before it is accepted."
- Gate triage: "Runs when a check fails, to find out why."
- Triage: "Decides which review findings to waive and which go back."
- Divergence: "Steps in when fix rounds keep raising new findings."

### 3. Send-back line

- From a review (`back.from === "review"`): the line starts at the bottom of the Triage box, whether
  or not Triage ran.
- From gates: Gate triage is now always below Gates, so the line leaves the Gates box from its right
  side and runs down the gap between Gates and the Review frame. It crosses no box.
- From Closing: unchanged.

### 4. Closing → Gate triage

The model gets `regate` (null or `{ text }`). It is set when a visit of the shown round holds a
`gate_triage` run and the nearest earlier visit in `facts.visits` with phase `implement`, `gate`,
`review` or `close` has phase `close`. Parked, waiting and queued visits between them are skipped.

The test is the order of visits, not a failed gate event: in SPEC-0643 round 4 the final checks
failed with `CLOSING → TRIAGING` (reason `spec_dod`) while the ledger holds no failed `gate` event
there.

The drawing shows a red line, thinner (width 1.5) than the send-back line (width 3), from the bottom
of the Closing box to the bottom of the Gate triage box, with an arrow head. Its label reads
`final checks failed, then merged` in the newest round of a `MERGED` campaign and
`final checks failed` otherwise. It runs in its own lane above the send-back line's lane, and it and
its label overlap neither a box, the send-back label nor the let-through label. A round can have
this line together with a send-back line or a let-through label.

### 5. Other transitions

`flowNotes` in `app.js` shows the "Other transitions" heading only when `flow.other` has entries or
`flow.unplaced.runs` is not zero, and never the word "none". Ledger gap lines are shown as today,
with or without the heading.

### 6. Labels

Every text in a box lies inside that box at 1280x680, where the drawing is at its least height
(292 px). The small boxes use the muted 12 px style for their second line, as in the mockup. A
status word of section 2, `asked for a fix` and `no waivers` are shown in full.

## Alternatives considered

- **Keep drawing optional steps only where they ran** (SPEC-0648) — the human asked for the blocks.
- **Count repeats in `facts.rounds[]` on the server** — it changes the API; the artifacts already
  carry the count.
- **Detect the closing failure from a failed gate event** — it misses a Definition-of-Done failure,
  which is the case in SPEC-0643.

## Acceptance criteria

- [x] AC1: A reviewer's line width follows the artifacts `findings` count, so a round whose findings
      are all repeats draws lines wider than the minimum; without that count it follows the number
      of marks, hidden ones included.
- [x] AC2: Every round, and a spec-only campaign, draws Spec review, Gate triage, Triage and
      Divergence in the same places, with no empty column in the Review frame.
- [x] AC3: A step that did not run is faint and dashed and reads `not needed`, `not run here` or
      `not yet` by the table of section 2; Spec review shows its figures in every round when it ran.
- [x] AC4: A step that did not run opens by click, tap and Enter, shows its explanation line and
      filters the timeline and runs.
- [x] AC5: Triage shows the number of findings it waived, or `no waivers`, when it ran.
- [x] AC6: A review send-back line starts at the Triage box; a gates send-back line crosses no box.
- [x] AC7: A round where gate triage ran after closing shows the thin red line from Closing to Gate
      triage with its label, also without a failed gate event; other rounds do not.
- [x] AC8: With no other transition and no unplaced run, the page shows neither "Other transitions"
      nor "none"; with either, the list is shown as before, and gap lines still show.
- [x] AC9: At 1280x680 every box text lies inside its box, and the thin line's label overlaps no
      box or other label.
- [x] AC10: The drawing works in light and dark at 1440x900, 1280x680 and 390x844 with no CSP
      violation, and no page-wide sideways scroll.

## Test plan

- **Automated tests** (no new `tests/test_*.py` module, so no new tier marker):
  - `tests/js/runpage.test.js`, run by `tests/test_dashboard_page_logic.py`:
    - a round whose findings are all repeats (`facts` count 0, artifacts counts 1, 4, 1, matching
      marks) has those `found` values and wider lines; fallback to marks, with more marks than fit,
      for missing and errored artifacts and a null count (AC1);
    - replace "the optional boxes are there only in the rounds where they ran" with: all four boxes
      in every round and spec only, each wording of the table (earlier round sent back by gates and
      by review, round that reached closing, newest round running, parked, abandoned), Spec review
      in round 2, `N waived` and `no waivers` (AC2, AC3, AC5);
    - `drawFlow`: the review send-back path starts at the Triage box, the gates path at the right
      side of Gates, no direct Collator → Closing line (AC2, AC6);
    - `regate`: set for close then gate triage with no failed gate event, with a parked visit
      between, and together with let-through; unset for gate triage after a normal gate; the line's
      class and width and both label texts (AC7).
  - `tests/js/page_logic.test.js`: a not-run box opens by click and Enter, shows its line and
    filters the runs; "Other transitions" absent with an empty list and present with an entry or an
    unplaced run; update the assertion that expects the heading unconditionally (AC4, AC8).
  - `tests/test_dashboard_layout.py`: in headless Chromium at 1280x680, on campaign documents that
    show `not run here`, `not needed`, `asked for a fix`, `no waivers` and the thin line with a
    let-through label, each box text's bounding box is inside its box's and the thin line's label
    intersects no box or other label; at 390 px the page does not scroll sideways (AC9, AC10).
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** serve the dashboard from the worktree and, in a real browser at 1440x900,
  1280x680 and 390x844, light and dark, next to the mockup, check every round of SPEC-0643
  (`IDEA-1596-20261223-1caa`: line widths, the thin line in round 4), the SPEC-0646 campaign
  (waivers) and a spec-only campaign. Open a not-run box, and check the console for CSP errors.
  Record the result here (AC10).
- **Regression guard:** the existing dashboard tests (assets, tokens, packaging, parked actions,
  aggregate view) pass; `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-25)

- `uv run pytest -q tests/test_dashboard*.py` without the page-logic and layout modules: 760 passed,
  3 skipped, 1 failed (the colour guard below); `tests/test_dashboard_tokens.py` passed (23) after
  `.run-regate` was added to its list.
- `uv run pytest -q tests/test_dashboard_page_logic.py` (both JS test files run from it): 12 passed.
- `uv run pytest -q tests/test_dashboard_layout.py`: 17 passed, none skipped.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0.
- The affected-test selection and the full suite were left to gating (SPEC-0645).
- Manual verification, scripted in headless Chromium against the dashboard served from the worktree
  on loopback, at 1440x900, 1280x680 and 390x844, light and dark: every round of
  `IDEA-1596-20261223-1caa` (SPEC-0643), the SPEC-0646 campaign and the spec-only campaign
  `IDEA-1628-20261225-30df`. No box text outside its box, nothing over the thin line's label, no
  page-wide sideways scroll, no CSP violation; a not-run box opened and showed its line. SPEC-0643
  rounds 2 to 4 draw widths for 1, 4 and 1 findings, and round 4 has the thin line. The only console
  errors were 503 answers from the tail and stream endpoints while the script reloaded pages.
  Screenshots were compared with the mockup; the gates send-back line, which none of those campaigns
  has, was checked on a fixture.

### As shipped

- When the thin line and a send-back line from Closing are in the same round, the send-back line
  leaves the Closing box 24 px right of its middle, so the two do not run on top of each other.
- The Review frame is 4 px shorter, which leaves the thin line's lane below it.
- `tests/test_dashboard_tokens.py` lists `.run-regate` among the users of `--c-fail`.
- Closing → Gate triage (section 4) also looks past earlier `gate` visits: the thin line is drawn
  when the nearest earlier `implement`, `review` or `close` visit is `close`. A wait or a park
  splits one triage into two `gate` visits, and a re-gate adds one before it.
- The current step box without a recorded run reads `not yet`, ahead of the table in section 2:
  Gate triage read `not needed` while it was triaging a failed final check.
- The Collator box puts `N out` on a third line; `10 merged, 10 out` was wider than the box.

### Test record (2026-12-25, after review)

- `node --test tests/js/runpage.test.js`: 30 passed. New cases: a triage after closing split or
  re-gated, a later round's own triage, the current step without a run, an artifacts count of 0,
  a finished flow in a non-terminal state.
- `uv run pytest -q tests/test_dashboard_layout.py tests/test_dashboard_page_logic.py
  tests/test_dashboard_tokens.py`: 52 passed, none skipped. The layout fixture now has two-digit
  Packet and Collator counts, which found the Collator overflow, and requires the send-back label.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0.

## Rollout / migration

No data migration and no API change. Restarting the dashboard service picks up the new page.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated (status and date).

## Open questions

None.
