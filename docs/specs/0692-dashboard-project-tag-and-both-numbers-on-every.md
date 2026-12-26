---
id: SPEC-0692
title: "Dashboard: project tag and both numbers on every item"
short_title: "Dashboard tags and both numbers"
status: proposed
owner: user
created: 2026-12-26
milestone: "M9: agentic workflow"
tags: [dashboard]
kind: feature
parent: SPEC-0676
depends_on: [SPEC-0677]
source_idea: IDEA-1695
---

## Context

The dashboard names a piece of work by its spec, or by a label, and seldom by its idea. The home
page shows the project only in some places and as plain text, and the browser tab always reads
`nightwright`. A person has to look the pair up.

[SPEC-0677](./0677-one-checked-record-of-project-epic-idea-spec-and.md) shipped the resolver
(`src/nightwright/identity.py`). SPEC-0682 (IDEA-1669) adds the shared naming rule for the
terminal: `identity.link_map`, `identity.names_of_campaign` / `_spec` / `_idea`,
`src/nightwright/worknames.py` and the stored project color slots, and leaves the dashboard as a
split remainder. This spec is that remainder.

**Prerequisite:** SPEC-0682 must be on the base branch before the build starts. It was still being
built when this spec was written, so it cannot be listed in `depends_on` yet. This spec uses its
functions and does not write a second copy. If `worknames.py` or `identity.link_map` is missing from
the base, the implementer stops and reports the wait. Where the shipped names differ from the ones
here, the shipped code wins.

The approved look is in [docs/design/project-identity](../design/project-identity/README.md)
(`main-page.png`, `main-page-phone.png`, `campaign-header.png`).

## Goals / Non-goals

**Goals**

- Every item the dashboard names shows its project tag, idea number and spec number, or says which
  number is missing.
- The dashboard, the terminal and the resolver name each item alike.
- Project colors come from the stored slot.

**Non-goals**

- The roadmap page, its ideas group and epic labels (IDEA-1675 and its parts).
- Messages and terminal views (IDEA-1696), and repairing old records (IDEA-1674).
- New layouts for the main page or the campaign page.
- Changes to existing JSON keys or values, campaign ids, `queue.campaign_label`, commits or PR text.

## Decision

The server adds an `identity` object to every dashboard row that stands for a piece of work, from
SPEC-0682's link map, and one `project_slots` map to each document. A new `static/worknames.js`
turns them into one tag and one name, used by the home page, the campaign page and the older views.
The pages never join ids themselves.

The name follows SPEC-0682's table, idea first:

| Known | Name |
|---|---|
| idea and spec | `IDEA-1630 / SPEC-0655` |
| idea, no spec | `IDEA-1132 / no spec yet` |
| spec, no idea | `no idea / SPEC-0492` |
| work item with neither | `no idea / no spec yet` |
| fix-forward, revert, merge | the present short name (`fixforward #31`, `revert #4`, `merge`) |

The project is a filled tag with the full name, first in the identity line. A row with no known
project reads `no project` on grey. The tag is left out only under a heading that already carries
the same tag, or in a view of one project.

## Design

### Documents (`src/nightwright/agentic/dashboard/identity_doc.py`, new)

`annotate(cfg, doc)` adds, and never changes or removes, these keys:

- `identity`: `{"project", "kind", "idea_id", "spec_id"}` with the values of
  `identity.names_of_campaign` / `_spec` / `_idea`, so `"none"` and `"not recorded"` appear as the
  resolver gives them.
- `identity.refs`, only on rows with `waiting_on` or `blocked_by` entries:
  `{ref: {"project", "kind", "idea_id", "spec_id"}}` for each entry that names an idea, a spec or a
  campaign (`worknames.Namer.ref`).
- `project_slots`, top level: `{project: 1..8}` for every project named anywhere in the document,
  from the store of SPEC-0682 and [SPEC-0681](./0681-roadmap-by-project-true-dependency-map-project.md)
  (`project-colors.json`).

It annotates:

- in `nw.dashboard.v1` (`snapshot.build`, before `compute_rev`): the rows of `active`, `needs_you`,
  `conductor_handling`, `waiting`, `backlog.rows`, `backlog.top`, `delivered`, `spec_reviews`, the
  `inbox` entries, and any `recent_events` entry that carries a campaign;
- in the campaign document (`campaign.build`): the `state` block, and the `handover` block when it
  names another piece of work.

`main` (red main) and gate jobs stand for a project, not a piece of work: they get a slot only.

One link map serves one document build. A row from another host uses what the row itself carries
(`worknames.row_names`). A failure leaves the `identity` keys out, logs one warning and fails no
section. The link cache and new color slots are the only files a build may write, as SPEC-0682 and
SPEC-0681 define them. A change to an idea or spec file alone shows at the next periodic rebuild.

### `static/worknames.js` (new)

Served like the other scripts (`assets.py`, `index.html`, loaded before `home.js`). It has:

- `workName(identity, fallback)`: the Decision table, the same results as `worknames.work_name`.
- a name node: the two parts in separate `nowrap` spans, so a line breaks only at ` / ` and never
  inside a number. No part is dropped, cut or ellipsized.
- a tag node: a real text element with the full project name and a class `pj pj-sN` from
  `project_slots` (`pj` alone when there is no slot).

A row without `identity` (an older server) shows what the page shows today.

### Colors and tag (`app.css`, `tools/dashboard_contrast.py`)

`:root` gets `--pj-1` to `--pj-8` as `light-dark(light, dark)`, in slot order: `#145a5e #96dee5`,
`#394183 #8296dc`, `#481200 #efc0a6`, `#3f4205 #e7f7aa`, `#056ea3 #71c0fb`, `#5b224b #d5a1c8`,
`#6a6c6f #99999a`, `#142030 #e4f0fe`. `.pj-sN` picks the variable; no style or script names a
project. If these variables already exist on the base (IDEA-1675's pages), they are reused.

`.pj`: 11.5px/17px, weight 600, padding `0 6px`, radius 4px, filled with the slot color, text in
`--card`; `--grey` without a slot. It never shrinks or truncates. On the amber needs-you bar it is
inverted: background `--c-on-wait`, text in the slot color.

`dashboard_contrast.py` gains, at the text threshold, `--card` on each `--pj-n` and each `--pj-n` on
`--c-on-wait`.

### Surfaces (`static/`)

| Surface | Code | After |
|---|---|---|
| running and waiting cards | `home.js` `cardModel` and card drawing | tag, name, age on the head line |
| queue rows | `home.js` `queueWaits` and queue drawing | two-line rows: title, then tag, name, wait; one-line rows: tag and name before the title |
| waits (`waits for …`) | `home.js` `queueWaits` | the target's name from `identity.refs`, with its tag when its project differs from the row's |
| delivered rows | `home.js` | tag, name, duration and cost under the title; the age drops the word `ago`, as captured |
| needs-you bars | `home.js` `need-bar` | `! Needs you`, inverted tag, name; on desktop the text spans the bar |
| compact and dock rows, "more" lists, menus, runner and gate rows | `home.js` | tag and name for work; tag only for a gate job |
| hover cards (previews) | `home.js` `headRow` callers, including the red-main fix | tag and name in the head, replacing the plain project text; red main shows the tag |
| campaign page header | `runpage.js`, `app.js` `drill-ident` | tag, name, title; only the title is shortened |
| campaign page park panel, resume and abandon forms | `app.js`, `resumeForm` and the abandon form | an identity line (tag, name) in the form, above its submit button |
| inbox and escalation cards, answer forms, spec reviews | `app.js` | tag and name in the card head; the link still opens the same campaign |
| browser tab | `app.js` `route` | see below |

The implementer searches `static/*.js` for other places that print `spec_id`, `label`, `campaign`
or `project` as an item's name (`shortId(`, `labelOf(`, `.id`), applies the rule and adds them to
this table. The aggregate view names no single item and stays as it is. `labelOf` and `shortId`
may still be used to match rows; only what is displayed changes.

**Tab title.** On a campaign page: `IDEA-n / SPEC-n · <project> · nightwright` (for a repair or
merge, its short name first). Until the document loads: `<campaign id> · nightwright`. Every other
route: `nightwright`, restored on leaving a campaign.

### Widths

Layouts stay as approved. At 1440×900 and 390×844 the tag and both numbers are whole, and the title
is shortened first. At 390 px the identity line of a queue or delivered row may wrap, queue rows
grow to fit (at least 48px high) in one column, and the home page's row fitting (`dockLayout`,
`gridLayout`) uses the real row heights so no row is clipped.

## Alternatives considered

- **Send a ready name string**: the pages need the parts to keep numbers unbroken and to build tab
  titles; a shared fixture keeps the two implementations equal.
- **A slot inside each `identity`**: rows with a project but no work item (red main, gate jobs)
  need the color too.
- **Color classes from the project name, as the mockup does**: ruled out by the design README.

## Acceptance criteria

- [ ] Every row and state block listed under *Documents* that stands for work has `identity` with
      the values of the `names_of_*` functions, and every resolvable wait ref is in `identity.refs`.
- [ ] With `identity` and `project_slots` removed, each document equals the one built without
      annotation.
- [ ] `workName` returns the same string as `worknames.work_name` for every Decision row, including
      `"none"`, `"not recorded"`, fix-forward, revert and merge.
- [ ] Every surface in the table shows the project tag and, for work, the full name; a waits text
      names its target by both parts, with a tag when the project differs.
- [ ] The tab title follows the Design for a campaign with both numbers, one without a spec and a
      repair, and returns to `nightwright` on leaving.
- [ ] Tag colors come from `project_slots`; no script or style selects a color by project name, and
      adding a project changes no other project's color.
- [ ] `tools/dashboard_contrast.py` exits 0 with the new pairs, light and dark.
- [ ] At 1440×900 and 390×844 the tag and both numbers are not clipped or ellipsized, no id breaks
      across lines, no home row is clipped and the page does not scroll sideways.
- [ ] A link-map or color-file failure fails no document section and no page.
- [ ] `worknames.js` is served and packaged with the dashboard.

## Test plan

- **Automated tests:**
  - New `tests/test_dashboard_identity.py`, with `pytestmark = pytest.mark.fast`, over the fixture
    store of `tests/identity_fixtures.py` (two projects, a cross-project wait, items missing each
    link):
    - `identity`, `refs` and `project_slots` in both documents, including a repair, a merge, a row
      from another host and a `main` red row;
    - additive-only: the stripped documents equal the unannotated ones;
    - a failing link map and a damaged colors file;
    - for each fixture item the dashboard's names equal `names_of_*`;
    - one name fixture run through `work_name` and through `workName`;
    - a source guard: no project name in `app.css` or `static/*.js` color rules.
  - `tests/test_dashboard_page_logic.py`: the home model and drawing for each surface row, waits,
    hover cards, inbox cards, resume and abandon forms, tab title, and a row without `identity`.
  - `tests/test_dashboard_layout.py`: at 1440×900 and 390×844, with `comfort-assistant` and a
    `BOARDWRIGHT-0002` item: home with a needs-you bar, queue and delivered rows and an open hover
    card, and the campaign header; assert no clipped or ellipsized tag or number, no id broken across
    lines, no clipped home row and no sideways scrolling.
  - The contrast and packaging tests cover the new pairs and the new script.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** serve this worktree's dashboard read-only over the live data, open the
  home page and one campaign page at 1440 and 390 px in light and dark, compare with the three
  captures, and compare one item's name with `nw queue status`. Record the result under
  *As shipped*.
- **Regression guard:** update assertions that expect a lone id or plain project text. Tests that
  assert the dashboard writes nothing allow only the link cache, the colors file and its lock. The
  queue's gates run the affected tests.

## Rollout / migration

Build after SPEC-0682 is on the base branch. No data migration. A running dashboard picks the change
up on restart; open tabs need a reload. Until IDEA-1674 repairs old records, their missing links
read `no idea` or `no spec yet`.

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
