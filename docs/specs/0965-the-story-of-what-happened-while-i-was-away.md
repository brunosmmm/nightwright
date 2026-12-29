---
id: SPEC-0965
title: Write and keep a story of what finished in a period
short_title: "Stories of what finished in a period"
status: done
owner: user
kind: feature
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2261
parent: none
depends_on: [SPEC-0906, SPEC-0961]
---

## Context

After a night of queue work the number of finished items is overwhelming, and the list of delivered
items does not tell what happened. [SPEC-0906](./0906-keep-one-short-plain-summary-of-every-finished.md)
and [SPEC-0961](./0961-summarize-newly-merged-items-automatically.md) now keep one short plain
summary per merged item. Nothing yet groups them for a period of time.

The human approved the look and behavior of a main-page line and a story page (ESC-0151, option 1,
"build it as shown"): branch `story-mockup`, commit `fe6d9673`, `docs/design/story-page`. This spec
is the first of two parts: the stories and their data. The line and the page are under
*Split remainders*.

A test on 24 items (night) and 317 items (week) chose Sonnet for the story: Sonnet and Haiku both
placed every item once, but Haiku listed problems fixed in the period as having happened in it.

## Goals / Non-goals

**Goals**
- A story per project and period, grouped by what the items achieved together, each story holding
  its items.
- "Since you left" starts at the human's last visit, not at an agent's or a script's request.
- The dashboard serves the items, the stories and whether the main-page line is due.

**Non-goals**
- The summary per item (SPEC-0906, SPEC-0961, unchanged).
- A story that mixes projects, or periods other than "since you left" and "last 7 days".

## Decision

A new module, `stories`, has Sonnet group the finished items of a project and period into at most
five stories, from their summaries only. A story is written when the dashboard is asked for it,
checked by code, kept, and written again only when something new has finished. New dashboard routes
serve the stories, record visits of a person's browser and keep the line hidden until the next
absence. No page uses these routes until the second part is built.

## Design

```nw-picture
part: Queue
pictures:
  - type: design change
    title: nw can write and keep a story of what finished in a period
    inside: system
    parts:
      - {name: Dashboard, mark: changed, says: "Serves the stories; no page shows them yet", file: src/nightwright/agentic/dashboard}
      - {name: Stories, mark: new, says: "Has Sonnet group the items, checks and keeps it", file: stories.py}
      - {name: Item summaries}
      - {name: Launcher}
    links:
      - [Dashboard, Stories, reads and asks]
      - [Stories, Item summaries, reads]
      - [Stories, Launcher, asks Sonnet]
```

### Visits and periods

`POST /api/story/visit` records a visit of a person's browser. It and a successful phone answer
button (`ntfy_buttons.redeem`) are the only things that record one: a GET, another write route or a
command-line answer never does. When the page sends it is part of the second part.

`<data_dir>/story/visit.json` holds `last_seen`, `away: {from, to}` and `hidden`. A visit that comes
at least `min_away_hours` (2) after `last_seen` sets `away` to `[last_seen, now]`; every visit sets
`last_seen`. One record serves all of the user's devices.

The two periods are **away**, from `away.from` to now, and **week**, the last 7 days. With no `away`
yet, there is only the week.

### Items

The items are the merged campaigns of `item_summaries.items` whose merge time is in the period,
per project. A project with none is left out. For each item: id, name `IDEA-n / SPEC-n` (or
`no spec`), merge time, the summary's `before`, `now` and `trouble`, else the title.

### The story

The call is built like `item_summaries.request` (read-only, no tools, empty directory, JSON schema,
Claude runner, `NW_AGENTIC_RUNNER` overriding it). Input: each item with an `ok` summary as a number
from 1 with `before`, `now`, `noticeable`, `trouble` and merge time, the period's kind and length.
Nothing else is given: no spec, no code, no records. The given texts are marked as data.

The answer is `{opening, stories: [{headline, text, items}], smaller: {text, items}}`. The
instructions say: group by what the items achieved together; at most five stories; every item in
exactly one list, the rest in `smaller`; headlines of at most 9 words; an opening sentence without
the number of items; `before` describes what was wrong earlier, so a problem fixed in the period is
never told as having happened in it; a period of at most 36 hours names what changed, a longer one
says where the project moved; plain American English, no ids, file names or code names.

Code refuses an answer when a number is missing, repeated or unknown, there are more than five
stories, a headline is over 9 words, a story's headline or text or the opening is empty,
`smaller.text` is empty while `smaller.items` is not, the opening holds a digit, or a text holds a
code-like token (the rule of `item_summaries.refusal`). A refused answer is asked once more. A
second refusal stores `failed` for that item set, and nothing is asked again until the item set
changes. A call that fails as a whole stores nothing.

Items without an `ok` summary are not sent; nw adds them to the smaller items. A period with no
item that has an `ok` summary gets no call.

### Keeping, asking and limits

One file per project and period, `<data_dir>/story/<project>.<away|week>.json`, holds the answer
with item ids, the ids sent, the period's start, model, cost and status. An away story belongs to
its `away.from`; a new absence needs a new story.

A kept story is **stale** when the period has an item it does not place, or an item now has an `ok`
summary that was not sent. Items that left the period are dropped from its lists when it is read,
and a story left empty disappears. Nothing else rewrites it.

- `POST /api/story/write {project, period}` starts a daemon thread in the dashboard process when
  that story is missing or stale. A project with a single item gets no call.
- One story call at a time (a lock), and at most one per project and period in 10 minutes. Within
  those 10 minutes a stale story is served with the unplaced items among the smaller items.
- No call starts while `item_summaries.held` gives a reason or when `daily_usd` would be passed;
  spending uses `metered.reserve` / `metered.settle` in `<data_dir>/story/spend.json`; the result is
  passed to `usage_limits.note_run`.
- Settings `agentic.story`: `model` (`sonnet`), `daily_usd` (2.00), `call_usd` (0.50),
  `min_away_hours` (2), `min_items` (3). An unknown key or bad value is reported as a problem and no
  call is made; the defaults of the last two still apply.
- Each call is journaled as `story` with project, period, item count, cost, status and error.

### Routes

All use the dashboard's existing host, origin and identity checks, and the POSTs its CSRF check.

- `GET /api/story` never calls a model and records nothing. It returns `away` (or null), `line:
  {show}`, and per period and project: the items, `single` (one item), the story or null, and its
  state: `ready`, `writing` (a call for it is running) or `none` (no story and none running). It
  also returns the settings problems.
- `POST /api/story/visit`, `POST /api/story/write` and `POST /api/story/hide`.

`line.show` is true only when `away` exists, its period has at least `min_items` finished items over
all projects and `hidden` differs from `away.from`. `hide` stores `hidden = away.from`, so the line
stays hidden until the next absence, on every device.

### Map changes

- `Stories`: Tells what finished in a period, from the item summaries (new part, in `Queue`; owns
  `src/nightwright/agentic/stories.py`; uses `Item summaries: reads`, `Launcher: starts a call`).
  `Dashboard` uses it (`Stories: reads and asks`). Place it in the `_map.yaml` views where the
  drawing needs a place.
- `_records.yaml` already holds its 24 records: join `Phone subscription` and `Phone channel` into
  one record `Phone set-up` (where: `dashboard folder`; their four fields), and add the record
  `Story` (where: `data folder`; fields: `project and period`, `sentences and their items`,
  `model and cost`, `your last visit and time away`, `spend today`), the link
  `[Story, Queue item, tells about]` and the places in `rows`.

## Alternatives considered

- **Write stories from the runner before anyone asks** — pays for stories nobody reads.
- **Record a visit on every GET** — agents and scripts would end the absence.
- **Haiku for the story** — told fixed problems as having happened in the period.

## Acceptance criteria

- [x] Only `POST /api/story/visit` and a successful phone button change `last_seen`; `GET
  /api/story`, a page GET and the other story routes do not. The POSTs without a valid CSRF token
  are refused.
- [x] A visit at least `min_away_hours` after the last one sets the absence from the earlier time; a
  sooner one leaves it unchanged.
- [x] `line.show` is true only with an absence and at least `min_items` finished items, and after
  `hide` stays false until the next absence.
- [x] Items per project and period come from the merged campaigns; no story mixes projects; a
  project with nothing finished is left out; a project with one item is marked `single` and makes no
  call.
- [x] The call gets only the summaries, numbered, with the period, and the instructions hold every
  rule listed under *The story*.
- [x] An answer that breaks a check is asked once more, and a second refusal stores `failed` until
  the item set changes. An answer with no smaller items and an empty smaller text is accepted. Every
  item of the period is in exactly one list of a served story.
- [x] A kept story is not asked again while nothing new finished or was summarized; items that left
  the period are not listed.
- [x] No call is made by a GET, during a usage limit, past `daily_usd`, more than once in 10 minutes
  per project and period, or with bad settings; each call is journaled with its cost.
- [x] `GET /api/story` says `writing` while a call runs, `ready` with a story and `none` otherwise,
  with the items in each case.
- [x] The system map and `_records.yaml` hold the changes above and `python3 tools/system_map.py`
  exits 0.

## Test plan

- **Automated tests:**
  - New `tests/test_stories.py`, one module marker `pytestmark = pytest.mark.fast`, with the fake
    runner and a temporary data dir: periods and the absence rule; items per project; the prompt's
    content and instructions; each refusal rule, the accepted answer with `smaller: {text: "",
    items: []}`, the single retry and `failed`; items without a summary; staleness and dropped
    items; the single-item project; the 10-minute spacing, usage holds, daily limit, settings,
    failed call and journal.
  - New `tests/test_dashboard_story.py`, one module marker `pytestmark = pytest.mark.fast`: the
    routes over a test server (GET records no visit and calls no model, visit, hide, write, CSRF
    refusal, the phone button's visit, the three states, `line.show`).
  - `tests/test_system_map.py`: update its expected parts and records.
  - `tests/test_dashboard_layout.py -k "repositorys_map or stored_data"`: the map still draws.
- **Tiers and map:** `python3 tools/test_tiers.py --check` and `python3 tools/system_map.py` exit 0.
- **Manual verification:** none before merge.
- **Regression guard:** the project's gates pass.

### Test record (2026-12-29)

- `uv run pytest -q tests/test_stories.py tests/test_dashboard_story.py tests/test_system_map.py
  tests/test_item_summaries.py tests/test_dashboard_ntfy_buttons.py`: 453 passed.
- On a worker: `uv run pytest -q tests/test_dashboard_layout.py -k 'repositorys_map or
  stored_data'`: passed.
- `python3 tools/test_tiers.py --check`, `python3 tools/system_map.py`: exit 0.
- The affected tests and the other suites were left to gating.

Tests by criterion:

- AC1: `tests/test_dashboard_story.py::test_reads_and_the_other_story_routes_record_no_visit_and_a_get_calls_no_model`,
  `::test_only_a_successful_tap_records_a_visit`, `::test_a_post_without_the_csrf_value_is_refused`
- AC2: `tests/test_stories.py::test_a_late_enough_visit_sets_the_absence_from_the_earlier_time`
- AC3: `tests/test_dashboard_story.py::test_the_line_needs_an_absence_and_enough_items_over_all_projects`,
  `::test_hide_lasts_until_the_next_absence`
- AC4: `tests/test_stories.py::test_items_are_the_merged_campaigns_of_each_project_and_period`,
  `::test_no_story_mixes_projects`, `::test_nothing_finished_is_no_project_and_no_call`,
  `::test_a_single_item_makes_no_call`
- AC5: `tests/test_stories.py::test_the_call_gets_only_the_numbered_summaries_and_the_period`,
  `::test_a_short_absence_is_told_as_such`
- AC6: `tests/test_stories.py::test_each_refusal_rule`, `::test_a_refused_answer_is_asked_once_more`,
  `::test_a_second_refusal_stores_failed_until_the_item_set_changes`,
  `::test_no_smaller_items_and_an_empty_smaller_text_is_accepted`,
  `::test_items_without_a_summary_are_added_to_the_smaller_ones`
- AC7: `tests/test_stories.py::test_a_kept_story_is_not_asked_again_while_nothing_is_new`,
  `::test_items_that_left_the_period_are_not_listed_and_nothing_is_asked`
- AC8: `tests/test_stories.py::test_no_call_starts_while_a_limit_holds`,
  `::test_no_call_passes_the_daily_limit`,
  `::test_a_new_item_is_among_the_smaller_until_ten_minutes_passed`,
  `::test_bad_settings_are_a_problem_and_make_no_call`, `::test_a_refused_answer_is_asked_once_more`
- AC9: `tests/test_dashboard_story.py::test_the_three_states_with_the_items`
- AC10: `tests/test_system_map.py::test_own_map_loads_and_holds_the_named_parts`,
  `::test_the_repositorys_own_list_of_records`

## Rollout / migration

No migration. Nothing is written until the dashboard is asked for a story, and the first recorded
visit only sets `last_seen`.

## Split remainders

- IDEA-2341 — Show what happened while you were away: the main-page line and story page — build the approved
  mockup (branch `story-mockup`, commit `fe6d9673`, `docs/design/story-page`) as shown, on the
  story routes (needs: this).
  Visits: the page sends the visit when it loads or becomes visible and on a trusted pointer, key,
  wheel or touch event, only while the document is visible and `navigator.webdriver` is not true, at
  most once a minute, and before it reads the story data. Tests in `tests/test_dashboard_layout.py`:
  with `navigator.webdriver` overridden to false by an init script, a load and a real click each
  send a visit (at most one a minute); a script-dispatched event and any event while the document is
  hidden send none; under webdriver none is sent.
  Main-page line: on top, with the times, one row per project (project color, name, item count,
  opening sentence, Read) and Hide; a project with one item shows the item.
  Story page: a tab per project, marked when it needs the human; "Since you left" (disabled with no
  absence) and "Last 7 days"; the chart colored by story (half-hours with usage-limit pauses in gray
  up to 36 hours, days beyond); the stories, the smaller items as one row that opens; a story's
  items (a sheet on a phone) with name linking to the run page, time, now, before and trouble; no
  scroll at desktop size; while a story is being written the page says so and shows the plain list,
  also shown when none can be written. The page asks for a missing or stale story.
  Side area, from nw's records and never from the model. "Needs you": the dashboard's entries of
  that project, each with its Answer button.
  "Decided automatically": one line in the same area with the number of answered escalations of the
  project (`escalations.list_all(cfg, "answered")`) whose answer is `auto` and whose `answered_at`
  is in the period, when there are any. An answer the human later replaced is not counted.
  `inbox.auto_applied_entries` is not used: it stops at 24 hours. A test with an auto answer 3 days
  old counts it in the week period.
  "What went wrong": fixed sentences made by code, from only these records of
  `system_timeline.periods` that overlap the period: `backend`/`limited` (usage limit),
  `usage`/`held` (held to save usage), `runner`/`stopped` and `runner`/`draining` (nw not starting
  work), `resource` low temporary space, disk or memory and `oom_kill`, and `machine` records other
  than an update. A record with a `project` counts only for that project; every other listed record
  counts for all projects, whatever its backend. `settings`, `slots`, `usage`/`level`,
  `runner`/`up` and `main` records give no sentence. A test feeds one record of every kind and
  checks exactly which give a sentence.
  Further sentences: how many items stopped in the period and how many of them went on, items given
  up, and red-base fix items opened in the period (how often the main branch was failing).
  It carries a post-merge check that a real Sonnet story for nw's own project groups its items
  sensibly and does not tell fixed problems as having happened.
- IDEA-2342 — Phone notification with the opening sentence — when the away story is ready, send its opening
  sentence as a phone notification; the human put it later, not in this part (needs: Show what
  happened while you were away: the main-page line and story page)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

### As shipped

- The second asking after a refused answer belongs to the same asking, so it does not wait the
  10 minutes. Both calls reserve their own spend; when the second may not start, nothing is stored.
- The time each story was last asked for is kept in `story/spend.json`, so a dashboard restart does
  not forget it, and a failed call also waits 10 minutes.
- A stale story is served with the unplaced items among the smaller ones until it is rewritten,
  also after the 10 minutes. A story waiting for its turn at the lock is already `writing`.
- `item_summaries` gained `code_like` (the token check of `refusal`), and `request` takes the
  persona, system text and answer schema.
- On the map, `Stories` has its own last row in the `Agent runs` and `Queue` views; in the other
  places tried an arrow ran through a box or two labels overlapped.

## Open questions

None.
