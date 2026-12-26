---
id: SPEC-0682
title: "Project tag and both numbers on the queue, campaign and ideas terminal surfaces"
short_title: "Names in queue, campaign and ideas"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
milestone: "M9: agentic workflow"
tags: [cli]
kind: feature
parent: SPEC-0676
depends_on: [SPEC-0677]
source_idea: IDEA-1669
---

## Context

Work is named by its idea in some places and by its spec in others, almost never by both, and its
project is often not shown, so a person has to look the pair up. `nw queue status` prints neither
number next to the campaign id and title. The audits of 2026-12-26 found that `nw queue status` and
`nw campaign list` drop the project at 80 columns, `nw campaign show` prints `spec IDEA-n` when
there is no spec, and `nw ideas` and `nw next` lack or cut the spec. Project colors in the terminal
are derived from a hash of the project name (`render.project_style`).

[SPEC-0677](./0677-one-checked-record-of-project-epic-idea-spec-and.md) shipped the resolver
(`src/nightwright/identity.py`) that answers project, idea and spec for any piece of work. The
approved look is in [docs/design/project-identity](../design/project-identity/README.md).

This is the first part of IDEA-1669: the shared naming core and the queue, campaign and ideas
terminal surfaces. The other parts are listed under *Split remainders* and use this core. This spec
reuses an earlier unmerged draft of the same idea.

## Goals / Non-goals

**Goals**

- One naming rule and one Python helper for project, idea and spec.
- The queue, campaign and ideas terminal surfaces name a piece of work by all three, or say which
  number is missing.
- One stored color per project.

**Non-goals**

- Messages and the other terminal surfaces: events, escalations, mailbox, notifications and command
  notifier substitutions, mail, digest, conductor wake digest and conductor tables, close and
  red-main messages, cost-cap question, timeline, herdr watch and run panes, and the TUI.
- The dashboard: `identity` objects, `worknames.js`, CSS color variables, every page, form, hover
  card and the browser tab.
- The roadmap page and its CLI (IDEA-1675), epic labels, and repairing old records (IDEA-1674).
- Changes to campaign ids, branch names, commit messages, PR titles and bodies, stored state keys,
  `queue.campaign_label` or any JSON output.

## Decision

A piece of work is named `IDEA-n / SPEC-n`, idea first, with its project as a filled color tag
first in the identity line. Names come from `identity.py` only.

| Known | Name |
|---|---|
| idea and spec | `IDEA-1630 / SPEC-0655` |
| idea, no spec | `IDEA-1132 / no spec yet` |
| spec, no idea | `no idea / SPEC-0492` |
| work item with neither | `no idea / no spec yet` |
| fix-forward, revert, merge | the present name (`campaign_label`) |

The resolver's `"none"` and `"not recorded"` read the same here; `nw links check` tells them apart.
Where there is no room for one line, the two parts are stacked (idea above spec). No part is ever
dropped, cut or ellipsized, and no id is broken across lines; the title is shortened first. An idea
with several specs shows the campaign's own spec.

A row with no known project reads `no project`, uncolored. The tag is left out only under a heading
that carries the same tag, or in a view of one project.

## Design

### Names from the resolver

`identity.py` gains `link_map(cfg)`, built from `Index` so no other module joins ids. It returns
and caches:

- per `(project, spec)`: `idea_id`, `why` (`missing`, `mismatch` or `unresolved`, as
  `Index._spec_idea` gives it, else empty) and the spec's `created` date;
- per idea id: its `:PROJECT:`, `:SPEC:`, `created` date and spec keys;
- whether any source was unreadable.

Three functions in `identity.py` take that map and return `{project, kind, idea_id, spec_id}` with
the record's values: `names_of_campaign(links, state)`, `names_of_spec(links, project, spec_id)`
and `names_of_idea(links, idea_id)` (one entry per spec). `state` is a mapping with `project`,
`kind`, `spec_id` and `idea.id`. A renderer that holds only a payload row loads the campaign state
by its id; a federated row from another host uses the values the cached row carries.

These are the two display rules that differ from `Index.of_campaign`, and they live only in
`identity.py`:

1. When the record's `spec_id` is `"not recorded"` but the campaign state or the idea's `:SPEC:`
   names a spec, that id is shown.
2. `state["idea"]["id"]` also fills in for a spec whose file is found, but only when the spec
   yields no idea with `why = missing`, never for `mismatch` or `unresolved`, and only if it passes
   the date rule.

Everything else equals `Index.of_campaign`. A failed read yields `"not recorded"`, never an error.

### Cache

Building `Index` took 4.3 s on the real store on 2026-12-26, so the map is cached in
`<data_dir>/cache/identity-links.json`, written atomically and keyed by a signature (path, mtime,
size) of every file the index reads for links: the spec files (internal, outbox, project repos,
live campaigns) and the ideas files. A changed signature rebuilds it; a damaged or unwritable cache
is ignored. `nw queue watch` keeps the map in memory and rechecks the signature.

### `src/nightwright/worknames.py` (new)

- `work_name(names, *, stacked=False, fallback="") -> str`: pure; the Decision table. `fallback` is
  the present name, used for `kind` merge and repair.
- `project_tag(project, *, cfg=None) -> rich.text.Text`: the full name, filled with the slot's
  color and black text (the dark-scheme colors are light enough for that on either terminal
  background); plain name under `NO_COLOR` or in plain output. Without `cfg` it loads the config.
- `project_slot(cfg, project) -> int`: see below.

### Project colors

`<data_dir>/project-colors.json` holds `{"schema": "nw.projectcolors.v1", "slots": {name: 1..8}}`,
written under a lock. A new file is seeded with Meta-Tools 1, boardwright 2, comfort-assistant 3,
RatosBar 4. An unlisted project gets the lowest unused slot, or the least used one when all eight
are taken. A stored slot never changes unless a human edits the file. Terminal colors for slots 1
to 8 are the dark values of the design README: `#96dee5`, `#8296dc`, `#efc0a6`, `#e7f7aa`,
`#71c0fb`, `#d5a1c8`, `#99999a`, `#e4f0fe`.

`render.project_text(project)` returns `worknames.project_tag`, so every existing caller
(`agentic/cli_queue.py`, `agentic/cli_campaign.py`, `nw project list`) shows the same color.
`render.project_style` and its crc32 palette are removed.

### Tables

The identity cell holds the campaign id where the table has one today, and the work name, stacked
below 120 columns. A separate project column is removed: the project is in a group heading or first
in the identity cell. Both numbers come before the title, and the title is shortened first.

`nw queue list` (and its alias `status`), `nw queue backlog` and `nw campaign list` group the rows
of each section by project under a heading that is the tag. Groups follow the order of their first
row; order inside a group and queue position numbers are unchanged. All other tables put the tag in
the identity cell.

### Surfaces (`src/nightwright/`)

| Surface | Where | Today | After |
|---|---|---|---|
| `nw queue list` / `status`: campaigns, needs you, waiting, backlog, federated rows | `agentic/cli_queue.py` `_queue_table`, `_list_needs_you`, `_waiting_table`, `_backlog_table`, `_campaign_cell` | campaign id or `spec_id`; project column dropped when narrow | grouped by project; campaign id and name |
| `nw queue backlog` | `cli_queue.py` `queue_backlog`, `_backlog_table` | `spec_id or idea_id` | grouped by project; campaign id and name |
| `nw queue watch` cards (full and compact) | `cli_queue.py` `_human_title`, `_active_panel`, `_card_title`, `_card_compact`, `_cards_rows` | `SPEC  title` or title, project colored by name | tag, name, title; one tag per card |
| `nw queue watch` runner line | `cli_queue.py` `_dash_header` | project name colored by name | tag (no single work item, so no name) |
| `nw queue watch` sections: needs you, conductor, waiting, spec reviews, backlog, delivered | `cli_queue.py` `_needs_you_table`, `_conductor_table`, `_dash_waiting`, `_dash_spec_reviews`, `_dash_backlog`, `_dash_delivered` | campaign id, or `spec_id` or `—` | tag, campaign id, name |
| waiting-on and `nw queue graph` | `cli_queue.py` `_blocked_cell`, `_graph_line` | dependency id | name of each dependency and node, with its tag when the project differs from the heading or row |
| `nw queue forecast` | `agentic/forecast.py` near 517 | `spec_id` or `—` | tag, name |
| `nw queue unqueued` | `cli_queue.py` `_unqueued_table` | id column; project dropped when narrow | tag, name |
| `nw campaign list` and parts | `agentic/cli_campaign.py` near 100, 556, 639, 818 | `spec_id`; project dropped | grouped by project; campaign id and name |
| `nw campaign show` header | `cli_campaign.py` near 606 | `spec <label>  project P` (`spec IDEA-n`) | tag, name |
| `nw ideas`, `nw idea search` | `report.py` `ideas`, `_idea_id_label`, `_idea_table_widths` | `IDEA-n` | tag and name in the id column; several specs listed one per line |
| `nw next` | `report.py` `next_ideas` | spec missing or cut | as `nw ideas`; the `next` hint never replaces or narrows the id column |

The implementer searches these commands' render paths for other either-or picks (`spec_id or`,
`label or`), applies the rule and adds them to this table.

## Alternatives considered

- **Change `campaign_label` to return both ids**: it feeds JSON `label` values and history.
- **A project column instead of grouping**: it is what 80 columns already drops.
- **Load `identity.Index` on every command**: adds seconds to each `nw queue status`.
- **Derive the color from the project name**: ruled out by the approved design.
- **All surfaces in one spec**: too large for one campaign.

## Acceptance criteria

- [x] `work_name` returns the Decision table's string for every row, including `"none"` and
      `"not recorded"`, idea first, on one line and stacked.
- [x] A campaign queued from a spec with a usable `source_idea` shows both numbers; an idea with
      several specs shows the campaign's own; a recorded spec with no file yet is still shown; a
      reused idea id is not.
- [x] `names_of_campaign` differs from `Index.of_campaign` only by the two display rules in Design.
- [x] Fix-forward, revert and merge campaigns keep their present names.
- [x] Every row of the surface table shows its project and, where it stands for a piece of work, its
      name, except where the Decision allows the tag to be left out.
- [x] At 80 columns both numbers and the full project name appear whole on each surface; titles are
      shortened instead.
- [x] Project colors come from `project-colors.json`, a stored slot does not change when projects
      are added, and no surface derives a project color from its name.
- [x] The link map is rebuilt only when a source file changes, and a damaged cache or unreadable
      spec fails no surface.
- [x] The `--json` output of these commands is unchanged.

## Test plan

- **Automated tests:**
  - New `tests/test_work_names.py`, with `pytestmark = pytest.mark.fast`:
    - `work_name` for each Decision row, one line and stacked, and the fallback names.
    - `names_of_campaign` / `_spec` / `_idea`: idea only in state; `source_idea` only; reused id;
      several specs; spec with no file; missing and unreadable files.
    - one shared fixture compared against `Index.of_campaign`: equal in the ordinary cases, and
      different only for the recorded spec with no file and the state idea on a `why = missing`
      spec; `mismatch` and `unresolved` specs stay equal.
    - link map: a second call builds no `Index`; a touched spec or ideas file rebuilds it; a
      damaged cache is replaced.
    - project slots: seed, new project, ninth project, hand-edited file, `NO_COLOR`;
      `render.project_text` gives the stored color and `render.project_style` is gone.
    - a table test per surface row, rendered at width 80, asserting project and both parts appear
      whole, with idea-only and spec-only cases for `queue list`, `campaign list` and `ideas`;
      group order and queue positions.
    - `--json` output of the listed commands equals its earlier keys and values.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** with IDEA-1630 / SPEC-0655 if still active (else any campaign with both),
  run `COLUMNS=80 nw queue status`, `nw queue watch`, `nw queue backlog`, `nw queue graph`,
  `nw queue forecast`, `nw queue unqueued`, `nw campaign list`, `nw campaign show <id>`,
  `nw ideas`, `nw idea search <word>` and `nw next`. Each shows the project and both parts. Run
  `nw queue status` twice and record that the second run does not rebuild the link map.
- **Regression guard:** update existing assertions that expect a lone id, a project column or an
  ungrouped table; the queue's gates run the affected tests.

### Test record (2026-12-26)

- `uv run pytest -q` on `tests/test_work_names.py` (new) and the test files whose assertions
  changed or that render these surfaces (queue, campaign, dashboard, forecast, ideas, idea table,
  kind glyph, identity and render tests): passing on the last run of each. The queue visibility
  width snapshots were regenerated.
- `python3 tools/test_tiers.py --check` exits 0.
- Manual, `COLUMNS=80` on the real store: `queue status`, `queue watch --once`, `queue backlog`
  (empty then), `queue graph`, `queue forecast`, `queue unqueued`, `campaign list`,
  `campaign show`, `ideas`, `ideas --tree`, `idea search` and `next` ran; campaign rows showed tag
  and both parts, and no id was cut. `queue watch` was run as `--once`, not as the live view. A
  second `queue status` left `identity-links.json` untouched (same mtime), so it was not rebuilt.
- The affected tests were left to gating.

### Test record (2026-12-26, after the first gate)

- The five failures of `pytest-affected` were addressed. Two more in `test_idea_freshness.py`, hidden
  by `-x`, were fixed too. That file, `test_federation_relay.py`, `test_cli_campaign_history.py`,
  `test_idea_capture_guard.py`, `test_work_names.py` and the idea table tests pass (278 tests, then
  `test_work_names.py` alone with one more: 40). The rest of the affected tests are left to gating.
- `campaign history --list` crashed on a missing import; it ran on the real store after the fix.
- `test_status_all_hosts_filters` compares live ages and failed when a second passed between calls.
  It now freezes `queue._age`; its assertions are unchanged.
- Manual: `ideas` and `next` at 120 and 200 columns showed no cut id.

### Test record (2026-12-26, after the test review)

- Added tests only, no source change: display rule 2's date rule and `mismatch` case, a non-first
  spec of several, merge, revert and fix-forward rows, spec review rows including an outbound id,
  the cross-project graph dependency, damaged or unwritable colors file, project, outbox and live
  campaign specs rebuilding the link map, `--json` output equal to the payload builders, and
  federated rows' heading and name. The section table test no longer skips the backlog.
- `tests/test_work_names.py` and `test_status_all_hosts_filters`: 48 passed. Seven deliberate
  breaks of the covered source lines each failed a test.

### Test record (2026-12-26, after the code review)

- Fixed the review's findings, each with a test in `tests/test_work_names.py`: `ideas --tree` with
  several specs and a `:SPEC:` token that looks like markup, the spec a wait on an idea names,
  every spec of an unqueued idea, a reused id on the flat and tree views, a failed campaign listing,
  a float color slot, `--plain` tags, an idea row without an id and a graph dependency with no node.
- That file and the identity, links check, idea table, freshness, state color, kind glyph, render,
  queue visibility and forecast test files: 356 passed. `test_tiers.py --check` exits 0.
- Manual, `COLUMNS=80` on the real store: `ideas --tree` (also `--plain`), `ideas --all`,
  `queue unqueued` and `queue graph` ran; no name was joined to another or broken after the `/`.

### As shipped (2026-12-26)

- Names are put on payload rows (`worknames.Namer.annotate`) after any `--json` output, so the
  renderers take no config.
- Below 120 columns an idea with several specs shows the idea once, then one spec per line.
- `ideas --tree` and an idea row of `queue unqueued` list every spec, one per line. A wait on an
  idea names the one spec the resolver's wait record takes (`identity.names_of_wait`), with the
  idea's project.
- The link map (`nw.identitylinks.v2`) keeps each heading of a reused idea id apart by its
  `:CREATED:`, so an older row shows its own specs. The tree has one node per id, as before.
- From 120 columns the idea tables put the tag and the first name on one line.
- Under `NW_PERSONA_RUN=1` the link map and new color slots are kept in memory and nothing is
  written (SPEC-0272).
- "Idea-only and spec-only" cases apply to `queue list` and `campaign list`; an ideas row always
  has an idea, so it has no spec-only case.
- `campaign show` prints tag and name on their own first line, above the campaign id and state.
  `queue forecast` keeps the campaign id between the tag and the name.
- The waiting-on column is never folded or dropped once it holds names, so below 80 columns the
  title moves under the id sooner.
- In `queue watch`, identity cells take several lines. When the frame does not fit the given
  height, the bottom sections show fewer rows (`+N more`). The row view below 120 columns uses two
  lines per campaign.
- Project tags rendered without a config read the data dir through `worknames._data_dir`;
  `tests/conftest.py` points it at a temporary directory so no test writes the user's colors.

## Rollout / migration

No data migration. `project-colors.json` and the link cache are created on first use. A running
`nw queue watch` picks the change up on restart. Until IDEA-1674 repairs old records, their missing
links read `no idea` or `no spec yet`.

## Split remainders

- Message and remaining terminal surfaces — escalations, mailbox, notifications, mail, digest, events, herdr and TUI use the shared name. Includes block layouts for `nw escalations list` and `nw mailbox list` below 120 columns, `{project}`, `{idea}`, `{spec}` and `{work}` in a command notifier, the conductor tables and wake digest, close and red-main messages, the cost-cap question, the steward notice and the timeline header.
- Dashboard project tag and both numbers — identity objects, worknames.js, home, campaign page and older views, color variables and layout tests. Includes the needs-you bar, hover cards, resume and abandon forms and the browser tab title, at 1440 and 390 px, with existing JSON values unchanged.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
