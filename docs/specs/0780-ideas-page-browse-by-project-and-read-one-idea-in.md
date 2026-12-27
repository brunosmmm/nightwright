---
id: SPEC-0780
title: "Ideas page: browse and search ideas by project, with state pills"
short_title: "Ideas page: browse and search"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1736
parent: SPEC-0711
kind: feature
tags: [dashboard, ideas]
depends_on: [SPEC-0715, SPEC-0754]
---

## Context

The dashboard serves the idea list, one idea in full and search
([SPEC-0715](./0715-ideas-page-data-list-full-detail-and-search.md)), and no page shows them. In the
browser an idea is still a title and a hover card on the roadmap.

The human reviewed a mockup on 2026-12-27 and asked for a way back from an idea and for state pills;
both are in it. `docs/design/ideas-page/` (`README.md`, `template.html`, `mock.js`) is the reference
for looks, behavior and words. The mockup reads a private data dump.

The page is built in two parts. This spec is the first: the view, the list, search, state pills and
the overview. The second, "Ideas page: read one idea in full" (under *Split remainders*), is the
idea reader.

The documents lack some facts the mockup shows: project color slots, why a run stopped, where a
stopped or waiting run resumes, what a queued idea waits for, whether an idea was explored, and the
title, status and kind of a spec. Search returns at most 200 hits, too few to count matches per tab.

## Goals / Non-goals

**Goals**
- Ideas can be browsed in the browser as in the terminal's ideas tab: projects with counts, ideas by
  bucket, and search.
- Every idea shows one state pill, read from its live queue campaign first.
- Every idea has its own address that can be opened, shared and reloaded; Back works.
- The list and overview match the approved mockup, light and dark, desktop and phone.

**Non-goals**
- Editing ideas in the browser (SPEC-0711).
- Changes to the terminal's ideas tab, `nw idea search`, or the layout of other dashboard pages
  (the header gains one link).
- Project, tab, search text or state filter in the address. As in the mockup, only the idea is.

## Decision

A new view `#/ideas` of the dashboard page, in its own script, draws the mockup's projects row, list
and overview from the SPEC-0715 documents. The documents gain the missing facts, taken from the code
the terminal uses. An idea's state pill is read from its live queue campaign first, and from its spec
second. An open idea shows a minimal view (back bar, title, pair, pill) until the reader is built.

## Design

### Added data (`agentic/dashboard/ideas_build.py`, `ideas.py`, `server.py`)

The schema names stay; all keys are additions and follow SPEC-0715's "unknown is explicit" rule.

| Where | Key | Value |
|---|---|---|
| list | `specs` | `{spec id: {title, status, kind}}` for every spec `load_board` read (`Board.specs`, new field, so no second read) |
| list | `project_slots` | `{project: 1..8}` from `project_colors.slots`, as `identity_doc.annotate` |
| row | `explored` | the explore count (also stays in the detail document) |
| row | `waiting_on` | `ref` of the first prerequisite with `met` false, else `"none"` |
| row `runs[]` | `reason` | `park.reason` of a `PARKED` campaign, else `"none"` (`CampaignRef` gains `park_reason`) |
| row `runs[]` | `resume_to` | `park.resume_to` of a `PARKED` campaign, `waiting.resume_to` of a `WAITING` one, else `"none"` (`CampaignRef` gains `resume_to`); the reader's Spec step follows it |

`ideas` rows are emitted in the terminal's order: the all-projects buckets of the board, in
`BUCKET_ORDER`, each already sorted. Rows without an id stay left out.

`GET /api/ideas/search?q=&ids=1` answers `query`, `total` and `ids`, every matching idea id in rank
order, with no limit. The other rules of the route (including the 200-character `q`) are unchanged,
and so is the answer without `ids=1`.

### Page files

- New `static/ideas.js`, in the pattern of `lanes.js` (`window.nwIdeas`, `module.exports` under
  node). Pure functions hold the rules (pill, list filtering and order); a controller draws them. It
  is added to `assets.ROUTES` and `index.html`.
- `index.html` gains the header link `Ideas` (`#/ideas`), with `aria-current="page"` while open, and
  a `<section id="ideas">`. `app.js` routes `#/ideas` and `#/ideas/<IDEA-n>` like its other views and
  sets the title `IDEA-n · nightwright`. The legend is hidden on this view.
- The mockup's styles go into `app.css`, every rule scoped under `#ideas`, `body.ideas` or the new
  link, so other pages do not change. Existing color tokens and `pj-sN` classes are used.
- All nodes are built with `createElement` and text nodes: no `innerHTML` or `insertAdjacentHTML`.
  The CSP (`style-src 'self'`) forbids `style` attributes. Project colors are classes; bar widths are
  set through `element.style` in script.

### Fetching

The list is fetched only while the view is open and visible, then every 15 s with `If-None-Match`.
503 is retried after `Retry-After` and shows "loading" (or the error text after a failed first
build). `error` other than `"none"`, or `restored`, puts one line above the list saying the data is
old and from when. A redraw keeps the scroll positions and the search field's focus.

### Layout and behavior

As in the mockup, which wins over this summary for looks and words:

- **Projects row**: "All projects" and each project with its open count, "(no project)" last.
- **List**: search field; tabs Open, In flight, Built, Dropped with counts for the selected project
  and search; state pills with counts that filter the tab (shown when it holds more than one state);
  "Include N review follow-ups", off by default, for titles matching the mockup's follow-up pattern,
  which are also retitled as there. A row has title, pill, project tag (all projects only),
  `IDEA-n / SPEC-n`, priority, open questions and age. 80 rows are drawn and more on scroll. Rows are
  links (`<a href="#/ideas/IDEA-n">`) so they open in a new tab.
- **Overview** (no idea open, not on a phone): recent changes by day from `activity`, each opening
  its idea, and "Last 7 days" new and built per project from `projects`.
- **Open idea, minimal view**: the back bar ("Back to recent changes", "Back to the list" on a
  phone), project tag, pair, pill and title. On a phone it replaces the list.
- **Pair**: the spec shown is `via` when it is not `"none"`, else `id`; a string `spec` is shown as
  it is ("no spec yet", "SPEC-NNNN unmerged").

### State pill

A **live run** is the newest entry of `runs` whose state is not `MERGED`, `HANDED_OFF` or
`ABANDONED`. An Open idea with a live run is listed under In flight, as the approved mockup says
("A queued idea without a spec is in the In flight tab"). This is placement on this page only; the
document's `bucket` stays the terminal's.

Built and Dropped ideas show "Built" and "Dropped". Otherwise, the first match (spec kind and status
come from the row and `specs`):

| Condition | Pill | Group |
|---|---|---|
| live `SPEC_WRITING` / `SPEC_REVIEW` | Writing the spec / Spec in review | Running |
| live `OPENING` / `IMPLEMENTING` | Starting / Building | Running |
| live `GATING`, `TRIAGING` | Running tests | Running |
| live `REVIEWING`, `DIVERGENCE_TRIAGE` / `CLOSING` | In review / Closing | Running |
| live `QUEUED`, `WAITING` | Waiting for `waiting_on`, or "Waiting for a slot" | Waiting |
| live `PARKED` | "Stopped, " + reason in words; "needs a decision" for `human_decision` or `none` | Stopped |
| live, any other state | the state in words | Running |
| spec kind `epic` | "Epic", plus ", N of M built" with a roll-up | Epics |
| merged spec | "Spec ready, not queued" (`accepted`), "Spec missing", else "Spec <status>, not queued" | Not in the queue |
| `SPEC-NNNN unmerged` | "Spec not merged, not queued" | Not in the queue |
| In flight, no spec | "Started, not queued" | Not in the queue |
| `explored` > 0 or state `INCUBATE` | Explored | Explored |
| else | New | New |

In flight is ordered Running, Waiting, Stopped, then the rest, keeping the document's order inside
each group.

### Search

Typing filters at once on id, spec, and title from the list; after 200 ms the page asks
`search?q=&ids=1` and adds those ids. Every word must match. Rows keep the list's order, not the
rank. An answer for an older query is dropped. A `q` is cut to 200 characters. When the tab has no
match, the mockup's sentence points to the other tabs' counts.

### Address and keyboard

Opening an idea sets `#/ideas/IDEA-n`, so reload, sharing and browser Back work; the back button goes
to `#/ideas`. Opening an address selects what is needed to show the row (its project when another one
is selected, its tab, follow-ups, a cleared search or state filter). Ideas are matched by number, so
zero padding does not matter. An unknown id shows the overview, as the mockup does.

Only while the view is open, and not while typing or with Ctrl, Alt or Meta: `j`/`k` next/previous
row, `/` search, `[`/`]` previous/next project.

## Alternatives considered

- **A separate HTML page** — a second header, theme and live state to keep in step.
- **Copy `mock.js`** — it builds HTML strings and `style` attributes, which the CSP and SPEC-0711's
  "org text is data" rule exclude, and it searches bodies the list does not carry.
- **Move a queued idea to In flight in the board** — it would change the terminal's ideas tab.

## Acceptance criteria

- [x] The list document has `specs`, `project_slots`, `explored`, `waiting_on` and each run's
      `reason` and `resume_to`; rows are in the terminal's order per bucket.
- [x] `search?ids=1` returns every match (more than 200 when there are that many) in the rank order
      of the plain search, and the plain search is unchanged.
- [x] The header has an `Ideas` link, and `#/ideas` shows the projects row, the four tabs, state
      pills, the follow-ups box and the overview, matching the mockup in light and dark at desktop
      and phone width, with no horizontal scrolling on the phone and no CSP errors.
- [x] Each row of the pill table gives that pill and group; an Open idea with a live run is under In
      flight; In flight is in the stated order.
- [x] A word that is only in an idea's Log finds it; an id or spec number finds it; tab counts
      follow the search.
- [x] `#/ideas/IDEA-n` shows that idea's back bar, title, pair and pill on a fresh load, Back
      returns, rows are links, and `j`, `k`, `/`, `[`, `]` work as described and do nothing on other
      views.
- [x] Loading, failed and restored data are each said in words; the view asks for no ideas route
      while another view is open.
- [x] Apart from the header link the other dashboard views look and behave as before, `ideas.js`
      uses neither `innerHTML` nor `insertAdjacentHTML` and sets no `style` attribute, and no idea
      data dump or built mockup page is committed.

## Test plan

- **Automated tests:**
  - Extend `tests/test_dashboard_ideas_integration.py` (already marked `integration`): the added
    keys, including a parked run with a reason and `resume_to`, a waiting run with `resume_to` and an
    unmet prerequisite; row order against `Board.buckets` for all projects and one project; `ids=1`
    with more than 200 matches, rank order, and the unchanged plain answer.
  - New `tests/js/ideas.test.js` (node, `fakedom.js`): the pill table row by row, live-run placement
    and In flight order; follow-up filter and retitle; search merge and stale answers; titles with
    HTML show as characters; routes, the minimal view, unknown id, keys on and off the view; 503,
    `error` and `restored`; no ideas request off the view; a source check for `innerHTML`,
    `insertAdjacentHTML` and `setAttribute("style"`.
  - A new test in `tests/test_dashboard_page_logic.py` (already marked `fast`) runs that file under
    node and fails without node; `tools/affected_tests.py` selects it for `ideas.js`.
  - Extend `tests/test_dashboard_server_assets.py`: `/ideas.js` is served and `index.html` loads it
    and has the link. It adds no second tier marker.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification** (read only; this checkout's dashboard on a spare port, without replacing
  the running one's `server.json`, as in SPEC-0715):
  1. Build the mockup with `docs/design/ideas-page/build.py` outside the repo from a local data dump,
     or use the built copy named in IDEA-1736's Log; compare its list and overview with the page at
     about 1800, 1300 and 390 px wide, light and dark, and check the console for CSP errors.
  2. Compare the project counts and the first rows of each tab with `nw tui`'s ideas tab.
  3. Reload and share an idea address, use Back, and the keys.
  4. Note the list size, plain and gzipped: at most 1.8 MB and 350 KB. Write it under *As shipped*.
- **Regression guard:** the existing dashboard page, asset, page-logic and ideas tests pass; a visual
  look at the main page, the roadmap and a run page shows only the new link.

### Test record (2026-12-27)

- `node --test tests/js/ideas.test.js`: 13 passed.
- `uv run pytest` over `test_dashboard_ideas_integration`, `test_dashboard_page_logic`,
  `test_dashboard_server_assets`, `test_dashboard_assets`, `test_dashboard_layout`,
  `test_dashboard_packaging`, `test_dashboard_page`, `test_dashboard_theme`, `test_dashboard_server`,
  `test_dashboard_readonly`, `test_dashboard_http_readonly`, `test_dashboard_imports`,
  `test_tui_ideas_board` and `test_tui_ideas_queue`: all passed (one skip), after fixing four
  failures of the first run. `python3 tools/test_tiers.py --check` exits 0,
  `tools/dashboard_contrast.py` exits 0; `test_test_waits.py` passes.
- The affected-test selection and the full suite were left to the queue's gates.
- Manual, live store, read only: `server.make_server` on a free loopback port over a scratch
  `data_dir` that linked the real campaigns and outbox, so neither `server.json` nor the running
  dashboard's build file was touched; headless Chromium.
  1. Compared with the built mockup at 1800, 1300 and 390 px (the page was also looked at in
     dark at each width): same layout and words. No horizontal scroll at 390 px; no console or CSP
     errors. Row order differs from the mockup's data, being the terminal's.
  2. Compared with `ideas_board.load_board`, which the terminal's tab draws (the TUI itself was
     not opened): project counts and the first rows of Open, Built and Dropped agree; Open is 798
     against 803, the five ideas with a live run being under In flight.
  3. A fresh load and a reload of `#/ideas/IDEA-1736`, Back, the back bar, `j`, `k`, `[`, `]`,
     `/` and a spec-number search behaved as described, on desktop and phone width.
  4. List size: 1,325,709 bytes plain, 226,844 gzipped (limits 1.8 MB and 350 KB).
  - Main page and roadmap: only the new header link.

Fix loop 1 (the gate's two style guards): the projects row takes its slot colors from per-slot
rules, and the old-data line is a `--fg` notice with a ⚠. The new waiting marks are listed in
`test_dashboard_tokens.py`. A search left unanswered (the view left, or a failed request) is now
asked again when the list next answers. `tests/test_dashboard_*.py` without `-x`: 1098 passed,
3 skipped, 1 failed (`test_dashboard_roadmap.py::test_a_spec_file_edit_shows_after_max_stale`,
which passed when that file was run alone). Tests were added after that run; the files they are in
were rerun and passed (`test_dashboard_page_logic.py` had four failures in one four-worker run on
a loaded machine and passed with two workers). `tools/dashboard_contrast.py` exits 0. The projects row (selected and not)
and the old-data line were looked at in light and dark.

Fix loop 2 (the review): on a phone the list keeps its place while an idea is open; a fresh load of
an idea address scrolls the list to its row, also when the cached list did not have the idea; `j`
and `k` move the focus with the selection when a row had it; leaving a run page no longer
overwrites the idea's title. The tests for these fail on the previous code. By hand, headless
Chromium against a throwaway server with 150 generated ideas: at 390 px the list is where it was
after the back bar and after browser Back; at 1300 px a fresh address shows the selected row.

Tests per criterion (`T` = `tests/`, `I` = `tests/test_dashboard_ideas_integration.py`,
`J` = `tests/js/ideas.test.js`, `A` = `tests/test_dashboard_assets.py`):

- AC1: `I::test_page_facts_in_the_list`, `I::test_page_facts_without_colors_or_a_known_prerequisite`,
  `I::test_rows_are_in_the_terminals_order`.
- AC2: `I::test_search_ids_is_every_match_in_the_plain_order`,
  `I::test_search_limit_defaults_to_50_and_is_capped_at_200`.
- AC3: `T/test_dashboard_server_assets.py::test_ideas_script_is_served_and_the_page_links_to_it`,
  `J::the list, the overview and the minimal view of one idea`,
  `J::state pills, the follow-ups box, the tabs and the projects row filter the list`,
  `A::test_the_ideas_page_follows_the_theme_and_is_one_column_on_a_phone`,
  `J::a row shows its pair, priority, open questions, age and, under All projects, its project`,
  `J::recent changes open their idea, and a chosen project limits the overview`. The look itself and
  the absence of CSP errors were checked by hand.
- AC4: `J::the pill table, row by row`,
  `J::an open idea with a live run is in flight, ordered running, waiting, stopped, the rest`.
- AC5: `I::test_search_ids_is_every_match_in_the_plain_order`,
  `J::search filters at once, then adds the server's ids and drops a stale answer`,
  `J::a late answer after leaving is dropped, and a lost search is asked again`.
- AC6: `J::the list, the overview and the minimal view of one idea`,
  `J::a fresh load of an address selects what shows the row`, `J::an address clears what hides its row`,
  `J::j, k, /, [ and ] work on the view and nowhere else`,
  `J::keys with a modifier or in a field do nothing`,
  `J::on a phone the list keeps its place while an idea is open`,
  `J::a fresh load scrolls the list to the row of the address`,
  `J::an address of an idea the cached list lacks is shown when a later list has it`,
  `J::j and k take the focus to the new row, when a row had it`,
  `J::a superseded spec is shown and judged as its successor`.
- AC7: `J::loading, failed and restored data are said in words`,
  `J::a fetch that fails after a list keeps it, says so, and a 304 takes the line away`,
  `J::no ideas route is asked for while another view is open or the page is hidden`,
  `J::the router: the header link, the views and the title`,
  `J::through the app: the list is asked for again when the page is shown, and the title is the idea's`.
- AC8: `A::test_the_ideas_styles_reach_no_other_view`, `A::test_app_js_forbidden_tokens`,
  `A::test_no_ideas_data_or_built_mockup_is_committed`,
  `J::the script writes no markup and sets no style attribute`.

### As shipped (2026-12-27)

- `search?ids=1` also matches each idea's id and spec ids, so a number and a Log-only word find
  an idea together. The plain search's hits come first, in its order; matches that need an id
  follow. The plain search is unchanged.
- A `foreign` or `?` spec link reads "Spec status unknown" (Not in the queue) and takes no kind
  from `specs`.
- The projects row counts open ideas from the rows after live-run placement.
- In flight's "rest" is ordered by pill group, as in the mockup.
- `runs[].resume_to` is served but not yet read; the reader uses it. Escape is left to the reader
  too.
- The new media queries are written in `em` and row links are set through `a.href`: the page's
  existing CSS and script guards require both.

## Rollout / migration

One change, no data moves. The dashboard server is restarted to serve the new script and keys. A
saved ideas build from before the change lacks the new keys until the next build, so the page treats
a missing key as `"none"`.

## Split remainders

- IDEA-1902 — Ideas page: read one idea in full — second part of SPEC-0780, replacing its minimal view with the mockup's reader (needs: this)
  - Data and fetching: detail document gains `built_at` (`BoardItem.built_at` in ISO form, else `"none"`); the open idea's detail is fetched on open and again when the list's `rev` changes, a late answer for another idea is dropped, and a redraw keeps scroll and opened folds.
  - Reader: back bar that stays while scrolling, project tag, pair, pill, title, progress line, actions, Summary (Findings for a follow-up), Questions (open with priority and rationale, then answered), Log (all entries, newest first, long ones folded), side column (Epic, Parts, Waits for, Holds back, Queue runs, Closed, Suggested next step, Details); phone layout.
  - Every fact of the terminal's detail pane is shown, absent ones as `none` or `not recorded`. Queue runs are campaign id, day and state as text. Details adds `Spec: <id>, superseded by <via>` when `via` is not `"none"`, and lists state, created, workstream, handed off, explored, folded into, superseded by, close reason, research, extensions, open clock and the spec's title, outbound and exported.
  - Progress line: the mockup's, but the Spec step follows the live run: "being written" for `SPEC_WRITING`, "in review" for `SPEC_REVIEW`, "accepted" (done) for `IMPLEMENTING`, `GATING`, `TRIAGING`, `REVIEWING`, `DIVERGENCE_TRIAGE` and `CLOSING` even when the spec is missing or unmerged on the base branch. For a live `PARKED` or `WAITING` run it follows `runs[].resume_to` as if that were the state. Otherwise the merged spec's status, "not merged yet", or "not yet".
  - Org text: built as DOM nodes, never parsed as HTML; headings, lists, code blocks, inline code, bold, follow-up finding rows; `http(s)` links are anchors (new tab, `noopener noreferrer`), other targets such as `javascript:` are text.
  - Idea and spec references with the mockup's hover card; Copy link (selectable address without a clipboard) and the action sentences (no "Add to queue" or "Open its run" button); Escape and back; "IDEA-n was not found" for an unknown id.
- IDEA-1737 — Ideas page: open ideas from every dashboard page, and add an idea to the queue from it — the mockup's "Add to queue" button and preview, "Open its run", the idea view's links to its spec's run and its epic on the roadmap, and idea ids on other dashboard pages opening this page (needs: this; Ideas page: read one idea in full)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
