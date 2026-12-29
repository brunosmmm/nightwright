---
id: SPEC-0970
title: "Tell from nw's records what went wrong while you were away"
short_title: "What went wrong, from nw's records"
status: done
owner: user
kind: feature
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2341
parent: none
depends_on: [SPEC-0965]
---

## Context

[SPEC-0965](./0965-the-story-of-what-happened-while-i-was-away.md) writes and keeps a story of what
finished per project and period, and serves it on `GET /api/story`. The story is written from the
item summaries only, so it does not know what stopped work or how a stop ended.

The human approved the look and behavior of a main-page line and a story page (ESC-0151, option 1,
"build it as shown"): branch `story-mockup`, commit `fe6d9673`, `docs/design/story-page`. Its side
area shows "What went wrong" and what was decided automatically, from nw's records. This spec serves
those facts. It is built first; the visits, the line and the page follow (*Split remainders*).

## Goals / Non-goals

**Goals**
- "What went wrong" and "Decided automatically" come from nw's records, never from a model.
- `GET /api/story` holds what the line and the page need beside the stories.

**Non-goals**
- Any change to a page. The visits, the main-page line and the story page are under
  *Split remainders*.
- How a story is written, checked, kept and limited (SPEC-0965, unchanged).
- The summary per item (SPEC-0906, SPEC-0961).
- The phone notification with the opening sentence (IDEA-2342).

## Decision

A new module, `story_facts`, makes fixed sentences about what went wrong, counts the automatic
decisions and lists the usage-limit pauses, all by code from nw's records. `GET /api/story` serves
them, and the dashboard's handler adds each project's color slot. No page shows them yet.

## Design

```nw-picture
part: Queue
pictures:
  - type: design change
    title: The story data says what went wrong, from nw's records, not a model
    inside: system
    parts:
      - {name: Dashboard, mark: changed, says: "Adds each project's color to the story data", file: src/nightwright/agentic/dashboard}
      - {name: Stories, mark: changed, says: "Adds what went wrong; no page shows it yet", file: story_facts.py}
      - {name: System timeline}
      - {name: Questions}
      - {name: History}
      - {name: Queue}
    links:
      - [Dashboard, Stories, reads and asks]
      - [Stories, System timeline, reads]
      - [Stories, Questions, reads]
      - [Stories, History, reads]
      - [Stories, Queue, reads]
```

### The added fields (`agentic/story_facts.py`)

`stories.document` adds, per period, `to` (now, the period's end) and `pauses`, and per project
`wrong` and `decided_auto`. The dashboard's `GET /api/story` handler adds each project's `slot`
(`project_colors.slots(..., save=False)`); no code of `stories` or `story_facts` calls
`project_colors`. The route still records no visit and calls no model.

A record or event counts in a period when it overlaps it: it starts before `to` and either has no end
or ends after the period's start. A span is `[from, to]`, clipped to the period; `to` is null while
the record has no end.

### Sentences

`wrong` is a list of `{text, spans}`, in the order of the table and then of the event sentences; rows
per backend or machine are sorted by name. Records come from `system_timeline.periods`. A record with
a `project` counts only for that project; every other listed record counts for all projects, whatever
its `backend`. Overlapping or touching spans of one sentence are one span. `<times>` is the number of
those spans: "once", "twice" or "N times".

| Records (`kind`/`what`) | Sentence |
|---|---|
| `backend`/`limited`, per backend | "The <backend> usage limit stopped work <times>." followed by "It still holds." when one has no end, else by "Work went on by itself." ("claude" is written "Claude") |
| `usage`/`held` | "Work was held <times> to save usage." |
| `runner`/`stopped`, `runner`/`draining` (one sentence) | "nw was not starting new work <times>." |
| `resource`/`low_temp` | "Temporary space ran low <times>." |
| `resource`/`low_disk` | "Disk space ran low <times>." |
| `resource`/`low_memory` | "Memory ran low <times>." |
| `resource`/`oom_kill` | "A run was killed for lack of memory <times>." |
| `machine`/`off`, `draining`, `down`, per machine | "Worker <machine> was out of service <times>." |

No sentence comes from `settings`, `slots`, `usage`/`level`, `runner`/`up`, `main`,
`machine`/`updating` or `machine`/`up` records. (`up` is the normal state, so it is not something
that went wrong.)

`pauses` is the spans of all `backend`/`limited` records of the period, merged, with an open one
ending at `to`.

Further sentences, with empty `spans`, from the events (`events.read_since`) of that project whose
time is in the period:

- Campaigns with a `parked` event: "N items stopped in the period. M of them went on." M counts those
  whose current state (`store`) is neither `PARKED` nor `ABANDONED`. For one item: "1 item stopped in
  the period." with "It went on." or "It did not go on."; when M is 0 of several, "None of them went
  on."
- Campaigns with an `abandoned` event: "N items were given up." ("1 item was given up.")
- Campaigns named by `red_main_fix_opened` events: "The main branch was failing: N fix items were
  opened." ("1 fix item was opened.")

A zero count gives no sentence. When the timeline or the events cannot be read, `wrong` is null and
the rest of the answer is served.

### Decided automatically

`decided_auto` is the number of records of `escalations.list_all(cfg, "answered")` of that project
whose `answer.auto` is true and whose `answered_at` is in the period. An answer the human later
replaced is no longer `auto`, so it is not counted. `inbox.auto_applied_entries` is not used: it
stops at 24 hours.

### Map changes

- `Stories`: Tells what finished in a period, and from nw's records what went wrong (uses
  `System timeline: reads`, `Questions: reads`, `History: reads`, `Queue: reads campaigns`; also owns
  `src/nightwright/agentic/story_facts.py`). Place it in the `_map.yaml` views where the drawing
  needs a place.
- `_records.yaml`: no change. Nothing new is stored.

## Alternatives considered

- **Have the model write "What went wrong"** — it does not know how a stop ended; nw's records do.
- **Make the sentences in the page** — the rules would be testable only in a browser.

## Acceptance criteria

- [x] `GET /api/story` carries `to` and `pauses` per period and `slot` (the project's color slot),
  `wrong` and `decided_auto` per project, and still records no visit and calls no model.
- [x] A test with one record of every kind gets exactly the sentences of the table, with none from
  `settings`, `slots`, `usage`/`level`, `runner`/`up`, `main` and `machine`/`updating` or `up`
  records.
- [x] A record with a project counts only there; a record outside the period does not count; spans are
  clipped to the period, overlapping or touching spans count once, and `pauses` holds the usage-limit
  spans.
- [x] The sentences for stopped items (with how many went on), given-up items and red-base fix items
  count only the project's events in the period, and a zero count gives no sentence.
- [x] When the records cannot be read, `wrong` is null and the rest of the answer is served.
- [x] `decided_auto` counts the project's `auto` answers in the period: an auto answer 3 days old
  counts in the week, and one the human replaced does not.
- [x] The system map holds the changes above and `python3 tools/system_map.py` exits 0.

## Test plan

- **Automated tests:**
  - New `tests/test_story_facts.py`, one module marker `pytestmark = pytest.mark.fast`, temporary
    data dir: one record of every kind; project scoping; merged spans, period overlap and clipping;
    `pauses`; the event sentences; unreadable records; `decided_auto` with a 3-day-old auto answer, a
    replaced one and another project's.
  - `tests/test_dashboard_story.py`: `GET /api/story` carries the added fields and still records no
    visit and calls no model.
  - `tests/test_system_map.py`: update its expected parts.
  - Run: `uv run pytest -q tests/test_story_facts.py tests/test_dashboard_story.py
    tests/test_stories.py tests/test_system_map.py`, and
    `uv run pytest -q tests/test_dashboard_layout.py -k "repositorys_map or stored_data"`.
- **Tiers and map:** `python3 tools/test_tiers.py --check` and `python3 tools/system_map.py` exit 0.
- **Manual verification:** none before merge.
- **Regression guard:** the project's gates pass.

### Test record (2026-12-29)

- `uv run pytest -q tests/test_story_facts.py tests/test_dashboard_story.py tests/test_stories.py
  tests/test_system_map.py`: 276 passed.
- On a worker (`nw gate test`, GATEJOB-5705): `uv run pytest -q tests/test_dashboard_layout.py -k
  "repositorys_map or stored_data"` passed.
- `python3 tools/test_tiers.py --check` and `python3 tools/system_map.py` exit 0.
- The affected tests were left to gating.
- AC1: `tests/test_dashboard_story.py::test_the_get_carries_what_went_wrong_and_still_records_and_calls_nothing`
- AC2: `tests/test_story_facts.py::test_one_record_of_every_kind_gives_exactly_the_sentences_of_the_table`
- AC3: `tests/test_story_facts.py::test_a_record_with_a_project_counts_only_there_and_the_rest_everywhere`,
  `::test_a_record_outside_the_period_does_not_count`,
  `::test_spans_are_clipped_and_overlapping_or_touching_ones_count_once`,
  `::test_pauses_are_the_merged_usage_limit_spans_of_every_backend`
- AC4: `tests/test_story_facts.py::test_the_event_sentences_count_the_projects_events_in_the_period`,
  `::test_one_stopped_item`, `::test_several_stopped_items_of_which_none_went_on`,
  `::test_one_item_given_up_and_one_fix_item`, `::test_no_records_and_no_events_give_nothing`
- AC5: `tests/test_story_facts.py::test_unreadable_records_make_wrong_null_only`,
  `::test_gaps_of_the_timeline_do_not_make_wrong_null`,
  `tests/test_dashboard_story.py::test_each_period_is_served_when_the_timeline_cannot_be_read`
- AC6: `tests/test_story_facts.py::test_decided_auto_counts_the_projects_auto_answers_in_the_period`
- AC7: `tests/test_system_map.py::test_own_map_loads_and_holds_the_named_parts`, and
  `python3 tools/system_map.py`

### As shipped

As designed. Two cases the Design does not name: a stopped item whose state cannot be read is not
counted as one that went on, and `pauses` is empty when the timeline cannot be read.

## Rollout / migration

No migration. Nothing new is stored.

## Split remainders

- IDEA-2349 — Visits, the main-page line and the story page — build the approved mockup as shown (ESC-0151, option
  1, "build it as shown"; branch `story-mockup`, commit `fe6d9673`, `docs/design/story-page`:
  `template.html`, `mock.js`, `README.md`) on the story routes; the mockup gives layout and wording,
  its data is hand-made. (needs: this)
  Visits (`static/app.js`): POST `/api/story/visit` when the page loads, becomes visible, and on a
  trusted `pointerdown`, `keydown`, `wheel` or `touchstart` event; only while the document is visible
  and `navigator.webdriver` is not true; at most once a minute per open page. A due visit ends (also
  a failed one) before the story data is read, and the data is read again after each later visit.
  Tests in `tests/test_dashboard_layout.py`: with `navigator.webdriver` overridden to false by an
  init script and a controlled clock, a load and a real click more than a minute later each send one
  visit, a second click within a minute sends none, a script-dispatched event and any event while
  the document is hidden send none; under webdriver none is sent.
  Line (new `static/story.js`, in `assets.ROUTES` and `index.html`): when `line.show` is true, on top
  of the main page on desktop and phone, with "While you were away", the times, one row per project
  of the away period (project color from `slot`, name, item count, opening sentence, Read) and Hide
  (POST `/api/story/hide`; it stays away after a reload). A one-item project shows that item's `now`,
  or its title. A row being written says "The story is being written…"; with no story it shows the
  newest item's `now` or title.
  Story page (`#/story/<project>`, reached from Read or by its address, no new navigation entry): a
  tab per project with its item count, marked when the project needs the human; "Since you left"
  (disabled with no absence) and "Last 7 days"; the opening sentence as heading; the chart colored by
  story (half-hours with the `pauses` in gray up to 36 hours, days beyond); the stories, then the
  smaller items as one row that opens; a chosen story's items beside the list (a sheet on a phone),
  dimming the others in the chart, each with its name linking to the run page, time, now, before and
  trouble. No page scroll at desktop size and no horizontal scroll on a phone.
  Asking: the line and the page POST `/api/story/write` for each story they show of a project with
  two or more items; a one-item project asks for none. After asking, the page reads `GET /api/story`
  again when the POST ends and then every 5 seconds while any story shown (in the line or on the
  story page) is `writing`, and does not say that no story could be written before that read. So,
  without any input from the person, the opening sentence appears in the line and the story on the
  page once it is written; a layout test shows both on an untouched page. While a story is being
  written the page says so and shows the plain list of items; with no story and none being written it
  says "No story could be written." and shows the same list; a one-item project shows the item
  without either note.
  Side area, when no story is chosen: "Needs you", the home page's own entries of that project (open
  escalations and parks), each with an Answer button that opens the same answer panel; one "Decided
  automatically" line with `decided_auto` when above zero; "What went wrong", the `wrong` sentences,
  with their clock times in the browser's time for a period of at most 36 hours and at most three
  spans, "Nothing." when empty and "nw could not read its records." when null.
  Also extend `tests/test_dashboard_assets.py` and `tests/test_dashboard_packaging.py`. A post-merge
  check that a real Sonnet story for nightwright's own project (`Meta-Tools`) groups its items
  sensibly and does not tell fixed problems as having happened.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
