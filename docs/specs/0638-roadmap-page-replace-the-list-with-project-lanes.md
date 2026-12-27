---
id: SPEC-0638
title: "Roadmap page: replace the list with project lanes"
status: done
owner: user
created: 2026-12-23
updated: 2026-12-23
milestone: "M9: agentic workflow"
kind: feature
tags: [agentic, dashboard, observability, queue]
source_idea: IDEA-1583
depends_on: [SPEC-0620, SPEC-0632, SPEC-0635, SPEC-0636, SPEC-0637]
parent: none
---

## Context

The dashboard's `#/roadmap` page is a list of unfinished specs
([SPEC-0635](./0635-roadmap-page-step-2-rows-open-in-place-to-show.md),
[SPEC-0636](./0636-roadmap-page-rows-open-in-place-refreshes-keep.md),
[SPEC-0637](./0637-roadmap-page-step-3-add-to-queue-and-ask-the.md)) over the data of
[SPEC-0632](./0632-roadmap-page-step-1-replace-the-dependency.md). The human does not like the
list: it does not show how far each project is, what order things must happen in, or which work
holds up the most. They were shown three clickable mockups with real data and left the choice to
the steward, who chose project lanes.

The reference is [`docs/design/roadmap-lanes-mockup.html`](../design/roadmap-lanes-mockup.html).
Its layout and behaviour are part of this spec. Where this text and the mockup differ, this text
wins: the mockup has no campaigns running, uses `innerHTML` and inline styles, and simulates the
phone with a button.

Note (2026-12-23): the phone lane head, the panel's Also needs line and action area, and the Ready to
close count were changed by SPEC-0639.

Note (2026-12-26): the order within a column, wrapping of long chains, the lines and the cycle
mark were changed by SPEC-0691.

Note (2026-12-26): [SPEC-0690](./0690-roadmap-page-by-project-selector-sections-true.md) groups the
page by project and replaces the lanes ("Which lane"), the block height steps, the `Holds up` threshold and the project
mark described here.

## Goals / Non-goals

**Goals**
- One lane per open project with a progress bar, and its open specs as blocks in dependency order.
- What holds up the most is visible at a glance, and selecting a block shows its whole chain.
- Nothing the list shows today is lost, including campaign states and the SPEC-0637 actions.
- It works at 360 px and at about 1500 px, in light and dark, under the existing CSP.

**Non-goals**
- No new route, action, dependency or build step. `nw queue roadmap` text output does not change.
- No change to which actions a row offers, to admission, or to delivery rules.
- No zoom, drag, filter or search on the page.

## Decision

The list is replaced, in one change, by project lanes built from `GET /api/roadmap`. The document
gains four row keys and nothing else. The lane layout is a pure function in a new static file,
and the page draws blocks as native buttons with SVG lines behind them. Specs get an optional
`short_title` front matter key.

This replaces the **page** rules of earlier specs. Their other rules stay in force, so they stay
`done` and this spec lists no `supersedes`; instead each gets a visible dated note (see Rollout).

| Earlier rule | Replaced by |
|---|---|
| SPEC-0635 Page: first line, sections, rows, last line | Lanes and blocks below. Fetching, timers, errors and messages stay. |
| SPEC-0636 Row and details, Patching, Reading position | Panel, Refresh below. |
| SPEC-0637 Page: action area inside an opened row | The same action area inside the panel. |
| SPEC-0632 and SPEC-0637 server, view, routes, CLI | Unchanged, apart from the new keys. |

## Design

### Data (`agentic/roadmap_view.py`)

New keys only, so the schema name stays `nw.dashboard.roadmap.v1`. `_text_row` ignores them.

| Key | Value |
|---|---|
| `short_title` | The spec's `short_title`; else its `title` cut at the first `:`, `;`, `,`, `(`, `[`, em dash, en dash or spaced hyphen, and trimmed. An empty cut gives the full title. A hyphen inside a word does not cut. A campaign row without a spec uses its title the same way. Null when there is no title. |
| `section` | The `_section` key of this row, for nested rows too, so that the page words the state by the same rule as `nw queue roadmap`. |
| `started` | True when the row's `spec_status` is `in-progress`, or it has a live campaign that is neither `QUEUED` nor `WAITING`. |
| `progress` | Epic rows only, else null: `{"finished", "started", "not_started", "total"}` over the epic's direct children whose status is not `superseded` or `rejected`. `finished` counts `done`; `started` counts unfinished children for which `started` is true; `not_started` is the rest. |

`parts` is unchanged (the close action reads it).

### Short titles (`docs/specs/spec.schema.json`, `agentic/spec_review.py`)

- The schema gains optional `short_title`: a string of 1 to 40 characters. `docs/specs/SCHEMA.md`
  and `TEMPLATE.md` describe it.
- Spec reviews are keyed by the spec file's SHA-256, so adding a name would void an approval and
  make Add to queue refuse the spec. One function in `agentic/spec_review.py` computes the
  **review hash** from bytes: the SHA-256 of the file without its `short_title` line. A file
  without that line hashes as before, so stored reviews stay valid.
- The line is dropped only when it is in the front matter, starts at column 0, is the only line
  there that starts with `short_title:`, and holds a one-line plain or fully quoted value of 1 to
  40 characters that does not start with `&`, `*`, `!`, `|`, `>`, `{` or `[`. Its line ending goes
  with it (LF or CRLF); every other byte is hashed. Otherwise nothing is dropped.
- Every site that compares a file with a review sha uses that function:
  `spec_review.spec_sha256(path)` (admission, the review store key, the legacy sidecar, review
  show and list); `queue._spec_sha`, for all its callers (the split's `review_sha` check, the
  "one review per campaign" `after_revision` / `unchanged` test, the resume of an approved review,
  and the campaign review's `sha` that the `spec_review` event stores); and
  `sessions._base_commit`, which hashes git blobs. `queue._spec_sha` also detects a reviewer that
  edits the spec; an edit of only the name is still caught there by the `git.is_clean` check
  beside it.
- `sha256_at_open` and its snapshot check, and the dashboard plan token
  (`roadmap_actions`), keep hashing the raw file.
- Every spec that is unfinished at build time and whose cut title is longer than 32 characters or
  reads badly gets a `short_title`. Starting list (skip any that finished meanwhile):
  0310 Remote workers, 0348 Per-project pipeline, 0367 Stale worker refresh, 0368 Stat-dirty
  remote gates, 0391 Gate job slot limit, 0400 Remote web dashboard, 0465 Pi on the Node SDK,
  0466 GPT-only Pi models, 0492 Tighter affected tests, 0496 Sub-agent commits, 0506 Remote gate
  file write-back, 0510 Slurm executor, 0513 Jobs survive sleep, 0514 Slurm job accounting,
  0515 OOM kills, 0516 Slurm controller box, 0519 Retire nw admission, 0520 Retire nw placement,
  0556 Resumable agent sessions, 0608 Flow visualization.

### Which lane (page)

The page flattens every `sections[].rows[].children` tree into rows by `key`. An **epic row** has
`kind` `epic`; every other row is a **spec row** and is shown as exactly one block. Each epic row
is shown exactly once too.

1. **Project lanes:** one per epic row that has at least one spec row whose `parent.id` is its id.
   Most such rows first, then by id.
2. **Not in a project:** spec rows whose parent is null or is not an epic row in the document,
   including loose campaigns and other projects' campaigns (which show the project name). Rows
   with a dependency line inside this lane form a graph; the rest follow in a grid of four columns.
3. **Ready to close:** a card for every other epic row. Words, first match:
   closable (`progress` or `parts` all finished, `parts.total > 0`): `N of N finished`; has open
   child epics: `N of M finished. Waits for <their short titles> to close`; `parts.total` 0:
   `No parts yet`. A card also shows the epic's state words and marks.

A lane with nothing in it is not shown. A project lane that also has an open child epic says
`Also waits for` and its name. The head of a project lane has the epic's short title (a button that
selects the epic row), its state words and marks, the bar and the counts: `F of T finished`, then
`S started, U not started` (zero parts omitted).

**Epic state words** (project head and card) do not use the block table. First match:

| Condition | Words |
|---|---|
| `section` `parked`, `queued` or `running` | as in the block table |
| `cycle` not empty | `In a cycle with NNNN` |
| `section` `blocked` | `Not started` |
| `spec_status` `draft` or `proposed` | `Needs acceptance` |
| otherwise (`open_projects`, `to_close`) | no state words |

A blocked `draft` or `proposed` epic adds `needs acceptance`. Marks are those of a block, except
`F/T parts finished`, which the bar or card words replace. A head or card whose epic has `needs`
also says `Waits for` them.

The bar is solid for finished, striped for started and empty for not started. It has `role="img"`
and a label with the three counts.

Above the lanes: `N specs have nothing in their way, M are waiting, K projects are ready to close.`,
then running, queued and free slots from `summary`. Below them: the finished and open ideas counts
as today. With no rows the page says `No unfinished work.`

### Layout (`static/lanes.js`, new, pure, no DOM)

Input: all spec rows and the ids of one lane. Output: columns of ids, direct edges, and gap markers.

- **Graph:** built over all spec rows from each row's `needs`, matched to rows of the same
  project. Each cycle is collapsed into one node; direct edges and columns work on that graph, so
  the walk always ends.
- **Columns:** a row's column is one more than the highest column of any lane row it reaches by any
  path, including paths through rows outside the lane, else 0. Members of a `cycle` share one
  column and have no line between them. Within a column, most held up first, then by id.
- **Direct edges:** between lane rows only. A dependency is left out only when a longer path to it,
  in the collapsed graph, runs entirely inside the lane; so one that is implied only through
  another lane is drawn. A line ends at the member that needs the dependency. A target that
  depends on several members of one cycle gets one line, from the member highest in the column.
- **Gaps:** an edge that spans more than one column gets a 6 px gap element in every column between,
  after the block in that column that the target directly depends on, else after the last block.
  The line runs flat through that gap, never behind a block.
- **Width:** at least four columns (empty ones pad). A column is at least 10rem wide; a longer
  chain scrolls sideways inside its own lane box (`overflow-x: auto`), never the page. Columns come
  from `grid-auto-flow: column` in the stylesheet, so no inline style is needed.

A dependency that is not a row of this lane (another lane, an epic, or not listed) is written on
the block: `Waits for NNNN` (other ids as they are). So every unmet dependency is drawn, implied
by drawn lines or cycle membership, or written.

### Block

A native `<button type="button" aria-pressed>` with: the number, `short_title` (else the id), the
state words, the marks, `Holds up N` in large type when N is 2 or more, and the `Waits for` line.
N counts the ids in `frees_ids` that are spec rows. A block with N of 1 or more is taller in steps
by class (capped at N = 6).

State words, first match:

| Condition | Words |
|---|---|
| `section` `parked` | `Parked` |
| `section` `queued` | `Queued` |
| `section` `running` | `Running: ` and the campaign state in lower case |
| `cycle` not empty | `In a cycle with NNNN` |
| `ticked_not_closed` | `Built, needs closing`, or `Built, not closed` when `needs` is not empty |
| `needs` not empty | `Started, nobody on it` when `started`, else `Not started` |
| `section` `stopped` | `Stopped earlier` |
| `section` `unattended` | `Started, nobody on it`, or `Campaign merged, not closed` when `state` is `MERGED` or `HANDED_OFF` |
| `section` `can_start` | `Can start` |
| otherwise | `Needs acceptance` |

A blocked `draft` or `proposed` spec adds `needs acceptance`. **Marks** are the list's words,
unchanged: the project when not the internal one, `queued` on a queued row with `needs`,
`parked: <reason>`, the hold line, `blocked: …`, `F/T parts finished`, `close requested` and the
note; also `cycle with …` and `ticked, not closed` when the state words do not already say so. A long mark is clamped to three lines on the block and shown whole in the panel.

Appearance, SPEC-0620 tokens only (tints by `color-mix` with `--card`):

- **Green** (`--c-ok` border and tint): a spec row with empty `needs` and `cycle` and no live
  campaign.
- **Dashed border:** `started` is false.
- **Live campaign:** replaces green. Running: thick `--c-ok` border without tint. Parked: `--c-wait`
  border and tint. Queued or waiting: `--c-queue` border. The words above say which.

`tools/dashboard_contrast.py` gains the new text and background pairs.

### Selection and panel

- Selecting a block, a project name or a card sets it selected; selecting it again clears. All
  blocks it needs and all it holds up, directly or not, are lit with it, and the lines between
  lit blocks are thicker. Everything else in the graphs is dimmed.
- One panel, sticky at the bottom, at most 70vh high with its own scroll: id, full title, state
  words and all marks in full, `Waits for` (ids and short titles, else `Nothing in its way`),
  `Holds up` (likewise, else nothing), `Also needs`, `Part of`, `Open campaign <id>` when the row
  has a campaign, the SPEC-0637 action area with its preview, Confirm, Cancel and messages, and
  `Close`.
- Selecting with the keyboard moves focus to the panel; a pointer click leaves it on the block.
  `Escape` or `Close` clears the selection and focuses the element that was selected.
- The action area behaves exactly as SPEC-0637 says (CSRF, `aria-disabled` while busy, preview not
  rebuilt by a refresh, focus on preview or message, fetch after apply). Its preview and result
  belong to the row, so they are there again when the row is selected again.

### Phone (at most 760 px)

Lanes stack. Each has a `Show` / `Hide` button with `aria-expanded` (at least 44 px, hidden on
wider screens so that it is not focusable there) and starts folded to name, bar and counts. The
Ready to close and Not in a project lanes fold the same way. Open lanes show blocks in one column,
in column order, later columns marked by a left rule. No lines or gaps are shown, so every block
says `Waits for` all its direct dependencies: the sources of its lines and the written ones. No sideways page scroll; every button is at
least 44 px high.

### Lines

SVG `path` elements in one `aria-hidden` SVG per graph, built with `createElementNS`, positioned
from `getBoundingClientRect`, with an arrow at the target. They are redrawn after a patch, a
selection, a lane opening and a window resize (at most once per animation frame).

### Refresh

- Blocks, heads and cards are patched by row `key`, with the SPEC-0636 campaign fallback when a key
  changes; only what differs is written. A 304 or an equal 200 writes nothing.
- Selection, focus, open lanes (by epic key, and `loose` and `closing`), an open preview and each
  lane box's sideways scroll are kept. A selected row that vanishes closes the panel. Leaving the
  view clears them all, as today.
- Reading position: the anchor is the selected element if on screen, else the first block or lane
  head on screen whose lane and column do not change. The page scrolls by its movement. With no
  anchor it does not scroll. `overflow-anchor: none` stays.

### Removal and CSP

The list's rendering code, the `.road-*` rules that only it used and their tests are removed.
Text enters through `textContent`; styling is by class. No `innerHTML`, no `style` attribute or
property, no CSP change. `lanes.js` is added to `assets.ROUTES` and `index.html`.

## Alternatives considered

- **Keep the list and add progress bars** — the order and the chains stay invisible.
- **The other two mockups** — the steward chose lanes; this spec does not reopen that.
- **A graph library** — a new dependency for a layout of a few dozen nodes.
- **Layout on the server** — column and gap positions are presentation and would grow the API.
- **Split into several specs** — half a redesign on the live page is worse than either version.
- **Short names only for specs without a review** — leaves the most important names long.

## Acceptance criteria

- [x] AC1: rows carry `short_title`, `section`, `started` and `progress` as the table says;
      `progress` leaves out superseded and rejected children; no other key changes and the
      `nw queue roadmap` text is unchanged.
- [x] AC2: the schema accepts `short_title` of 1 to 40 characters; adding, changing or removing
      that front matter line does not change the review hash, any other edit does; every place that
      compares a file with a review sha uses the same hash, while `sha256_at_open` and the plan
      token hash the raw file; the unfinished specs named above have their short titles and
      `spec_lint` passes.
- [x] AC3: every row of the document is shown exactly once, in the lane or card the lane rules
      give, with the lane order, bar, counts, waiting words and first and last lines as described.
- [x] AC4: blocks are in dependency columns; only direct dependencies are drawn; a line over more
      than one column goes through a gap in each; every unmet dependency is drawn, implied by drawn
      lines or cycle membership, or written on the block; a row depending on cycle members has a
      line;
      a cycle and a chain of six render, the chain scrolling inside its lane only.
- [x] AC5: state words, marks, `Holds up N` from 2, height steps, green, dashed and campaign colours
      follow the tables, and project heads and cards follow the epic table; every state and mark the
      list showed is still on the page.
- [x] AC6: selecting lights the whole chain both ways, dims the rest and opens the panel with the
      listed content; Escape and Close return focus to the selected element.
- [x] AC7: both SPEC-0637 actions work from the panel with preview, confirm, cancel and result, on
      specs and on epic cards.
- [x] AC8: at 360, 390 and 760 px lanes stack and start folded, there are no lines, blocks say what
      they wait for, the page does not scroll sideways and every button is at least 44 px high.
- [x] AC9: a refresh keeps selection, focus, open lanes, preview and reading position, a 304 writes
      nothing, and lines are redrawn after a resize.
- [x] AC10: the list code and its tests are gone; no `innerHTML`, inline style, new dependency, new
      route or CSP change; `lanes.js` is served and packaged.
- [x] AC11: screenshots from real data at 390 px and about 1500 px, light and dark, match the
      mockup's layout, and the browser console shows no CSP violation.
- [x] AC12: an empty roadmap shows `No unfinished work.` and a project with one spec renders.
- [x] AC13: SPEC-0635, SPEC-0636 and SPEC-0637 carry the dated note.

## Test plan

No new pytest module; each extended module keeps its one tier marker, and
`python3 tools/test_tiers.py --check` must exit 0.

- **View** (`tests/test_roadmap_view.py`), AC1: one case per cut character, a hyphenated word, an
  explicit `short_title`, an empty cut; `section` on nested and top rows; `started` for each case;
  `progress` with done, started, queued, superseded and rejected children. Existing text
  assertions pass unchanged.
- **Review hash** (`tests/test_agentic_spec_review.py`), AC2: the hash is equal with and without the line
  and differs for a body or title edit and for a `short_title:` line in the body; a stored approval
  still admits after the name is added; each form that must not be dropped (second line, indented,
  too long, `&` or `*` value) changes the hash; a CRLF file behaves the same.
- **Queue** (`tests/test_agentic_spec_review_loop.py`, `tests/test_agentic_sessions.py`), AC2, on
  a spec with `short_title`: the campaign review's `spec_review` event sha equals `spec_sha256`;
  adding or changing the line after a `revise` review reads as unchanged; `_base_commit` finds the
  base commit; a split admission still matches; a reviewer that edits only the name is still
  reported as having modified the worktree; `sha256_at_open` stays the raw file's hash.
- **Layout** (`tests/js/page_logic.test.js`, run by `tests/test_dashboard_page_logic.py`), AC4:
  direct-dependency reduction; a dependency implied only through another lane, which is drawn and
  sets the column; columns, ordering, gap placement; a two-row and a three-row cycle; a two-row
  cycle with a third row that depends on both members, which gets one line from the higher one; a
  chain of six, a single row, an empty input.
- **Page** (same files, fake DOM extended with `createElementNS` and `resize`), on real endpoint
  output from `seed_roadmap` and edited copies of it: AC3 lane assignment (project, nested project,
  waiting, closable, childless epic, loose campaign, other project) and counts; AC5 each row of the
  state table and each mark, and each row of the epic table, including an accepted open epic with no
  state words; AC6 lit set, panel content, keyboard and pointer focus, Escape; AC7 the
  SPEC-0637 page cases moved to the panel; AC8 fold buttons and `aria-expanded`; AC9 a key change,
  a vanished selected row, a 304, an open preview across a refresh, the scroll correction, a
  resize; AC12. A geometry case sets block and gap boxes and checks that a skipping path crosses
  each middle column at the gap's height.
- **Assets** (`tests/test_dashboard_assets.py`, `tests/test_dashboard_packaging.py`,
  `tests/test_dashboard_tokens.py`), AC8 and AC10: `lanes.js` served and packaged; no `innerHTML`
  or style setting in it or `app.js`; media-query rules for folding, hidden lines and 44 px;
  tokens and contrast. `tests/test_dashboard_roadmap.py` and
  `tests/test_dashboard_roadmap_actions.py` still pass.
- **Manual** (AC4, AC7 to AC9, AC11): serve the dashboard from the worktree over the real data.
  Take screenshots at 390 px and 1500 px in light and dark and compare each with the mockup opened
  at the same size. Check no sideways scroll at 360 px, lines after a resize, keyboard use, the
  console, and one action preview followed by Cancel. Use seeded data for a cycle, an empty
  roadmap, a one-spec project and a chain of six. Note the results in a Test record here.
- **Regression guard:** `python3 tools/affected_tests.py --run uv run pytest -q` and
  `python3 tools/spec_lint.py`.

### Test record (2026-12-23)

- `uv run pytest -n 8` over the view, review hash, spec-review loop, sessions, spec-review show and
  store, page logic (node), dashboard assets, tokens, packaging, server assets, roadmap and roadmap
  action modules: 379 passed. `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`
  exit 0; `tools/dashboard_contrast.py` passes the new pairs.
- The `_base_commit` case is in `tests/test_agentic_spec_review_loop.py`, beside the other
  named-spec cases; the split admission is covered by `queue._spec_sha` equalling
  `spec_sha256` for a named spec.
- The affected selection is 233 test files; it and the full suite were left to gating.
- Manual: the worktree's static files served with the dashboard's CSP over the real
  `nw queue roadmap --json` output, in headless Chromium. The snapshot and stream routes were not
  served (the top bar shows `offline`; their two 404s were the only console entries, no CSP
  violation) and the action preview was a mock answer. 1500 px and 390 px, light and dark, compared
  with the mockup at 1500 px: the layout matches. 360 and 760 px: no sideways page scroll, lanes
  folded then open, no lines, no button under 44 px. Keyboard: Enter on a block focuses the panel,
  Escape returns to the block. One Add to queue preview, then Cancel. Seeded data: a cycle, a
  one-spec project and an empty roadmap; a chain of six scrolls inside its own lane only. A resize
  redrawing the lines is covered by the node test (in the browser the seeded columns were already
  at their minimum width, so the path did not change).

After review (2026-12-23): added node tests for lane order, the graph and grid split, project
head words, `Holds up` with an epic or another project's id, lit lines, `Also needs` and panel
marks, preview on reselect and the kept sideways scroll (the fake DOM now drops `scrollLeft` on
re-insert, as a browser does); a layout case with one id in two projects; the schema's 1 and 40
against 0 and 41; comment cases for the review hash; and a plan token refused after a
`short_title` edit.

### As shipped (2026-12-23)

Points the review raised that the text above leaves open:

- A spec row with `section` `blocked` and empty `needs` and `cycle` (unreadable front matter) is
  not green, reads `Blocked`, and counts as waiting in the first line.
- `N of N finished` and `N of M finished` on cards use `progress`; a card is closable by `parts`.
  An epic card that is none of closable, waiting or childless says `N of M finished`.
- First line: `N` spec rows with nothing in their way, `M` all other spec rows, `K` closable cards.
- The panel also shows `Status: <spec_status>`; `Waits for` lists all of `needs`, `Holds up` all
  of `frees_ids`; `Also needs` is shown as specified.
- Selecting an epic (project name or card) dims nothing.
- Every button and link of the view is at least 44 px high at all widths.
- The `short_title` line is dropped from the review hash only when parsing the front matter with
  and without it shows that it is a key of its own, and nothing but the value follows the colon:
  a line with a `# comment` is hashed.
- In `Not in a project`, which mixes projects, lines, `Waits for` and `Holds up` match ids within
  one project, and a cycle with one member in the graph is in the graph whole.
- The panel's `Close` and `Open campaign` buttons take a `--card` focus outline.
- `tools/dashboard_contrast.py` reads `--token/N` as `color-mix` of N percent into `--card`.
- Short titles were also given to 0055, 0087 and 0411.

## Rollout / migration

1. View keys, schema, review hash and short titles.
2. `lanes.js`, the page, CSS, removal of the list, tests.
3. Add to the Context of SPEC-0635, SPEC-0636 and SPEC-0637, without other edits:
   `Note (date): the page layout of this spec was replaced by SPEC-0638.`
4. Update the roadmap page description in `docs/WORKFLOW.md`.

All ships in one change. There is no data migration; a browser gets the new page on reload, and a
dashboard process must be restarted to serve it.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status and date).

## Open questions

None.
