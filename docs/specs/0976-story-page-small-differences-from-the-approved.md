---
id: SPEC-0976
title: "Story page: small differences from the approved mockup"
short_title: "Story page fixes"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2364
parent: SPEC-0865
kind: feature
tags: [dashboard]
depends_on: [SPEC-0973]
---

## Context

The live story page ([SPEC-0973](./0973-visits-the-main-page-line-and-the-story-page.md)) was compared on
2026-12-29 with the approved mockup (branch `story-mockup`, commit `fe6d9673`, `docs/design/story-page`).
Six differences were found. The causes in the code:

1. **"Close" breaks.** `#story` sets `overflow-wrap: anywhere` and `.st-close` may shrink in the flex row
   `.st-ph`, so a long headline squeezes the word into "Clos" and "e".
2. **The chosen tab is black or white.** `/api/story` serves the project color slot as 0 to 7
   (`project_colors.slots`), but `dashboard/static/story.js` builds the class `pj-s<slot>`. The classes are
   `pj-s1` to `pj-s8` (`app.js` adds 1). Slot 0 matches no rule, and every other project gets the color of
   the slot before it.
3. **Items take more room.** The global rule `a, button, summary { min-height: 44px; }` makes the row with an
   item's name 44px tall. In the mockup the name is plain text and the row is one line.
4. **"no spec".** `stories._item` names an item without idea and spec just `no spec`, also a merge request.
5. **Long opening.** Nothing limits the length of the opening sentence (38 words in the first real week).
6. **"nw was not starting new work 234 times."** `story_facts._sentence` counts every runner stop and drain.
   In the week before this spec the runner journal holds 242 restarts for new code and 3 other stops.

## Goals / Non-goals

**Goals**
- The six differences above are gone.

**Non-goals**
- Any other change to the story page, and any change to the System page.
- Rewriting stories that are already kept. A kept story is replaced when it would be today.
- A new mockup. The changes restore the approved one.

## Decision

Fix all six in place. For the sixth, planned restarts (for new code, or by `nw queue restart`) are left out
of "What went wrong" when they finish within 10 minutes. A planned stop that lasts longer, and stops that nw
did not plan, are counted as before. The opening sentence is asked for with at most 20 words and refused with
more than 25.

## Design

```nw-picture
part: Dashboard
picture: none
```

**1. Close** (`dashboard/static/app.css`): `#story .st-close` gets `flex: none` and `white-space: nowrap`;
`#story .st-ph h2` gets `min-width: 0`, so the headline is what wraps.

**2. Tab color** (`dashboard/static/story.js`, `drawTabs`): the class is `pj-s` + (`slot` + 1). The served
value stays 0 to 7. The existing CSS then fills the chosen tab with the project's color. The layout test
fixtures give 0-based slots.

**3. Item spacing** (`app.css`): the name link in `.st-id` keeps a 44px tap target but takes only one text
line of layout: `position: relative`, `min-height: 44px` and a negative block margin that cancels the excess
(`margin-block: calc(0.7em - 22px)` at a line height of 1.4). `#story .st-ph` gets `z-index: 1`, so items
scrolling under the sticky headline do not paint over it. The rule applies to the item entry wherever it
is drawn (a chosen story, and the list of a project without a story).

**4. Merge request names** (`stories.py`, `_item`): the name stays `<idea> / <spec or "no spec">`. For a
campaign with `kind: merge` that has no idea from its record or state:

- its idea is the one `IDEA-<n>` named in `merge.branch` and `merge.note`, when together they name exactly
  one distinct id; the name is then `IDEA-<n> / no spec`;
- otherwise, and when it has no spec either, the name is `merge request, no spec`.

**5. Opening sentence** (`stories.py`): `INSTRUCTIONS` says "`opening` is one sentence of at most 20 words
about the whole period. It never says the number of items." `refusal` returns `the opening is over 25 words`
for an opening of more than 25 words, counted by `split()` like headlines. The one retry and the `failed`
state after a second refusal are unchanged.

**6. Planned restarts** (`story_facts.py`, `system_timeline.py`):

- A `runner` record is planned when its `why` is `code changed` or `code_changed`, or when it carries
  `planned: true`.
- A planned `stopped` record is left out only while it is at most 10 minutes long, measured to its end, or to
  now while it is open. A longer one is counted as any other stop: the restart did not finish. A planned
  `draining` record is left out however long it lasts, because the runner keeps admitting work while it drains.
- The length is that of the record's own `start` and `end`, not of its part inside the period, so `_sentence`
  also gets `now`. It returns None for a record that is left out, which then adds neither a count nor a time
  span. Records already stored for code restarts are judged the same way at once.
- `system_timeline._journal_row` sets `planned: true` on the `stopped` record it opens for a `stop` row for
  which `_is_restart` is true (this covers `nw queue restart`, whose stop row does not say so). `what` and
  `why` are unchanged, so the System page reads the same. The key must reach the callers of `TL.periods`.
- A silent restart, a crash of a running runner and any other stop are not planned. The sentence stays
  "nw was not starting new work <times>." and counts only those; with none it is absent.
- A `nw queue restart` recorded before this change, or read only after a later restart replaced the restart
  plan, is counted as before.

## Alternatives considered

- **Say the total time and reason of the restarts** — the idea allows it, but a restart for new code is
  normal work, not something that went wrong.
- **Serve the color slot as 1 to 8** — the other pages get 0 to 7 from the same function.
- **Drop the 44px tap target on the item name** — matches the mockup, but makes the link hard to tap on a
  phone.

## Acceptance criteria

- [x] With a chosen story whose headline is long, at 1440×900 and at 390×844, "Close" is on one line.
- [x] The chosen project tab is filled with the project's color and every tab's border has it: a project
      served with slot 0 uses `--pj-1`, one with slot 7 uses `--pj-8`.
- [x] In an item entry the row with the name is at most 24px tall in the layout, the paragraph below starts
      at most 4px under that row, and the name link's box is still at least 44px tall.
- [x] While the items of a chosen story scroll, the headline and "Close" stay on top and "Close" can be
      clicked.
- [x] A merge request with no idea and no spec is named `merge request, no spec`; one whose branch or note
      names exactly one idea is named `IDEA-<n> / no spec`; other items are named as before.
- [x] The model is asked for an opening of at most 20 words; an opening of 25 words is kept and one of 26 is
      refused.
- [x] Restarts for new code and by `nw queue restart` that finish within 10 minutes add nothing to "What
      went wrong"; a crash of a running runner, a silent restart and another stop are counted in the "not
      starting new work" sentence.
- [x] A planned stop that no runner start ends within 10 minutes is counted in the "not starting new work"
      sentence.
- [x] The System timeline's runner records keep their `what` and `why`.

## Test plan

- **Automated tests** (existing modules, each already has its speed tier marker):
  - `tests/test_dashboard_layout.py`: the tabs test serves slots 0, 1 and 7 and checks classes and computed
    colors; a chosen story with a long headline checks that "Close" is one line at both sizes; the same
    story checks the name row height, the gap below it and the link's 44px box, and, with enough items to
    scroll, that the element at the middle of "Close" is the button.
  - `tests/test_stories.py`: item names for a merge request with no id, with one id in the branch, in the
    note, and with two ids; the instruction text; openings of 25 and 26 words.
  - `tests/test_story_facts.py`: a planned `stopped` record of 10 minutes or less (`why` `code_changed`, or
    `planned: true`) gives no sentence; a longer one, closed or still open, is counted; a `draining` record
    with `why` `code changed` gives none however long; `silent restart`, a crash and `signal` are counted; a
    span that is left out does not join or lengthen a counted one.
  - `tests/test_system_timeline.py`: a stop named by the restart plan yields `planned: true` with the same
    `what` and `why`, also through `periods`; a stop without a plan does not.
- **Manual verification:** none before merge.
- **Regression guard:** the four modules above pass, `python3 tools/test_tiers.py --check` exits 0, and the
  project's gates pass.

### Test record (2026-12-29)

- `uv run pytest -q tests/test_stories.py tests/test_story_facts.py tests/test_system_timeline.py`: 214 passed.
- `nw gate test --cmd 'uv run pytest -q tests/test_dashboard_layout.py'` (GATEJOB-5731, on a worker): passed.
  With only the `z-index` of `.st-ph` removed, `test_close_item_rows_and_the_sticky_headline` failed at both
  sizes (GATEJOB-5734); the line was restored.
- `python3 tools/test_tiers.py --check`: exit 0. The affected tests were left to gating.
- After the first gate run, `tests/test_system_map.py`'s copy of the record list got the new `System period`
  field. `uv run pytest -q tests/test_system_map.py tests/test_stories.py tests/test_story_facts.py
  tests/test_system_timeline.py`: 387 passed; `python3 tools/system_map.py`: OK.
- By criterion (`layout` = `tests/test_dashboard_layout.py`, `stories` = `tests/test_stories.py`,
  `facts` = `tests/test_story_facts.py`, `timeline` = `tests/test_system_timeline.py`):
  - AC1: layout::test_close_item_rows_and_the_sticky_headline
  - AC2: layout::test_the_page_opens_by_address_with_tabs_and_periods
  - AC3: layout::test_close_item_rows_and_the_sticky_headline
  - AC4: layout::test_close_item_rows_and_the_sticky_headline
  - AC5: stories::test_a_merge_request_is_named_by_the_one_idea_it_mentions,
    stories::test_another_campaign_is_not_named_from_merge_text,
    stories::test_items_are_the_merged_campaigns_of_each_project_and_period
  - AC6: stories::test_the_call_gets_only_the_numbered_summaries_and_the_period,
    stories::test_an_opening_of_25_words_is_kept_and_one_of_26_is_refused
  - AC7: facts::test_a_planned_stop_counts_only_when_it_lasts_over_ten_minutes,
    facts::test_a_planned_drain_is_left_out_however_long,
    facts::test_an_unplanned_stop_is_counted_however_short,
    timeline::test_a_stop_of_a_planned_restart_is_marked
  - AC8: facts::test_a_planned_stop_counts_only_when_it_lasts_over_ten_minutes,
    facts::test_an_open_planned_stop_is_measured_to_now
  - AC9: timeline::test_a_stop_of_a_planned_restart_is_marked,
    timeline::test_runner_periods_with_start_end_and_why

## Rollout / migration

No data moves. The running dashboard serves the change after its usual restart.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
