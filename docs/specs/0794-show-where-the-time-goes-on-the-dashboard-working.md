---
id: SPEC-0794
title: "Show where the time goes on the dashboard: working against waiting, by cause"
short_title: "Waiting time on the dashboard"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1799
parent: SPEC-0651
kind: feature
tags: [agentic, dashboard, scheduling]
depends_on: [SPEC-0664, SPEC-0745, SPEC-0777]
---

## Context

[SPEC-0664](./0664-see-where-campaign-time-goes-working-against.md) measures working time against
waiting time, split by cause, and `/api/snapshot` carries `wait_now` and `wait_totals` on campaign
rows. No page reads them, and there is no view per project. This is what is left of criterion 1 of
[SPEC-0651](./0651-nw-scheduling-what-runs-when-why-work-waits-and.md).

The human approved a mockup on 2026-12-27:
[`docs/design/time-and-order`](../design/time-and-order/README.md). It is the live dashboard with
small additions, and nothing that is there now moves. This spec builds its three waiting-time
additions: "held up N%" in the status line with its hover, "Time so far" in two hovers, and the
waiting time on the run page. The landing times are
[SPEC-0777](./0777-draw-the-forecast-on-the-dashboard.md), already built.

```nw-picture
part: Dashboard
picture: none
```

## Goals / Non-goals

**Goals**
- The home page says which share of today's time was spent held up, and its hover says where the
  time went in each project.
- The hover of a campaign card and of a queued row says how long it has worked and waited, and why.
- The run page says how much of a campaign's total time was waiting, and lists the causes.
- The words and places are those of the approved mockup.

**Non-goals**
- Order suggestions on the dashboard (IDEA-1792), reordering by hand (IDEA-1868) and automatic
  reordering (IDEA-1793), although the same mockup shows the first two.
- Periods other than today on the home page. `nw campaign waits` keeps serving them.
- "Time so far" in the hover of a delivered row, or anything on the roadmap or the ideas page: the
  mockup adds nothing there.
- A new cause, or a change to how time is measured or recorded.

## Decision

The dashboard draws the approved additions from the one wait computation of `agentic/waits.py`.
The server adds what the pages cannot derive: today's totals per project in the snapshot, the
start of an open work stretch on each row, the wait fields on every queued row, and a campaign's
totals in the run page's document.

Parked time is never shown as waiting. In today's totals, time waiting for other work
(`dependency`) is not "held up" either: it is listed apart as waiting its turn. For one campaign
(hovers and run page) that time is waiting, under "for other work".

## Design

### Server

`src/nightwright/agentic/waits.py`:

- `row_fields` also returns `work_since`: the start of the open segment when the campaign is not
  closed and that segment is work, else null. `wait_totals` still stops where the open segment
  starts, so a row changes only when a segment ends.
- A new `today(cfg, evidence, now)` returns the totals of the current day of the server's local
  time, from midnight until `now` cut down to the whole minute (so the numbers, and the snapshot's
  `rev`, move at most once a minute because of the clock). It covers every campaign that is not
  closed and every campaign closed today (a closed one with `updated_at` before midnight is
  skipped), whether or not a row of the snapshot shows it. It includes open segments.
- `row_fields` and `today` take segments from one helper. A closed campaign's segments are kept
  the way its row fields are kept now (SPEC-0705) and are not recomputed on each build. A campaign
  that cannot be computed is left out of the totals.

```json
{"day_start": "…", "until": "…",
 "projects": [{"project": "…", "work_s": 0, "held_s": 0, "turn_s": 0,
               "causes": {"campaign_slot": 0, "gate_slot": 0, "runner_restart": 0,
                          "merge_held": 0, "other": 0}}]}
```

`held_s` is the sum of `causes`; `turn_s` is the `dependency` time; parked time is in none of
them. Projects are sorted by name, and a project whose three numbers are all 0 is left out.

`compute_rev` ignores `waits_today.until`, so an idle server keeps its `rev`. `day_start` and the
day's seconds count, so the clock moves `rev` at most once a minute, while an open campaign's work,
held or turn time grows. `compute_rev` already drops every key named `held_s`; here `held_s` is
the sum of `causes`, which count, so a change in held time still moves `rev`. This narrows the rule
that a clock-only rebuild keeps the same `rev` (SPEC-0401).

`src/nightwright/agentic/dashboard/snapshot.py`:

- a new top-level section `waits_today` holds that document; it fails alone, like the other
  sections;
- every row of `backlog.rows` carries the wait fields, not only the rows of `backlog.top`. The
  home page draws the queue from `backlog.rows`.

`src/nightwright/agentic/dashboard/campaign.py`: the run page's document gains a section `waits`,
the `totals` of `waits.campaign_report` (`work_s`, `wait_s`, `parked_s`, `causes`), open segment
included. It fails alone.

### Words

One helper in `static/worknames.js`, used by the home page and the run page:

| Cause | Words |
|---|---|
| `dependency` | for other work |
| `campaign_slot` | for a free slot |
| `gate_slot` | for a test slot |
| `runner_restart` | for a runner restart |
| `merge_held` | for main to be green |
| `other` | between steps |

`parked` has no words and is never listed. Causes under 30 seconds are left out; the rest are
sorted longest first. A duration reads `under 1m`, `16m` or `1h 5m`, rounded to whole minutes.

`merge_held` also covers a close queued behind another merge. The approved words are kept: the
totals carry the cause only, not its detail.

### Home page (`static/home.js`, `static/app.css`)

- **Status line.** A fact `held up N%` directly before today's spend, with N in bold:
  `held_s / (work_s + held_s)` over all projects, rounded, and 0 when both are 0. When
  `waits_today` is an error the fact reads `held up unavailable`.
- **Its hover**, titled "Where the time went today": per project its mark, a "Working" bar and a
  "Waiting" bar (`held_s`) with their durations, then one indented bar per cause. A project with
  60 seconds or more of `turn_s` adds "<duration> waiting their turn behind other work, not
  counted". The hover ends with "Parked time is not counted either." With no project it says
  "Nothing yet today." under the title.
- **"Time so far"**, a section in the hover of a campaign card and of a queued row, after
  "Expected to land" and before "Cost" (card) or "Place in the queue" (queued row): the same
  Working, Waiting and cause bars for that campaign. It is the row's `wait_totals` plus the open
  stretch, counted from `wait_now.since` (under `wait_now.cause`) or `work_since` up to the
  snapshot's `generated_at`. Waiting is the sum of the causes without `parked`. A row whose
  `wait_totals` is null has no section.

The waiting bars use the page's existing waiting color (`--c-wait`).

### Run page (`static/runpage.js`, `static/app.js`)

With `W = wait_s - parked_s` from the `waits` section, and never more than the total time shown:

- after the total time in the identity line, muted: "<W> of it waiting". The button's spoken
  label says the same;
- its panel, below "Time per stage", adds a heading "Waiting <W>" and one row per cause, the cause
  words starting with a capital.

When the section is absent or an error, the run page is as it is now.

## Alternatives considered

- **Compute today's totals in the page from the snapshot rows** — rejected: the rows do not cover
  every campaign of the day, and their totals are for a campaign's whole life.
- **Send every campaign's segments to the page, as the mockup does** — rejected: it grows the
  snapshot with every campaign, for numbers the server can add up.
- **Put the open segment into `wait_totals`** — rejected: every build would change every running
  row; SPEC-0664 excludes it on purpose.

## Acceptance criteria

- [x] `today` returns, per project, work, held, turn and per-cause seconds of the current day only:
      a segment that began yesterday counts from midnight, parked time is in no number,
      `dependency` time is in `turn_s` and not in `held_s`, a campaign closed today is counted and
      one closed before today is not.
- [x] Two calls of `today` within one minute, with no new ledger event, return the same numbers,
      and the segments of a closed campaign are computed once across repeated snapshot builds.
- [x] A change of `waits_today.until` alone leaves the snapshot's `rev` as it was; a change of
      `day_start` or of a project's work, turn or cause seconds moves it.
- [x] The snapshot has `waits_today`, and every row of `backlog.rows` has `wait_now`,
      `wait_totals` and `work_since`, also beyond the first `BACKLOG_TOP` rows.
- [x] `work_since` is the start of the open work segment of a working campaign and null for a
      waiting or closed one.
- [x] The status line shows `held up N%` before today's spend with the stated formula, and
      `held up unavailable` when the section is an error.
- [x] Its hover shows, per project, the bars, the causes, the turn line from 60 seconds on, and the
      parked note, in the words above.
- [x] The hovers of a campaign card and of a queued row show "Time so far" in the stated place,
      including the open stretch and without parked time; a row without totals shows none.
- [x] The run page shows "<duration> of it waiting" and the panel's "Waiting" heading and cause
      rows, without parked time and never above the total; without the section it is unchanged.
- [x] The home page's layout sizes still hold with the new status fact, on desktop and phone.

## Test plan

- **Automated tests** (all extend existing modules, so no new speed-tier marker):
  - `tests/test_waits.py`: `today` (midnight clip, parked, dependency, closed today and before,
    minute rounding, closed segments computed once) and `work_since`.
  - `tests/test_dashboard_snapshot.py`: `waits_today`, its failing alone, and the wait fields on a
    backlog row beyond `BACKLOG_TOP`. `until` alone does not move `rev`, while `day_start` and a
    project's seconds do; `test_rev_ignores_ages_and_generated_at` and
    `test_rev_changes_with_cost` stub `waits.today` so they do not depend on the minute.
  - `tests/test_dashboard_campaign.py`: the `waits` section and its failing alone.
  - `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`): the status fact
    and its hover, "Time so far" in both hovers with an open wait, an open work stretch and no
    totals, and the run page's identity line and panel with, without and with a failed section.
  - `tests/js/runpage.test.js` (run by `tests/test_dashboard_page_logic.py`): the run page
    model's waiting time, with parked time and the cap at the total.
  - `tests/test_dashboard_layout.py`: the existing home page sizes with `held up N%` in the status
    line.
- **Manual verification:** compare the words and places with `docs/design/time-and-order`
  (`README.md`, `build.py`, `mock.js`) and note the result under `### Test record`.
- **Regression guard:** the dashboard and wait test files named above pass;
  `python3 tools/spec_lint.py` exits 0; `python3 tools/test_tiers.py --check` exits 0.

### Test record (2026-12-27)

Run and passing:

- `uv run pytest -q tests/test_waits.py tests/test_dashboard_snapshot.py tests/test_dashboard_campaign.py`
- `uv run pytest -q tests/test_dashboard_page_logic.py`: 18 passed and 4 cases of
  `test_an_app_js_edit_selects_the_node_driving_tests` timed out on a loaded machine (load about 25);
  those cases passed when run again alone.
- `node --test tests/js/page_logic.test.js` (264, with the pytest fixture) and
  `node --test tests/js/runpage.test.js` (37)
- `uv run pytest -q tests/test_dashboard_layout.py`: 81 passed. The first run failed four
  `test_a_narrow_computer_window_keeps_one_screen` cases, which led to the narrow window rule under
  As shipped.
- `python3 tools/spec_lint.py`, `python3 tools/test_tiers.py --check`

- After the gate failed `test_css_layout_rules` (a `min-width` above 360 px in `app.css`), the narrow
  window rule was rewritten: `tests/test_dashboard_assets.py` and `tests/test_dashboard_layout.py`,
  133 passed.
- The dashboard and wait test files, `-n 4`, with the gate's mark filter: 1299 passed, 3 skipped,
  and `test_dashboard_roadmap.py::test_a_spec_file_edit_shows_after_max_stale` failed. That file
  builds no wait data and passed three times alone (20 of 20).

The affected tests beyond these files were left to gating.

Tests per acceptance criterion:

- AC1: `tests/test_waits.py::test_today_counts_the_current_day_by_project_and_cause`,
  `::test_today_with_no_campaign_and_at_midnight`
- AC2: `tests/test_waits.py::test_today_is_cut_to_the_minute_and_leaves_out_what_it_cannot_compute`,
  `::test_a_closed_campaign_is_computed_once`
- AC3: `tests/test_dashboard_snapshot.py::test_rev_counts_the_days_seconds_and_not_until`
- AC4: `tests/test_dashboard_snapshot.py::test_waits_today_is_a_section_that_fails_alone`,
  `::test_every_backlog_row_has_the_wait_fields`
- AC5: `tests/test_waits.py::test_work_since_is_the_open_work_stretch`
- AC6: `tests/js/page_logic.test.js` "SPEC-0794 status line"
- AC7: `tests/js/page_logic.test.js` "SPEC-0794 status hover", "SPEC-0794 words"
- AC8: `tests/js/page_logic.test.js` "SPEC-0794 Time so far" (three tests)
- AC9: `tests/js/page_logic.test.js` "SPEC-0794 run page", `tests/js/runpage.test.js`
  "SPEC-0794 waiting time", `tests/test_dashboard_campaign.py::test_the_waits_section_is_the_campaigns_totals_and_fails_alone`
- AC10: `tests/test_dashboard_layout.py::test_home_fits_one_screen_and_stacks_on_a_phone`

Manual check against `docs/design/time-and-order` (read, not rendered side by side): the cause
words, "held up N%" before today's spend, the hover's title, turn line and note, "Time so far"
between "Expected to land" and "Cost" or "Place in the queue", "of it waiting" and the panel's
"Waiting" rows are those of `build.py` and `mock.js`.

### As shipped

- In a computer window of 821 to 1100 px the run page's identity line does not show "<duration> of
  it waiting": the line has no room and the page scrolled sideways. The time button's spoken label
  and its panel still say it. Wider windows and the phone layout show it.
- "Time so far" is in every `item` hover, as in the mockup, so also in that of a parked campaign the
  conductor handles. The escalation and park hovers have none.
- A `waits_today` error counts in the health line's "sections in error", like the other sections.
  Its hover says "unavailable". "Parked time is not counted either." also follows "Nothing yet
  today.".
- When the run page has no total time, it shows no waiting time. A cause row is never above the
  waiting total.
- Two more existing tests changed, because the new numbers move with the clock.
  `test_dashboard_flow_cards.py::test_rev_is_stable_and_a_build_writes_nothing` stubs `waits.today`,
  as the two `rev` tests of the Test plan do: its builds can straddle a minute. The clock keys of
  `test_identity_documents.py` gain `work_s`, `parked_s` and `causes`, so the run page's `waits`
  section is compared by its keys and not by its running seconds.

## Rollout / migration

No data moves and no setting. The snapshot and run page documents only gain keys. The additions
appear once the dashboard runs the merged code.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass; the project's gates pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
