---
id: SPEC-0790
title: "Ideas page: read one idea in full"
short_title: "Ideas page: read one idea"
status: accepted
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1902
parent: SPEC-0711
kind: feature
tags: [dashboard, ideas]
depends_on: [SPEC-0780, SPEC-0715]
---

## Context

[SPEC-0780](./0780-ideas-page-browse-by-project-and-read-one-idea-in.md) shipped the `#/ideas` view:
projects, list, search, state pills and overview. An open idea shows only a back bar, project tag,
pair, pill and title. Its Summary, questions and Log can still be read only in `nw tui` and
`nw idea show`, although `GET /api/ideas/<IDEA-n>`
([SPEC-0715](./0715-ideas-page-data-list-full-detail-and-search.md)) already serves them.

This is the second part of SPEC-0780's split. `docs/design/ideas-page/` (`README.md`,
`template.html`, `mock.js`) is the reference for looks, behavior and words.

## Goals / Non-goals

**Goals**
- Every fact the terminal's detail pane shows about an idea can be read in the browser.
- The reader matches the approved mockup, light and dark, desktop and phone.
- Org text is readable as formatted text and can never run as HTML or script.

**Non-goals**
- Editing ideas in the browser (SPEC-0711).
- Changes to the terminal's ideas tab, `nw idea show` or other dashboard pages.
- The terminal pane's "match:" search snippet: it belongs to a search, not to the idea.
- The list, search, pills and overview: built by SPEC-0780, the other part of its split.

## Decision

The minimal view of an open idea is replaced by the mockup's reader, in a new script that fetches the
idea's detail document and builds every node as DOM. The detail document gains `built_at`. Where the
reader must say more than the mockup (all facts of the terminal, a live run's Spec step, an unknown
id), the rules below apply.

This replaces two behaviors of SPEC-0780: the minimal view, as its split planned, and "an unknown id
shows the overview", which now says the idea was not found. The rest of SPEC-0780 stands.

## Design

### Data (`agentic/dashboard/ideas_build.py`)

The detail document gains one key, `built_at`: `BoardItem.built_at` in ISO form, else `"none"`. The
list document and the routes do not change. A detail from an older saved build lacks the key; the
page reads that as `"none"`.

### Page files

- New `static/ideas_reader.js` (`window.nwIdeaReader`, `module.exports` under node): pure rules
  (org text, progress line, action sentence, references, detail rows) and the drawing of the reader.
  `ideas.js` keeps the route, the list and the requests and calls it. It is added to `assets.ROUTES`
  and `index.html`.
- The reader's and hover card's styles go into `app.css`, scoped as SPEC-0780's are. Media queries
  are in `em`.
- Nodes are made with `createElement` and text nodes: no `innerHTML`, `insertAdjacentHTML` or `style`
  attribute. Bar widths and the card's position are set through `element.style`.

### Fetching

- `GET /api/ideas/<id>` is asked when an idea is opened, and again when the list answers with a new
  `rev`. It sends `If-None-Match` with the last tag of that idea. Nothing is asked while the view is
  closed or the page hidden.
- An answer for an idea that is no longer the open one is dropped.
- While the first answer is pending, the header comes from the list row and the body says "loading".
  A 503 is retried after `Retry-After`. Any other failure says the error in words; a later redraw
  keeps what was already shown. A failed or abandoned request is asked again when the list next
  answers, as SPEC-0780 does for search.
- A redraw of the same idea keeps the reader's scroll position, the opened Log folds and keyboard
  focus. A 304 or an unchanged `rev` redraws nothing. Opening another idea starts at the top.

### Reader

Top to bottom, as in the mockup:

1. **Back bar**, which stays while the text scrolls: "Back to recent changes", on a phone "Back to
   the list". It links to `#/ideas`.
2. **Names**: project tag, pair, pill (SPEC-0780's rules), then the title as `h1`.
3. **Progress line** (below).
4. **Actions**: the action sentence and "Copy link".
5. **Summary**, headed "Findings" for a follow-up (SPEC-0780's title pattern), where finding lines
   are drawn as the mockup's rows. A `"none"` summary shows the mockup's sentence.
6. **Questions**: the count ("N open, M answered" or "none"), open questions with priority and
   `rationale`, then answered ones.
7. **Log**: the count, then every entry, newest first (`log` is in file order, so the page reverses
   it). An entry's timestamp is shown as day and time, with any other headline text kept; a headline
   without one is shown as it is. A body over the mockup's height is folded behind "Show all of it"
   / "Show less".
8. **Side column** (below). On a phone the reader is one column, the side column after the text, and
   it replaces the list, with no horizontal scrolling.

Absent facts are said in words: a `"none"` value reads `none`, an `"unknown"` or missing value reads
`not recorded`. Nothing is left blank.

### Side column

A section without content is left out, except Details.

| Section | Content |
|---|---|
| Epic | `epic`: the idea whose spec is that id, as a link with its roll-up bar; else the spec id and title |
| Parts | when `rollup` is set: bar, "N of M specs built", the count of open parts without a spec, the first 8 ideas whose `epic` is this spec, "and N more" |
| Waits for | each of `prerequisites` |
| Holds back | each of `waited_on_by` |
| Queue run(s) | every entry of `runs`: campaign id, day and state, as text |
| Closed | `close_reason`, `folded_into`, `superseded_by`, those that are set |
| Suggested next step | `next`, unless the idea is Built or Dropped |
| Details | the rows below |

**Details** always lists: Kind, Priority, Tags, Bucket, State, Created, Last change, Time logged
(`clocked_hours`), Open clock (yes/no), Workstream, Handed off, Explored (count and `explored_at`),
Folded into, Superseded by, Close reason, Research (root and source, or its note), Extensions (one
line per entry; an object as its keys and values), Spec status, Spec title, Outbound (yes/no),
Exported (yes/no). The four spec rows (status, title, outbound, exported) read `none` without a linked
spec. Spec status is `spec.status`, whatever the pill and the progress line say, so it is on the page
for a dropped idea and during a live run; a `?` or empty status reads `not recorded`. When `spec.via`
is not `"none"` it adds
`Spec: <id>, superseded by <via>`. As in the mockup, "Epic: none" (or "not recorded") is listed when
there is no Epic or Parts section, and "Waits for: nothing" (or "not recorded") when there is no
Waits for section. An `epic` of conflicting records reads "conflicting".

### Progress line

The mockup's steps: Captured, Explored, Spec, Queue (Parts for an epic), Built (dated by `built_at`);
a dropped idea has Captured and Dropped. The Spec step follows the live run (SPEC-0780's definition):

| Live run state | Spec step |
|---|---|
| `SPEC_WRITING` | "being written", current |
| `SPEC_REVIEW` | "in review", current |
| `IMPLEMENTING`, `GATING`, `TRIAGING`, `REVIEWING`, `DIVERGENCE_TRIAGE`, `CLOSING` | "accepted", done, even when the spec is missing or unmerged on the base branch |

A live `PARKED` or `WAITING` run uses its `resume_to` in this table as if it were the state. In every
other case, including a `resume_to` of `"none"` or not in the table, the step says the merged spec's
status, "not merged yet" for `SPEC-NNNN unmerged`, or "not yet" (a Built idea without a spec keeps
the mockup's "skipped"). Only a merged spec that is not `missing` or unknown counts as done. The
other steps, and which step is current outside the first two rows, are the mockup's.

### Org text

Summary, question, rationale, Log and close reason text go through one converter that returns DOM
nodes. It handles what `mock.js` does: paragraphs, headings, bulleted and numbered lists,
`#+begin_…`/`#+end_…` blocks, inline code (`~x~`, `=x=`, backticks), bold, and follow-up finding
rows. Unlike the mockup, a checklist item keeps its box as `☐` or `☑`.

A link (`[[target][label]]`, `[[target]]` or a bare URL) whose target starts with `http://` or
`https://` is an anchor with `target="_blank"` and `rel="noopener noreferrer"`. Any other target,
such as `javascript:`, is text: the label, then the target in parentheses when they differ. Markup in
the text shows as characters. Code is not converted further.

### References and hover card

Outside code and anchors, an `IDEA-n` of a list row (matched by number) or a spec id in the list's
`specs` is a reference. An idea reference links to its address. A spec reference links to the idea
whose `spec.id` or `spec.via` it is; with none it is focusable text. Other ids stay plain text. The
side column's idea entries follow the same rule, and an id that is not known says "not found".

Hover or focus shows the mockup's card: for an idea its project tag, pair, title, pill text and open
question count; for a spec its id, title and status. It stays inside the window and is hidden on
scroll, on leaving and on a route change.

### Actions, keys and unknown ids

- The sentence, first match; none for a Dropped idea or one with a live run: Built with a spec,
  "Already built as SPEC-n."; an epic, "This is an epic: its parts are queued, not the epic."; a
  linked spec, "It has a spec. Queue SPEC-n from the roadmap.". There is no "Add to queue" or "Open
  its run" button.
- "Copy link" copies the idea's address and says "Copied". Without a clipboard, or when the write is
  refused, it shows the address in a read-only field, selected.
- Escape in a field leaves the field; otherwise, with an idea open, it goes to `#/ideas`. Browser
  Back works as before.
- When the detail route answers 404, or the address is not an idea id, the reader shows the back bar
  and "IDEA-n was not found" (the text of the address).

## Alternatives considered

- **Grow `ideas.js`** — it already holds the list and requests; the reader is as large again.
- **A Markdown or org library** — a dependency, and an HTML string output that SPEC-0711 excludes.
- **Put the body into the list document** — SPEC-0711 keeps bodies out of the list.

## Acceptance criteria

- [ ] The detail document has `built_at`: the board's time in ISO form for a built idea that has one,
      else `"none"`.
- [ ] Opening an idea asks its detail once, a new list `rev` asks again, a late answer for another
      idea is dropped, a redraw keeps the scroll position and opened folds, and no detail is asked
      while the view is closed or hidden.
- [ ] Loading and failed details are said in words.
- [ ] The reader shows the parts of *Reader* in order, with a back bar that stays while scrolling,
      open questions with priority and rationale before answered ones, all Log entries newest first
      and long ones folded.
- [ ] For an idea of each bucket, every fact of the terminal's detail pane is on the page with the
      same value, and an absent one reads `none` or `not recorded`.
- [ ] The side column has the sections and Details rows of *Side column*, including the superseded-spec
      row when `via` is set, and queue runs are text with campaign id, day and state.
- [ ] Details shows the linked spec's status in a Spec status row, also for a dropped idea and an
      idea with a live run.
- [ ] The Spec step follows the table of *Progress line*, including `resume_to` of parked and waiting
      runs and the fallbacks.
- [ ] Org text is formatted as described; HTML in it shows as characters; only `http(s)` targets
      become anchors, with `_blank` and `noopener noreferrer`; `javascript:` targets are text.
- [ ] Known idea and spec ids are references with the hover card, on pointer and keyboard focus;
      unknown ids are plain text.
- [ ] Copy link and the action sentences work as described, with and without a clipboard, and there
      is no "Add to queue" or "Open its run" button.
- [ ] Escape and Back return from an idea, and an unknown id says "IDEA-n was not found".
- [ ] The reader matches the approved mockup in light and dark at desktop and phone width, with no
      horizontal scrolling on the phone and no CSP errors.
- [ ] The ideas scripts use neither `innerHTML` nor `insertAdjacentHTML` and set no `style`
      attribute, the new styles reach no other view, and no idea data is committed.

## Test plan

- **Automated tests:**
  - Extend `tests/test_dashboard_ideas_integration.py` (already marked `integration`): `built_at` for
    a built and an open idea; for one idea of each bucket, the detail document agrees with
    `idea_desk.load_detail` and the board item on every fact the terminal's pane shows.
  - New `tests/js/ideas_reader.test.js` (node, `fakedom.js`): the progress table row by row with
    parked and waiting runs and the fallbacks; reader order, questions, Log order and folding; side
    sections and Details rows with present, `none` and `unknown` values; a dropped idea with a
    rejected spec and an idea with a live run over a merged spec both show the spec status; org
    text, including HTML,
    `javascript:` and `http(s)` links and checklists; references and hover card; action sentences and
    Copy link with and without a clipboard; detail requests, late answers, 503, failure, 404 and a
    redraw keeping scroll and folds; Escape.
  - Update `tests/js/ideas.test.js` where it expects the minimal view or the overview for an unknown
    id.
  - A test in `tests/test_dashboard_page_logic.py` (already marked `fast`) runs the new file under
    node and fails without node; `tools/affected_tests.py` selects it for `ideas_reader.js`.
  - Extend `tests/test_dashboard_server_assets.py` (`/ideas_reader.js` is served and loaded) and
    `tests/test_dashboard_assets.py` (the source and style-scope checks cover the new script and
    rules). No new Python test module, so no new tier marker.
- **Manual verification** (read only; this checkout's dashboard on a spare port over a scratch data
  directory, without touching the running one's `server.json` or build file, as in SPEC-0780):
  1. Build the mockup with `docs/design/ideas-page/build.py` outside the repo from a local data dump;
     compare the reader at about 1800, 1300 and 390 px, light and dark, for an open idea with
     questions and a long Log, a built epic, a follow-up and a dropped idea; check the console for
     CSP errors.
  2. For three of them compare every fact with `nw idea show` and the terminal's view model.
  3. Use Escape, browser Back, Copy link, the hover card and an unknown id.
- **Regression guard:** the dashboard test files named above pass, and the project's gates pass.

## Rollout / migration

One change, no data moves. The dashboard server is restarted to serve the new script and key; until
the next ideas build `built_at` reads as `none`.

## Split remainders

- IDEA-1737 — Ideas page: open ideas from every dashboard page, and add an idea to the queue from it — the reader's "Add to queue" button and preview, "Open its run", and its links to its spec's run and its epic on the roadmap (needs: this)

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
