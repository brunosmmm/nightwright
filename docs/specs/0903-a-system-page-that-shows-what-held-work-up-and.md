---
id: SPEC-0903
title: "A System page that shows what held work up, and when"
short_title: "System page"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2226
parent: SPEC-0865
kind: feature
milestone: "M9: agentic workflow"
tags: [dashboard, observability]
---

## Context

[SPEC-0880](./0880-a-timeline-of-the-system-s-state-apart-from-the.md) keeps a timeline of the system's
state (usage limits, `nw` restarts, main failing, test machines, disk and memory, settings) and
[SPEC-0884](./0884-measure-what-agents-and-tests-use-on-each-machine.md) keeps samples of what this
machine used. `waits.window_segments` (`src/nightwright/agentic/waits.py:808`) knows when each work item
waited and why. Today only `nw system timeline` prints this, as text. The dashboard does not show it.

The human approved a mockup of the page on 2026-12-29 (ESC-0149, "build it as shown"). It is on branch
`system-page-mockup`, commit `eb3662ac`, in `docs/design/system-page/` (`template.html`, `mock.js`,
`README.md`), and is read with `git show eb3662ac:docs/design/system-page/<file>`.

## Goals / Non-goals

**Goals**
- One dashboard page shows how many items were held up and why, on one time axis, above the system's states.
- Choosing a state, a bar or a reason lists the items it held up.
- The layout and behavior are those of the mockup, on phone and desktop, light and dark, with real data.

**Non-goals**
- Recommending or changing slot counts or other settings (IDEA-2154).
- New recording or sampling, and measuring on worker boxes.
- Actions on the page: it only reads.
- A window longer than 2 days, or a choice of project.

## Decision

The dashboard gets a `#/system` page, linked as "System" in the header after "Ideas". It is the mockup's
page, built as a static file of the dashboard. It draws one new read-only document, `GET /api/system`,
which the server builds in the background from the system timeline, the waits and the machine samples.

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: A new System page shows what held work up, and when
    inside: Dashboard
    parts:
      - {name: System page, mark: new, says: "Chart, state lanes and the items held up", file: system.js}
      - {name: Web server, mark: changed, says: Sends the system data to the page, file: server.py}
      - {name: System data, mark: new, says: Gathers the last 2 days in the background, file: system_doc.py}
      - {name: System timeline, mark: changed, says: Also gives its periods on their own, file: system_timeline.py}
      - {name: Waiting causes, says: When each item waited and why, file: waits.py}
      - {name: Machine samples, says: What this machine used, file: machine_history.py}
    links:
      - [System page, Web server, asks]
      - [Web server, System data, gets]
      - [System data, System timeline, reads periods]
      - [System data, Waiting causes, reads waits]
      - [System data, Machine samples, reads samples]
```

## Design

### Periods on their own (`agentic/system_timeline.py`)

The part of `report` that reads the records and ends what a stopped runner left open (`_records`, the
log's gaps, `_dead_runner`) becomes `periods(cfg, *, now) -> (records, gaps)`. `report` calls it and its
output does not change. It does not call `sync` and changes neither the log nor its state (it takes the
log's lock as `report` does): the log is what the runner wrote.

### The document (`agentic/dashboard/system_doc.py`, new)

`build(cfg, now=None)` returns `nw.dashboard.system.v1` for the last 48 hours. Times are epoch seconds.

| key | holds |
|---|---|
| `since`, `until` | the window |
| `waits` | `[item, start, end, cause]` of every wait of every project, clipped to the window |
| `items` | per campaign id named in `waits`: `name`, `title`, `project`, `color` |
| `periods` | the lane marks: `id`, `lane`, `title`, `note`, `start`, `end` (null while open), `list`, `held`, `machine` (the record's `machine`, null when it has none) and `backend` (the record's `backend`, null when it has none) |
| `machine` | `[time, lowest free memory MB, highest busy share of the processor, most agents, most test runs]`, one per 10 minutes that has samples |
| `gaps` | what could not be read, as text |

- `name` is `worknames.work_name` (`IDEA-n / SPEC-n`, or "no spec yet"); a merge or a repair keeps its
  present name. `title` is the title the dashboard's other pages show, empty when none is known. `color` is
  `project_colors.slots(..., save=False)`.
- `items` and `waits` come from one `waits.window_segments` call.

**Lanes.** `slots` records, `usage` records and `machine` records with `what: up` are not shown. A
`runner` `up` record makes no mark of its own: it only ends a restart mark.

| `lane` | records | `title`; `note` |
|---|---|---|
| `limit` | `backend` | "<Backend> usage limit: <the record's `why`>"; "reset <time>", or "still in force" while open |
| `restart` | `runner` `draining` and `stopped`, joined into one mark that ends at the next `up` | "nw restarted"; the stop reason, "to load its new version" for a code change |
| `main` | `main` | "<project>: main was failing"; "merges were held" or "other merges went on" |
| `mach` | `machine` not `up`, and `resource` (`oom_kill` as below) | "<machine>: <state>" (`low disk`, `low memory`, `low temporary space`); the record's `why` |
| `set` | `settings` | "Settings changed", with "for <project>" when scoped, or "Settings could not be loaded"; the record's `why` |

**What a mark held up.** `held` is `[item, seconds, cause]` (the item's total and its largest cause), most
first, over the mark clipped to the window. It follows the rule `nw system timeline` uses for a period's
cost (`system_timeline._explains`, the waits' `detail` included), so the two agree. `list` says which list
the page shows:

- `held`: the record has such a rule; the heading is "Held up N items for X in all", or "Held nothing up".
- `during`: low disk and low memory have no rule. `held` then has the waits for a free slot or another
  merge in that time, under the heading "Waiting for a slot or a merge in this time".
- `none`: settings marks, memory kills and a limit on one model (`why` starting "model limit") have no list.

A memory kill (`resource` `oom_kill`) is a point mark titled "<machine>: memory kill" ("Memory kill" when
the record names no machine), with the record's `why` as note and `list` `none`.

### The route

`GET /api/system` in `dashboard/server.py`, with the same sign-in rules as the other reads. It is cached
beside the snapshot cache as the roadmap is (`roadmap.beside`): built off the request thread, `503` with
`loading` until the first build is done, an `ETag`, and no held copy on disk. A failed build answers `503`
with the error. A `GET` changes neither the timeline's log and state nor any campaign's files.

### The page (`dashboard/static/system.js`, new)

Added to `assets.ROUTES`, `index.html` and the router in `app.js`; its styles go in `app.css`, the reason
colors (`--s-*`) with the mockup's light and dark values. The policy `style-src 'self'` allows no `style`
attribute, so the mockup's inline styles become classes, or properties set from the script. Text from the
document is put in as text, never as markup.

As in the mockup:

- **Head:** "Held up X in the last 24 hours. Main reason: Y, Z" and the period buttons "6 hours",
  "24 hours" (the default) and "2 days". Waiting for another item is not in X, and neither it nor "Between
  steps, or not recorded" is named as the main reason. With nothing held it reads "Nothing was held up in
  the last 24 hours"; with no reason to name, the second sentence is left out.
- **Chart:** items held up over time, stacked by reason, over five lanes on the same time axis with each
  lane's total (time at least one mark was in force; a count for restarts and settings). Short marks get a
  minimum width.
- **Panel:** the reasons with their added-up time, "other" last among them. "Waiting for another item" is
  counted there but off in the chart until chosen. Choosing a reason, a bar or a mark lists the items (the
  first 12 by time, then "and N more", and a count of those under a minute), with "Back to all reasons" and
  Escape to return. Tooltips on bars and marks; marks work with the keyboard.
- **Phone** (under 60rem): the list of a selection is a sheet over the page. **Desktop:** chart and panel
  side by side, the page itself does not scroll, the panel scrolls within itself. This applies to
  `#/system` only.

Reasons, by cause: "Claude usage limit" (`usage_limit`; "Usage limit" when a limit mark in the window has a
`backend` other than `claude`, and the lane is then "Usage limits"), "No free slot" (`campaign_slot`, `gate_slot`),
"Another merge was going first" (`merge_held`), "nw was restarting" (`runner_restart`), "Stopped, needed a
decision" (`parked`), "Waiting for another item" (`dependency`), "Between steps, or not recorded"
(`between_steps`, `not_recorded`, `other` and any cause not listed here). `temp_space` gets one more row,
"Low temporary space", with its own color, shown only when the window has such time.

**Machine samples.** When a time bar, or a mark whose `machine` is this machine (`local`) or null, is
chosen, the panel adds one line under the time: "This machine then: at least X GB of memory free,
processor up to P% busy, at most N agents and M test runs". It is left out when the window has no sample
or the mark's `machine` is a worker.

While the page is open and visible it asks again every 60 seconds and keeps the period, the choice about
waiting for another item and the selection; a selected mark that is gone clears the selection. A failed or
loading answer shows a line saying so and keeps what was drawn. `gaps` are shown as one line in the panel.

## Alternatives considered

- **Use `nw system timeline --json` as the data** — it has hours per item and cause, not when each wait
  happened, so it cannot draw the chart.
- **Put it in the snapshot document** — every page would load 2 days of waits it does not show.
- **Draw on the server** — the page's choices (period, selection, width) are the browser's.

## Acceptance criteria

- [x] `GET /api/system` returns `nw.dashboard.system.v1` with the waits, item names, lane marks and machine
      rows of the last 48 hours of a seeded store, and leaves the system timeline's log and state and the
      campaigns' files unchanged.
- [x] The route answers `503` with `loading` before the first build, sends an `ETag`, and answers `304` to
      a matching `If-None-Match`.
- [x] For a mark made from one record with a timeline rule, the sum of `held` seconds, in hours, equals
      (to `report`'s rounding) the `cost_h` that `report` gives for that record and window.
- [x] `nw system timeline --json` output is unchanged by the `periods` refactor.
- [x] The header has a "System" link to `#/system`, and `system.js` is served and packaged.
- [x] The page shows the headline, the three periods (24 hours by default), the stacked chart, the five
      lanes with totals and the reason list, with waiting for another item off in the chart until chosen.
- [x] Choosing a reason, a bar or a mark lists the matching items; "Back to all reasons" and Escape return.
- [x] `temp_space` shows as its own row only when present, and a cause the page does not know counts in
      "Between steps, or not recorded".
- [x] A selected time bar, or a mark whose `machine` is `local` or null, shows the machine line; none is
      shown without samples or for a worker's mark.
- [x] `usage` records make no mark; a memory kill is a `mach` mark with `list` `none`.
- [x] A refresh keeps the period and the selection.
- [x] `app.css` gives the reason colors in light and dark, the phone sheet under 60rem and the
      non-scrolling two-column page from 60rem, for this page only.
- [x] The page sets no `style` attribute in markup and puts document text in as text.

## Test plan

- **Automated tests:**
  - `tests/test_dashboard_system_doc.py` (new, `pytestmark = pytest.mark.fast`): a seeded store, timeline
    log and machine samples; the document's keys and values (a mark's `machine` and `backend` included);
    each lane, including restart marks joined to the next `up`, a model limit, low memory, memory kills
    (`oom_kill`, with and without a machine) and `usage` records making no mark; `held` against `report`'s
    `cost_h`; the log, state and campaign files unchanged; the route's `503`, `200`, `ETag` and `304`.
  - `tests/test_dashboard_system_page.py` (new, `pytestmark = pytest.mark.fast`): imports `assets`, names
    `system.js`, `app.js`, `app.css`, `fakedom.js` and `system_page.test.js`, checks the CSS rules, the
    header link and the route list, and runs `node --test tests/js/system_page.test.js`.
  - `tests/js/system_page.test.js` (new): on `fakedom.js` with a fixed document: headline (also empty and
    "other" only), periods, reason rows, selection and return, temporary space and unknown causes, the
    "Usage limit" wording for another backend, the machine line (absent for a worker's mark), refresh, markup in a title staying text, and no `style` attribute in what is drawn.
  - `tests/test_system_timeline.py` (extended): `periods` ends what a stopped runner left open and
    changes neither the log nor its state; `report` is unchanged.
- **Manual verification:** none required; the human approved the look.
- **Regression guard:** `tests/test_dashboard_assets.py`, `tests/test_dashboard_packaging.py`,
  `tests/test_dashboard_layout.py` and `tests/test_dashboard_page_logic.py` pass, with their file lists
  extended where they name the static files. `python3 tools/test_tiers.py --check` exits 0.

### Test record (2026-12-29)

- AC1: `tests/test_dashboard_system_doc.py::test_document_holds_the_window_waits_items_and_colors`, `::test_each_lane_its_title_note_and_list`,
  `::test_machine_rows_are_ten_minutes_each`, `::test_building_changes_neither_the_timeline_nor_a_campaign`
- AC2: `tests/test_dashboard_system_doc.py::test_route_answers_loading_then_the_document_with_an_etag`
- AC3: `tests/test_dashboard_system_doc.py::test_held_agrees_with_the_reports_cost`
- AC4: `tests/test_system_timeline.py::test_periods_ends_what_a_stopped_runner_left_open_and_writes_nothing`,
  `::test_report_joins_waiting_and_cost`
- AC5: `tests/test_dashboard_system_page.py::test_system_js_is_served_and_the_header_links_to_the_page`,
  `tests/test_dashboard_packaging.py`
- AC6: `tests/js/system_page.test.js` "the headline", "three periods", "the chart stacks by reason", "the reasons"
- AC7: `tests/js/system_page.test.js` "a reason lists its items", "a bar lists what was held", "a mark lists what it held up"
- AC8: `tests/js/system_page.test.js` "temporary space has its own row"
- AC9: `tests/js/system_page.test.js` "a mark lists what it held up", "no samples, no machine line"
- AC10: `tests/test_dashboard_system_doc.py::test_each_lane_its_title_note_and_list`
- AC11: `tests/js/system_page.test.js` "it asks again each minute"
- AC12: `tests/test_dashboard_system_page.py::test_css_gives_the_reason_colors_in_light_and_dark`,
  `::test_css_colors_the_swatches_the_chart_and_each_lane`,
  `::test_css_lays_the_page_out_for_a_desktop_and_a_phone_and_no_other`
- AC13: `tests/js/system_page.test.js` "the document's text stays text"

Passed: the new test files, `tests/test_system_timeline.py`, `test_dashboard_assets.py`,
`test_dashboard_packaging.py`, `test_dashboard_server_assets.py`, `test_dashboard_page_logic.py`,
`test_dashboard_layout.py` (on a worker), `tools/test_tiers.py --check`, `tools/system_map.py`.
Two `test_an_app_js_edit_selects_the_node_driving_tests` cases hit the 60 s wait on this busy
machine (the selection took 95 s) and passed with `NW_TEST_WAIT_S=500`. The page was also looked at
in headless Firefox with sample data, desktop and narrow. The affected tests were left to gating.
`test_dashboard_assets.py` gained `system.js` in its file lists, including the one of files that may
name the SVG namespace.

After the first gate failed on the stylesheet token rules: the `--s-*` tokens are in the one `:root`
block, and `test_dashboard_tokens.py` lists the main-failing lane as a user of `--c-fail`. All
`tests/test_dashboard_*.py`, `test_system_timeline.py` and `test_temp_space_notice.py` passed on a
worker (GATEJOB-5596), and `tools/dashboard_contrast.py` passes.

After review: an old copy is covered by `tests/js/system_page.test.js` "a copy the server holds as
old" and `test_dashboard_system_doc.py::test_an_old_document_is_served_marked_held_while_the_next_is_built`.

### As shipped

Built to the Design, with these additions:

- **Phone header.** The fourth link made the header take a third line with the notifications button
  shown. Under 40rem the header links are smaller, with less space around them (smaller again under
  22.5rem), on every page. On a narrow run page the "System" link is hidden, as "Roadmap" is.
- **Waiting for another item** is a switch for the chart, as in the mockup: it lists no items.
- A chosen reason dims the other reasons in the chart for every period.
- The route's handler for the roadmap now serves both cached documents (`_cached_doc`).
- A copy the server marks as old (`held`, as the roadmap's) is drawn with a line saying when it is
  from, and is asked for again after 5 seconds.

## Rollout / migration

No stored data changes. The page appears when the dashboard service runs the new code.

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
