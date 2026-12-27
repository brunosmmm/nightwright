---
id: SPEC-0752
title: Roadmap boxes word waits without campaign ids
short_title: "Plain waiting text on roadmap boxes"
status: proposed
owner: user
created: 2026-12-27
source_idea: IDEA-1804
parent: none
kind: feature
---

## Context

Seen on 2026-12-27 on `#/roadmap/Meta-Tools`: a queued box reads `blocked: waiting on
IDEA-1790-20261227-4dbf (after: campaign IDEA-1790-20261227-4dbf is ...`, although an arrow or a
`Waits for` line on the box already shows that wait. A running box reads `Running: spec_review`.

Both come from `src/nightwright/agentic/dashboard/static/app.js`:

- `marks()` adds `"blocked: " + r.blocked_by.join("; ")` to a row's box, epic head, card and side
  panel. `blocked_by` holds the queue's own texts (`queue.after_whys` and the dependency
  texts), which name campaign ids.
- `campaignWords()` and `blockState()` only lower-case the campaign state, so `_` stays.

## Goals / Non-goals

**Goals**
- A wait that the roadmap already shows is not said a second time.
- The waiting text on the roadmap page shows no campaign date-and-hex suffix.
- A running state reads as words.

**Non-goals**
- `nw queue roadmap` text, `--json`, `GET /api/roadmap` and the `blocked_by` strings do not
  change: the CLI has no arrows, and other readers parse those strings.
- Other dashboard pages (queue list, campaign page) are not changed.
- The label of a box that is a campaign with neither an idea nor a spec stays its full id, as do
  wait lines that name such a box: that id is its only name.

## Decision

On the roadmap page, a `blocked_by` entry that is an ordinary wait (it starts `waiting on `) is
dropped when the box already shows a wait (an arrow or a `Waits for` line). When the box shows
none, the entry reads `Waits for <number>`. Every other blocked text is kept, because it reports a
problem that an arrow cannot, with campaign ids cut to their number. Running states show spaces
instead of underscores.

## Design

All changes are in `src/nightwright/agentic/dashboard/static/app.js`.

**Short ids.** A helper `shortIds(text)` cuts the campaign suffix from every campaign id in a
text: `/\b([A-Z][A-Z0-9_]*-\d+)-\d{8}-[0-9a-f]{4}\b/g` becomes `$1`
(`IDEA-1790-20261227-4dbf` → `IDEA-1790`; the format is `store.new_campaign_id`).

**Marks.** `marks(r, parts, waitShown)` takes whether the caller shows a wait:

| Caller | `waitShown` |
|---|---|
| block (`paintBlock`) | `hasWaits(b)` |
| epic head (`paintEpic`), card (`paintCards`) | `r.needs.length > 0` |
| side panel | `r.needs.length > 0`, or `b` is set and `hasWaits(b)` |

`blocked_by` is split in two:

- Ordinary waits, entries starting `waiting on `: nothing when `waitShown`. Otherwise one mark
  `Waits for A, B`, each name being the token after `waiting on ` passed through `shortIds`,
  without repeats.
- All other entries (`after X: campaign X abandoned`, `after X: idea not found`, `X not found`,
  `superseded; waiting on …`): the mark `blocked: …` as today, joined with `; `.

The whole list `marks()` returns is passed through `shortIds`, so a park reason, hold line or
note on the roadmap shows no suffix either.

**Wait lines.** `w.ref` and `w.why` of `other_waits` go through `shortIds` wherever the roadmap
prints them: the block's `Waits for` line, the side panel and the `Waits for: ` tip.

**State words.** One helper `runningWords(state)` returns `"Running: "` plus the state in lower
case with `_` replaced by spaces. `campaignWords()` and `blockState()` both use it, so
`SPEC_REVIEW` reads `Running: spec review`.

## Alternatives considered

- **Reword `blocked_by` in `queue.py`** — the conductor's quiet stream, `waiting_on_ids` and the
  CLI depend on those strings.
- **Drop the whole `blocked:` mark** — an abandoned or unknown prerequisite would no longer be
  explained on the box.
- **Always show `Waits for …` as text** — it repeats the arrow, which is the complaint.

## Acceptance criteria

- [ ] A block with a wait (in `needs`, `remote_waits` or `other_waits`) whose row has only
      `waiting on …` entries in `blocked_by` shows no `blocked:` mark and no `waiting on` text.
- [ ] A block with no wait whose row has `blocked_by` `waiting on IDEA-1790-20261227-4dbf (after:
      campaign IDEA-1790-20261227-4dbf is QUEUED)` shows the mark `Waits for IDEA-1790`.
- [ ] An entry `after IDEA-1790: campaign IDEA-1790-20261227-4dbf abandoned` still shows, as
      `blocked: after IDEA-1790: campaign IDEA-1790 abandoned`, also next to a shown wait.
- [ ] The epic head, the card and the side panel follow the same rule as the block, with the
      `waitShown` values in the Design table.
- [ ] A park reason, hold line or note that contains a campaign id shows without its suffix.
- [ ] An `other_waits` entry whose `ref` is a campaign id shows without its suffix in the block's
      `Waits for` line, the side panel and the `Waits for: ` tip.
- [ ] A running row and a running block without a row in state `SPEC_REVIEW` read
      `Running: spec review`.
- [ ] `nw queue roadmap` text and the `GET /api/roadmap` document are unchanged.

## Test plan

- **Automated tests:** add `roadmap: SPEC-0752 …` cases to `tests/js/page_logic.test.js`, run by
  `tests/test_dashboard_page_logic.py::test_page_logic_under_node`, using the file's `mkDoc`,
  `mkRow` and `epicRow` helpers:
  - block with a shown wait and ordinary `blocked_by` entries: no `blocked:` or `waiting on` text;
  - block without a shown wait: exactly the mark `Waits for IDEA-1790`, and two entries for the
    same number give it once;
  - mixed list: the abandoned entry stays with short ids, the ordinary one follows the rule;
  - epic head, card and side panel, each with and without a wait;
  - a hold line and an `other_waits` ref with a campaign id (block, panel, tip);
  - `SPEC_REVIEW` on a row's block and on a block without a row.
- **Regression guard:** `uv run pytest tests/test_dashboard_page_logic.py
  tests/test_roadmap_view.py tests/test_dashboard_roadmap.py`. The existing marks case
  (`blocked: a; b`) and the CLI text assertion (`blocked: waiting on SPEC-0001`) stay unchanged
  and pass. No new `tests/test_*.py` module.
- **Manual verification:** N/A — the node tests read the painted text of each surface.

## Rollout / migration

Static page script only; no data moves. The new text shows once the dashboard serves the merged
`app.js`.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass (`uv run pytest`).
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
