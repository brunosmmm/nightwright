---
id: SPEC-0692
title: "Dashboard: project tag and both numbers on every item"
short_title: "Dashboard tags and both numbers"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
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
- `identity.refs`, only on rows that have such an id:
  `{ref: {"project", "kind", "idea_id", "spec_id"}}` (`worknames.Namer.ref`). Ref keys are the ids
  in `waiting_on` and those `queue.waiting_on_ids(blocked_by)` returns, in that order, each once.
  `blocked_by` entries are sentences (`waiting on SPEC-0337 (accepted)`); a sentence is never a key.
- `project_slots`, top level: `{project: 1..8}` for every real project named in the document, from
  the store of SPEC-0682 and [SPEC-0681](./0681-roadmap-by-project-true-dependency-map-project.md)
  (`project-colors.json`). That store keeps a slot for good, so empty values, `none`,
  `not recorded` and `?` are never passed to it and get no slot; their tag reads `no project` on
  grey.

It annotates:

- in `nw.dashboard.v1` (`snapshot.build`, before `compute_rev`): the rows of `active`, `needs_you`,
  `conductor_handling`, `waiting`, `backlog.rows`, `backlog.top`, `delivered`, `spec_reviews`, the
  `inbox` entries, and any `recent_events` entry that carries a campaign;
- in the campaign document (`campaign.build`): the `state` block, and the `handover` block when it
  names another piece of work.

A `spec_reviews` row records no project or campaign. Its identity uses the one project whose link
map holds that spec id. If none or several do, `project` and `idea_id` are `not recorded` and
`spec_id` is the row's.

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
| queue rows | `home.js` `queueWaits` and queue drawing | two-line rows: title, then tag, name, wait; one-line rows: tag and name before the title; see *Widths* |
| waits (`waits for …`) | `home.js` `queueWaits` | see *Waits* |
| delivered rows | `home.js` | tag, name, duration and cost under the title; the age drops the word `ago`, as captured |
| needs-you bars | `home.js` `need-bar` | `! Needs you`, inverted tag, name; on desktop the text spans the bar |
| compact and dock rows, "more" lists, menus, runner and gate rows | `home.js` | tag and name for work; tag only for a gate job |
| hover cards (previews) | `home.js` `headRow` callers, including the red-main fix | tag and name in the head, replacing the plain project text; red main shows the tag |
| campaign page header | `runpage.js`, `app.js` `drill-ident` | tag, name, title; only the title is shortened |
| campaign page park panel, resume and abandon forms | `app.js`, `resumeForm` and the abandon form | an identity line (tag, name) in the form, above its submit button |
| inbox and escalation cards, answer forms | `app.js` | tag and name in the card head; the link still opens the same campaign |
| spec reviews | `home.js` `DRAW.reviews` | tag and name on each review |
| browser tab | `app.js` `route` | see below |

The implementer searches `static/*.js` for other places that print `spec_id`, `label`, `campaign`
or `project` as an item's name (`shortId(`, `labelOf(`, `.id`), applies the rule and adds them to
this table. The aggregate view names no single item and stays as it is. `labelOf` and `shortId`
may still be used to match rows; only what is displayed changes.

**Waits.** The page takes the ids from the row's `identity.refs` keys, not by splitting the
`blocked_by` sentences. A ref matches a current row by campaign id, idea id, or spec id or label in
the same project, and the present order holds: yours, running, queued.

| Queue wait kind | Reads |
|---|---|
| `you` | `waits for you`, as today |
| `run`, `queue` (the target is a current row) | `waits for <name>` of the matched ref |
| `why`, with a ref (the target is not a current row) | `waits for <name>` of the first ref |
| `why`, with no id (status, branch, idea, not ready) | the `why` text, as today |
| `next`, `slot` | as today |

A target's name carries its tag when its project differs from the row's. A row without `identity`
keeps today's matching and text.

**Tab title.** On a campaign page: `IDEA-n / SPEC-n · <project> · nightwright` (for a repair or
merge, its short name first). Until the document loads: `<campaign id> · nightwright`. Every other
route: `nightwright`, restored on leaving a campaign.

### Widths

Layouts stay as approved. At 1440×900 and 390×844 every tag and name the page draws is whole, wait
targets included, and the title is shortened first. In any narrow place what gives way, in order,
is: the title, then height (the line wraps), then the number of rows or cards shown. A name may
wrap at ` / `. Ids inside unchanged prose (`why`, card sentences, titles) may be cut as today.

- **Cards.** When a card head is too narrow, the name wraps at ` / ` (then the age moves to the next
  line) and `gridLayout` counts the taller head in the card height, so no card line is clipped.
  Cards that then do not fit fold into the existing `+ N more running`.
- **Queue and delivered rows.** A row whose tag, name and wait target do not fit on their line uses
  two-line rows, and the wait text moves to its own line. `dockLayout` chooses columns and row
  height from those real heights so that no tag or number is ellipsized, showing fewer rows and
  counting the rest in `more` (`queueMore`, `doneMore`). The `.w` column's 45% limit and ellipsis
  do not apply to a tag or name.
- **390 px.** One column; queue and delivered rows grow to fit, at least 48px high.

## Alternatives considered

- **Send a ready name string**: the pages need the parts to keep numbers unbroken and to build tab
  titles; a shared fixture keeps the two implementations equal.
- **A slot inside each `identity`**: rows with a project but no work item (red main, gate jobs)
  need the color too.
- **Color classes from the project name, as the mockup does**: ruled out by the design README.

## Acceptance criteria

- [x] Every row and state block listed under *Documents* that stands for work has `identity` with
      the values of the `names_of_*` functions, and the keys of `identity.refs` are exactly the ids
      in `waiting_on` and in `queue.waiting_on_ids(blocked_by)`.
- [x] A spec-review row whose spec id one project holds gets that project and its idea; one held by
      none or several reads `not recorded` for both and keeps its `spec_id`.
- [x] No empty value, `none`, `not recorded` or `?` is stored in `project-colors.json` or appears in
      `project_slots`, and such a row shows a grey `no project` tag.
- [x] With `identity` and `project_slots` removed, each document equals the one built without
      annotation.
- [x] `workName` returns the same string as `worknames.work_name` for every Decision row, including
      `"none"`, `"not recorded"`, fix-forward, revert and merge.
- [x] Every surface in the table shows the project tag and, for work, the full name.
- [x] Each queue wait kind reads as the *Waits* table says, including a target that is not a current
      row and a blocker with no id, with a tag when the target's project differs.
- [x] The tab title follows the Design for a campaign with both numbers, one without a spec and a
      repair, and returns to `nightwright` on leaving.
- [x] Tag colors come from `project_slots`; no script or style selects a color by project name, and
      adding a project changes no other project's color.
- [x] `tools/dashboard_contrast.py` exits 0 with the new pairs, light and dark.
- [x] At 1440×900 and 390×844, sparse or dense, no drawn tag or name (wait targets included) is
      clipped or ellipsized, no id in a name breaks across lines, no home card or row is clipped,
      hidden rows and cards are counted in `more`, and the page does not scroll sideways.
- [x] A link-map or color-file failure fails no document section and no page.
- [x] `worknames.js` is served and packaged with the dashboard.

## Test plan

- **Automated tests:**
  - New `tests/test_dashboard_identity.py`, with `pytestmark = pytest.mark.fast`, over the fixture
    store of `tests/identity_fixtures.py` (two projects, a cross-project wait, items missing each
    link):
    - `identity`, `refs` and `project_slots` in both documents, including a repair, a merge, a row
      from another host and a `main` red row;
    - ref keys from `waiting_on` and from `blocked_by` sentences, and none for an id-less blocker;
    - a spec-review row with a unique spec id, one held by two projects and one held by none;
    - building a document with an unknown-project row leaves no `none`, `not recorded`, `?` or empty
      key in `project-colors.json`;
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
  - In the same file, a dense case at both sizes: at least 8 running cards, a queue long enough to
    get one-line rows today, delivered rows, and a queued item waiting on a `BOARDWRIGHT-0002` item
    of another project (`comfort-assistant` waiting on `boardwright`). The same assertions hold, the
    wait target is whole, and the `more` counts add up to the items not shown.
  - The contrast and packaging tests cover the new pairs and the new script.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** serve this worktree's dashboard read-only over the live data, open the
  home page and one campaign page at 1440 and 390 px in light and dark, compare with the three
  captures, and compare one item's name with `nw queue status`. Record the result under
  *As shipped*.
- **Regression guard:** update assertions that expect a lone id or plain project text. Tests that
  assert the dashboard writes nothing allow only the link cache, the colors file and its lock. The
  queue's gates run the affected tests.

### Test record (2026-12-26)

- `tests/test_dashboard_identity.py` (new, 11 cases) passed; all `tests/test_dashboard_*.py` ran,
  and the failures they showed (pinned key sets, allowed new files, a racy build count) were fixed
  and rerun green. The layout tests ran in headless Chromium, including the new sparse and dense
  cases at 1440×900 and 390×844 and the campaign header.
- `python3 tools/test_tiers.py --check`, `tools/dashboard_contrast.py` and `spec_lint` exit 0.
- The affected-test selection and the full suite are left to gating.
- After the first gate run: `tests/test_flow_node_metrics.py` and `tests/test_flow_medians.py` still
  asserted that a build writes nothing. They now allow only the link cache, the colors file and its
  lock, and both files pass (68 tests).
- After the second gate run: `tests/test_waits.py::test_snapshot_rows` pinned a whole delivered row.
  It now asserts the row's `identity` and compares the rest exactly; the file passes (32 tests).
- After review: the large card head now wraps like the other heads (with 2 and 4 cards the name had
  wrapped before the title was shortened), and rows that `fitDock` replaces or trims no longer anchor
  a preview. Added browser cases with 1, 2 and 4 cards, page-logic cases for every surface, the
  other wait kinds and the anchors, and identity cases for `waiting`, inbox parks and auto-applied
  rows and a `waiting_on`-only id. `tests/test_dashboard_page_logic.py` (16), `..._identity.py` (11),
  the new layout cases, `..._parked.py` and `..._assets.py` pass.
- Manual: this worktree's snapshot and one campaign document were built over the live data and
  drawn from the shipped scripts in headless Chromium (not through a running server): home at
  1440 in light and dark, the campaign page at 1440 and 390. Tags and names are whole and match
  `nw queue status` (for example `IDEA-1696 / SPEC-0693`, `fixforward #33`). A dense home page on
  seeded data was also checked at 1440 and 390.

### As shipped

- Color slots come from `project_colors.slots` plus 1.
- The `handover` block names no other piece of work, so only `state` is annotated in the campaign
  document.
- A ref matches a current row's spec id or label in the ref's own project (the waiting row's when
  the ref has none), so a wait on another project's spec finds its running card.
- With identity, a queued row waiting on you reads `waits for you` in one-line rows too.
- The dock is fitted after drawing, from measured sizes (`fitDock`): one-line rows that do not fit
  their line become two-line rows, and rows that do not fit leave the panel and are counted in
  `more`. A card head that wraps is measured too and passed to `gridLayout`.
- Phone card cells have a minimum height of 134px instead of a fixed one.
- The first build after a start reads the link map (about 2 s on the live data), so a fresh server
  answers "loading" a little longer; `test_dashboard_http_readonly` now waits for it.
- `test_builds_do_not_grow_with_clients` allows one build that is under way.

## Rollout / migration

Build after SPEC-0682 is on the base branch. No data migration. A running dashboard picks the change
up on restart; open tabs need a reload. Until IDEA-1674 repairs old records, their missing links
read `no idea` or `no spec yet`.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
