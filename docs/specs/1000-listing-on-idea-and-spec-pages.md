---
id: SPEC-1000
title: Show stored pictures and decisions on the idea page, for the idea and its spec
short_title: "Pictures and decisions on the idea page"
status: done
owner: user
created: 2026-12-30
updated: 2026-12-30
kind: feature
source_idea: IDEA-2455
parent: none
depends_on: [SPEC-0993, SPEC-0994]
---

## Context

[SPEC-0993](./0993-agents-attach-pictures-to-review-findings-and.md) keeps the pictures, metadata and
decisions that agents report, in a store under `<data_dir>/attachments/`. Each record names its
project, campaign, idea and spec. [SPEC-0994](./0994-show-stored-pictures-on-the-run-page-and-list.md)
shows one campaign's records on its run page, serves a picture at `GET /api/attachments/<sha256>`
and lists the records with `nw attachments list`. To see what was kept for an idea across its queue
runs, a person has to open each run page or use the command.

The dashboard reads an idea on its page (`#/ideas/IDEA-N`, `dashboard/static/ideas_reader.js`). It
has no separate page for a spec: an idea's page shows its linked spec, and a `SPEC-NNNN` reference
leads to the page of the idea that owns the spec (`refNode`). So the idea page is the page of both.

## Goals / Non-goals

**Goals**
- An idea's page shows the stored pictures, metadata and decisions of every run of the idea and of
  its linked spec, joined as on the run page.
- A reference to a spec therefore leads to a page that shows what was kept for that spec.
- The approved layout of the idea page stays: what is added is lines inside the column that holds the
  summary.
- Agent text and files stay untrusted: text is shown as plain text only.

**Non-goals**
- A new page for a spec, or a new panel, column, card or headed section on the idea page.
- An epic's page listing the records of its parts. Each part's page shows its own.
- The terminal app and the ideas list, search and map.
- Changing what is captured or stored, the image route, the run page or `nw attachments list`.
- Naming pictures in fix briefs, escalations and follow-up ideas (IDEA-2456, part of the split of
  SPEC-0993).

## Decision

The ideas build puts an `attachments` key in the detail document of each idea that has records: the
records of the idea and of its linked spec, joined as `for_campaign` joins them. The idea page draws
them under the summary, in the same column, as closed fold lines like the follow-up finding rows:
one for decisions and one for findings. Opening a line shows each entry with its pictures (large,
with caption and role) and its metadata, drawn by the run page's `strip` function.

## Design

```nw-picture
part: Dashboard
picture: none
```

### Reading the store (`agentic/attachments.py`)

- `records(cfg) -> list`: the records (index lines with `owner`) of every project's index, oldest
  `ts` first, each with `metadata` as `_with_metadata` gives it. Read-only, as the other readers:
  a missing store gives `[]` and a torn line is skipped.
- `grouped(records) -> dict | None`: the joining that `for_campaign` does today, moved out of it:
  `{"findings": [...], "decisions": [...]}` or `None` without an entry. It takes records oldest
  first. `for_campaign` calls it, and its result does not change.

### Ideas build (`agentic/dashboard/ideas_build.py`)

`build` calls `records` once. A record belongs to an idea when its `project` equals the idea's
project (the list row's `project`) and at least one is true:

- its `idea` has the same `idea_key` as the idea's id;
- its `spec` equals, ignoring case, the id or the `via` successor of the idea's spec link. A link
  whose status is `foreign` or `?` matches nothing, because its id may be another spec of this repo.

The detail document gets `attachments`: `grouped` of the idea's records, each once, oldest first,
with every string passed through the cleaning that the campaign document uses (`_cleaned`). The key
is absent when the result is `None`, so an idea without records has the document it has today. The
list rows and the list document get nothing new.

If reading or grouping fails, the build still finishes: every detail document gets
`attachments: {"error": "<type>: <message>"}`.

### Freshness (`agentic/dashboard/ideas.py`)

`watermark` includes `<data_dir>/attachments/*/index.jsonl`, so a new record starts a new build in
the same way a changed campaign state file does. It only calls `stat()` on these files.

### Idea page (`static/ideas_reader.js`)

After the summary box, inside the same column (`.text`), when `d.attachments` is present:

- `Decisions, N`, when there are decisions, and then `Findings with pictures or metadata, N`, when
  there are findings. Each is one `details` element, closed at first, styled as a follow-up finding
  row. An open one stays open across a redraw (`cur.folds`), and the summary line and picture links
  keep the focus (`kept`).
- Inside, one entry per record group: the title, then the reason (a decision) or the severity (a
  finding), then `strip(document, entry, true)` from `runpanels.js`. So pictures come only from
  `/api/attachments/<sha256>` with a 64-hex checksum, and all text is set as text content.
- With an `error` object, one muted line says `Stored pictures and decisions: not available`.

No panel, column, card or headed section is added, and nothing on the page moves. The existing
`.pane-strip`, `.pane-meta` and `.pane-figure` styles are used; `app.css` gets only what spacing and
narrow screens need. The server does not change.

## Alternatives considered

- **A page per spec** — a new page and address for what the idea page already shows, and specs
  already lead to it.
- **A route that reads the store on each page view** — the page would need a second request and its
  own refresh, while the detail documents are already built and refreshed.
- **A new section in the side column** — it would change the approved layout, and the column is too
  narrow for pictures with captions.
- **Pictures always open** — an idea with many runs would push its questions and log far down.

## Acceptance criteria

- [x] `grouped` joins records as `for_campaign` did before the change, and `for_campaign` returns
      the same results. `records` returns every project's records oldest first and creates and
      changes nothing in the data folder.
- [x] An idea's detail document has in `attachments` the records of the same project that name the
      idea, and those that name its linked spec or that spec's successor, also from several
      campaigns, each record once, joined into entries.
- [x] A record of another project is not included, even with the same idea or spec id, and a
      `foreign` or `?` spec link adds no record by spec id.
- [x] An idea without records has no `attachments` key, the list document has none, control
      characters are removed from the strings, and a failure to read the store leaves the build
      finished with the `error` object.
- [x] A new or grown `index.jsonl` changes the ideas watermark.
- [x] The idea page shows the lines `Decisions, N` and `Findings with pictures or metadata, N` (each
      only with entries) after the summary in the same column, closed at first; an opened line shows
      title, reason or severity, pictures with caption and role, and metadata, and stays open across
      a redraw. A detail document without `attachments` draws the page as before, and with the
      `error` object the page says they are not available.
- [x] A title, reason, caption, metadata key or value holding HTML appears as that text, no element
      is made from it, and an image URL is built only from a 64-hex checksum.

## Test plan

**Automated tests**

- `tests/test_attachments_list.py` (extend): `records` over two projects, order, a torn line, an
  empty store and an unchanged store after reading; `grouped` joining and `None`; the existing
  `for_campaign` cases unchanged.
- `tests/test_dashboard_ideas_integration.py` (extend): stores written with `attachments.record` in
  temporary folders; the detail document matched by idea, by linked spec and by successor, over two
  campaigns, with no duplicate; the other-project and `foreign` cases; no key without records and
  none in the list document; cleaned strings; a failing reader; the watermark before and after a
  record is added.
- `tests/js/ideas_reader.test.js` (extend, run by `tests/test_dashboard_page_logic.py`): both lines
  with their counts and place after the summary, one group alone, closed at first and open after a
  redraw, the entry contents, HTML as text, a bad checksum, the error line, and a document without
  `attachments` drawn as before.
- `tests/test_dashboard_assets.py`, `tests/test_dashboard_server_assets.py` and
  `tests/test_dashboard_layout.py` pass.
- `python3 tools/test_tiers.py --check` exits 0.
- `python3 tools/system_map.py` exits 0.

**Manual verification:** none.

**Regression guard:** the named files above pass, and the project's gates pass.

### Test record (2026-12-30)

- AC1: `tests/test_attachments_list.py::test_records_are_every_projects_oldest_first_with_metadata_and_read_only`,
  `::test_records_of_a_missing_store_is_empty_and_creates_nothing`,
  `::test_grouped_joins_records_of_several_campaigns`, `::test_grouped_is_none_without_an_entry`
  and the unchanged `::test_for_campaign_*` cases.
- AC2: `tests/test_dashboard_ideas_integration.py::test_detail_attachments_are_the_ideas_and_its_specs_records`.
- AC3: same file, `::test_detail_attachments_leave_out_other_projects_and_foreign_links` and
  `::test_an_unsure_spec_link_adds_nothing_by_spec_id`.
- AC4: same file, `::test_no_records_no_key_and_the_list_has_none`,
  `::test_detail_attachment_strings_are_cleaned` and
  `::test_a_store_that_cannot_be_read_leaves_the_build_finished`.
- AC5: same file, `::test_watermark_sees_a_new_and_a_grown_attachment_index`.
- AC6: `tests/js/ideas_reader.test.js`, "stored records: two closed lines …", "… a group without
  entries has no line", "… an opened line and the focus stay across a redraw …" and "… a failed read
  is one line, and no `attachments` draws as before".
- AC7: same file, "stored records: HTML is that text and makes no element" and "… only a 64-hex
  checksum makes a picture".

Run and passed: `uv run pytest -q tests/test_attachments_list.py
tests/test_dashboard_ideas_integration.py tests/test_dashboard_page_logic.py
tests/test_dashboard_assets.py tests/test_dashboard_server_assets.py` (254 passed);
`tests/test_dashboard_layout.py` on a worker box (GATEJOB-5969), now measuring the idea page with
both lines open; `python3 tools/test_tiers.py --check` and `python3 tools/system_map.py` (exit 0).
The affected tests were left to gating.

## Rollout / migration

No migration. Records already stored are shown. The dashboard needs its usual restart to take the
new build and page code.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
