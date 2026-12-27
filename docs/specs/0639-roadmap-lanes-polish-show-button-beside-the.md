---
id: SPEC-0639
title: "Roadmap lanes polish: phone Show button, Also needs, Ready to close count, panel action area, one short name"
short_title: Roadmap lanes polish
status: done
owner: user
created: 2026-12-23
updated: 2026-12-23
milestone: "M9: agentic workflow"
kind: feature
tags: [agentic, dashboard]
source_idea: IDEA-1585
depends_on: [SPEC-0638]
parent: none
---

## Context

The roadmap page's project lanes
([SPEC-0638](./0638-roadmap-page-replace-the-list-with-project-lanes.md)) are live. Comparing the
live page with [`docs/design/roadmap-lanes-mockup.html`](../design/roadmap-lanes-mockup.html)
showed five small faults:

1. On a phone, `Show` / `Hide` sits on its own row under the project name. The mockup has it on
   the name's row, at the right.
2. The panel's `Also needs` line repeats ids that `Waits for` already lists (select SPEC-0516:
   0511 appears twice).
3. The Ready to close lane says 8 projects while the first line says 7. The lane counts every
   card, including Mini agentic workflow, which still waits for Remote workers.
4. In the panel, the action button sits in a full-width light box on the dark panel
   (`.road-panel .road-act:not(:empty)` in `static/app.css`).
5. SPEC-0515's short name, `OOM kills`, names only one of the outcomes the spec covers.

Note (2026-12-26): [SPEC-0690](./0690-roadmap-page-by-project-selector-sections-true.md) groups the
page by project and replaces the count line words.

## Goals / Non-goals

**Goals**
- Fix the five faults above in one change.
- Preview, confirm, result and error messages stay readable and keyboard focus stays visible in
  the panel, in light and dark.

**Non-goals**
- No change to `GET /api/roadmap`, `roadmap_view.py`, `lanes.js`, routes, actions or CSP.
- No change to the `nw queue roadmap` text, which keeps its `also needs` wording.
- No change to the lanes above 760 px, to the cards, or to the first line's words.

## Decision

Fix all five in the page's `app.js` and `app.css` and in SPEC-0515's front matter. These rules
amend the page rules of SPEC-0638. Its other rules stay in force, so it stays `done`, this spec
lists no `supersedes`, and SPEC-0638 gets a visible dated note.

## Design

### Phone: fold button on the name row (`static/app.css`)

Inside `@media (max-width: 760px)`, `.road-head` becomes a grid with the columns
`minmax(0, 1fr) auto`. The `h3` takes the first column and the fold button the second, on the same
row, at the right. Every other child of the head (state words, bar, counts, `Also waits for`) spans
both columns (`grid-column: 1 / -1`). The button keeps its 44 px minimum height; the `auto` column keeps
its label on one line (no `white-space` rule, which the SPEC-0638 asset test forbids), and a long
project name wraps in its own column. This covers all
three lane kinds (project, `Not in a project`, `Ready to close`). The head's DOM order (title, then
fold) already matches, so `app.js` does not change for this. Wider screens keep their rules.

### Panel: `Also needs` (`static/app.js`)

The panel's `Also needs` line lists the ids of `also_needs` that are not in `needs` (the ids its
`Waits for` line lists). When none is left there is no line. The row data is not changed.

### Ready to close count (`static/app.js`)

The lane's count line splits the cards into three groups, each card in exactly one:

| Group | Cards | Words |
|---|---|---|
| closable | `closable(epic)` is true | `1 project` / `K projects` (always shown, also `0 projects`) |
| waiting | not closable, has an open child epic | `W waiting` |
| other | every remaining card (for example `No parts yet`) | `L not ready` |

The parts are joined with `, `; a zero `waiting` or `not ready` part is omitted. Example:
`7 projects, 1 waiting`. K is the same number as in the page's first line. The cards, their order
and their words do not change. `roadModel` already knows both facts (`closable`, `openEpics`); it
passes the counts to the lane.

### Panel: action area without a box (`static/app.css`)

- Remove the padding, radius, text colour and background of
  `.road-panel .road-act:not(:empty)`; only its top margin stays.
- The `.road-go` button is then drawn on the dark panel as in the mockup: `--card` background,
  `--fg` text, content width.
- Plain lines of the area (`Close requested …`, `Conductor answered: …`) inherit the panel's
  `--card` text colour.
- The preview (`.road-preview`, with its Confirm and Cancel) and a message (`.road-act .msg`) keep
  a surface of their own: `--card` background, padding, rounded corners. The preview's text is
  `--fg`; a message keeps its `ok` / `err` / `warn` colour, which needs the light surface.
- Focus outlines that fall on the dark panel (the go button, the preview, a message) use `--card`.
  Confirm and Cancel sit on the preview's surface and keep the `--fg` outline.

The action area's behaviour (SPEC-0637, SPEC-0638) does not change.

### Short name (`docs/specs/0515-*.md`)

The front matter line becomes `short_title: Infra failure outcomes`. No other byte of that file
changes, so its review hash stays the same (SPEC-0638).

## Alternatives considered

- **Count all cards and reword the heading** — the two counts on one page would still differ.
- **Remove `also_needs` duplicates in `roadmap_view.py`** — it would change the API and the
  `nw queue roadmap` text to fix a display fault.
- **Remove the light surface from the preview and messages too** — the `ok` and `err` colours are
  chosen for a light surface and would be hard to read on the dark panel.

## Acceptance criteria

- [x] AC1: at 360, 390 and 760 px each lane's `Show` / `Hide` is on the same row as the lane's
      name, at the right, at least 44 px high; the other head lines use the full width; a long name
      wraps and the page does not scroll sideways. Above 760 px the page looks as before.
- [x] AC2: the panel's `Also needs` line has no id that `Waits for` lists; it is absent when no id
      is left; an id that is only in `also_needs` is still shown.
- [x] AC3: the Ready to close lane's count line follows the table: its project count equals the
      first line's, waiting cards are counted as `W waiting`, other unready cards as `L not ready`,
      zero parts omitted. Every card is still shown.
- [x] AC4: in the panel, a resting action area draws no box around the button; the preview and
      messages have a `--card` surface; plain lines are readable on the dark panel; focus is visible
      on the go button, preview, message, Confirm and Cancel, in light and dark.
- [x] AC5: SPEC-0515 has `short_title: Infra failure outcomes`, its review hash is unchanged and
      `spec_lint` passes.
- [x] AC6: SPEC-0638 carries the dated note.

## Test plan

No new test module; each extended module keeps its one tier marker, and
`python3 tools/test_tiers.py --check` must exit 0.

- **Page** (`tests/js/page_logic.test.js`, run by `tests/test_dashboard_page_logic.py`):
  - AC2: a row whose `also_needs` is all in `needs` has no `Also needs` in the panel; a row with
    one repeated and one new id shows only the new one. Adjust the existing `Also needs` case if
    its data repeats an id.
  - AC3: on the lane-assignment case (one closable, one waiting, one childless card) the lane's
    count line reads `1 project, 1 waiting, 1 not ready`; with only closable cards it reads the
    project count alone; with none closable it starts `0 projects`.
- **Assets** (`tests/test_dashboard_assets.py`):
  - AC1: the 760 px media block holds the `.road-head` grid, the full-width rule for its other
    children and the fold button's column; the wide rules still hide the button.
  - AC4: `.road-panel .road-act:not(:empty)` declares no background or padding; the panel rules
    give the go button, preview and message the colours and focus outlines above.
  - `python3 tools/dashboard_contrast.py` still passes; add any new text and background pair to it.
- **Manual** (AC1, AC3, AC4): serve the dashboard from the worktree over the real data and, in
  light and dark, take screenshots at 390 px and 1500 px and compare them with the mockup. Check
  360 and 760 px for the fold row and no sideways scroll. Select SPEC-0516 (or a row with the same
  overlap) and check `Also needs`. Compare the lane count with the first line. In the panel, reach
  the action button by keyboard, open one preview, then Cancel. Note the results here.
- **AC5:** `python3 tools/spec_lint.py`; `git diff` of the SPEC-0515 file shows one changed line.
- **AC6:** inspect the SPEC-0638 diff.
- **Regression guard:** `python3 tools/affected_tests.py --run uv run pytest -q`.

### Test record (2026-12-23)

- Automated: `tests/test_dashboard_assets.py` and `tests/test_dashboard_page_logic.py` 40 passed;
  `python3 tools/affected_tests.py --run uv run pytest -q -n 4` 2756 passed, 3 skipped;
  `tools/dashboard_contrast.py` passes (no new colour pair: all are already listed);
  `tools/test_tiers.py --check` exits 0; `spec_lint` passes. The full suite is left to gating.
- AC5: the SPEC-0515 diff is one line and its `review_hash` equals the one before. AC6: the
  SPEC-0638 diff adds only the note.
- Manual: the worktree's dashboard on a loopback port over the real data, driven in headless
  Chromium, light and dark.
  - 360, 390, 760 px: all six lanes have the 44 px fold button on the name's row, flush right; the
    other head lines span the head; no sideways scroll, also with a 115-character stand-in name.
    At 1500 px the button is hidden. The 390 px view matches the mockup except that our button is
    bordered, as before.
  - SPEC-0516: `Waits for` lists 0510 and 0511 and there is no `Also needs` line.
  - The lane reads `7 projects, 1 waiting`; the first line says 7 projects.
  - SPEC-0506: the go button was reached with Tab, the preview opened with Enter, Tab reached
    Confirm and Cancel, and Cancel returned the focus to the go button. Confirm was not pressed.
    The focus ring was visible on each. No refusal or apply was produced: the `err`, `ok` and
    `warn` message surfaces and rings were checked by computed style on stand-in nodes.

## Rollout / migration

1. `app.css`, `app.js` and their tests.
2. The SPEC-0515 `short_title` line.
3. Add to the Context of SPEC-0638, without other edits:
   `Note (date): the phone lane head, the panel's Also needs line and action area, and the Ready to
   close count were changed by SPEC-0639.`

All ships in one change. There is no data migration; a browser gets the new page on reload, and a
dashboard process must be restarted to serve it.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status and date).

## Open questions

None.
