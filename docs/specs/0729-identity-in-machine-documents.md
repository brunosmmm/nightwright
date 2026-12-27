---
id: SPEC-0729
title: "The identity record in machine documents"
short_title: "Identity in JSON documents"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1769
parent: SPEC-0676
kind: feature
milestone: "M9: agentic workflow"
tags: [dashboard, cli, ideas]
---

## Context

[SPEC-0677](./0677-one-checked-record-of-project-epic-idea-spec-and.md) added one resolver,
`identity.Index`, whose record holds `project`, `kind`, `epic`, `epic_project`, `idea_id`,
`spec_id`, `waits` and `conflicts`. It left the JSON documents out. What later specs added:

- **SPEC-0681** gave `nw.dashboard.roadmap.v1` the `projects`, `map` and `ideas` keys. `map.items`
  and `map.epics` come from one `Index` (`agentic/roadmap_map.py`, `build`), but no entry carries
  the record, and no epic lists its members.
- **SPEC-0682** changed terminal surfaces only.
- **SPEC-0692** put an `identity` object on the rows of `nw.dashboard.v1` and
  `nw.dashboard.campaign.v1` (`agentic/dashboard/identity_doc.py`). It has four of the eight keys
  (`project`, `kind`, `idea_id`, `spec_id`), plus `refs`, and comes from the cached link map.

The backlog, escalation, spec review and `nw campaign show` documents carry no identity. So a reader
of the JSON cannot get an item's epic or waits without joining ids itself.

## Goals / Non-goals

**Goals**
- Every document named below carries the whole record for each piece of work in it.
- Roadmap epic rows list their members.
- A test holds that idea ids do not reach the git output of a request-sourced campaign.

**Non-goals**
- Removing, renaming or changing the value of an existing key.
- Changing stored files: campaign `state.json`, escalation records and stored reviews.
- Any page, terminal layout or text output.
- Other documents (`nw.queue.v1`, `nw.queue.dashboard.v1`, `nw.campaigns.v1`,
  `nw.campaign.export.v1`, the answer and withdraw results).
- Changing how campaigns, branches or commits are named.
- Changing the roadmap's `progress`, `parts`, `children` or epic counts.

## Decision

The documents below gain a nested `identity` object holding the SPEC-0677 record. Where SPEC-0692
already has `identity`, the same object gains the four missing keys. Roadmap epic rows gain
`members`. Each document resolves its records through at most one `identity.Index`. The new keys are
added when a document is emitted and are never stored.

## Design

### The object

`identity` has exactly the eight record keys of SPEC-0677, with its `"none"`, `"not recorded"` and
`"conflict"` values. The two dashboard documents also keep `refs`, whose entries stay four keys.

### One lookup

`identity.py` gains `Index.of_item(*, campaign=None, project=None, spec_id=None, idea_id=None,
spec_path=None) -> dict | None`, so no caller joins ids. An argument that is None, empty, `none`,
`not recorded` or `conflict` counts as not set. The first rule that applies wins:

1. `campaign` is the id of a campaign the index loaded (ended ones included): `of_campaign`.
2. `spec_id` is set: the project is that of the indexed spec with this id at `spec_path`; else
   `project` if it holds the id; else the only project that holds it; else `project`. The record is
   `of_spec`'s. An unknown spec keeps the asked `spec_id`, with `project` as asked or
   `"not recorded"`.
3. `idea_id` is set: the `of_idea` record. An unknown idea keeps the asked `idea_id`, and the other
   fields read `"not recorded"` (`kind` reads `work`).
4. Otherwise None, and the object gets no `identity`. A dashboard row that already has SPEC-0692's
   `identity` follows the rule under *Documents* instead.

The queue side imports only `identity.py`, never the dashboard. The index is built on the first row
that needs it, and each document build runs inside `Q.read_once(reuse_parsed=True)`.

A failure to build the index or a record logs one warning (never on stdout) and emits the document
as it is today: no new keys, and SPEC-0692's four-key `identity` stays.

### Documents

| Document | Emitted by | Objects that gain `identity` |
|---|---|---|
| `nw.dashboard.v1` (snapshot) | `dashboard/snapshot.py` | every row SPEC-0692 names, `spec_reviews` rows included |
| `nw.dashboard.campaign.v1` | `dashboard/campaign.py` | `state` |
| `nw.queue.backlog.v1` | `nw queue backlog --json` | each of `items` |
| `nw.escalation.v1` | `nw escalations show --json` | the top level |
| `nw.escalation.list.v1` | `nw escalations list --json` | each of `escalations` |
| `nw.spec.review.v1` | `nw spec review ID --json` | the top level |
| `nw.spec.review.show.v1` | `nw spec review ID --show --json` | the top level |
| `nw.spec.reviews.v1` | `nw spec reviews --json` | each of `reviews` |
| `nw.campaign.v1` | `nw campaign show --json` | the top level |
| `nw.dashboard.roadmap.v1` | `roadmap_view.build` | `sections[].rows[]` and their nested `children`, `map.items[]`, `ideas[]` |

- **Escalations** pass the record's campaign, project, spec id and idea id to `of_item`, so a
  campaign that no longer exists falls back to the spec, then the idea.
- **Reviews** pass `spec_id` and the `spec_path` of the payload or stored review when it has one.
  `nw spec reviews` rows have none.
- **Dashboard documents:** `identity_doc.annotate` keeps the four name keys and `refs` as SPEC-0692
  computes them and adds `epic`, `epic_project`, `waits` and `conflicts` from `of_item`, looked up
  by passing the row's campaign and the `project`, `spec_id` and `idea_id` of its name keys
  together. When it returns None, `epic`, `epic_project` and `waits` read `"not recorded"` and
  `conflicts` is `[]`. A row from another host (`host` set) is never resolved against local data
  and reads the same four values. `identity_doc.projects` does not descend into `waits` or
  `conflicts`, so `project_slots` keeps its present entries and numbers.
- **Display rules:** the dashboard documents' `project`, `kind`, `idea_id` and `spec_id` keep
  SPEC-0682's two display rules (`names_of_campaign`), so they can differ from `of_campaign` for a
  campaign whose spec id has no file, or whose spec has no idea of its own while the state names
  one.
- **Roadmap:** `roadmap_map.build` uses its own `Index`. A `map.items` entry and an `ideas` entry
  take the record the map already resolved for that piece. A section row takes the record of its
  live campaign, else of its spec, else of its idea. A `map.items` entry describes the piece, not
  one campaign. For an idea campaign its `identity` can differ from that campaign's record in the
  other documents and in the section row (`project`, `spec_id`, epic): the map counts it as the one
  unfinished spec that names the idea, when there is exactly one, and an idea with no `:PROJECT:`
  reads `"not recorded"` there, while `of_campaign` gives the campaign's project.

### `members` on roadmap epic rows

A section row with `kind: "epic"` and each `map.epics` entry gain
`members: [{"record": {…}, "state": "open" | "finished" | "dropped"}]`, as
`Index.epic_members(project, id)` returns it. `map.epics` uses the same list it counts, so `total` is
the number of members that are not `dropped`. A section row's `progress` and `parts` still count by
`parent` only, so they can differ from `members`.

`identity` and `members` are computed after the map and assigned only when all succeed. A failure
leaves the map as today. With `with_map=False` (text output) nothing is added.

### Cost

Measured 2026-12-27 on the live store: building one `Index` takes about 1 s cold and 0.5 s warm,
against about 0.6 s for a warm snapshot build. The added time is accepted. No `Index` is kept between
builds, because `waits[].met` depends on campaign states that the link map's signature does not
cover.

### Idea ids in git output

Idea ids in these documents are local output only (SPEC-0535), and no commit, branch or PR title code
reads a record. The new test covers the two kinds of request-sourced campaign whose names carry no
idea id by construction: a `request_only` campaign (SPEC-0541), and a spec campaign whose spec has
`source_request`. An idea campaign queued by the idea id of a request-linked idea is different:
`plan_add_idea` names it `IDEA-NNN-…`, and so its branch and commit subjects. That is a split
remainder.

## Alternatives considered

- **A second key such as `record` beside SPEC-0692's `identity`** — two objects for one thing, and
  the idea asks for `identity`.
- **Take all eight keys from the `Index` in the dashboard** — SPEC-0692's four values could change.
- **Add the eight keys to the link map cache** — `waits` would be stale until a spec or ideas file
  changed.
- **Add the record to stored states and reviews** — it would go stale.

## Acceptance criteria

- [x] Each document in the table carries `identity` with all eight keys on each object listed there,
      for a campaign, a spec and, where the document can hold one, an idea without a spec.
- [x] A cross-project wait, an epic conflict and items with no epic, idea or project read in every
      document as `Index` reports them, except where *Display rules* and the `map.items` rule say a
      place differs.
- [x] For a live spec campaign whose spec has a file and settles its own idea, `identity` is equal
      in the snapshot, campaign, backlog, escalation and `campaign show` documents, the roadmap
      section row and `map.items` (`refs` aside).
- [x] In the two display-rule cases the dashboard documents keep SPEC-0692's four values.
- [x] For an idea campaign, the roadmap section row carries the campaign's record and `map.items`
      carries the piece's record.
- [x] An idea-only dashboard row carries its idea's epic and waits, and a dashboard row that
      `of_item` cannot resolve keeps its four values with `epic`, `epic_project` and `waits`
      `"not recorded"` and `conflicts` `[]`.
- [x] With `identity`'s new keys and `members` removed, each document equals the one built without
      this change, `project_slots` included.
- [x] Each section epic row and `map.epics` entry has `members` equal to `epic_members`, and each
      `map.epics` entry's `finished`, `dropped` and `total` agree with its `members`.
- [x] One document build constructs at most one `Index` for its records (with a warm link map, one
      in all), and none when it has no row to name.
- [x] When the index raises, each command and build still succeeds with its present content.
- [x] A row from another host is not resolved against local specs or ideas.
- [x] `state.json`, escalation records and stored reviews are unchanged after the documents are
      emitted.
- [x] A `request_only` campaign with a linked private idea, and a spec campaign of a
      `source_request` spec, have no idea id in their branch name, in any commit message on the
      branch or in the PR title.

## Test plan

- **Automated tests:** new `tests/test_identity_documents.py`, with
  `pytestmark = pytest.mark.fast`, on the `tests/identity_fixtures.py` store with two projects.
  - `of_item`: each of its four rules, each sentinel argument read as not set, the unknown spec and
    idea, and the path match for an id two projects hold.
  - Display rules: a campaign whose spec id has no file, and one whose spec has no idea of its own
    while the state names one. The dashboard documents keep SPEC-0692's four values.
  - Dashboard rows: an idea-only row, a row whose campaign no longer exists but whose spec does,
    and one where neither the campaign, the spec nor the idea can be resolved.
  - Every document in the table, through `CliRunner` or its build function: keys, values, equality
    across documents, existing content against a build with the lookup disabled, `Index`
    construction count, the raising index, the remote row, and stored files byte for byte.
  - Roadmap: `members` on both kinds of epic row, nested `children`, `ideas`, `with_map=False`.
    Idea campaigns, one whose idea exactly one unfinished spec names and one whose idea has no
    `:PROJECT:`: the section row has `of_campaign`'s record and `map.items` has the piece's.
- **Automated tests:** new `tests/test_request_privacy_integration.py`, with
  `pytestmark = pytest.mark.integration`. It builds both campaigns with a private idea linked by
  `:REQ:`, using the `request_only_state` helper of `tests/test_request_source.py`, runs the writer
  and implementer with fake runs, closes with a PR policy and a faked `git.gh_pr_create`, then
  checks the branch, `git log <base>..<branch> --format=%B` and the captured title.
- `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** on the live store, run `uv run nw queue backlog --json`,
  `uv run nw queue roadmap --json`, `uv run nw escalations list --all --json`,
  `uv run nw spec reviews --json` and `uv run nw campaign show <ID> --json`. Each listed object has
  `identity`, and one item's values match `uv run nw campaign show`.
- **Regression guard:** `tests/test_dashboard_identity.py`,
  `tests/test_work_names_everywhere.py`, `tests/test_dashboard_roadmap.py` and
  `tests/test_identity.py` pass. Only assertions that compare a whole `identity` object or roadmap
  row are widened to include the new keys.

### Test record (2026-12-27)

- `uv run pytest tests/test_identity_documents.py tests/test_request_privacy_integration.py
  tests/test_dashboard_identity.py`: 23 passed. The regression guard
  (`test_work_names_everywhere.py`, `test_dashboard_roadmap.py`, `test_identity.py`, with these)
  passed once the two `identity` comparisons in `test_dashboard_identity.py` were widened.
- The other test files changed here (`test_agentic_escalations_cli.py`,
  `test_agentic_spec_review.py`, `test_runner_jobs.py`, `test_work_names.py`,
  `test_roadmap_map.py`) pass.
- After the first gate run: `test_spec_review_store.py` and `test_spec_review_cwd.py` compared
  the emitted review with the stored one; they now leave `identity` out of the comparison and
  assert that only the emitted document has it (33 passed).
- After the second gate run: `test_waits.py` compared a dashboard row's four-key `identity`; it
  now expects all eight keys. The test files that build or read the documents in the table (94,
  found by name) then ran without `-x`: 3479 passed, 5 skipped and one failed,
  `test_work_names_messages.py`, which compared the escalation listing with the stored records.
  Widened the same way, it and `test_waits.py` pass (78 passed).
- `python3 tools/test_tiers.py --check` exits 0. The affected tests are left to the gates.
- After review: `test_identity_documents.py` now takes the stored-files baseline before anything
  is emitted, compares the three review documents' values with `Index`, checks that a review's
  `spec_path` picks the project when two hold the id, asserts an idea-only row's waits and counts
  the `Index` of a review run (11 passed). The stored-files and `spec_path` checks were seen to
  fail against a temporary mutation of each.
- Manual, on the live store with the worktree's code: `nw campaign show IDEA-1769-20261227-87cd
  --json`, `nw queue backlog --json` (14 of 14 items with `identity`), `nw escalations list --all
  --json` (52 of 97; none of the other 45 names a campaign, spec or idea),
  `nw spec reviews --json` (381 of 381) and `nw queue roadmap --json` (50 section rows, 58
  `map.items` and 728 ideas, all with it; 14 section epic rows and 21 `map.epics` with `members`).
  Every object with `identity` had all eight keys. This campaign's section row, its `map.items`
  entry and its stored review equal `campaign show`. A warm snapshot build spent 0.77 s on 136
  records.

### As shipped (2026-12-27)

- `identity.py` also gains `records_for(cfg, asks)` and `with_identity(cfg, objs, asks=None)`, the
  one-`Index`, one-warning wrapper every document uses.
- An object that carries no campaign, spec or idea id (an escalation or a dashboard row about a
  project only) gets no `identity`, by rule 4.
- `of_item` matches `spec_path` against every copy read for a spec (outbox and repo), and takes the
  first of an idea's `of_idea` records.
- Besides the regression guard files, tests that compare a whole CLI document or idea entry were
  widened: the nine files named in the Test record (`test_spec_review_store.py`,
  `test_spec_review_cwd.py`, `test_waits.py` and `test_work_names_messages.py` among them).

## Rollout / migration

No data moves. The dashboard serves the new keys after it restarts on the new code. Pages ignore keys
they do not read.

## Split remainders

- IDEA-1773 — Idea campaigns of request-linked ideas carry the idea id — `plan_add_idea` mints the campaign id,
  and so the `nw/…` branch and `nw(…)` commit subjects, from the private idea id even when the idea
  has `:REQ:`. Name such a campaign without it (SPEC-0535) and extend the privacy test to it.
  (needs: none)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual step performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
