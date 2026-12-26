---
id: SPEC-0632
title: "Roadmap list data: all unfinished specs, grouped by what can start and what blocks it, with `nw queue roadmap`"
status: done
owner: user
created: 2026-12-22
updated: 2026-12-22
milestone: "M9: agentic workflow"
kind: feature
tags: [agentic, observability, queue, cli]
source_idea: IDEA-1570
depends_on: [SPEC-0356]
parent: none
---

## Context

The dashboard's `#/roadmap` page ([SPEC-0612](./0612-flow-v4-queue-roadmap-by-dependency-depth.md))
draws `queue.graph_view` as columns of boxes by dependency depth. It shows only campaigns already in
the queue, so it is nearly empty, and the drawing does not answer "what can start next". The human
called it criminally bad UI. A four-reviewer analysis (owner planning, phone, steward, designer;
2026-12-22) agreed, and the human approved replacing the diagram with a list of all unfinished
specs, grouped by what can start and what blocks it.

The work lands in two specs. This one delivers the data: the list, its grouping and a CLI that
prints it. A follow-up spec changes the page to show it.

On 2026-12-22 the internal specs held 35 unfinished specs: 12 epics and 23 work specs. 9 of the 23
had no unfinished dependency and 14 waited, SPEC-0510 freed 11, 7 epics had every child finished,
and SPEC-0496 was the only spec that could start. The page showed almost none of this. These counts
move; recount before using them.

`nw queue unqueued` is not a usable source: it omits epics and in-progress specs, took 11.5 s, and
most of its rows are ideas.

## Goals / Non-goals

**Goals**
- One list of every unfinished internal nightwright spec, epics included, that shows what is running,
  what can start, what is stuck and what blocks each waiting spec.
- A new view that is fast enough to open without waiting, readable today as
  `nw queue roadmap [--json]`.

**Non-goals**
- Any change to admission, dependency rules, campaign states or priorities. The view is read-only.
- Any change to `nw queue graph`, `nw.queue.graph.v1` or `nw queue unqueued`.
- Finish dates or estimates (they were within 2x only about 40 percent of the time).
- Listing specs of other projects that have no live campaign.
- A project filter, listing finished specs or ideas, or starting or queuing work.
- **The page (follow-up spec, depends on this one).** No change here to `/api/roadmap`, the
  dashboard's files or SPEC-0612's status. The approved design and the review decisions it must
  carry are:
  - `GET /api/roadmap` serves this view through one cache. It supersedes SPEC-0612 for the page.
  - The SVG diagram, its legend, the depth columns, the cycle list and the project selector are
    deleted with their code and tests. No toggle back.
  - The page is this list: first the running, free-slot and queued line, then the sections; finished
    work and ideas are counts only. Full titles wrap and are never cut off.
  - Phone and desktop: no sideways scroll at 360 px, rows at least 44 px, light and dark, verified
    with real data. SPEC-0620 colors, never color as the only cue. Strict CSP: no inline styles,
    no `innerHTML`.
  - A row with a campaign opens its drilldown.
  - IDEA-1533 follow-ups to carry over: a test for a `rev` change during a request; a
    `rev`-triggered stale 200 is retried as a 304 is; a test for a rebuild after a spec-file-only
    edit; the phone and desktop check. The SVG and cycle-list ones become obsolete.

## Decision

A new read-only view `nw.dashboard.roadmap.v1` lists every unfinished internal spec and every live
campaign, sorts them into sections and nests each waiting spec under what blocks it. All of those
rules live in the view, built on the server side. `nw queue roadmap [--json]` prints it (the CLI
parity [SPEC-0608](./0608-flow-visualization-in-the-web-dashboard.md) requires of dashboard
payloads), and the follow-up page reads the same document.

## Design

### Which rows exist

- Every internal spec (base checkout specs directory) with status `draft`, `proposed`, `accepted`
  or `in-progress`, epics included, `SPEC-0000` excluded.
- Every live (non-terminal) campaign, of any project. A live campaign with no listed spec (another
  project, a spec not yet on the base checkout, an idea or merge campaign) gets its own row, with
  the title `row_view` gives it.
- A campaign belongs to a listed spec when its `spec_id` matches, or when it has no `spec_id` and
  that spec is the only listed one whose `source_idea` is the campaign's idea. There is one row per
  spec id.
- A row's `campaign` and `state` are its live campaign (`_pick_campaign` among the live ones). With
  no live campaign they are the newest campaign (by `created_at`, then id), which is then
  `ABANDONED`, `MERGED` or `HANDED_OFF`. Its status word is then the spec status, and `note` says
  `campaign abandoned`, `campaign merged` or `campaign handed off`. A spec with no campaign at all
  has `campaign`, `state` and `note` null. A row with a `campaign` is one the page can link to a
  drilldown.

### Dependencies

- A spec's dependencies are its `depends_on`; for a queued spec campaign, the list admission reads
  (`_graph_deps`). `after` entries of kind `spec` that `after_met` reports unmet count as
  dependencies too. Other `after` entries appear only as text.
- Delivered follows the admission rule (`dependency_met` for internal specs, `_dep_blocker` for a
  campaign's dependency). Only unmet dependencies are shown.
- A row with unmet dependencies on listed rows is nested under exactly one of them: the one with
  the largest `frees`, then the lowest id. The others, including unlisted ones, are in
  `also_needs`. Nesting continues to any depth. Running and parked rows are never nested; they stay
  in their section and carry every unmet dependency in `also_needs`.
- `frees` is the number of listed specs that wait on this row, directly or through other waiting
  specs, each counted once.
- Members of a dependency cycle are not nested under each other. Each is a top-level row in
  **Blocked** (unless running, parked or queued) with the other members in `cycle`. The computation
  is iterative and terminates on any graph.

### Sections

A top-level row goes in the first section that matches. Empty sections are omitted. Order in the
document is the order of this table.

| # | Section (`key`) | A row belongs when |
|---|---|---|
| 1 | Running (`running`) | its campaign is in `ACTIVE_STATES` |
| 2 | Parked (`parked`) | its campaign is `PARKED` |
| 3 | Queued (`queued`) | its campaign is `QUEUED` or `WAITING` and it is not nested |
| 4 | Can start (`can_start`) | a non-epic `accepted` spec with no unmet dependency and its newest campaign is not `ABANDONED` |
| 5 | Started but nobody working on it (`unattended`) | a non-epic `in-progress` spec with no unmet dependency, no live campaign, and its newest campaign is not `ABANDONED` |
| 6 | Stopped earlier (`stopped`) | a non-epic spec with no unmet dependency whose newest campaign is `ABANDONED` |
| 7 | Needs acceptance (`needs_acceptance`) | a non-epic `draft` or `proposed` spec with no unmet dependency and its newest campaign is not `ABANDONED` |
| 8 | Blocked (`blocked`) | a spec with no live campaign whose unmet dependencies are all unlisted (missing, rejected, superseded with a pending replacement, another project), or a cycle member |
| 9 | Projects to close (`to_close`) | an epic with at least one child, every child `done`, `superseded` or `rejected` |
| 10 | Open projects (`open_projects`) | every other epic, with `parts` = finished and total children |

- "Newest campaign is not `ABANDONED`" includes a spec with no campaign.
- An epic with an unmet dependency is nested or Blocked like any spec; sections 9 and 10 take only
  epics without one.
- Sections 3, 7, 8 and 10 are additions to the approved list, so that every unfinished spec has a
  place.
- Rows in a section, and children under a row, are ordered by `frees` (largest first), then id.

### View (`agentic/roadmap_view.py`, new; queue side, no dashboard import)

`build(cfg) -> dict`:

```json
{"schema": "nw.dashboard.roadmap.v1",
 "summary": {"running": 0, "parked": 0, "queued": 0,
             "slots": {"total": 0, "busy": 0, "free": 0}, "finished": 0, "ideas": 0},
 "sections": [{"key": "can_start", "title": "Can start", "rows": [
   {"id": "SPEC-0496", "title": "…", "spec_status": "accepted", "kind": "feature",
    "project": "Meta-Tools", "campaign": null, "state": null, "park_reason": null,
    "blocked_by": [], "after": [], "also_needs": [], "cycle": [], "frees": 0,
    "ticked_not_closed": false, "parts": null, "note": null, "children": []}]}]}
```

- `slots` uses `slots_for(cfg)` for `total` and the `SLOT_STATES` count for `busy`, as
  `nw queue --json` does; `free` is never below 0. `running` counts `ACTIVE_STATES` campaigns
  (a `GATING` one runs but holds no slot), `queued` counts `QUEUED` plus `WAITING`.
- `finished` counts internal specs with status `done`. `ideas` counts open internal ideas
  (`idea_is_open`); it is `null` when the ideas file cannot be read, never a false 0.
- `park_reason`, `blocked_by` and `after` come from `row_view` / `backlog_view`.
- `ticked_not_closed` is true for an unfinished spec whose body has at least one checkbox and no
  unticked one (fenced code blocks ignored). It is worded `ticked, not closed`, never `done`.
- `unqueued_view` is not called. The view's own pass reads each spec file and lists campaigns once;
  calls into `backlog_view`, `_dep_blocker`, `after_met` and `dependency_met` may read again. The
  target is under 2 s on the real data.

### CLI (`agentic/cli_queue.py`)

`nw queue roadmap --json` prints the document. Without `--json` it prints
`R running · F free slots · Q queued` (`nothing queued` when Q is 0), then each section title and
its rows with children indented (id, full title, status word, project when not the internal one,
`Frees N` when N is at least 1, `also needs …`, `queued` on a nested queued row, cycle, park
reason, held or blocked text, `ticked, not closed`, parts and note), then one line with the
finished and idea counts.

## Alternatives considered

- **Reuse `nw queue unqueued`** — omits epics and in-progress specs, is slow and mostly ideas.
- **Extend `nw.queue.graph.v1`** — it is a campaign graph; this list is spec-first, and the graph
  CLI must not change.
- **Group and nest in the browser** — the CLI would then disagree with the page, and the rules
  would be testable only through node.
- **A separate "Waiting" section** — hides which blocker to work on first.
- **One spec for the view and the page** — too large for one campaign; the view lands on its own.

## Acceptance criteria

- [x] The view has exactly one row for every internal `draft`, `proposed`, `accepted` and
      `in-progress` spec, epics included and `SPEC-0000` excluded, and one for every live campaign
      without such a spec; another project's spec with no live campaign has none.
- [x] Every combination of spec status and campaign history puts a top-level row in exactly one
      section, the first the table gives it; sections are in table order and empty ones absent.
- [x] `campaign`, `state` and `note` follow "Which rows exist" for live, terminal-only and
      campaign-less specs, and an unfinished spec with every box ticked has `ticked_not_closed`.
- [x] A spec with unmet dependencies on listed rows that is not running or parked appears once,
      nested under the one with the largest `frees` (then lowest id), with every other unmet
      dependency in `also_needs`; unmet `after` specs count, and delivery agrees with admission for
      `done`, unfinished and `superseded`-with-pending-replacement dependencies.
- [x] `frees` counts each transitively waiting spec once; children and section rows are ordered by
      it; a dependency cycle terminates, its members are listed once each and name the cycle.
- [x] `summary` gives the running, parked, queued, slot, finished and idea counts as defined;
      an unreadable ideas file gives `ideas: null`.
- [x] `nw queue roadmap` prints the text described above and, with `--json`, the document of
      `build`; it writes nothing and does not call `unqueued_view`.
- [x] `nw queue graph` output, `nw queue unqueued` output, `/api/roadmap` and the dashboard page
      are unchanged.
- [x] On the real data the view builds in under 2 s and its counts match a recount from the spec
      files and the queue.

## Test plan

- **Automated tests:** new `tests/test_roadmap_view.py` with `pytestmark = pytest.mark.fast`, on a
  seeded specs directory and data dir:
  - row set and exclusions, including campaign matching by `spec_id`, by `source_idea`, and a
    `source_idea` shared by two specs;
  - one case per section, including a draft without dependencies, an abandoned campaign, a merged
    campaign on an unfinished spec, both epic sections and a nested epic;
  - an older abandoned campaign followed by a newer merged or handed-off one lands in Can start,
    Started or Needs acceptance according to its status;
  - `campaign`, `state` and `note` for live, terminal-only and campaign-less specs;
  - several blockers, delivered ones hidden, `after`, the superseded case, `frees` on a diamond, a
    cycle and a self-loop;
  - summary counts including `GATING`, `WAITING` and unreadable ideas;
  - ticked detection with a fenced code block;
  - `nw queue roadmap` text and JSON; `unqueued_view` is not called and nothing is written.
- **Regression guard:** `tests/test_agentic_queue_visibility.py` and the
  `tests/test_dashboard_*.py` modules pass unchanged; run the affected tests
  (`python3 tools/affected_tests.py --run uv run pytest -q`);
  `python3 tools/test_tiers.py --check` exits 0; `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** against the real data dir, run `nw queue roadmap` and time
  `nw queue roadmap --json`. Recount the unfinished specs, work specs without unfinished
  dependencies, waiting specs, the largest `Frees` and the epics with every child finished, and
  compare. Record the results here.

### Test record (2026-12-22)

- `tests/test_roadmap_view.py` (new, fast tier): 21 passed.
- With `tests/test_agentic_queue_visibility.py` and `tests/test_dashboard_*.py`, unchanged:
  750 passed, 3 skipped.
- `python3 tools/affected_tests.py --guards --exclude-marks integration,tui,remote,perf --run
  uv run pytest -q -n 4`: 2466 passed, 1 failed (`tests/test_rich_output_guard.py`: the command
  printed with `click.echo`). Fixed; that guard and the view and visibility tests then passed
  (63 passed). The heavy tiers and the full suite are left to gating.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0.
- Manual, real data dir with this worktree's specs: ran `nw queue roadmap`. An independent
  recount from the spec files and the queue matched the view: 36 unfinished (12 epics, 24 work),
  10 work specs without unfinished dependencies and 14 waiting, largest `Frees` 11 (SPEC-0510),
  7 epics with every child finished, 548 finished, 2 running and 3 queued. The idea count (367)
  equals what `load_tasks` gives with `idea_is_open`.
- Timing on 8 CPUs, load about 5: `build` 1.94 s on the first run, then 1.35 s; `nw queue
  roadmap --json` 1.99 to 2.06 s including interpreter start. At load 12 to 14 `build` took 2.4
  to 3.7 s.
- After the review fixes: `tests/test_roadmap_view.py` 42 passed; 12 deliberate breakages of the
  view (never-nested parked rows, the admission list, row ordering, the slot clamp, the hold and
  cycle text, the once-per-build read and others) each failed it. The fast-tier tests that use the
  changed `queue` helpers, with the dashboard tests: 1545 passed, 3 skipped.
  `tools/test_tiers.py --check` exit 0. On real data at load about 3.5, `build` took 1.28 to
  1.31 s, `nw queue roadmap --json` 2.00 to 2.06 s including interpreter start, and the recount
  matched again (35 unfinished, 23 work, 9 without unfinished dependencies, 14 waiting).

### As shipped

- **Sections 4 and 5 differ from the table above** (spec review finding). This entry overrides
  those two rows, the "first the table gives it" reading of the second acceptance criterion and
  the test plan's "older abandoned campaign" bullet for this case; the Design and Test plan text
  stay as accepted. As built:
  - **Can start:** a non-epic `accepted` spec with no unmet dependency whose newest campaign is
    not `ABANDONED`, `MERGED` or `HANDED_OFF`.
  - **Started but nobody working on it:** a non-epic spec with no unmet dependency and no live
    campaign that is `in-progress` with a newest campaign not `ABANDONED`, or `accepted` with a
    newest campaign `MERGED` or `HANDED_OFF` (its work is delivered or has an open PR).
- Rows carry one extra key, `hold`: the SPEC-0631 `held by …` / `park requested by …` line, which
  the text output prints.
- `frees` counts listed specs only; a campaign row without a listed spec can carry a waiting
  chain but is not counted. A self-loop's `cycle` is the row's own id, so it stays visible.
- `ideas` reads only the headings and property drawers of the org sources (parsing them with
  orgparse took about 10 s) and applies `idea_is_open` and `is_internal_idea` to them. It counts
  every configured org source, and is `null` when the ideas file or any of them is missing or
  cannot be read.
- A finished spec is read for `id`, `status` and `parent` only, falling back to full YAML when
  they are not plain lines.
- A spec whose front matter does not parse is not dropped: its `id`, `title`, `status` and
  `parent` are read from plain lines (the file name gives the id if need be). Unless its status
  clearly says closed it is listed with the note `unreadable front matter`, in **Blocked** when
  no campaign is live, and it keeps its epic open.
- A box marked `[-]` or `[~]` counts as unticked.
- **Two changes in `queue.py`:** `read_once()` lets one `build` load the org ideas and each
  dependency spec file once, on this thread only and without changing any admission rule; and
  `_spec_meta` no longer raises on invalid YAML, which also covers the other list views.
- **Limit of the 2 s target:** when a `QUEUED` idea campaign without a spec is not blocked by an
  `after` entry, admission's idea lookup loads the org corpus, about 10 s more on the real data.
  It is now once per build, not once per such campaign.

## Rollout / migration

Additive: a new module and a new subcommand, with no data migration and no flag. Add the command to
`docs/WORKFLOW.md`. The page keeps working as SPEC-0612 describes until the follow-up spec lands.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated (status and date).

## Open questions

None. Text layout is decided during implementation and tuned from use.
