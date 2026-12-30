---
id: SPEC-0994
title: Show stored pictures on the run page and list them as JSON
short_title: "Show stored pictures and list them"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-30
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

SPEC-0993 gives a finding or decision a plain `about` list of strings. A later project decision, in
the summary of IDEA-2453, replaces it with flat key-value metadata: each key holds a list of plain
strings, for example `{"part": ["Power.C10", "Power.U4"], "net": ["VBUS"]}`.

## Goals / Non-goals

**Goals**
- A finding or decision carries flat key-value metadata, which nw stores, returns and shows without
  giving any key a meaning.
- The run page shows a campaign's stored pictures, metadata and decisions inside the findings list
  it already has.
- The dashboard serves a stored picture by checksum, with headers that keep it from being anything
  but an image.
- `nw attachments list` gives the records as JSON, with filters, also by metadata key and value.
- Records already stored with an `about` list are still read and shown.
- Agent text and files stay untrusted: text is shown as plain text only.

**Non-goals**
- A new panel, column or card on the run page.
- Bringing pictures back from runs on a worker (IDEA-2454, part of the split of SPEC-0993).
- Listing on the idea and spec pages (IDEA-2455, part of the split of SPEC-0993).
- Naming pictures in fix briefs, escalations and follow-up ideas, `--attach` options, and pictures
  of a plan or from remote gates (IDEA-2456, IDEA-2457, IDEA-2458, parts of the split of SPEC-0993).
- Giving a metadata key a meaning, nesting, or value types other than a list of strings.
- Changing anything else about what is captured or stored (files, their limits, decisions), rewriting
  stored index lines, or removing anything from the store.

## Decision

Flat key-value `metadata` replaces the `about` list of SPEC-0993 in the answer shape, the prompt
and the record. `attachments.py` gains the only readers of the store, which read an old `about` list
as the metadata key `about`. The campaign document gains an `attachments` key, which the run page
draws inside its findings list. A read-only route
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
      - {name: Attachments, mark: changed, says: Keeps key-value metadata and reads the store, file: attachments.py}
    links:
      - [Dashboard, Attachments, reads pictures]
      - [Command line and terminal app, Attachments, lists records]
```

### Metadata (`agentic/attachments.py`)

```json
{"findings": [{"severity": "major", "title": "…", "attachments": [],
   "metadata": {"part": ["Power.C10", "Power.U4"], "net": ["VBUS"]}}],
 "decisions": [{"title": "…", "reason": "…", "metadata": {"net": ["VBUS"]}}]}
```

- `FINDING_PROPERTIES` and `DECISIONS_PROPERTY` declare `metadata`, an object whose values are
  arrays of strings, in place of `about`. So every reviewer schema and the implementer's take it.
  The key is not required.
- Limits, per finding or decision: 20 keys, 128 values per key, a key of 64 characters and a value
  of 200. They replace `ABOUT_MAX` and `ABOUT_LEN`. What is over a limit is dropped, not cut.
- The sanitizer also drops a `metadata` that is not an object, a key whose value is not a list and a
  value that is not a string, so none of them makes `verdict_ok` false. Each drop for a type or a
  limit goes to the run's one info finding (`attachment refused`). The answer is kept as given.
- Control characters are removed from keys and values (`clean_text`). Keys that are then equal are
  merged. An empty key or value, a repeated value and a key left without values are dropped without
  a note. The limits apply to the merged result.
- An answer that still has an `about` list (a project's own prompt, or a worker on older code) is
  taken as values of the key `about`, under the same limits.
- `stripped` removes both `metadata` and `about`, so prompts built from stored answers see neither.
  `finding_key` does not change.
- A new index record holds `metadata` in place of `about` and has the schema
  `nw.attachment.record.v2`. The `agent_decisions` event's decisions hold `metadata` too. A finding
  with `metadata` and no file gets a record, as one with `about` does today, also from a run on a
  worker.
- The prompt paragraph (`PROMPT`) describes `metadata`, with its shape and limits, in place of
  `about`.
- Both readers turn an old record's non-empty `about` list into `metadata` `{"about": [...]}`, give
  `{}` when there is none, and return no `about` field. The index is not rewritten.

### Reading the store (`agentic/attachments.py`)

All three readers are read-only: they create no folder, file or lock. A missing store or index gives
an empty result. A torn index line is skipped (`read_index`).

- `listing(cfg, *, project, commit, idea, spec, campaign, run_id, metadata) -> list` reads every
  `<data_dir>/attachments/*/index.jsonl` and returns the records (lines with `owner`), oldest `ts`
  first. Each record is the stored one, with `metadata` as above, plus `commits` (the `commit` of its link lines, matched on
  `campaign` and `run_id`), `merged` (the list of `merged` SHAs of its campaign) and, on each file,
  `path` (the absolute store path).
- `for_campaign(cfg, state) -> dict | None` reads the index of the campaign's project, keeps the
  records whose `campaign` is this one and returns:

```json
{"findings": [{"key": "…", "title": "…", "severity": "major", "metadata": {"part": ["U3"]},
               "files": [{"sha256": "…", "caption": "Before", "role": "before"}]}],
 "decisions": [{"title": "…", "reason": "…", "metadata": {}, "files": []}]}
```

  Finding records are joined by `key`, and decision records, which have no key, by equal `title`
  and `reason`. In a joined entry each `sha256` appears once, and the values of each metadata key
  are united, each once; a file keeps the caption and role of its oldest record, and the entry takes
  title and severity from its newest. A finding entry with no file and no metadata is left out. With
  no entry at all the result is `None`.
- `read_picture_by_sha(cfg, sha256) -> (bytes, content_type) | None` accepts only 64 lowercase hex
  characters. It looks for `<sha256>.png` or `.jpg` in each project folder of the store and takes a
  file only if it is opened without following symlinks, is a regular file of at most
  `MAX_FILE_BYTES`, starts with the PNG or JPEG signature and hashes to `sha256`. The content type
  comes from the signature.

### Campaign document

`dashboard/campaign.build` adds `attachments` (the result of `for_campaign`, every string passed
through `_cleaned`; metadata keys were cleaned at capture) only when it is not `None`, so a campaign without records has the document it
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
- `paneList` adds, directly under a row with an entry, a strip with its thumbnails and its
  metadata, one line per key (`key: value, value`). The CSS bounds the height of the metadata, which
  scrolls inside the strip. The strip is a sibling of the row button, not inside it. `paneRow` itself is unchanged, so
  finding rows in other opened items stay as they are.
- A `Decisions` entry shows title, reason, metadata and thumbnails. An `Other pictures` entry shows
  title, severity, metadata and thumbnails. They are not buttons.
- The opened item of a finding (`findingModel` in `runitems.js`) shows the same pictures larger,
  each with its caption and role, and the metadata. A change in them redraws an open item.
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
`--spec SPEC-NNNN` (both ignoring case), `--campaign ID`, `--run RUN_ID`, `--commit SHA` and
`--meta KEY=VALUE`, which may be repeated: every pair must be in the record's `metadata`. It is
split at the first `=` and both sides are matched exactly, so old records match with
`--meta about=VALUE`. A
commit is 7 to 40 hex characters, matched as a prefix, ignoring case, against a record's `head`, its
`commits` and its `merged`. Any other commit value, and a `--meta` value without `=` or with an
empty side, is a usage error.

### Map changes

- `Attachments`: does unchanged.
- `Dashboard`: does unchanged; uses Attachments: reads pictures.
- `Command line and terminal app`: does unchanged; uses Attachments: lists records.

`_map.yaml` `rows` or `quiet` may be adjusted if the map layout test needs it. `_records.yaml` does
not change: no kind of record is added, and it does not name the `about` list.

## Alternatives considered

- **Build the page's data from the `agent_decisions` ledger events** — the ledger holds no finding
  pictures, so the page and the command would read two sources. A decision that the store could not
  write is therefore not on the page; its `attachment refused` note still is.
- **Put thumbnails inside the row button** — a link inside a button is invalid and would open the
  row instead of the picture.
- **Serve by project and file name** — a checksum is the only input the route needs, so no path from
  a request reaches the file system.

## Acceptance criteria

- [x] A reviewer answer and an implementer answer with `metadata` pass conformance, and the record
      and the `agent_decisions` event hold it. At least 64 values under one key are all kept. Keys,
      values and lengths over the limits, and wrong types (nesting included), are dropped, leave
      `verdict_ok` true and give the run's one info finding. An `about` list in an answer is kept
      under the key `about`.
- [x] The prompt paragraph describes `metadata` and its limits, `finding_key` is the same with and
      without it, and later prompts contain neither `metadata` nor `about`.
- [x] A record stored with an `about` list is returned by the command and shown on the page as
      metadata under the key `about`, and the index file is not rewritten.
- [x] `for_campaign` returns only the campaign's records, joins findings by `key` and decisions by
      title and reason, lists each file and each value of a metadata key once per entry, and returns
      `None` without an entry. The campaign document has `attachments` only in the other case, with control
      characters removed, and a failure in it leaves the other sections.
- [x] In the findings list, a row whose key has an entry shows its thumbnails and metadata directly
      under it, unmatched finding entries are in `Other pictures`, decisions are in `Decisions`,
      also without any finding, and the finding total, round columns and row order are unchanged. A
      document without `attachments` gives the list it gives today.
- [x] The opened item of a finding with an entry shows its pictures with caption and role, and its
      metadata.
- [x] A title, reason, caption, metadata key or value holding HTML appears as that text, and no element
      is made from it. An image URL is built only from a 64-hex checksum.
- [x] `GET /api/attachments/<sha256>` returns the stored bytes with `Content-Type` `image/png` or
      `image/jpeg`, `X-Content-Type-Options: nosniff` and
      `Content-Security-Policy: default-src 'none'; sandbox`.
- [x] The route answers 404 for a malformed or unknown checksum, a symlink, a file over 2 MiB, one
      that is not PNG or JPEG and one whose content does not match its checksum; 405 for a POST; and
      403 for a refused Host or identity, as other routes do.
- [x] `nw attachments list` prints the `nw.attachment.list.v1` JSON with `commits`, `merged` and file
      `path`, exits 0 with an empty list on an empty store, and each of `--project`, `--commit`
      (matching a head, a run commit and a merge commit), `--idea`, `--spec`, `--campaign` and
      `--run` returns only matching records. `--meta KEY=VALUE` returns only records holding that
      value under that key, and repeated, only those holding every pair. A commit value that is not
      7 to 40 hex characters, and a `--meta` value without `=` or with an empty side, are usage
      errors.
- [x] Reading the store, from the page, the route or the command, creates and changes nothing in the
      data folder.
- [x] The system map has the uses of *Map changes*, and `python3 tools/system_map.py` exits 0.
- [x] (post-merge) A real CLI accepts the answer schemas with `metadata`. Check: in the ledger of a
      campaign started after the merge and after the runner restarted on the merged code, an
      implementer run and a reviewer run each have `verdict_ok` true.

## Test plan

**Automated tests**

- `tests/test_attachments.py` (extend, changing its `about` cases): conformance of every extended
  schema with `metadata`; 64 and 128 values under one key kept; each limit and wrong type, with the
  note; cleaned and merged keys; an `about` list in an answer; the record, the `agent_decisions`
  event, `stripped`, `finding_key` and the prompt paragraph.
- `tests/test_attachments_e2e.py` (extend): the fake implementer and reviewer report `metadata`, and
  it reaches the index.
- `tests/test_attachments_list.py` (new, `pytestmark = pytest.mark.fast`): stores written with
  `attachments.record` and `attachments.link` in temporary folders; `for_campaign` joining, dedup
  and `None`; an index line with an `about` list read by both readers and left as it
  is; `listing` with each filter, `--meta` pairs, the three kinds of commit, two projects, a torn line and
  an empty store; `nw attachments list` output, exit codes and the bad commit value; the store is
  unchanged after reading (names and contents, no new lock file).
- `tests/test_dashboard_campaign.py` (extend): the document with and without records, cleaned
  strings and a failing section.
- `tests/test_dashboard_server.py` (extend): the route's bytes and headers for PNG and JPEG, every
  404 case, 405, and refusal by Host and identity.
- `tests/js/runpanels.test.js` (extend, run by `tests/test_dashboard_page_logic.py`): matching,
  both groups with and without findings, unchanged model without `attachments`, and the strip with
  metadata lines, HTML in its captions, keys and values, and a bad checksum.
- `tests/js/page_logic.test.js` (extend, run by `tests/test_dashboard_page_logic.py`): the findings
  list as `paneList` draws it: the strip is the next sibling of its row's button, `Other pictures`
  and `Decisions` follow the finding groups, with and without findings, and their entries are not
  buttons, HTML in a decision's title and reason and in an entry's title appears as text with no
  element made from it, and a document without `attachments` draws the list as before.
- `tests/js/runitems.test.js` (extend, run by `tests/test_dashboard_run_items.py`): the opened
  finding with pictures, captions, roles and metadata.
- `tests/test_system_map.py` and `tests/test_dashboard_layout.py` pass with the map changes.
- `python3 tools/test_tiers.py --check` exits 0.
- `python3 tools/system_map.py` exits 0.

**Manual verification:** none.

**Regression guard:** `tests/test_agentic_personas.py`, `tests/test_remote_personas.py`,
`tests/test_dashboard_assets.py` and `tests/test_dashboard_server_assets.py` pass, and the project's gates pass.

### Test record (2026-12-30)

Criteria, in the order listed:

- AC1: `tests/test_attachments.py::test_reviewer_schemas_take_the_keys_and_a_wrong_type_never_fails`
- AC1: `tests/test_attachments.py::test_many_values_under_one_key_are_all_kept`
- AC1: `tests/test_attachments.py::test_over_a_limit_or_of_a_wrong_type_is_dropped_with_one_note`
- AC1: `tests/test_attachments.py::test_an_implementers_metadata_reaches_the_record_and_the_event`
- AC1: `tests/test_attachments.py::test_a_dropped_value_gives_the_runs_one_info_finding`
- AC1: `tests/test_attachments.py::test_an_about_list_in_an_answer_is_the_key_about`
- AC1: `tests/test_attachments_e2e.py::test_pictures_are_kept_after_merge_and_sweep`
- AC2: `tests/test_attachments.py::test_prompt_paragraph`
- AC2: `tests/test_attachments.py::test_record_fields_dedup_idempotence_and_links`
- AC2: `tests/test_attachments.py::test_stripped_and_the_finding_key_ignore_metadata`
- AC3: `tests/test_attachments_list.py::test_an_old_about_list_is_the_key_about_and_the_index_is_not_rewritten`
- AC3: `tests/test_dashboard_campaign.py::test_the_document_has_attachments_only_with_records`
- AC4: `tests/test_attachments_list.py::test_for_campaign_joins_and_lists_each_file_and_value_once`
- AC4: `tests/test_attachments_list.py::test_the_entry_takes_title_and_severity_from_its_newest_record`
- AC4: `tests/test_attachments_list.py::test_for_campaign_returns_only_its_campaigns_records`
- AC4: `tests/test_attachments_list.py::test_for_campaign_is_none_without_an_entry`
- AC4: `tests/test_dashboard_campaign.py::test_the_document_has_attachments_only_with_records`
- AC4: `tests/test_dashboard_campaign.py::test_an_attachments_failure_fails_alone`
- AC5: `tests/js/page_logic.test.js::SPEC-0994: the strip stands under its row, the other pictures and decisions after the findings`
- AC5: `tests/js/page_logic.test.js::SPEC-0994: the groups are drawn without any finding`
- AC5: `tests/js/page_logic.test.js::SPEC-0994: a document without attachments draws the list as before`
- AC5: `tests/js/runpanels.test.js::SPEC-0994: an entry goes on the row with its key; the rest and the decisions are apart`
- AC5: `tests/js/runpanels.test.js::SPEC-0994: both groups stand without any finding; without attachments the model is as before`
- AC5: ``tests/js/runpanels.test.js::SPEC-0994: without a readable flow section every finding entry is in `other```
- AC6: `tests/js/page_logic.test.js::SPEC-0994: the opened finding shows its pictures with caption and role, and its metadata`
- AC6: `tests/js/runitems.test.js::SPEC-0994: the opened finding shows its pictures, captions, roles and metadata`
- AC6: `tests/js/runitems.test.js::SPEC-0994: a finding with metadata alone is headed Metadata; without an entry there is no block`
- AC7: `tests/js/runpanels.test.js::SPEC-0994: the strip draws thumbnails, a line per key, and HTML as text`
- AC7: `tests/js/runpanels.test.js::SPEC-0994: an image URL is built only from 64 lowercase hex characters`
- AC7: `tests/js/page_logic.test.js::SPEC-0994: the strip stands under its row, the other pictures and decisions after the findings`
- AC8: `tests/test_dashboard_server.py::test_a_stored_picture_is_served_as_an_image_and_nothing_else`
- AC9: `tests/test_dashboard_server.py::test_a_picture_the_reader_does_not_take_is_404`
- AC9: `tests/test_dashboard_server.py::test_the_picture_route_refuses_other_methods_hosts_and_identities`
- AC10: `tests/test_attachments_list.py::test_the_list_has_commits_merged_and_paths`
- AC10: `tests/test_attachments_list.py::test_commits_and_merged_stay_within_their_campaign`
- AC10: `tests/test_attachments_list.py::test_records_are_oldest_first_across_projects`
- AC10: `tests/test_attachments_list.py::test_each_filter`
- AC10: `tests/test_attachments_list.py::test_a_record_without_the_filtered_value_does_not_match`
- AC10: `tests/test_attachments_list.py::test_a_bad_commit_or_meta_is_a_usage_error`
- AC10: `tests/test_attachments_list.py::test_an_empty_store_lists_nothing_and_creates_nothing`
- AC11: `tests/test_attachments_list.py::test_reading_changes_nothing`
- AC11: `tests/test_dashboard_server.py::test_the_picture_route_refuses_other_methods_hosts_and_identities`
- AC12: `tests/test_system_map.py` and `python3 tools/system_map.py` (OK)
- AC13 (post-merge): not run.

Run and passing: the test files of the Test plan, plus `tests/test_cli_startup.py`,
`tests/test_completion.py`, `tests/test_rich_output_guard.py` and the `tree_guard` tests;
`tests/test_dashboard_layout.py` on a worker (GATEJOB-5928); `python3 tools/test_tiers.py --check`
and `python3 tools/system_map.py` exit 0. The affected tests are left to gating. The first gate
stopped on the raw-output guard: the command's JSON write is now in its allowlist.

### As shipped

- `paneModel` returns the unmatched finding entries and the decisions as its own fields, `other`
  and `decisions`; `groups` holds finding rows only. Without a readable flow section every
  finding entry is in `other`.
- The strip sets `href`, `src`, `target`, `rel`, `alt` and `loading` as DOM properties (the asset
  guard forbids `setAttribute` of `href` and `src`).
- The route's reader opens a file with `O_NOFOLLOW` and `O_NONBLOCK`.
- Reading changes nothing under `<data_dir>/attachments/`. A request the server refuses still
  writes its audit line under `<data_dir>/agentic/dashboard/`, as on every route.
- New link lines in the index carry `nw.attachment.record.v2` too; old lines are left as they are.
- The options `--run`, `--commit` and `--meta` complete from the stored records, and `--project`,
  `--idea`, `--spec` and `--campaign` use the shared completers (the completion guard requires
  one). The test is `tests/test_attachments_list.py::test_the_options_complete_from_the_store`.
- The design picture above matches what was built.

## Clock Log

## Rollout / migration

No migration. Records stored since SPEC-0993 are shown and listed, their `about` list read as the
metadata key `about`. The dashboard needs its usual restart to serve the new route, and the runner
to take `metadata`.

## Split remainders

None.

## Post-merge checks

- AC13 — passed 2026-12-30 — IDEA-2453-20261229-c134 — in the ledger of a campaign started after the merge and after the runner restarted on the merged code, an implementer run and a reviewer run each have `verdict_ok` true. — evidence: The merge closed IDEA-2453-20261229-c134 at 2026-12-30T01:02:54 (merged_sha 47371c08). The earlier AC13 check at 01:04 found no later campaign. Campaigns have opened since then. Their ledgers record `nw_sha`, the code the runner ran at open. BOARDWRIGHT-0109 (opened 04:47) and BOARDWRIGHT-0110 (05:32) have `nw_sha` f42ebe91, which is the commit from 03:59 on IDEA-2458. BOARDWRIGHT-0113 (06:47) and BOARDWRIGHT-0114 (06:57) have `nw_sha` 331ceb29, the code the runner runs now. In BOARDWRIGHT-0110, `run.end` of persona implementer (line 9) has `verdict_ok` true. The reviewer runs conformance_reviewer (line 23), test_reviewer (line 25), adversarial_reviewer (line 30) and review_marshal (line 17) also have `verdict_ok` true. The same holds in BOARDWRIGHT-0109 and BOARDWRIGHT-0111. In BOARDWRIGHT-0113, which ran on 331ceb29, the implementer `run.end` (line 9) has `verdict_ok` true. Its verdict has `decisions[].metadata` (for example `{"view": ["Voltage loss"]}`) and an `attachments` list, so

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
