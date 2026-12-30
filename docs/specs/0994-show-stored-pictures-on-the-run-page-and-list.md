---
id: SPEC-0994
title: Show stored pictures on the run page and list them as JSON
short_title: "Show stored pictures and list them"
status: proposed
owner: user
created: 2026-12-29
kind: feature
source_idea: IDEA-2453
parent: none
depends_on: [SPEC-0993]
---

## Context

[SPEC-0993](./0993-agents-attach-pictures-to-review-findings-and.md) keeps the pictures, `about`
strings and decisions that agents report, under `<data_dir>/attachments/<project>/`: files named by
checksum and an append-only `index.jsonl` with one record per finding or decision, plus link lines
for the commits made later. Nothing reads that store for a person or a program. The run page's
findings list (`paneModel` in `dashboard/static/runpanels.js`, drawn by `paneList` in `app.js`)
shows text only, the dashboard serves no stored file, and there is no command that lists records.

## Goals / Non-goals

**Goals**
- The run page shows a campaign's stored pictures, `about` strings and decisions inside the findings
  list it already has.
- The dashboard serves a stored picture by checksum, with headers that keep it from being anything
  but an image.
- `nw attachments list` gives the records as JSON, with filters.
- Agent text and files stay untrusted: text is shown as plain text only.

**Non-goals**
- A new panel, column or card on the run page.
- Bringing pictures back from runs on a worker (IDEA-2454, part of the split of SPEC-0993).
- Listing on the idea and spec pages (IDEA-2455, part of the split of SPEC-0993).
- Naming pictures in fix briefs, escalations and follow-up ideas, `--attach` options, and pictures
  of a plan or from remote gates (IDEA-2456, IDEA-2457, IDEA-2458, parts of the split of SPEC-0993).
- Reading, interpreting or filtering on `about` strings.
- Changing what is captured or stored, or removing anything from the store.

## Decision

`attachments.py` gains the only readers of the store. The campaign document gains an `attachments`
key, which the run page draws inside its findings list. A read-only route
`GET /api/attachments/<sha256>` serves one stored picture, and `nw attachments list` prints the
records as JSON.

## Design

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: The run page and a new nw command read the stored pictures
    parts:
      - {name: Dashboard, mark: changed, says: Shows pictures and decisions on the run page}
      - {name: Command line and terminal app, mark: changed, says: Lists stored records as JSON}
      - {name: Attachments, mark: changed, says: Reads its index and files for others, file: attachments.py}
    links:
      - [Dashboard, Attachments, reads pictures]
      - [Command line and terminal app, Attachments, lists records]
```

### Reading the store (`agentic/attachments.py`)

All three readers are read-only: they create no folder, file or lock. A missing store or index gives
an empty result. A torn index line is skipped (`read_index`).

- `listing(cfg, *, project, commit, idea, spec, campaign, run_id) -> list` reads every
  `<data_dir>/attachments/*/index.jsonl` and returns the records (lines with `owner`), oldest `ts`
  first. Each record is the stored one plus `commits` (the `commit` of its link lines, matched on
  `campaign` and `run_id`), `merged` (the list of `merged` SHAs of its campaign) and, on each file,
  `path` (the absolute store path).
- `for_campaign(cfg, state) -> dict | None` reads the index of the campaign's project, keeps the
  records whose `campaign` is this one and returns `None` when there is none, else:

```json
{"findings": [{"key": "…", "title": "…", "severity": "major", "about": ["U3"],
               "files": [{"sha256": "…", "caption": "Before", "role": "before"}]}],
 "decisions": [{"title": "…", "reason": "…", "about": [], "files": []}]}
```

  Finding records are joined by `key`, and decision records, which have no key, by equal `title`
  and `reason`. In a joined entry each `sha256` and each `about` string appears once; a file keeps
  the caption and role of its oldest record, and the entry takes title and severity from its newest.
- `read_picture_by_sha(cfg, sha256) -> (bytes, content_type) | None` accepts only 64 lowercase hex
  characters. It looks for `<sha256>.png` or `.jpg` in each project folder of the store and takes a
  file only if it is opened without following symlinks, is a regular file of at most
  `MAX_FILE_BYTES`, starts with the PNG or JPEG signature and hashes to `sha256`. The content type
  comes from the signature.

### Campaign document

`dashboard/campaign.build` adds `attachments` (the result of `for_campaign`, every string passed
through `_cleaned`) only when it is not `None`, so a campaign without records has the document it
has today. A failure of this section fails only this section, as the others do.

### Image route

`dashboard/server.py` handles `GET /api/attachments/<sha256>` in the same dispatcher as the other
documents, so the Host and Origin check, the identity gate and the refusal of a request body apply
to it. A picture is sent with `Content-Type` `image/png` or `image/jpeg`,
`X-Content-Type-Options: nosniff` (already set by `_send`) and
`Content-Security-Policy: default-src 'none'; sandbox`. A malformed or unknown checksum, or a file
the reader does not take, is a 404. A method other than GET is a 405. The route takes no path, name
or project from the request.

### Run page

Everything stands inside the existing findings list and the existing opened finding item. All text
is set as text content, never as HTML.

- `paneModel` (`runpanels.js`) reads `doc.attachments` when it is not an error object. A finding
  entry whose `key` equals a row's key is put on that row. Every other finding entry goes to an
  `Other pictures` group, and the decisions to a `Decisions` group. Both groups follow the finding
  groups, only when they have entries, also when there is no finding. The finding total, the round
  columns and the order of the finding rows do not change.
- `paneList` adds, directly under a row with an entry, a strip with its thumbnails and its `about`
  strings. The strip is a sibling of the row button, not inside it. `paneRow` itself is unchanged, so
  finding rows in other opened items stay as they are.
- A `Decisions` entry shows title, reason, `about` and thumbnails. An `Other pictures` entry shows
  title, severity, `about` and thumbnails. They are not buttons.
- The opened item of a finding (`findingModel` in `runitems.js`) shows the same pictures larger,
  each with its caption and role, and the `about` strings. A change in them redraws an open item.
- A thumbnail is an `img` from `/api/attachments/<sha256>` (built only for 64 hex characters), with
  the caption, or else the role, as `alt`, loaded lazily, inside a link that opens it in a new tab
  (`rel="noopener"`). The CSS bounds its size and lets the strip wrap, on a phone too.
- The strip is built by one function in `runpanels.js` that takes the DOM document, so node tests
  can draw it.

### Command

A new module `agentic/cli_attachments.py` adds the group `attachments` with the command `list`,
registered in `agentic/cli.py` as `data` is. It always prints JSON:
`{"schema": "nw.attachment.list.v1", "records": […]}` from `listing`, and exits 0 also with no
record.

Options, all combined with AND: `--project NAME` (the record's `project`), `--idea IDEA-N`,
`--spec SPEC-NNNN` (both ignoring case), `--campaign ID`, `--run RUN_ID` and `--commit SHA`. A
commit is 7 to 40 hex characters, matched as a prefix, ignoring case, against a record's `head`, its
`commits` and its `merged`. Anything else is a usage error. `about` is printed as stored.

### Map changes

- `Attachments`: does unchanged.
- `Dashboard`: does unchanged; uses Attachments: reads pictures.
- `Command line and terminal app`: does unchanged; uses Attachments: lists records.

`_map.yaml` `rows` or `quiet` may be adjusted if the map layout test needs it. `_records.yaml` does
not change, since no record is added or changed.

## Alternatives considered

- **Build the page's data from the `agent_decisions` ledger events** — the ledger holds no finding
  pictures, so the page and the command would read two sources. A decision that the store could not
  write is therefore not on the page; its `attachment refused` note still is.
- **Put thumbnails inside the row button** — a link inside a button is invalid and would open the
  row instead of the picture.
- **Serve by project and file name** — a checksum is the only input the route needs, so no path from
  a request reaches the file system.

## Acceptance criteria

- [ ] `for_campaign` returns only the campaign's records, joins findings by `key` and decisions by
      title and reason, lists each file and `about` string once per entry, and returns `None`
      without records. The campaign document has `attachments` only in the other case, with control
      characters removed, and a failure in it leaves the other sections.
- [ ] In the findings list, a row whose key has an entry shows its thumbnails and `about` directly
      under it, unmatched finding entries are in `Other pictures`, decisions are in `Decisions`,
      also without any finding, and the finding total, round columns and row order are unchanged. A
      document without `attachments` gives the list it gives today.
- [ ] The opened item of a finding with an entry shows its pictures with caption and role, and its
      `about` strings.
- [ ] A title, reason, caption or `about` string holding HTML appears as that text, and no element
      is made from it. An image URL is built only from a 64-hex checksum.
- [ ] `GET /api/attachments/<sha256>` returns the stored bytes with `Content-Type` `image/png` or
      `image/jpeg`, `X-Content-Type-Options: nosniff` and
      `Content-Security-Policy: default-src 'none'; sandbox`.
- [ ] The route answers 404 for a malformed or unknown checksum, a symlink, a file over 2 MiB, one
      that is not PNG or JPEG and one whose content does not match its checksum; 405 for a POST; and
      403 for a refused Host or identity, as other routes do.
- [ ] `nw attachments list` prints the `nw.attachment.list.v1` JSON with `commits`, `merged` and file
      `path`, exits 0 with an empty list on an empty store, and each of `--project`, `--commit`
      (matching a head, a run commit and a merge commit), `--idea`, `--spec`, `--campaign` and
      `--run` returns only matching records. A commit value that is not 7 to 40 hex characters is a
      usage error. `about` is printed as stored.
- [ ] Reading the store, from the page, the route or the command, creates and changes nothing in the
      data folder.
- [ ] The system map has the uses of *Map changes*, and `python3 tools/system_map.py` exits 0.

## Test plan

**Automated tests**

- `tests/test_attachments_list.py` (new, `pytestmark = pytest.mark.fast`): stores written with
  `attachments.record` and `attachments.link` in temporary folders; `for_campaign` joining, dedup
  and `None`; `listing` with each filter, the three kinds of commit, two projects, a torn line and
  an empty store; `nw attachments list` output, exit codes and the bad commit value; the store is
  unchanged after reading (names and contents, no new lock file).
- `tests/test_dashboard_campaign.py` (extend): the document with and without records, cleaned
  strings and a failing section.
- `tests/test_dashboard_server.py` (extend): the route's bytes and headers for PNG and JPEG, every
  404 case, 405, and refusal by Host and identity.
- `tests/js/runpanels.test.js` (extend, run by `tests/test_dashboard_page_logic.py`): matching,
  both groups with and without findings, unchanged model without `attachments`, and the strip with
  HTML in its texts and a bad checksum.
- `tests/js/runitems.test.js` (extend, run by `tests/test_dashboard_page_logic.py`): the opened
  finding with pictures, captions, roles and `about`.
- `tests/test_system_map.py` and `tests/test_dashboard_layout.py` pass with the map changes.
- `python3 tools/test_tiers.py --check` exits 0.
- `python3 tools/system_map.py` exits 0.

**Manual verification:** none.

**Regression guard:** `tests/test_attachments.py`, `tests/test_dashboard_assets.py` and
`tests/test_dashboard_server_assets.py` pass, and the project's gates pass.

## Clock Log

## Rollout / migration

No migration. Records stored since SPEC-0993 are shown and listed as they are. The dashboard needs
its usual restart to serve the new route.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; the named tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
