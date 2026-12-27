---
id: SPEC-0752
title: Roadmap boxes word waits without campaign ids
short_title: "Plain waiting text on roadmap boxes"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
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
dropped only when the surface that prints it (block, epic head, card or side panel) already shows
that same target in an arrow or a `Waits for` line. The other ordinary waits read
`Waits for <number>`, also next to a shown wait on something else. Every other blocked text is
kept, because it reports a problem that an arrow cannot, with campaign ids cut to their number.
Running states show spaces instead of underscores.

## Design

All changes are in `src/nightwright/agentic/dashboard/static/app.js`.

**Short ids.** A helper `shortIds(text)` cuts the campaign suffix from every campaign id in a
text: `/\b([A-Z][A-Z0-9_]*-\d+)-\d{8}-[0-9a-f]{4}\b/g` becomes `$1`
(`IDEA-1790-20261227-4dbf` → `IDEA-1790`; the format is `store.new_campaign_id`).

**Marks.** `marks(r, parts, shown)` takes the set of names that the caller's waits stand for:

| Caller | Waits that make up `shown` |
|---|---|
| block (`paintBlock`) | `b.needs`, `b.remote_waits`, `b.other_waits` |
| epic head (`paintEpic`), card (`paintCards`) | `r.needs` |
| side panel | with `b` set: `b.needs`, `b.remote_waits`, `b.other_waits`; else `r.needs` |

The names of each wait, all passed through `shortIds`:

- an id in `needs`: the id, and the `idea_id` and `spec_id` of its target
  (`m.byId.get(project + "\n" + id)`, when the map has it);
- a `remote_waits` entry: its `ref`, and the id, `idea_id` and `spec_id` of its target
  (`m.blocks.get(w.key)`, when the map has it);
- an `other_waits` entry: its `ref`.

`blocked_by` is split in two:

- Ordinary waits, entries starting `waiting on `. An entry's name is the token after
  `waiting on `, passed through `shortIds`. An ordinary wait is dropped only when its name is in
  `shown`; the others make one mark `Waits for A, B` of their names, without repeats.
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

- [x] A block whose row has only `waiting on …` entries in `blocked_by`, each naming a target of
      the block's `needs`, `remote_waits` or `other_waits` (by its id, idea id, spec id or `ref`),
      shows no `blocked:` mark and no `waiting on` text.
- [x] An ordinary wait whose target the surface does not show, such as `waiting on
      IDEA-1790-20261227-4dbf (after: campaign IDEA-1790-20261227-4dbf is QUEUED)` on a block with
      no wait, shows as the mark `Waits for IDEA-1790`.
- [x] A row with `needs` [SPEC-0001] and `blocked_by` entries for SPEC-0001 and IDEA-1790 shows
      `Waits for IDEA-1790` and no second mention of SPEC-0001, on the block, the epic head, the
      card and the panel.
- [x] An entry `after IDEA-1790: campaign IDEA-1790-20261227-4dbf abandoned` still shows, as
      `blocked: after IDEA-1790: campaign IDEA-1790 abandoned`, also next to a shown wait.
- [x] The epic head, the card and the side panel drop an ordinary wait only when its name is in
      their own `shown`, built from the waits in the Design table: a target they do not print stays
      as `Waits for …`.
- [x] A park reason, hold line or note that contains a campaign id shows without its suffix.
- [x] An `other_waits` entry whose `ref` is a campaign id shows without its suffix in the block's
      `Waits for` line, the side panel and the `Waits for: ` tip.
- [x] A running row and a running block without a row in state `SPEC_REVIEW` read
      `Running: spec review`.
- [x] `nw queue roadmap` text and the `GET /api/roadmap` document are unchanged.

## Test plan

- **Automated tests:** add `roadmap: SPEC-0752 …` cases to `tests/js/page_logic.test.js`, run by
  `tests/test_dashboard_page_logic.py::test_page_logic_under_node`, using the file's `mkDoc`,
  `mkRow` and `epicRow` helpers:
  - block whose ordinary `blocked_by` entries all name shown targets (a local need named by its
    idea id, a remote wait, an `other_waits` ref): no `blocked:` or `waiting on` text;
  - block without a shown wait: exactly the mark `Waits for IDEA-1790`, and two entries for the
    same number give it once;
  - mixed waits: a row with `needs` [SPEC-0001] and entries for SPEC-0001 and IDEA-1790, where
    IDEA-1790 is not SPEC-0001's idea, painted on the block, epic head, card and panel: the mark is
    `Waits for IDEA-1790`, and no mark names SPEC-0001;
  - mixed list: the abandoned entry stays with short ids, the ordinary one follows the rule;
  - epic head, card and side panel, each with a shown and with an unshown target;
  - a hold line and an `other_waits` ref with a campaign id (block, panel, tip);
  - `SPEC_REVIEW` on a row's block and on a block without a row.
- **Regression guard:** `uv run pytest tests/test_dashboard_page_logic.py
  tests/test_roadmap_view.py tests/test_dashboard_roadmap.py`. The existing marks case
  (`blocked: a; b`) and the CLI text assertion (`blocked: waiting on SPEC-0001`) stay unchanged
  and pass. No new `tests/test_*.py` module.
- **Manual verification:** N/A — the node tests read the painted text of each surface.

### Test record (2026-12-27)

- `uv run pytest tests/test_dashboard_page_logic.py tests/test_roadmap_view.py
  tests/test_dashboard_roadmap.py`: 110 passed. The node run includes six new `roadmap: SPEC-0752 …`
  cases; the existing marks case and the CLI text assertion are unchanged.
- The affected tests beyond these files were left to gating.
- After review: added a seventh case, for a remote wait named by its target's id, idea id or spec
  id. `uv run pytest tests/test_dashboard_page_logic.py`: 21 passed. The case fails when the
  `remote_waits` target lookup is removed from `shownNames`.

## Rollout / migration

Static page script only; no data moves. The new text shows once the dashboard serves the merged
`app.js`.

### As shipped (2026-12-27)

Three points differ from the Design text, following the spec review:

- `shortIds` removes every match of `-\d{8}-[0-9a-f]{4}(?![\w-])`, the suffix anchor of
  `store._CID_SUFFIX_RE`, so digit-prefixed ids such as `3M-0001-…` are cut too.
- `w.ref` of `remote_waits` also goes through `shortIds` where it is printed (the cross link, the
  tip and the panel, when the target block is not on the map).
- `superseded; waiting on …` arrives inside `waiting on SPEC-X (…)`, so it is an ordinary wait, not
  one of the kept entries.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass (`uv run pytest`).
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
