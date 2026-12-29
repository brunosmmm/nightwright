---
id: SPEC-0894
title: "Ideas page shows what nw did"
short_title: "Ideas page shows what nw did"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
kind: feature
parent: SPEC-0651
source_idea: IDEA-2242
depends_on: [SPEC-0885]
---

## Context

[SPEC-0885](./0885-keep-the-open-ideas-sorted-and-clean-by-themselves.md) made `nw` check open
ideas, close the ones with clear proof and ask about the rest. It records this on each idea
(`:NW_CARE:`, `:NW_CLOSED:`, `:NW_CHECKED:`, a Log entry) and lists it with `nw idea care`, with
`undo` and `keep` (`agentic/idea_care.py`, `view`, `undo`, `keep`). The dashboard's Ideas page shows
none of it apart from the close reason and the Log of one idea. This spec is the part of IDEA-2027
that was split off for the page.

## Goals / Non-goals

**Goals**
- A person who opens an idea sees at the top what `nw` did to it, or when it last checked it.
- A person sees on the Ideas page what `nw` did lately, lists what it closed and what it asks about,
  and answers there: Undo, Close, Keep open.

**Non-goals**
- Changing when `nw` checks, closes or asks, or what it records.
- The duplicate and spec-done flags of SPEC-0885: they are not questions and stay in `nw idea care`.
  Duplicate proposals are IDEA-2243.
- The terminal app and the output of `nw idea care`.
- Notifications about closes or questions.

## Decision

The dashboard's ideas document carries, per idea, what `nw` closed, asks or last checked. The Ideas
page shows it in places it already has: a line under the idea's title, lines in "What changed
lately", two list filters in the row of filters, and buttons in the idea's row of actions. Undo,
Close and Keep open are previewed, then confirmed, like the page's other actions, and go through
the functions behind `nw idea care` and the idea close. Nothing on the page's layout moves and no
panel, section, column or card is added.

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: The Ideas page now shows what nw did, with Undo, Close and Keep
    inside: system
    parts:
      - {name: Dashboard, mark: changed, says: "Shows closes, checks and questions", file: dashboard/}
      - {name: Idea care, mark: changed, says: "Takes Undo and Keep from the page", file: idea_care.py}
      - {name: Ideas and specs, says: Holds what nw did on each idea}
    links:
      - [Dashboard, Idea care, "reads, undoes, keeps"]
      - [Dashboard, Ideas and specs, reads and closes]
      - [Idea care, Ideas and specs, marks and closes]
```

## Design

### 1. Data (`dashboard/ideas_build.py`, `dashboard/ideas.py`)

`build` calls `idea_care.view(cfg)` once, before it loads the board (`view` drops the task cache).
Each list row, and so each detail, gets `care`: `"none"`, or an object with the keys below, each an
object or `null`.

| Key | Source | Fields |
|---|---|---|
| `closed` | the `closed` list of `view` | `date`, `text` |
| `ask` | the `asks` list of `view` | `date`, `class`, `evidence` |
| `checked` | `:NW_CHECKED:` of the idea | `date`, `class` |

- `closed.text` is the idea's `CLOSE_REASON` when it starts `Closed by nw on ` (for a verdict close
  this reads `Closed by nw on <date>: already built by SPEC-n`). Otherwise (a close by one of the
  other writers of SPEC-0885 §3) it is `Closed by nw on <date> (<by>): <evidence>`, with the values
  of the closed list.
- `ask.class` is `already built`, `partly built`, `outdated` or `unclear`, and `settled` for an
  offer of a rule close. `ask.date` is the date of `:NW_CHECKED:`, else of `:NW_CARE:`, else `none`.
- When `view` raises, the document is built with `care: "none"` everywhere and a warning is logged.
- `ideas.watermark` includes `idea_care.store_path(cfg)`, so a changed offer rebuilds the document.

### 2. "What changed lately"

`build` adds these entries to `activity`, for listed ideas only, then sorts newest first and cuts to
`ideas_board.ACTIVITY_LIMIT`. `ideas_board`, which the terminal app uses, is unchanged. The dates are
days, so an entry shows no clock time.

| `kind` | One per | Shown as |
|---|---|---|
| `nw-closed` | idea with `care.closed` | `closed by nw`, the title and the id |
| `nw-asks` | idea with `care.ask` and a date | `nw asks`, the title and the id |
| `nw-checked` | project and day | `nw checked N ideas; nothing closed or asked` |

- An idea that has a `built` entry on the day of `care.closed.date` keeps it and gets no
  `nw-closed` entry (the note under its title still says `Closed by nw`). Otherwise the `nw-closed`
  entry replaces the `updated` entry of the same idea on that day.
- `nw-checked` counts the ideas whose last check is that day and that have neither `care.closed` nor
  `care.ask`. It carries `project` and `count`, has `id: "none"`, is not a link and follows the
  chosen project. A later check moves an idea to the later day.

### 3. Filters (`static/ideas.js`)

The row of filters (the one with the state pills and the "Include" boxes) gets two toggle buttons,
`Closed by nw N` and `nw asks N`. Each shows only when N is above zero; N follows the chosen project
and the search, on every tab.

- With one pressed, the list holds those ideas whatever their tab, newest `closed.date` or
  `ask.date` first. The "Include" boxes and state pills do not apply, and no tab reads as pressed.
- Pressing it again or picking a tab returns to the tab. So does opening an idea that is not in the
  filtered list, and the last idea leaving the list.

### 4. The note on an idea (`static/ideas_reader.js`, `static/ideas.js`)

One line under the title, the first that applies. Spec and idea ids in it are links, as elsewhere.

1. `care.closed`: `closed.text`, in place of the line about the spec ("Already built as SPEC-n.").
2. `care.ask`: `nw asks: close this idea? Last check on <date>: <class>. <evidence>` (without the
   "Last check" sentence for `settled` or a date of `none`).
3. `care.checked`, for an idea that is open or in flight:
   `Last check by nw on <date>: <class>.`

The idea's row of actions gets **Undo** for case 1 and **Close** and **Keep open** for case 2. A
press shows the effects of §5's plan with a confirm button. Like the queue control, the node is kept
across redraws, so an open preview, a message and the focus survive. After an apply the page loads
the list and the idea again. A saved build without `care` shows none of this.

### 5. Actions (`dashboard/care_actions.py`, `dashboard/server.py`)

`POST /api/care/<IDEA-n>/plan|apply`, body `{"form": "undo" | "close" | "keep"}`, plus `plan_token`
on apply. It goes through `server._post_answer`, so identity, CSRF check, audit line and cache
expiry are those of the other actions. The token is bound to the caller, the idea, the form, its
state, title and Summary, and its closed or asked entry. A plan or apply whose idea is not on the
list the form needs, or whose bound facts changed, is refused with 409 and writes nothing.

| Form | Needs | Apply |
|---|---|---|
| `undo` | on the closed list | `idea_care.undo`, `decided_by` "a person on the Ideas page" |
| `keep` | on the asks list | `idea_care.keep`, same `decided_by` |
| `close` | on the asks list, no live campaign | `explore.close_idea(cfg, id, "drop", reason=…)` |

- The close reason is `Closed from the Ideas page on nw's question: <class>. <evidence>`. It is a
  person's close: it writes no `:NW_CLOSED:` and is not on `nw`'s list. The plan's effects name the
  idea's spec when it has one.
- `idea_care.undo` and `keep` get an `env` argument passed to `who`; the dashboard passes an empty
  one, so the entry reads `Carried out by: a person` however the server was started.
- A refusal of `idea_care` or `explore` is relayed as the 409's error text.

### Map changes

- `Dashboard`: uses `Idea care` (reads, undoes, keeps); `does` unchanged.

## Alternatives considered

- **A new "nw" tab or panel** — changes the approved layout for two lists that fit the filter row.
- **One feed line per check** — up to 20 a day would push captures and builds out of the feed.
- **Read the Log entries for the feed** — the three fields already hold the last close and check.
- **Reuse `/api/ideas/<IDEA-n>/plan`** — that route means "queue this idea".

## Acceptance criteria

- [x] An idea `nw` closed shows its `Closed by nw on <date>: …` line under the title, in place of
      the spec sentence; one `nw` asks about shows the question with its class and evidence; an open
      idea that was only checked shows the date and class of the last check.
- [x] An idea that was undone, or closed by a person, shows no "Closed by nw" line and is in neither
      filter.
- [x] "What changed lately" holds one line per `nw` close (the `built` line where the idea has one
      that day, else `closed by nw`), one per question with a date, and one counted line per project
      and day for the other checks; it follows the chosen project.
- [x] `Closed by nw N` and `nw asks N` list exactly the ideas of the closed and asks lists of
      `nw idea care` that the page shows, across tabs, newest first, and can be left as §3 says.
- [x] Undo reopens the idea as `nw idea care undo` does, Keep open does what `nw idea care keep`
      does, and Close drops the idea with the reason of §5; each is previewed first, audited, and
      shows on the page after the apply.
- [x] A stale or unlisted request, a wrong CSRF or plan token and a close of an idea with a live
      campaign are refused and write nothing.
- [x] A changed care store rebuilds the ideas document, an unreadable one leaves the page working,
      and a saved build without `care` draws as before.
- [x] The system map says that `Dashboard` uses `Idea care`.

## Test plan

- **Automated tests:** new `tests/test_dashboard_idea_care.py` with
  `pytestmark = pytest.mark.fast`, on a temporary ideas file and data dir:
  - `care` in rows and details for a verdict close, a writer close, a question, a rule offer, a
    plain check, an undone idea and an unreadable store;
  - the activity entries, the checked count, the order and the cap; a `spec-status` close of a built
    idea, which keeps its `built` line and gets no `nw-closed` entry that day; a close without a
    `built` line that day, whose `nw-closed` entry replaces the `updated` one; the watermark changes
    with the store;
  - each action's plan and apply, the written entry and fields, the audit line, and each refusal.
- `tests/test_dashboard_page_logic.py` gets cases for the two filters (counts, order, leaving), the
  three note lines, the feed lines, the buttons' preview and confirm across a redraw, and a row
  without `care`.
- `tests/test_system_map.py` is updated for the new use.
- **Existing tests:** `tests/test_idea_care.py`, `tests/test_dashboard_cache.py`,
  `tests/test_dashboard_idea_actions.py`, `tests/test_dashboard_ideas_integration.py`,
  `tests/test_dashboard_http_readonly.py`, `tests/test_dashboard_layout.py`,
  `tests/test_dashboard_assets.py`, `tests/test_dashboard_server_assets.py` and
  `tests/test_dashboard_packaging.py` pass.
- **Manual verification:** none.
- **Regression guard:** `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit
  0, and the project's gates pass.

### Test record (2026-12-29)

- `uv run pytest -q` on `test_dashboard_idea_care`, `test_dashboard_page_logic`, `test_system_map`,
  `test_idea_care`, `test_dashboard_cache`, `test_dashboard_idea_actions`,
  `test_dashboard_ideas_integration`, `test_dashboard_http_readonly`, `test_dashboard_assets`,
  `test_dashboard_server_assets` and `test_dashboard_packaging`: pass. `test_dashboard_layout`
  passed on a worker (GATEJOB-5547). `node --test tests/js/ideas.test.js`: 51 pass.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0. The affected tests
  and the other suites are left to gating.
- AC1: `tests/js/ideas.test.js` "the note under the title";
  `test_dashboard_idea_care.py::test_rows_and_details_say_what_nw_did`, `::test_a_writers_close_and_a_lost_reason`.
- AC2: `::test_undone_person_closed_and_unmarked_ideas`; `ideas.test.js` "the two filters".
- AC3: `::test_the_feed_holds_closes_questions_and_a_count`, `::test_feed_rules_order_and_cap`,
  `::test_a_writers_close_and_a_lost_reason`; `ideas.test.js` "the feed says what nw did".
- AC4: `::test_rows_and_details_say_what_nw_did`; `ideas.test.js` "the two filters", "pressing a
  filter".
- AC5: `::test_undo`, `::test_undo_of_a_close_from_exported`, `::test_keep`, `::test_close`;
  `ideas.test.js` "Close and Keep open are previewed", "Undo, a refused apply".
- AC6: `::test_refusals_of_the_request`, `::test_a_changed_fact_refuses_the_apply`,
  `::test_close_waits_for_a_live_campaign`, `::test_close_of_an_id_two_ideas_carry_is_refused`,
  `::test_a_refusal_below_is_relayed`, `::test_an_expired_confirmation_is_refused`.
- AC7: `::test_a_changed_store_rebuilds_the_document`,
  `::test_an_unreadable_store_or_view_leaves_the_page_working`; `ideas.test.js` "the two filters",
  "the note under the title".
- AC8: `test_system_map.py::test_own_map_loads_and_holds_the_named_parts`.

### As shipped

Built to the Design, with these points it left open:

- A close is refused with 409 when more than one idea carries the id, as Undo and Keep open are.
- At most one filter is pressed: pressing the other one replaces it. A search still waiting for
  the server's answer does not leave the filter.
- After an apply the idea's buttons stay away until the list says something else about it, so an
  older build of the document does not offer the same action again.
- `test_dashboard_ideas_integration.py` lists `care` among the row keys.

## Rollout / migration

No data moves. The next build of the ideas document adds `care`.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
