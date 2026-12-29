---
id: SPEC-0965
title: The story of what happened while I was away
short_title: "What happened while you were away"
status: proposed
owner: user
kind: feature
created: 2026-12-29
source_idea: IDEA-2261
parent: none
depends_on: [SPEC-0906, SPEC-0961]
---

## Context

After a night of queue work the number of finished items is overwhelming, and the list of delivered
items does not tell what happened. [SPEC-0906](./0906-keep-one-short-plain-summary-of-every-finished.md)
and [SPEC-0961](./0961-summarize-newly-merged-items-automatically.md) now keep one short plain
summary per merged item. Nothing yet groups them for a period of time.

The human approved the look and behavior (ESC-0151, option 1, "build it as shown"): branch
`story-mockup`, commit `fe6d9673`, `docs/design/story-page` (`template.html`, `mock.js`,
`README.md`). A test on 24 items (night) and 317 items (week) chose Sonnet for the story: Sonnet
and Haiku both placed every item once, but Haiku listed problems fixed in the period as having
happened in it. A few items land in the wrong story, so items must be openable.

## Goals / Non-goals

**Goals**
- One line per project on top of the main page after an absence, opening a story page.
- A story per project and period, grouped by what the items achieved together, each story opening
  its items.
- Counts, times, problems, automatic decisions and what needs the human come from nw's records.

**Non-goals**
- The summary per item (SPEC-0906, SPEC-0961, unchanged).
- A story that mixes projects, or periods other than "since you left" and "last 7 days".
- Problems nw keeps no record of (for example a feature that did wrong work without failing).
- A new look approval: the approved mockup is built as shown.

## Decision

A new module, `stories`, computes the facts of a period from nw's records and has Sonnet group the
finished items into at most five stories, from their summaries only. A story is written when the
dashboard page asks for it, checked by code, kept, and written again only when something new has
finished. The dashboard shows the approved line on the main page and the approved story page. "Since
you left" starts at the human's last visit, recorded from the page running in a person's browser.

## Design

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: A story page tells what happened while you were away
    inside: system
    parts:
      - {name: Dashboard, mark: changed, says: "Shows the line and page, notes your visits", file: src/nightwright/agentic/dashboard}
      - {name: Stories, mark: new, says: "Adds up the facts, has Sonnet group the items", file: stories.py}
      - {name: Item summaries}
      - {name: System timeline}
      - {name: Launcher}
    links:
      - [Dashboard, Stories, shows and asks]
      - [Stories, Item summaries, reads]
      - [Stories, System timeline, reads pauses]
      - [Stories, Launcher, asks Sonnet]
```

### Visits and periods

The page sends `POST /api/story/visit` when it loads or becomes visible and on a trusted pointer,
key, wheel or touch event (`event.isTrusted`), only while the document is visible and
`navigator.webdriver` is not true, at most once a minute. This route is the only thing that records
a visit: a GET, a script's request or a command-line answer never does. A successful phone answer
button (`ntfy_buttons.redeem`) also records one.

`<data_dir>/story/visit.json` holds `last_seen`, `away: {from, to}` and `hidden`. A visit that comes
at least `min_away_hours` (2) after `last_seen` sets `away` to `[last_seen, now]`; every visit sets
`last_seen`. One record serves all of the user's devices. The page sends the visit before it reads
the story data, so its own return does not shorten the absence.

The two periods are **away**, from `away.from` to now, and **week**, the last 7 days. With no `away`
yet, the story page opens on the week and "Since you left" is disabled.

### Facts (no model)

The items are the merged campaigns of `item_summaries.items` whose merge time is in the period,
per project. A project with none is left out. `GET /api/story` returns, per period and project:
items (id, name `IDEA-n / SPEC-n` or `no spec`, merge time, the summary's `before`, `now`,
`trouble`, else the title), and:

- **Needs you:** the dashboard's current "Needs you" entries of that project
  (`dashboard/inbox.py`), the same as the main page. All are shown, each with its Answer button,
  which opens the existing answer view.
- **Decided automatically:** one line in the same area with the number of answers nw applied by
  itself in the period (from `inbox.auto_applied_entries`), when there are any.
- **What went wrong:** fixed sentences made by code, in the area of the mockup:
  - periods of `system_timeline.periods` that overlap the period and concern the whole system, the
    project or its backend, without `slots` and usage-level records: one sentence per kind of
    pause (usage limit, low temporary space and so on) with the count, and the start and end times
    when the period is at most 36 hours and there are at most 3;
  - items with a `park` step in the period: how many stopped, and how many of them went on;
  - items given up (`ABANDONED` in the period);
  - red-base fix items opened in the period: how often the main branch was failing.

  With none, the area says "Nothing."

Times are shown in the browser's local time.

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
stories, a headline is over 9 words, a text or the opening is empty, the opening holds a digit, or a
text holds a code-like token (the rule of `item_summaries.refusal`). A refused answer is asked once
more. A second refusal stores `failed` for that item set: the plain list is shown and nothing is
asked again until the item set changes. A call that fails as a whole stores nothing.

Items without an `ok` summary are not sent; nw adds them to the smaller items.

### Keeping, asking and limits

One file per project and period, `<data_dir>/story/<project>.<away|week>.json`, holds the answer
with item ids, the ids sent, the period's start, model, cost and status. An away story belongs to
its `away.from`; a new absence needs a new story.

A kept story is **stale** when the period has an item it does not place, or an item now has an `ok`
summary that was not sent. Items that left the period are dropped from its lists when it is read,
and a story left empty disappears. Nothing else rewrites it.

`GET /api/story` never calls a model. When the page shows the line or the story page and a project's
story is missing or stale, it sends `POST /api/story/write {project, period}`, which starts a daemon
thread in the dashboard process. A project with a single item gets no call.

- One story call at a time (a lock), and at most one per project and period in 10 minutes. Within
  those 10 minutes a stale story is shown with the unplaced items in the smaller row.
- No call starts while `item_summaries.held` gives a reason or when `daily_usd` would be passed;
  spending uses `metered.reserve` / `metered.settle` in `<data_dir>/story/spend.json`; the result is
  passed to `usage_limits.note_run`.
- Settings `agentic.story`: `model` (`sonnet`), `daily_usd` (2.00), `call_usd` (0.50),
  `min_away_hours` (2), `min_items` (3). An unknown key or bad value is reported as a problem and no
  call is made; the defaults of the last two still apply.
- Each call is journaled as `story` with project, period, item count, cost, status and error.

While a story is being written the page says so and shows the plain list (items newest first). The
plain list is also shown when there is no story and none can be written.

### The pages

New `dashboard/static/story.js`, served like the other assets; styles in `app.css`, taken from the
mockup's `template.html`. All routes use the dashboard's existing host, origin, identity and, for
POSTs, CSRF checks.

- **Main page:** "While you were away" on top, with the times, one row per project (color from
  `project_colors`, name, item count, the opening sentence, Read) and Hide. A project with one item
  shows that item's `now`. A story not yet there shows "Being written" or, when none can be written,
  no sentence. The line is shown only when `away` exists and its period has at least `min_items`
  items over all projects. Hide (`POST /api/story/hide`) stores `hidden = away.from`, so it lasts
  until the next absence, on every device.
- **Story page** (`#/story`, `#/story/<project>`): one tab per project with items in the period,
  marked "needs you"; the opening sentence; "Since you left" / "Last 7 days"; the chart of finished
  items colored by story (half-hours with usage-limit pauses in gray up to 36 hours, days beyond);
  the stories with their item counts, the smaller items as one row that opens; the side area with
  "Needs you" and "What went wrong". Choosing a story shows its items (a sheet on a phone) with
  name, time, `now`, `before` and `trouble`, dims the others in the chart, and each name links to
  the item's run page. Escape or Close returns. At desktop size the page does not scroll.

### Map changes

- `Stories`: Tells what finished in a period, from summaries and records (new part, in `Queue`;
  owns `src/nightwright/agentic/stories.py`; uses `Item summaries: reads`,
  `System timeline: reads pauses`, `Launcher: starts a call`). `Dashboard` uses it
  (`Stories: reads and asks`). Place it in the `_map.yaml` views where the drawing needs a place.
- `_records.yaml` already holds its 24 records: join `Phone subscription` and `Phone channel` into
  one record `Phone set-up` (where: `dashboard folder`; their four fields), and add the record
  `Story` (where: `data folder`; fields: `project and period`, `sentences and their items`,
  `model and cost`, `your last visit and time away`, `spend today`), the link
  `[Story, Queue item, tells about]` and the places in `rows`.

## Alternatives considered

- **Write stories from the runner before anyone asks** — pays for stories nobody reads.
- **Let the model count and report problems** — it miscounts and repeats fixed problems.
- **Record a visit on every GET** — agents and scripts would end the absence.
- **Haiku for the story** — told fixed problems as having happened in the period.

## Acceptance criteria

- [ ] Only the visit route and a successful phone button change `last_seen`; a GET of the page or of
  `/api/story` does not. The page script sends no visit when hidden or under `navigator.webdriver`,
  and sends interaction visits only for trusted events.
- [ ] A visit at least `min_away_hours` after the last one sets the absence from the earlier time; a
  sooner one leaves it unchanged.
- [ ] The main-page line appears only with an absence and at least `min_items` finished items, has
  one row per project with finished items, and after Hide stays away until the next absence.
- [ ] Items and counts per project and period come from the merged campaigns; no story or number
  mixes projects; a project with nothing finished has no row or tab; a project with one item shows
  the item and makes no call.
- [ ] "Needs you" matches the dashboard's entries for the project, the automatic-decision line and
  each "What went wrong" sentence follow from records as described, and none is model text.
- [ ] The call gets only the summaries, numbered, with the period, and the instructions hold every
  rule listed under *The story*.
- [ ] An answer that breaks a check is asked once more; a second refusal shows the plain list until
  the item set changes. Every item of the period is in exactly one list of a shown story.
- [ ] A kept story is not asked again while nothing new finished or was summarized; items that left
  the period are not listed.
- [ ] No call is made by a GET, during a usage limit, past `daily_usd`, more than once in 10 minutes
  per project and period, or with bad settings; each call is journaled with its cost.
- [ ] While a story is being written the page says so and shows the plain list.
- [ ] The story page has the tabs, period switch, chart, story rows, item view and side area of the
  mockup; at desktop size it does not scroll, and on a phone the items open as a sheet.
- [ ] The system map and `_records.yaml` hold the changes above and `python3 tools/system_map.py`
  exits 0.
- [ ] (post-merge) A real Sonnet story for nw's own project groups its items sensibly and does not
  tell fixed problems as having happened. Check: read `story/Meta-Tools.week.json` in nw's data
  folder and compare its stories with the summaries of the items they list; with no such file there
  is no data.

## Test plan

- **Automated tests:**
  - New `tests/test_stories.py`, one module marker `pytestmark = pytest.mark.fast`, with the fake
    runner and a temporary data dir: periods and the absence rule; items per project; each "What
    went wrong" sentence and the automatic-decision count; the prompt's content and instructions;
    each refusal rule, the single retry and `failed`; items without a summary; staleness and dropped
    items; the single-item project; the 10-minute spacing, usage holds, daily limit, settings,
    failed call and journal.
  - New `tests/test_dashboard_story.py`, one module marker `pytestmark = pytest.mark.fast`: the
    routes over a test server (GET records no visit and calls no model, visit, hide, write, CSRF
    refusal, the phone button's visit, the answer's "being written" and plain-list states, the new
    asset served), and the conditions of the line.
  - Extend `tests/test_dashboard_layout.py`: the line with two projects; the story page at desktop
    (no scroll) and phone width (item sheet); choosing and closing a story; tabs and period switch;
    Hide; no visit sent under webdriver.
  - `tests/test_system_map.py`: update its expected parts and records.
- **Tiers and map:** `python3 tools/test_tiers.py --check` and `python3 tools/system_map.py` exit 0.
- **Manual verification:** none before merge; the real-model check is the post-merge criterion.
- **Regression guard:** the project's gates pass.

## Rollout / migration

No migration. The first visit after the dashboard restarts only records `last_seen`; the line
appears after the first absence. The week view works at once.

## Split remainders

- Phone notification with the opening sentence — when the away story is ready, send its opening sentence as a phone notification; the human put it later, not in this part (needs: this)

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
