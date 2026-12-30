---
id: SPEC-1006
title: "Decision text in the Findings panel keeps off the panel's edge"
short_title: "Findings panel decision inset"
status: done
owner: user
created: 2026-12-30
updated: 2026-12-30
source_idea: IDEA-2555
parent: SPEC-0865
kind: feature
tags: [dashboard]
---

## Context

On the run page (`#/c/<campaign>`), the Findings panel lists finding rows, then "Other pictures"
and "Decisions" as entries (`paneList` in `src/nightwright/agentic/dashboard/static/app.js`,
SPEC-0994). Seen live on 2026-12-30 (desktop 1440x860, light): the title and reason of a decision
start at the panel's very edge.

Measured in headless Chromium, as the distance from the panel card's outer edge (its 1px border
included) to the content:

| Content | 1440x860 | 390x844 |
|---|---|---|
| Panel heading | 13px | 13px |
| Group heading ("Decisions, 1") | 9px | 9px |
| Finding row (severity mark) | 9px | 1px |
| Decision title and reason | 1px | 1px |
| Decision picture and metadata, left | 19px | 19px |

`.pane-entry` in `app.css` has no side padding, and `.pane-strip` indents pictures and metadata by
1.1rem, which lines up with nothing in an entry. `.pane-meta` also has `max-height: 4.5rem;
overflow-y: auto`, so longer metadata scrolls in a small box of its own inside the scrolling panel,
with two scrollbars side by side.

## Goals / Non-goals

**Goals**
- The text of a panel entry (a decision, or an "Other pictures" entry) has the finding rows' left
  and right inset, on desktop and on a phone.
- An entry's pictures and metadata start where its text starts.
- Metadata in the Findings panel is shown in full, with no scroll box of its own.

**Non-goals**
- Moving or resizing finding rows, group headings, the panel heading or the panel. On a phone the
  finding rows stand at the card's border (1px); they are not decision text and stay as they are.
- The left indent of the pictures and metadata under a finding row.
- Pictures and metadata outside the Findings panel: the questions on the home page and the idea
  and spec pages.
- A mockup approval. The human said none is needed.

## Decision

Entries in the Findings panel get an 8px inset on the left and on the right, at every width. That is
what the finding rows have on desktop and what the group headings have on both. An entry's pictures
and metadata drop their own left indent, so they start with the text. Metadata anywhere in the
Findings panel is shown in full.

On a phone the finding rows have no side padding of their own, so copying them there would leave the
text on the edge, which is the fault being fixed. The desktop inset is used at both sizes.

```nw-picture
part: Dashboard
picture: none
```

## Design

Only `src/nightwright/agentic/dashboard/static/app.css` changes. No markup, script or server data
changes. Every new rule is scoped to `#drill-pane`, so the other users of the same classes keep
their looks.

- `#drill-pane .pane-entry`: `padding-left` and `padding-right` of 8px. The vertical padding stays.
- `#drill-pane .pane-entry .pane-strip`: `padding-left: 0`.
- `#drill-pane .pane-scroll:not(.item-body) > .pane-strip` (the strip under a finding row in the
  list): `padding-right: 8px`, so that metadata now shown in full does not run to the panel's edge.
  Its left indent stays. The picture strip of an opened item (`.item-body`) keeps its insets.
- `#drill-pane .pane-meta`: `max-height: none; overflow: visible`. The panel's own list scrolls.
  This also covers the metadata of an opened item in the same panel.

SPEC-0994 introduced these strips. This spec changes only their insets and the metadata height in
the Findings panel.

## Alternatives considered

- **Fold the metadata to one line that opens** - the idea allows it, but it adds a control and a
  state that must survive redraws. The panel already scrolls.
- **Give the finding rows on a phone the same 8px** - it moves the rows, which the idea does not
  ask for.
- **Use the panel heading's 12px inset** - the idea names the finding rows.

## Acceptance criteria

Insets are measured in a browser at 1440x860 and 390x844, from the outer edge of the Findings card
to the content, with a tolerance of 0.5px.

- [x] The title and reason of every decision entry and every "Other pictures" entry start 9px from
      the card's left edge (1px border and 8px inset) and end at least 9px from its right edge, at
      both sizes. At 1440x860 that left position equals the one of a finding row's severity mark.
- [x] The first picture and the metadata of an entry start at the same left position as its title,
      and the metadata ends at least 9px from the card's right edge.
- [x] With six metadata keys, every `.pane-meta` in the Findings panel is as high as its content
      (`scrollHeight` equals `clientHeight`), in an entry and under a finding row.
- [x] Metadata under a finding row ends at least 9px from the card's right edge and keeps its left
      indent.
- [x] The panel heading, group headings and finding rows stand where they did: 13px, 9px and, for
      the severity mark, 9px at 1440x860 and 1px at 390x844.
- [x] The page does not scroll sideways at either size, also with a long reason and a long metadata
      value without spaces.
- [x] In an opened item with stored pictures, the picture strip still has no left or right padding
      of its own (computed `0px` on both sides), at both sizes.

## Test plan

- **Automated tests:** extend `tests/test_dashboard_layout.py` (it keeps its one `fast` tier
  marker) with a headless Chromium test of the campaign page at 1440x860 and 390x844, using the
  `framed` helper. The campaign document has two findings, one of them with stored metadata of six
  keys, one "Other pictures" entry and one decision with a picture, six metadata keys, a long
  reason and a value without spaces. The test also opens an item that has stored pictures and reads
  the padding of its picture strip. It asserts every acceptance criterion. The test must run, not
  skip, on the box where it is verified.
- **Manual verification:** none.
- **Regression guard:** the other tests of `tests/test_dashboard_layout.py` and
  `tests/test_dashboard_page_logic.py` pass unchanged. `python3 tools/test_tiers.py --check` exits
  0.

### Test record (2026-12-30)

- On a worker (`nw gate test`, GATEJOB-6119): `uv run pytest -q -rs tests/test_dashboard_layout.py
  tests/test_dashboard_page_logic.py` passed.
- GATEJOB-6121: the new test ran at both sizes (2 passed, none skipped), and both cases failed with
  the new `app.css` rules removed from the worker's checkout.
- `python3 tools/test_tiers.py --check` exits 0.
- The affected tests were left to gating.
- AC1 to AC7: `tests/test_dashboard_layout.py::test_the_findings_panels_entries_keep_off_its_edges`
  (cases 1440x860 and 390x844).

## Rollout / migration

A stylesheet change with no stored data. It is live once the dashboard serves the new `app.css`.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass and the project's gates pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
