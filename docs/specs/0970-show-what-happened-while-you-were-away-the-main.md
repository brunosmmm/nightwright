---
id: SPEC-0970
title: "Show what happened while you were away: the main-page line and story page"
short_title: "While you were away: line and page"
status: proposed
owner: user
kind: feature
created: 2026-12-29
source_idea: IDEA-2341
parent: none
depends_on: [SPEC-0965]
---

## Context

[SPEC-0965](./0965-the-story-of-what-happened-while-i-was-away.md) writes and keeps a story of what
finished per project and period, and serves it on `GET /api/story` and
`POST /api/story/visit|write|hide`. No page uses these routes, so nothing records a visit and nobody
sees a story.

The human approved the look and behavior of a main-page line and a story page (ESC-0151, option 1,
"build it as shown"): branch `story-mockup`, commit `fe6d9673`, `docs/design/story-page`
(`template.html`, `mock.js`, `README.md`; read them with `git show fe6d9673:<path>`). This spec is
the second part of SPEC-0965: the line, the page, the visits and the side area's facts.

## Goals / Non-goals

**Goals**
- The dashboard records a person's visits, and no script's or agent's.
- A line on top of the main page and a story page, as the approved mockup shows them.
- "What went wrong" and "Decided automatically" come from nw's records, never from a model.

**Non-goals**
- How a story is written, checked, kept and limited (SPEC-0965, unchanged).
- The summary per item (SPEC-0906, SPEC-0961).
- The phone notification with the opening sentence (IDEA-2342).
- A new navigation entry: the story page is opened from the line, or by its address.
- A story that mixes projects, or periods other than "since you left" and "last 7 days".

## Decision

The dashboard page sends a visit when a person is looking at it, shows the line on top of the main
page when `line.show` is true, and has a story page at `#/story/<project>`. Code in a new module,
`story_facts`, adds to `GET /api/story` what went wrong, what was decided automatically and the
usage-limit pauses. The mockup is the reference for layout and wording; where this spec and the
mockup differ, this spec holds (the mockup's data is hand-made).

## Design

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: A line and a page show what finished while you were away
    inside: system
    parts:
      - {name: Dashboard, mark: changed, says: "Sends visits; shows the line and the story page", file: src/nightwright/agentic/dashboard}
      - {name: Stories, mark: changed, says: "Adds what went wrong, made by code", file: story_facts.py}
      - {name: System timeline}
      - {name: Questions}
      - {name: History}
    links:
      - [Dashboard, Stories, reads and asks]
      - [Stories, System timeline, reads]
      - [Stories, Questions, reads]
      - [Stories, History, reads]
```

### Visits (`static/app.js`)

The page POSTs `/api/story/visit` when it loads, when it becomes visible, and on a `pointerdown`,
`keydown`, `wheel` or `touchstart` event whose `isTrusted` is true. It sends only while
`document.visibilityState` is `visible` and `navigator.webdriver` is not `true`, and at most once a
minute per open page. A visit that is due goes before the story data is read: the page waits for the
POST to end (also a failed one), then reads `GET /api/story`. It reads the story data again after
each later visit, so an absence that a visit just set shows at once.

### Facts from nw's records (`agentic/story_facts.py`)

`stories.document` adds, per period, `to` and `pauses`, and per project `slot`
(`project_colors.slots(..., save=False)`), `wrong` and `decided_auto`. A record or event counts in a
period when it overlaps it (it starts before now and has no end, or ends after the period's start);
spans are clipped to the period.

**Sentences.** `wrong` is a list of `{text, spans}`. Records come from `system_timeline.periods`.
A record with a `project` counts only for that project; every other listed record counts for all
projects, whatever its `backend`. Overlapping or touching spans of one sentence are counted once.
`<times>` is "once", "twice" or "N times".

| Records (`kind`/`what`) | Sentence |
|---|---|
| `backend`/`limited`, per backend | "The <backend> usage limit stopped work <times>." plus "It still holds." when one has no end, else "Work went on by itself." ("claude" is written "Claude") |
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

Further sentences, with empty `spans`, from the event log (`events.read_since`) of that project in
the period:

- Campaigns with a `parked` event: "N items stopped in the period. M of them went on." M counts
  those whose current state is neither `PARKED` nor `ABANDONED`.
- Campaigns with an `abandoned` event: "N items were given up."
- Campaigns named by `red_main_fix_opened` events: "The main branch was failing: N fix items were
  opened."

A count of one uses the singular ("1 item stopped in the period.", "It went on."). A zero count
gives no sentence. When the records cannot be read, `wrong` is null, the rest of the answer is
served and the page says "nw could not read its records."

`pauses` is the clipped spans of all `backend`/`limited` records without a project; a project's own
`pauses`, when a record names it, are added under that project.

**Decided automatically.** `decided_auto` is the number of records of
`escalations.list_all(cfg, "answered")` of that project whose `answer.auto` is true and whose
`answered_at` is in the period. An answer the human later replaced is no longer `auto`, so it is not
counted. `inbox.auto_applied_entries` is not used: it stops at 24 hours.

### The line on the main page (`static/story.js`, new)

`story.js` is added to `assets.ROUTES` and `index.html`. When `line.show` is true, the line stands on
top of the main page, on desktop and phone as in the mockup: "While you were away", the times from
`away.from` to now, one row per project of the away period (project color, name, item count, opening
sentence, Read) and Hide. A project with one item shows that item's `now`, or its title, in the
sentence's place. While a story is being written the row says "The story is being written…"; with no
story it shows the newest item's `now`, or its title. Read opens `#/story/<project>` on "Since you
left". Hide POSTs `/api/story/hide` and removes the line. When the line is shown, the page asks
(`POST /api/story/write`) for each of its projects with two or more items.

### The story page (`#/story/<project>`)

As the mockup, with `static/app.css` rules for both themes:

- A tab per project of the period with its item count, marked "needs you" when the project has a
  "Needs you" entry. An unknown project name shows the first tab.
- "Since you left" and "Last 7 days". "Since you left" is disabled when `away` is null, and the page
  then shows the week.
- The period's label and the opening sentence as the heading.
- The chart of finished items, colored by story (the smaller items in their own gray). A period of at
  most 36 hours is in half-hours with the usage-limit `pauses` in gray; a longer one is in days,
  without pauses.
- The stories with headline, text and item count, then the smaller items as one row that opens.
- Choosing a story shows its items beside the list (a sheet on a phone) and dims the others in the
  chart. Close or Escape returns. Each item has its name linking to the run page (`#/c/<id>`), time,
  `now` (the title when there is no summary), "Before:" with `before`, and `trouble` when set.
- At desktop size (at least 60rem wide) the page itself does not scroll; the list and the side area
  scroll inside.
- When the view opens and when the project or period changes, the page asks
  (`POST /api/story/write`) for the shown story if it has two or more items; the server decides
  whether it is missing or stale. While the state is `writing`, the page reads `GET /api/story`
  again every 5 seconds.
- While a story is being written the page says "The story is being written…" and shows the plain
  list of the period's items, newest first. When there is no story and none is being written, it says
  "No story could be written." and shows the same list. A project with one item shows the item,
  without either note. The chart then has one color.

**Side area**, when no story is chosen:

- "Needs you": the dashboard's own entries of that project (the open escalations and the parks the
  home page lists), each with its text and an Answer button that opens the same answer panel as on
  the home page. "Nothing in this project." when there are none.
- When `decided_auto` is above zero, one line in the same area, under a "Decided automatically"
  label: "N questions were answered by the recommendation." ("1 question was").
- "What went wrong": the `wrong` sentences, or "Nothing." For a period of at most 36 hours a sentence
  with one to three `spans` also gives their clock times in the browser's time.

### Map changes

- `Stories`: Tells what finished in a period, and from nw's records what went wrong (uses
  `System timeline: reads`, `Questions: reads`, `History: reads`; also owns
  `src/nightwright/agentic/story_facts.py`). Place it in the `_map.yaml` views where the drawing
  needs a place.
- `_records.yaml`: no change. Nothing new is stored.

## Alternatives considered

- **Have the model write "What went wrong"** — it does not know how a stop ended; nw's records do.
- **Record a visit on every GET** — agents and scripts would end the absence.
- **Ask for stories only on the story page** — the line would have no opening sentence.

## Acceptance criteria

- [ ] With `navigator.webdriver` overridden to false, a load and a real click more than a minute
  later each send one visit; a second click within a minute sends none; a script-dispatched event and
  any event while the document is hidden send none; under webdriver none is sent.
- [ ] A visit that is due is answered before the page reads `GET /api/story`, and the page reads the
  story data again after a later visit.
- [ ] A test with one record of every kind gets exactly the sentences of the table, none from
  `settings`, `slots`, `usage`/`level`, `runner`/`up`, `main` and `machine`/`updating` or `up`
  records; a record with a project counts only there, and overlapping spans count once.
- [ ] The sentences for stopped items (with how many went on), given-up items and red-base fix items
  count only the project's events in the period; a zero count gives no sentence; unreadable records
  give `wrong: null` with the rest of the answer served.
- [ ] `decided_auto` counts the project's `auto` answers in the period: an auto answer 3 days old
  counts in the week, and one the human replaced does not.
- [ ] The line appears only when `line.show` is true, on top of the main page, with the times, one row
  per project (color, name, count, sentence, Read) and Hide; a one-item project shows the item; Hide
  removes it and it stays away after a reload.
- [ ] Read opens the project's story page. It has a tab per project, marked when the project needs the
  human, and both periods, "Since you left" disabled with no absence.
- [ ] The chart is colored by story, in half-hours with gray pauses up to 36 hours and in days beyond.
- [ ] The smaller items are one row that opens. A chosen story shows its items (a sheet on a phone)
  with a name linking to the run page, time, now, before and trouble.
- [ ] At desktop size the story page does not scroll, and at phone size it has no horizontal scroll.
- [ ] While a story is being written the page says so and shows the plain list; with no story it shows
  the list and says none could be written; the line and the page ask for the stories they show, and
  a one-item project asks for none.
- [ ] The side area shows the project's "Needs you" entries with working Answer buttons, the
  "Decided automatically" line when the count is above zero, and the "What went wrong" sentences.
- [ ] The system map holds the changes above and `python3 tools/system_map.py` exits 0.
- [ ] (post-merge) A real Sonnet story for nightwright's own project (`Meta-Tools`) groups its items
  by what they achieved together and tells no problem that was fixed in the period as having
  happened in it. Check: read the newest `<data_dir>/story/Meta-Tools.*.json` whose `status` is `ok`
  and compare its sentences and groups with the summaries of the items it holds; with no such file
  there is no data yet.

## Test plan

- **Automated tests:**
  - New `tests/test_story_facts.py`, one module marker `pytestmark = pytest.mark.fast`, temporary
    data dir: one record of every kind; project scoping; merged spans; period overlap and clipping;
    the event sentences; unreadable records; `decided_auto` with a 3-day-old auto answer, a replaced
    one and another project's.
  - `tests/test_dashboard_story.py`: `GET /api/story` carries `to`, `pauses`, `slot`, `wrong` and
    `decided_auto`, and still records no visit and calls no model.
  - `tests/test_dashboard_layout.py`, new tests with `story` in their names: the visit cases, with
    `navigator.webdriver` overridden to false by an init script and a controlled clock; the order of
    visit and read; the line (desktop, phone, one item, Hide); the story page (tabs, periods, chart,
    stories, smaller row, items and sheet, links, the writing, none and single states, asking, side
    area, Answer, no scroll).
  - `tests/test_dashboard_assets.py` and `tests/test_dashboard_packaging.py`: extended for
    `story.js`.
  - `tests/test_system_map.py`: update its expected parts.
  - Run: `uv run pytest -q tests/test_story_facts.py tests/test_dashboard_story.py
    tests/test_stories.py tests/test_dashboard_assets.py tests/test_dashboard_packaging.py
    tests/test_system_map.py`, and
    `uv run pytest -q tests/test_dashboard_layout.py -k "story or repositorys_map or stored_data"`.
- **Tiers and map:** `python3 tools/test_tiers.py --check` and `python3 tools/system_map.py` exit 0.
- **Manual verification:** none before merge.
- **Regression guard:** the project's gates pass.

## Rollout / migration

No migration. The first recorded visit only sets `last_seen`, so the line first shows after the next
absence of `min_away_hours`.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
