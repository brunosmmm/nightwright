---
id: SPEC-0780
title: "Ideas page: browse by project and read one idea in full, built to the approved mockup"
short_title: "Ideas page"
status: proposed
owner: user
created: 2026-12-27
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
for looks, behavior and words. The mockup reads a private data dump. It has one known gap that must
not be copied: a spec still on its campaign's branch shows as "being written" although it is
accepted and being built.

The documents lack some facts the mockup shows: project color slots, why a run stopped, what a
queued idea waits for, whether an idea was explored, the built date, and the title, status and kind
of a spec. Search returns at most 200 hits, too few to count matches per tab.

## Goals / Non-goals

**Goals**
- Everything the terminal's ideas tab shows about ideas can be read in the browser: projects with
  counts, ideas by bucket, search, and one idea in full.
- Every idea has its own address that can be opened, shared and reloaded; Back works.
- Org text reads as text: headings, lists, code, links.
- The page matches the approved mockup, light and dark, desktop and phone.

**Non-goals**
- Editing ideas in the browser (SPEC-0711).
- Changes to the terminal's ideas tab, `nw idea search`, or the layout of other dashboard pages
  (the header gains one link).
- Project, tab, search text or state filter in the address. As in the mockup, only the idea is.

## Decision

A new view `#/ideas` of the dashboard page, in its own script, draws the mockup from the SPEC-0715
documents. The documents gain the missing facts, taken from the code the terminal uses. An idea's
state pill and progress line are read from its live queue campaign first, and from its spec second.
Org text is turned into DOM nodes and is never parsed as HTML. The "Add to queue" button, its
preview, and links that leave the ideas page are IDEA-1737's.

## Design

### Added data (`agentic/dashboard/ideas_build.py`, `ideas.py`, `server.py`)

The schema names stay; all keys are additions and follow SPEC-0715's "unknown is explicit" rule.

| Where | Key | Value |
|---|---|---|
| list | `specs` | `{spec id: {title, status, kind}}` for every spec `load_board` read (`Board.specs`, new field, so no second read) |
| list | `project_slots` | `{project: 1..8}` from `project_colors.slots`, as `identity_doc.annotate` |
| row | `explored` | the explore count (moved up from the detail document) |
| row | `waiting_on` | `ref` of the first prerequisite with `met` false, else `"none"` |
| row `runs[]` | `reason` | `park.reason` of a `PARKED` campaign, else `"none"` (`CampaignRef` gains `park_reason`) |
| detail | `built_at` | `BoardItem.built_at` in ISO form, else `"none"` |

`ideas` rows are emitted in the terminal's order: the all-projects buckets of the board, in
`BUCKET_ORDER`, each already sorted. Rows without an id stay left out.

`GET /api/ideas/search?q=&ids=1` answers `query`, `total` and `ids`, every matching idea id in rank
order, with no limit. The other rules of the route (including the 200-character `q`) are unchanged,
and so is the answer without `ids=1`.

### Page files

- New `static/ideas.js`, in the pattern of `lanes.js` (`window.nwIdeas`, `module.exports` under
  node). Pure functions hold the rules (pill, progress steps, list filtering and order, text
  parsing); a controller draws them. It is added to `assets.ROUTES` and `index.html`.
- `index.html` gains the header link `Ideas` (`#/ideas`), with `aria-current="page"` while open, and
  a `<section id="ideas">`. `app.js` routes `#/ideas` and `#/ideas/<IDEA-n>` like its other views and
  sets the title `IDEA-n · nightwright`. The legend is hidden on this view.
- The mockup's styles go into `app.css`, every rule scoped under `#ideas`, `body.ideas` or the new
  link, so other pages do not change. Existing color tokens and `pj-sN` classes are used.
- The CSP (`style-src 'self'`) forbids `style` attributes. Project colors are classes; bar widths are
  set through `element.style` in script.

### Fetching

The list is fetched only while the view is open and visible, then every 15 s with `If-None-Match`.
503 is retried after `Retry-After` and shows "loading" (or the error text after a failed first
build). `error` other than `"none"`, or `restored`, puts one line above the list saying the data is
old and from when. The open idea's detail is fetched on open and again when the list's `rev`
changes; an answer for an idea no longer open is dropped. A redraw keeps the scroll positions, the
search field's focus and the opened folds.

### Layout and behavior

As in the mockup, which wins over this summary for looks and words:

- **Projects row**: "All projects" and each project with its open count, "(no project)" last.
- **List**: search field; tabs Open, In flight, Built, Dropped with counts for the selected project
  and search; state pills with counts that filter the tab (shown when it holds more than one state);
  "Include N review follow-ups", off by default, for titles matching the mockup's follow-up pattern,
  which are also retitled as there. A row has title, pill, project tag (all projects only),
  `IDEA-n / SPEC-n`, priority, open questions and age. 80 rows are drawn and more on scroll. Rows are
  links (`<a href="#/ideas/IDEA-n">`) so they open in a new tab.
- **Overview** (no idea open, not on a phone): recent changes by day, and "Last 7 days" new and built
  per project from `projects`.
- **Idea**: the back bar (stays while scrolling; "Back to the list" on a phone); project tag, pair,
  pill; title; progress line; actions; Summary (Findings for a follow-up); Questions, open with
  priority and rationale, then answered; Log, all entries, newest first, long ones folded behind
  "Show all of it"; and the side column: Epic, Parts, Waits for (`prerequisites`), Holds back
  (`waited_on_by`), Queue runs, Closed, Suggested next step, Details.
- **Actions**: "Copy link" (without a clipboard, it shows the address as selectable text) and, with
  no live run, the mockup's sentence: already built as SPEC-n; an epic's parts are queued, not the
  epic; or queue SPEC-n from the roadmap (merged spec only). No "Add to queue" or "Open its run"
  button. Queue runs are day and state as text.
- **Details** always lists Kind, State, Priority, Tags, Created, Last change, Time logged, Epic and
  Waits for, with `none`, `not recorded` or `conflict` as the document says. It also lists
  workstream, handed off, explored, folded into, superseded by, close reason, research, extensions,
  an open clock, and the spec's title, outbound and exported, when present. These rows go beyond the
  mockup, in its style, because the epic requires every fact of the terminal's detail pane.
- **Pair**: the spec shown is `via` when it is not `"none"`, else `id`; a string `spec` is shown as
  it is ("no spec yet", "SPEC-NNNN unmerged").
- Epic, part, prerequisite and `IDEA-n` or spec references open another idea of this page. A spec
  reference opens the idea that holds the spec (same project first); a known spec that no idea holds
  has a hover card and no link. Ideas are matched by number, so zero padding does not matter. Hover
  and focus show the mockup's card.

### State pill and progress line

A **live run** is the newest entry of `runs` whose state is not `MERGED`, `HANDED_OFF` or
`ABANDONED`. An Open idea with a live run is listed under In flight, as the approved mockup says
("A queued idea without a spec is in the In flight tab"). This is placement on this page only; the
document's `bucket` stays the terminal's.

Built and Dropped ideas show "Built" and "Dropped". Otherwise, the first match:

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

The progress line is the mockup's (Captured, Explored, Spec, Queue or Parts, Built; a dropped idea
has Captured and Dropped), except the Spec step, which follows the campaign:

- live `SPEC_WRITING`: "being written"; live `SPEC_REVIEW`: "in review";
- live `IMPLEMENTING`, `GATING`, `TRIAGING`, `REVIEWING`, `DIVERGENCE_TRIAGE` or `CLOSING`:
  "accepted", done, whatever the base branch holds (`missing`, unmerged or none);
- otherwise the merged spec's status; "not merged yet" for a `missing` or unmerged one; "not yet"
  without a spec ("skipped" when built).

So "being written" appears only while a campaign is writing.

### Search

Typing filters at once on id, spec, and title from the list; after 200 ms the page asks
`search?q=&ids=1` and adds those ids. Every word must match. Rows keep the list's order, not the
rank. An answer for an older query is dropped. A `q` is cut to 200 characters. When the tab has no
match, the mockup's sentence points to the other tabs' counts.

### Org text

Summary, rationale, Log, question and close-reason text are parsed to a block list and built with
`createElement` and text nodes. No `innerHTML` or `insertAdjacentHTML`.

- Blocks: paragraphs, `-`, `+` and numbered lists with continuation lines, `#+begin_…` blocks as
  preformatted text, headings (`*` lines and short `Title:` lines).
- Inline: `~code~`, `=code=`, backticks, `*bold*`, idea and spec references.
- Links: `[[http(s)://…][label]]` and bare `http(s)` URLs become anchors with
  `rel="noopener noreferrer"` and `target="_blank"`. A link to an idea id opens that idea. Any other
  target shows its label (or the target) as text. This goes beyond the mockup, which drops URLs,
  because the idea asks for links.
- A follow-up's finding lines are the mockup's foldable rows.

### Address and keyboard

Opening an idea sets `#/ideas/IDEA-n`, so reload, sharing and browser Back work; the back button and
Escape go to `#/ideas`. Opening an address selects what is needed to show the row (its project when
another one is selected, its tab, follow-ups, a cleared search or state filter). An unknown id shows
"IDEA-n was not found" with the back bar.

Only while the view is open, and not while typing or with Ctrl, Alt or Meta: `j`/`k` next/previous
row, `/` search, `[`/`]` previous/next project. Escape leaves a field, else goes back.

## Alternatives considered

- **A separate HTML page** — a second header, theme and live state to keep in step.
- **Copy `mock.js`** — it builds HTML strings and `style` attributes, which the CSP and the "org text
  is data" rule exclude, and it searches bodies the list does not carry.
- **Move a queued idea to In flight in the board** — it would change the terminal's ideas tab.
- **Read the spec from the campaign's branch in the build** — the campaign state already says whether
  the spec is being written, in review or past it.

## Acceptance criteria

- [ ] The list document has `specs`, `project_slots`, `explored`, `waiting_on` and each run's
      `reason`; the detail document has `built_at`; rows are in the terminal's order per bucket.
- [ ] `search?ids=1` returns every match (more than 200 when there are that many) in the rank order
      of the plain search, and the plain search is unchanged.
- [ ] The header has an `Ideas` link and `#/ideas` shows the projects row with open counts, the four
      tabs with counts, state pills, the follow-ups box and the overview.
- [ ] Each row of the pill table gives that pill and group; an Open idea with a live run is under In
      flight; In flight is in the stated order.
- [ ] A live run past spec review shows the Spec step as "accepted" when the spec is missing or
      unmerged on the base branch; "being written" appears only for `SPEC_WRITING`.
- [ ] For one idea of each bucket the page shows every fact of its detail document that the
      terminal's detail pane shows, and absent facts read `none` or `not recorded`, never blank.
- [ ] A word that is only in an idea's Log finds it; an id or spec number finds it; tab counts
      follow the search.
- [ ] Headings, lists, code blocks, inline code and `http(s)` links render as such; HTML in org text
      shows as characters; a `javascript:` link target is text; `ideas.js` uses neither `innerHTML`
      nor `insertAdjacentHTML` and sets no `style` attribute.
- [ ] `#/ideas/IDEA-n` opens that idea on a fresh load, Back returns, rows are links, and an unknown
      id says so.
- [ ] `j`, `k`, `/`, `[`, `]` and Escape work as described and do nothing on other views.
- [ ] Loading, failed and restored data are each said in words; the view asks for no ideas route
      while another view is open.
- [ ] The page matches the mockup in light and dark at desktop and phone width, with no horizontal
      scrolling on the phone and no CSP errors in the console.
- [ ] Apart from the header link, the other dashboard views look and behave as before.
- [ ] No idea data dump or built mockup page is committed.

## Test plan

- **Automated tests:**
  - Extend `tests/test_dashboard_ideas_integration.py` (already marked `integration`): the added
    keys, including a parked run with a reason and an unmet prerequisite; row order against
    `Board.buckets` for all projects and one project; `ids=1` with more than 200 matches, rank order,
    and the unchanged plain answer.
  - New `tests/js/ideas.test.js` (node, `fakedom.js`): the pill table row by row, live-run placement
    and In flight order; progress steps, including the missing and unmerged spec under each campaign
    phase; follow-up filter and retitle; search merge and stale answers; text parsing with HTML,
    `javascript:` links and code; absent values; routes, unknown id, keys on and off the view; detail
    refetch on a new `rev`; 503, `error` and `restored`; a source check for `innerHTML`,
    `insertAdjacentHTML` and `setAttribute("style"`.
  - A new test in `tests/test_dashboard_page_logic.py` (already marked `fast`) runs that file under
    node and fails without node; `tools/affected_tests.py` selects it for `ideas.js`.
  - Extend `tests/test_dashboard_server_assets.py`: `/ideas.js` is served and `index.html` loads it
    and has the link. It adds no second tier marker.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification** (read only; this checkout's dashboard on a spare port, without replacing
  the running one's `server.json`, as in SPEC-0715):
  1. Build the mockup with `docs/design/ideas-page/build.py` outside the repo from a local data dump,
     or use the built copy named in IDEA-1736's Log; compare it with the page at about 1800, 1300 and
     390 px wide, light and dark, and check the console for CSP errors.
  2. Compare three ideas (open, in flight, built) with `nw tui`'s detail pane.
  3. Reload and share an idea address, use Back, and the keys.
  4. Note the list size, plain and gzipped: at most 1.8 MB and 350 KB. Write it under *As shipped*.
- **Regression guard:** the existing dashboard page, asset, page-logic and ideas tests pass; a visual
  look at the main page, the roadmap and a run page shows only the new link.

## Rollout / migration

One change, no data moves. The dashboard server is restarted to serve the new script and keys. A
saved ideas build from before the change lacks the new keys until the next build, so the page treats
a missing key as `"none"`.

## Split remainders

- IDEA-1737 — Ideas page: open ideas from every dashboard page, and add an idea to the queue from it — the mockup's "Add to queue" button and preview, "Open its run", the idea view's links to its spec's run and its epic on the roadmap, and idea ids on other dashboard pages opening this page

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
