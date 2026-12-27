---
id: SPEC-0709
title: "Roadmap: project buttons, headings and epic labels as approved"
short_title: "Roadmap look as approved"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
milestone: "M9: agentic workflow"
tags: [dashboard]
kind: feature
parent: SPEC-0676
source_idea: IDEA-1726
depends_on: [SPEC-0690, SPEC-0706]
---

## Context

The human approved the captures in [docs/design/project-identity](../design/project-identity/README.md).
SPEC-0690 and SPEC-0706 built the page's data, lanes, key, ideas and hover card, and left the rest of
the look out as non-goals. Beside the captures, the live page had: the selector as small tags under
the first line, weak project headings, epics without a number or started counts, `Epics to close`
open, `not recorded` as a project name, and idea chains folded and listed above real work.

## Goals / Non-goals

**Goals**
- The roadmap looks like `roadmap-all.png` and its sister captures, on the live data.

**Non-goals**
- The number words of a block (`idea not recorded`), the hover card, the ideas group and the panel.
- Any other page.

## Decision

Draw the page as in the captures. This amends SPEC-0690 (selector, headings, epic heads, closing
lane) and drops SPEC-0706's folding of idea chains, which the captures do not have. Both stay `done`.

## Design

- **Selector** (`static/app.js` `paintNav`): above the first line. One bordered button per project in
  its stored color, filled when chosen; muted for a project with no item. Buttons keep the page's
  44 px target; the captures have 36 px. The phone keeps its native select.
- **Heading:** a thick rule and a large tag. The project without a name reads `No project`; its route
  and data name stay `not recorded`.
- **Epic head:** `Epic <id>` above the name; the bar has a striped part for started members, and a
  second line reads `n started, m not started`. `map.epics[]` gains `started`: the items of the epic
  that are started, never more than its unfinished members (`roadmap_map.py`).
- **Lanes:** `No epic` reads `Not part of an epic`; `No dependencies` reads `n items, in no order` in a
  dense grid; a block's epic note carries the count that the epic's card shows. Within one heat, lanes that are only ideas come
  last. Idea chains are drawn in All projects too.
- **Epics to close:** one line with `Show` at every width, its count reading `n epics ready`.

## Alternatives considered

- **Keep idea chains folded in All projects:** a shorter page, but not what was approved, and the
  order between ideas was the point of the map.

## Acceptance criteria

- [x] The selector is above the first line, with a button per project in its color.
- [x] Each project has the heading rule and large tag; the nameless project reads `No project`.
- [x] An epic head shows its id, finished, started and not started counts, and a striped started part.
- [x] `Epics to close` is one line until shown; idea chains are drawn, after the other lanes of
      their heat.
- [x] No sideways page scroll at 1440 and 390 px, light and dark; the contrast tool passes.

## Test plan

- `tests/js/page_logic.test.js` (via `tests/test_dashboard_page_logic.py`): selector place, classes and
  names; epic head words and bar parts; closing fold; idea lanes' order and drawing; the count words.
- `tests/test_roadmap_map.py`: `started` of an epic.
- `tests/test_dashboard_assets.py`, `tests/test_dashboard_tokens.py`, `tests/test_dashboard_layout.py`,
  `tests/test_dashboard_roadmap.py` and `python3 tools/dashboard_contrast.py`.
- Manual: the changed page on the live data beside the captures, 1440 and 390 px, light and dark.

### Test record (2026-12-26)

- On the worker (GATEJOB-5169): the eight dashboard and roadmap modules of this plan and
  `tests/test_dashboard_roadmap_actions.py`, `tests/test_roadmap_view.py` pass. After it, the epic note's count
  was changed to the card's; `tests/js/page_logic.test.js` then passed whole (203).
- `python3 tools/dashboard_contrast.py` exits 0.
- Manual: this tree's page on the live data (read-only), beside the captures: All, Meta-Tools and the
  phone in light, boardwright in dark. No sideways scroll. `tests/test_dashboard_layout.py` covers the
  other combinations.

## Rollout / migration

The static page and one added key in the roadmap document. A document without `started` shows none.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed.
- [x] No regressions.
- [x] Spec body matches what shipped.
- [x] `docs/LEDGER.md` updated.
