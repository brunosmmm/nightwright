---
id: SPEC-0682
title: "Show the project, idea number and spec number together everywhere work is named"
short_title: "Project tag and both numbers everywhere"
status: proposed
owner: user
created: 2026-12-26
milestone: "M9: agentic workflow"
tags: [dashboard, cli, tui]
kind: feature
parent: SPEC-0676
depends_on: [SPEC-0677]
source_idea: IDEA-1669
---

## Context

Work is named by its idea in some places and by its spec in others, almost never by both, and its
project is often not shown, so a person has to look the pair up. Each surface picks a name with its
own `or` expression: `home.js` `shortId` prefers the spec id, `app.js` `labelOf` prefers the label,
the campaign page shows the label only, and `nw queue status` prints neither number. The audits of
2026-12-26 also found that the needs-you bar, hover cards, the resume and abandon forms and the
browser tab name neither project nor both numbers; `nw queue status` and `nw campaign list` drop
the project at 80 columns; desktop notifications and escalation mail can name no work at all;
`nw escalations list` and `nw mailbox list` are unreadable at 80 columns; `nw campaign show` and
the TUI header print `spec IDEA-n` when there is no spec; and `nw ideas` and `nw next` lack or cut
the spec.

[SPEC-0677](./0677-one-checked-record-of-project-epic-idea-spec-and.md) shipped the resolver
(`src/nightwright/identity.py`) that answers project, idea and spec for any piece of work. The
approved look is in [docs/design/project-identity](../design/project-identity/README.md). This spec
reuses an earlier unmerged draft of the same idea.

## Goals / Non-goals

**Goals**

- Every surface a person reads names a piece of work by project, idea and spec, or says which
  number is missing.
- One naming helper in Python and one in the dashboard JS.

**Non-goals**

- The roadmap page and its CLI (IDEA-1675).
- Epic labels: the approved mockup labels project, idea and spec.
- New layouts for the main page and the campaign page, or a new spec view.
- Changes to campaign ids, branch names, commit messages, PR titles and bodies, stored state keys or
  `queue.campaign_label`.
- Renamed, removed or re-valued JSON fields.
- Repairing old records (IDEA-1674).

## Decision

A piece of work is named `IDEA-n / SPEC-n`, idea first, with its project as a filled color tag
first in the identity line. Names come from the SPEC-0677 resolver only.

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

The dashboard has no view that shows a spec (its routes are home, `#/c/`, `#/roadmap` and
`#/flow`), so the spec number is plain text, not a link.

## Design

### Names from the resolver

- `identity.py` gains `link_map(cfg)`: the `(project, spec) → idea` and `idea → specs` links that
  `Index` computes (same date rule), so no other module joins ids.
- Building `Index` took 4.3 s on the real store on 2026-12-26, so the map is cached in
  `<data_dir>/cache/identity-links.json`, written atomically and keyed by a signature (path, mtime,
  size) of every file the index reads for links: the spec files (internal, outbox, project repos,
  live campaigns) and the ideas files. A changed signature rebuilds it; a damaged or unwritable
  cache is ignored. Long-lived processes (dashboard server, herdr watcher, TUI) keep it in memory
  and recheck the signature.
- `identity.names_of_campaign(links, state)`, `names_of_spec(links, project, spec_id)` and
  `names_of_idea(links, idea_id)` return `{project, kind, idea_id, spec_id}` with the record's
  values. A spec id that the campaign state or the idea's `:SPEC:` records is shown even when no
  file for it is found. A campaign whose spec gives no idea uses `state["idea"]["id"]`. An idea id
  that fails the date rule is never shown. `names_of_idea` returns one entry per spec.
- A failed read yields `"not recorded"`, never an error.

### `src/nightwright/worknames.py` (new)

- `work_name(names, *, stacked=False, fallback="") -> str`: pure; the Decision table. `fallback` is
  the present name, used for `kind` merge and repair.
- `project_tag(cfg, project) -> rich.text.Text`: the full name, filled with the slot's dark color
  and black text (legible on light and dark terminals); plain name under `NO_COLOR` or in plain
  output. `project_tag_text` is the string form for mail and notifications.
- `project_slot(cfg, project) -> int`: see below.

### Project colors

`<data_dir>/project-colors.json` holds `{"schema": "nw.projectcolors.v1", "slots": {name: 1..8}}`,
written under a lock. A new file is seeded with Meta-Tools 1, boardwright 2, comfort-assistant 3,
RatosBar 4. An unlisted project gets the lowest unused slot, or the least used one when all eight
are taken. A stored slot never changes unless a human edits the file. Colors are never derived from
a name. Slots 1 to 8 (light, dark) are those of the design README: `#145a5e #96dee5`,
`#394183 #8296dc`, `#481200 #efc0a6`, `#3f4205 #e7f7aa`, `#056ea3 #71c0fb`, `#5b224b #d5a1c8`,
`#6a6c6f #99999a`, `#142030 #e4f0fe`.

### Terminal tables

`nw queue status` and `nw campaign list` group the rows of each section by project under a heading
that is the tag, so the project survives 80 columns. Groups follow the order of their first row;
order inside a group and queue position numbers are unchanged. Both numbers come before the title
(stacked below 120 columns), and the title is shortened first.

`nw escalations list` and `nw mailbox list` print, below 120 columns, one block per record: a head
line with tag, name, record id, age and status, then the question or text on its own wrapped lines
and, for escalations, the options. From 120 columns they stay tables, with tag and name columns in
place of the campaign column.

### Terminal and message surfaces (`src/nightwright/`)

| Surface | Where | Today | After |
|---|---|---|---|
| `nw queue status`: needs you, active, backlog, parked, delivered, compact rows | `agentic/cli_queue.py` `_campaign_cell`, near 927 | campaign id (plus `merge:` or `split`); project cut or dropped | grouped by project; campaign id and name |
| `nw queue show` title line | `cli_queue.py` `_human_title` | `SPEC  title` or title | tag, name, title |
| waiting-on and graph | `cli_queue.py` `_blocked_cell`, `_graph_line` | dependency id | name of each dependency, with its tag when the project differs |
| spec review table | `cli_queue.py` near 1107 | `spec_id` or `—` | tag, name |
| conductor backlog, parked, campaign tables | `cli_queue.py` near 1923, `agentic/cli_conduct.py:216`, `cli_conductor.py:111` | `spec_id or idea_id`, `label`, `spec_id or -` | tag, name |
| `nw campaign list` and parts | `agentic/cli_campaign.py:556,639,818` | `spec_id`; project dropped | grouped by project; name |
| `nw campaign show` header | `cli_campaign.py:606` | `spec <label>  project P` (`spec IDEA-n`) | tag, name |
| forecast rows | `agentic/forecast.py:517` | `spec_id` or `—` | tag, name |
| events (text) | `agentic/events.py` `summary_line`, `render.py` `queue_event` | campaign id | tag, name, campaign id |
| dashboard recent-event text | `dashboard/snapshot.py` `_summary` | `label or spec_id or campaign` | name |
| herdr watch list and event line | `agentic/herdr_watch.py:73` | `label or spec_id or campaign` | tag, name; `PART_MAX` cuts other parts only |
| herdr toasts and desktop notifications | `herdr_watch.py` `notification_for` | `spec_id or campaign`, sometimes empty | body starts with project and name, looked up from the campaign |
| herdr run panes | `agentic/herdr_runpanes.py:310` | `label or spec_id or cid` | stacked name in one line, `IDEA-n/SPEC-n`; pane ownership keyed as today |
| escalation notification | `agentic/escalations.py` `notify`, `_notify_argv` | title `nw: ESC needs you`, body the question | title adds project and name; command argv also substitutes `{project}`, `{idea}`, `{spec}`, `{work}` |
| escalation mail | `escalations.py` `_mail_text` | question and options only | first line project and name |
| escalation question (cost cap) | `agentic/cost_policy.py:415` | `spec_id or idea id or id` | name |
| escalations list, show | `agentic/cli_escalations.py:64,86` | campaign id | as above; `show` has a work line with tag and name |
| mailbox list and follow line | `agentic/cli_mailbox.py:163`, `mailbox.py` `summary_line` | `[campaign]` | tag, name, campaign id |
| steward notice mail | `agentic/queue.py` `_steward_notice_text` | campaign id | adds name |
| conductor wake digest | `agentic/quiet.py:515` | `label or spec_id or cid` | project and name |
| close and red-main messages | `agentic/close.py:1329`, `redmain.py:517,741` | `spec_id or campaign` | name |
| campaign timeline header | `agentic/timeline.py:316` | `spec_id or idea id or merge branch` | tag, name |
| `nw digest` | `digest.py:102,119,138,335` | campaign id, spec id or idea id alone | project and name |
| `nw ideas`, `nw idea search` | `report.py` `_idea_id_label`, table near 1319 | `IDEA-n` | name in the id column (stacked below 120 columns); project column or tag heading; several specs listed one per line |
| `nw next` | `report.py` `next_ideas`, table near 1397 | spec missing or cut | as `nw ideas`; hint text never replaces the id column |
| TUI campaign rows, overview, detail, mailbox picker | `tui/agentic_model.py:221,1206`, `tui/campaign_overview.py:218`, `tui/mailbox_tab.py:440` | `spec_id or idea_id` | tag, name |
| TUI header | `tui/agentic_model.py:413` | `spec IDEA-n` | tag, name |

Messages with no work item (for example `conductor_unresponsive`) stay as they are.

### Dashboard data

Every campaign, escalation, spec review, event and wait row in the snapshot, backlog and campaign
documents gains an `identity` object: `project`, `kind`, `idea_id`, `spec_id` (from the functions
above) and `project_slot`. Existing keys keep their values. This is the display subset of the
object SPEC-0677 lists under *Split remainders*; if that has landed first, only `project_slot` is
added to it.

### `dashboard/static/worknames.js` (new)

Served and loaded before `home.js`, `app.js` and `runpage.js`. It exports `text(identity,
fallback)` (same strings as `work_name`), `tag(identity)` and `node(identity, fallback)`. The tag
and each id are real text elements that do not shrink, clip or ellipsize; at 390 px the title
shrinks or the ids take their own line. Nothing is shown only in a `title` attribute or on hover.

Tag style: filled, full project name, 11.5px/17px, weight 600, padding 0 6px, radius 4px, first in
the identity line. Text color is `--card`; on the amber bar the tag is inverted. `app.css` declares
`--c-proj-1` to `--c-proj-8` for light and dark, and `tools/dashboard_contrast.py` checks each
against `--card` at 4.5.

### Dashboard surfaces (`agentic/dashboard/static/`)

| Surface | Where | Today | After |
|---|---|---|---|
| home: active, queue, parked, delivered, spend rows | `home.js` `shortId` and callers | `spec_id` or `label`; project as plain text or absent | tag, name |
| needs-you bar and list | `home.js` near 217, `app.js` | campaign id | inverted tag on the amber bar, name |
| hover cards and tooltips | `home.js` `previewModel` | one id | tag, name |
| waiting-on reference | `home.js` near 239 | one id | name, tag when the project differs |
| spec reviews | `home.js` near 879 | `spec_id` or `-` | tag, name |
| resume and abandon forms | `app.js` near 2231-2316 (`resumeForm`) | neither | tag and name in the form head |
| older views, event list, aggregate rows that name a campaign | `app.js` `labelOf` | `label` or `spec_id` | helper |
| campaign page identity line | `app.js:2580`, `runpage.js:90` | `label` only | tag, name |
| browser tab | `index.html` (`nightwright`) | fixed | on `#/c/`: `project · IDEA-n / SPEC-n · nightwright`; else unchanged |

`shortId` keeps only the fix-forward, revert and merge cases. The implementer searches for other
either-or picks (`spec_id or`, `spec_id ||`, `label ||`), applies the rule to any a person reads
and adds it to these tables.

### Left out

- Roadmap page and roadmap CLI: IDEA-1675.
- Flow graph nodes: they name pipeline steps, not pieces of work.
- PR titles and bodies, commit messages, branch names: identifiers or text that leaves this
  machine, and idea ids are private (SPEC-0535). Names added here are local output only.
- Log files and agent prompts: not naming surfaces.

## Alternatives considered

- **Change `campaign_label` to return both ids**: it feeds JSON `label` values and history.
- **Send the name as one server-built string**: the dashboard needs separate elements for layout.
- **A project column instead of grouping**: it is what 80 columns already drops.
- **Load `identity.Index` on every command**: adds seconds to each `nw queue status`.
- **Derive the color from the project name**: ruled out by the approved design.

## Acceptance criteria

- [ ] `work_name` and the JS `text` return the Decision table's strings for every row, including
      `"none"` and `"not recorded"`, idea first.
- [ ] A campaign queued from a spec with a usable `source_idea` shows both numbers; an idea with
      several specs shows the campaign's own; a recorded spec with no file yet is still shown; a
      reused idea id is not.
- [ ] Fix-forward, revert and merge campaigns keep their present names.
- [ ] Every row of both surface tables shows its project and name, except where the Decision allows
      the tag to be left out.
- [ ] At 80 columns both numbers and the full project name appear whole in each terminal surface;
      titles are shortened instead.
- [ ] At 80 columns `nw escalations list` and `nw mailbox list` show each record as a block with
      readable question or text.
- [ ] Desktop notifications, herdr toasts and escalation mail about a campaign name its project and
      work, and `{project}`, `{idea}`, `{spec}`, `{work}` are substituted in a command notifier.
- [ ] At 1440 px and 390 px the tag and both numbers are visible without hover, and unclipped, on
      home, the needs-you bar, the campaign page and an older view; hover cards and the resume and
      abandon forms carry them, and the campaign page's tab title names them.
- [ ] Project colors come from `project-colors.json`, a stored slot does not change when projects
      are added, and `python3 tools/dashboard_contrast.py` passes with the eight project pairs.
- [ ] The link map is rebuilt only when a source file changes, and a damaged cache or unreadable
      spec fails no surface.
- [ ] Existing JSON keys and values are unchanged; the only additions are `identity` objects.
- [ ] `home.js`, `app.js` and `runpage.js` build names only through `worknames.js`.

## Test plan

- **Automated tests:**
  - New `tests/test_work_names.py`, with `pytestmark = pytest.mark.fast`:
    - `work_name` for each Decision row, one line and stacked, and the fallback names.
    - `names_of_campaign` / `_spec` / `_idea`: idea only in state; `source_idea` only; non-idea
      `source_idea`; reused id; several specs; spec with no file; missing and unreadable files.
    - link map: second call builds no `Index`; a touched spec or ideas file rebuilds it; a damaged
      cache is replaced.
    - project slots: seed, new project, ninth project, hand-edited file, `NO_COLOR`.
    - a table test per terminal and message surface row, rendered at width 80, asserting project
      and both parts appear whole (with idea-only and spec-only cases for queue status, campaign
      list and `nw ideas`); group order and queue positions; TUI rows are asserted on pure model
      and formatting functions, without `run_test` or `tui_harness`.
    - JSON documents: earlier keys and values equal, `identity` present.
    - a source guard: the three JS files hold no `spec_id ||` or `label || r.spec_id` pick.
  - Extend `tests/test_dashboard_layout.py` (keeps its one marker): at 1440 and 390 px, with a long
    title and project name, find tag and both numbers on home, needs-you bar, campaign page and an
    older view, visible and unclipped; check hover card, both forms and `document.title`; call the
    JS `text` on each Decision row.
  - `python3 tools/test_tiers.py --check` and `python3 tools/dashboard_contrast.py` exit 0.
- **Manual verification:** with IDEA-1630 / SPEC-0655 if still active (else any campaign with both),
  run `COLUMNS=80 nw queue status`, `nw queue show <id>`, `nw campaign list`,
  `nw queue events --tail 20 --text`, `nw escalations list`, `nw mailbox list`, `nw digest`,
  `nw ideas` and `nw next`; open home and the campaign page at desktop and phone width and compare
  with the captures. Each shows the project and both numbers. Time `nw queue status` twice and
  record that the second run does not rebuild the link map.
- **Regression guard:** update existing assertions that expect a lone id or an ungrouped table; the
  queue's gates run the affected tests.

## Rollout / migration

No data migration. `project-colors.json` and the link cache are created on first use. A running
dashboard server and herdr watcher pick the change up on restart. Until IDEA-1674 repairs old
records, their missing links read `no idea` or `no spec yet`.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
