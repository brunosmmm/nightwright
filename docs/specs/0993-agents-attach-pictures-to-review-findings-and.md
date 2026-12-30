---
id: SPEC-0993
title: Agents attach pictures to review findings and decisions; nw captures and keeps them
short_title: "Keep pictures on findings and decisions"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
kind: feature
source_idea: IDEA-2442
parent: none
---

## Context

A reviewer's answer is findings with text and a `files` list. An implementer's answer is a status
and a summary. Neither can carry a picture, and a picture left in a worktree is lost when the
worktree is removed. For schematic and board changes (boardwright), the human wants to see the
agent's reasoning for a decision, with pictures, and to keep it as a paper trail and historical
data. The human decided ESC-0190, option 1: build the first step and keep the pictures in nw's data
folder. This spec captures and keeps them. Showing them and bringing them back from workers are
separate specs (see *Split remainders*).

What the code does today:

- Persona answer schemas (`src/nightwright/agentic/personas.py`) do not set
  `additionalProperties`, and `runner._conforms` ignores unknown keys.
- `queue._record_run` turns a finished run's answer into ledger events. The campaign worktree still
  exists at that point.
- `followups.finding_key` is `sha1(spec_id | title | files)`. `files` is part of the follow-up and
  run page finding identity.
- A persona may run on a worker (`remote_personas.py`). `RunResult.worker` names it. Ignored files
  in the worker's tree are not written back.
- Nothing in nw deletes a campaign folder or the data folder. `disk_clean` removes only finished
  campaigns' `tmp/` and replay logs, old sentinel logs and gate jobs, and temp folders left by dead
  processes. The other removals are temp folders, and the ntfy folder on the human's command.

## Goals / Non-goals

**Goals**
- A reviewer can attach pictures to a finding, and an implementer can report decisions with
  pictures.
- Accepted pictures outlive the worktree, are never swept, and are indexed by project, idea, spec,
  campaign, run and commit.
- Agent output is treated as untrusted. A bad attachment never fails or parks a campaign.

**Non-goals**
- Showing the pictures: the run page, the image route and the read command (see *Split
  remainders*).
- Bringing pictures back from a run on a worker (see *Split remainders*).
- SVG, HTML, live JSON and reviewers that draw (the idea leaves them out).
- Expiry or removal of stored pictures.
- Reading or acting on `about` strings.
- Reviews run outside a campaign (`nw spec review`).

## Decision

One optional attachment shape (`path`, `caption`, `role`) is added to reviewer findings, and one
optional `decisions` list to the implementer's answer. When nw records the answer of a run on its
own machine, it validates and copies the files into a checksum-named store under
`<data_dir>/attachments/<project>/` with an append-only index. Everything is optional, and every
problem with an attachment becomes an info note.

## Design

```nw-picture
part: History
pictures:
  - type: design change
    title: Pictures from local agent runs are kept after the worktree is gone
    parts:
      - {name: Agent runs, mark: changed, says: Answers may name pictures and decisions}
      - {name: Queue, mark: changed, says: Saves pictures of runs that are not on a worker}
      - {name: Attachments, mark: new, says: "Checks and keeps pictures, with an index", file: attachments.py}
    links:
      - [Queue, Agent runs, starts]
      - [Queue, Attachments, saves pictures]
      - [Agent runs, Attachments, cleans answers with]
```

### Answer shape

```json
{"findings": [{"severity": "major", "title": "…", "suggested_fix": "…",
   "attachments": [{"path": ".nw-attach/r1.png", "caption": "Before", "role": "before"}],
   "about": ["U3", "net VBUS"]}],
 "decisions": [{"title": "…", "reason": "…", "attachments": [], "about": []}]}
```

- `role` is `evidence`, `before` or `proposed`. A missing role is `evidence`. An unknown one is
  stored as `evidence` with a note. `caption` is optional.
- `attachments` and `about` are added to the finding items of every reviewer schema: conformance,
  test, adversarial, spec reviewer and declared reviewers (SPEC-0394). `decisions` is added to
  `IMPLEMENTER_SCHEMA`. None of the new keys is required, and the schemas declare no `enum` for
  `role`, so a CLI never rejects an answer over them.
- The sanitizer is in `attachments.py` and the runner calls it before the conformance check, on a
  copy of the answer. It drops a new key, or an item of it, whose type is wrong. So a malformed
  value never makes `verdict_ok` false. Every existing key is checked as before. The answer itself
  is kept as given. `_record_run` sanitizes it again and records the notes.
- The existing `files` list is not reused and `finding_key` does not change.
- Text limits: `caption` 300, `about` 20 strings of 200, `decisions` 20 per run, decision `title`
  200, `reason` 2000 characters. Excess is cut or dropped, with a note. Control characters are
  removed.

### Telling the agent

The generated invariant block of reviewer and implementer prompts (so that project-overridden
templates get it too) has one short paragraph: the keys are optional; only PNG and JPEG inside the
worktree are taken; the limits; new pictures go under `.nw-attach/`, and only when
`.nw-attach/.gitignore` is there (otherwise make none); paths are relative to the worktree root.

Before an implementer run, the runner calls a setup function in `attachments.py`, on the machine
that runs it, so that `<worktree>/.nw-attach/.gitignore` containing `*` exists. The folder ignores
itself, so its files are never committed and never make the tree look dirty, and no shared git
setting changes. A later reviewer on the same machine can attach the implementer's pictures.

An earlier agent run may have left a symlink there, so nw creates the folder and file without
following symlinks (`O_NOFOLLOW`, relative to the worktree's descriptor, the file with `O_EXCL`). A
real folder with a regular `.gitignore` that reads `*` is left as it is. If `.nw-attach` is not a
real directory, or `.gitignore` exists as anything else, nw writes nothing and records an info note.

### Validation

A new module `src/nightwright/agentic/attachments.py` owns validation and the store. A file is
accepted only if all of this holds:

- The path is relative and has no `..` component.
- Every component is opened without following symlinks (`O_NOFOLLOW`, relative to the parent's
  descriptor), so no symlink is accepted anywhere in the path.
- The opened file is a regular file (`fstat`; opened `O_NONBLOCK`, so a FIFO cannot hang nw).
- Its first bytes are the PNG or JPEG signature. The name's extension is ignored.
- It is at most 2 MiB (read at most one byte past the limit).
- Limits: 3 files per finding or decision, 12 per run, 20 MiB of distinct files per campaign (bytes,
  MiB = 1024²), counted against the index. A file the campaign already stored adds no bytes.

There is no expiry.

### Recording

`queue._record_run` calls the module for every campaign persona run whose answer is an object,
before the worktree can go (it gains the `cfg` it needs from its callers). For each finding with
attachments or `about`, and for every decision, nw stores the files and appends one record.

- **Decisions** are written as their own ledger event, `agent_decisions`
  (`persona`, `run_id`, `decisions` with `title`, `reason`, `about` and the stored files' `sha256`,
  `caption`, `role`), registered like any ledger event type. It is not a `finding`, so triage, fix
  loops, follow-ups and parking never see it.
- **Refused files** of one run are listed in one `finding` event of severity `info`, titled
  `attachment refused`, with each cleaned path and the reason.
- **Never fails:** every error in this path, a full disk included, is caught and becomes that note.
  The run's outcome, cost and state are what they would have been without attachments.
- The fix brief, the collator input and other prompts built from stored answers do not include
  `attachments`, `about` or `decisions`.

**Runs on a worker.** When `RunResult.worker` is set, nw never reads the named paths from its own
worktree, where an older file of the same name may exist. It stores no file, and if the answer names
any, the run's info note says that the pictures were not brought back from the worker. Findings'
`about`, and decisions with their text, are recorded as for a local run.

### Store and index

```
<data_dir>/attachments/<project>/<sha256>.png|.jpg
<data_dir>/attachments/<project>/index.jsonl
```

The store is outside `<data_dir>/agentic/`, so no campaign folder or sweep contains it. No code
removes from it. `<project>` is the campaign's project name reduced to `[A-Za-z0-9._-]` (never `.`
or `..`; `_none` without a project). Files are written to a temporary name and renamed. Index
appends take a lock.

A record (`nw.attachment.record.v1`) holds `ts`, `project` (the real name), `campaign`, `idea`,
`spec`, `run_id`, `persona`, `head` (the worktree's HEAD when recorded), `owner` (`finding` or
`decision`), `index`, `key` (`finding_key` of a finding), `title`, `severity` or `reason`, `about`,
and `files` (`sha256`, `type`, `bytes`, `caption`, `role`, `name`).

Commits made later are appended as link lines: `{campaign, run_id, commit}` when nw commits that
run's work, and `{campaign, merged}` when nw merges the campaign. So the merge commit is known also
when the branch commits were rebased. The queue appends both with the SHA that the commit or merge
step returned.

- Equal files are stored once per project, by checksum.
- Recording the same `(campaign, run_id, owner, index)` again (an adopted runner) appends nothing.
- A resumed or retried run has its own `run_id` and gets its own records, also when it repeats a
  finding. Findings the collator merges keep their own records.
- A run without a parsed answer (killed, timed out) records nothing.

### Data usage

`nw data usage` gains a source `attachments` for `<data_dir>/attachments/**`, with a retention text
saying it is kept for good and never swept. It is included in the total.

### Nothing attached

A project or persona that attaches nothing has the same states, ledger events and data as before.
The only differences are the optional prompt paragraph, the self-ignoring `.nw-attach/` folder and
an empty row in `nw data usage`.

### Map changes

- `Attachments`: Checks and keeps the pictures agents attach, with an index (new; `kind: store`,
  `in: History`, owns `src/nightwright/agentic/attachments.py`).
- `Queue`: does unchanged; uses Attachments: saves pictures.
- `Agent runs`: does unchanged; uses Attachments: cleans answers with.
- `_records.yaml` is at its limit of 24 records, so no box is added. The `Agent run` field `verdict`
  becomes `verdict, and pictures kept in the data folder`, and `Step` gains the field
  `a decision and its reason`.

## Alternatives considered

- **Reuse the finding's `files` list** — it is part of the follow-up key.
- **Keep pictures in the campaign folder** — the human asked for a permanent store in the data
  folder, indexed across campaigns.
- **Report decisions as findings** — they would feed triage and fix loops.
- **Commit pictures to the repository** — it grows the project's history with agent output.

## Acceptance criteria

- [x] A reviewer answer with `attachments` and `about` on a finding, and an implementer answer with
      `decisions`, pass conformance and are recorded; a wrong-typed new key or item leaves
      `verdict_ok` true and produces an info note. Answers without the keys pass as before and write
      no `agent_decisions` event, no note and no store file.
- [x] `finding_key` is the same with and without the new keys, the collator input and fix brief
      contain none of them, and decisions are written as `agent_decisions` events, never as findings,
      changing no campaign state or triage input.
- [x] Accepted files are in `<data_dir>/attachments/<project>/` named by checksum and readable after
      the worktree and branch are removed. Equal files are stored once and recording a run twice adds
      no record. `nw data usage` lists `attachments` in the total, and a disk clean sweep removes
      nothing from the store.
- [x] Each index record holds the fields of *Store and index*, and link lines give the run's commit
      and the campaign's merge commit.
- [x] Refused are: an absolute path, `..`, a symlink as the file or a parent, a non-regular file,
      content that is not PNG or JPEG, a file over 2 MiB, and files beyond the per-owner, per-run and
      per-campaign limits. A run's refusals give one info note, a store write error gives one too,
      and neither changes the run's outcome, fails or parks the campaign.
- [x] Implementer and reviewer prompts, also from project-overridden templates, say that the keys are
      optional, which files are taken, the limits, that new pictures go under `.nw-attach/` (only
      when its `.gitignore` is there) and that paths are relative to the worktree root; before an
      implementer run, `.nw-attach/.gitignore` exists, and the folder's files are not committed and
      do not make the worktree dirty.
- [x] With `.nw-attach` or its `.gitignore` replaced by a symlink, nw writes nothing through it and
      records an info note.
- [x] For a run on a worker, nw reads none of the named paths locally and stores no file, records a
      note that the pictures were not brought back, and still records decisions and `about`.
- [x] The system map has the entries and record changes of *Map changes*, and
      `python3 tools/system_map.py` exits 0.
- [x] (post-merge) A real CLI accepts the extended answer schemas. Check: in the ledger of a
      campaign started after the merge and after the runner restarted on the merged code, an
      implementer run and a reviewer run each have `verdict_ok` true.

## Test plan

**Automated tests**

- `tests/test_attachments.py` (new, `pytestmark = pytest.mark.fast`): each refusal rule with real
  files and symlinks in a temporary folder; content check against a wrong extension; each limit;
  role and text rules; sanitizer and conformance for every extended schema; the prompt paragraph in
  default and overridden templates; the `.nw-attach/` setup, with a symlinked folder, a symlinked
  `.gitignore` and an existing correct one; unchanged `finding_key`, collator input and fix brief;
  store dedup, idempotent recording, record fields and link lines; write error; a result with
  `worker` set and a local file of the same name stores nothing and gives the note.
- `tests/test_attachments_e2e.py` (new, `pytestmark = pytest.mark.integration`): a campaign with the
  fake runner where the implementer writes a picture under `.nw-attach/` and reports a decision and
  a reviewer attaches it to a finding; the commit does not contain it; a bad attachment does not
  fail or park; after the merge and worktree removal the stored file and the merge link line are
  there; a disk clean sweep with aged files keeps the store; a campaign that attaches nothing writes
  no `agent_decisions`, no note and no store file.
- `tests/test_data_usage.py` (extend): the `attachments` source and total.
- `python3 tools/test_tiers.py --check` exits 0.
- `python3 tools/system_map.py` exits 0.

**Manual verification:** none.

**Regression guard:** `tests/test_agentic_personas.py`, `tests/test_remote_personas.py` and
`tests/test_disk_clean.py` pass, and the project's gates pass.

### Test record (2026-12-29)

Ran `uv run pytest -q` on `tests/test_attachments.py`, `tests/test_attachments_e2e.py`,
`tests/test_data_usage.py`, `tests/test_agentic_personas.py`, `tests/test_remote_personas.py` and
`tests/test_disk_clean.py`: all pass. `python3 tools/test_tiers.py --check`,
`python3 tools/system_map.py` and `python3 tools/spec_lint.py` exit 0. The affected tests and the
full tiers were left to gating.

`A` = `tests/test_attachments.py`, `E` = `tests/test_attachments_e2e.py`.

- AC1: `A::test_reviewer_schemas_take_the_keys_and_a_wrong_type_never_fails`,
  `A::test_implementer_wrong_typed_decisions`, `A::test_nothing_attached_writes_nothing`,
  `E::test_nothing_attached_leaves_no_trace`,
  `E::test_a_campaign_spec_reviewers_picture_is_kept_and_left_out_of_the_review`,
  `E::test_a_recovered_run_of_an_unregistered_persona_keeps_its_picture`
- AC2: `A::test_later_prompts_do_not_carry_the_keys`, `A::test_a_clean_run_writes_decisions_and_no_finding`,
  `A::test_spec_review_document_drops_the_keys`,
  `E::test_a_fix_loop_carries_no_keys_and_a_symlinked_folder_is_noted`
- AC3: `E::test_pictures_are_kept_after_merge_and_sweep`,
  `A::test_record_fields_dedup_idempotence_and_links`,
  `tests/test_data_usage.py::test_attachments_source_and_total`
- AC4: `A::test_record_fields_dedup_idempotence_and_links`,
  `A::test_the_record_is_indexed_by_the_specs_source_idea`, `A::test_the_specs_source_idea_values`,
  `E::test_pictures_are_kept_after_merge_and_sweep`
- AC5: `A::test_each_refusal`, `A::test_content_decides_the_type_and_the_size_limit_is_inclusive`,
  `A::test_per_owner_and_per_run_limits`, `A::test_campaign_limit_counts_distinct_bytes`,
  `A::test_record_run_events`, `A::test_a_store_write_error_is_one_note`,
  `A::test_any_other_error_is_a_note_and_links_never_raise`, `A::test_missing_worktree`
- Index: `A::test_a_torn_index_line_loses_only_itself`, `A::test_recording_waits_for_the_project_lock`
- AC6: `A::test_prompt_paragraph`, `A::test_prompt_paragraph_with_an_overridden_template`,
  `A::test_the_claude_runner_sets_the_folder_up_before_the_agent_starts`,
  `A::test_setup_folder_ignores_itself`, `A::test_setup_is_for_implementer_runs_only`,
  `E::test_pictures_are_kept_after_merge_and_sweep`
- AC7: `A::test_setup_folder_writes_nothing_through_what_an_agent_left`,
  `A::test_setup_note_reaches_the_record`,
  `E::test_a_fix_loop_carries_no_keys_and_a_symlinked_folder_is_noted`
- AC8: `A::test_worker_run_reads_no_local_file`,
  `A::test_record_run_reads_the_setup_note_and_the_worker`
- AC9: `python3 tools/system_map.py`,
  `tests/test_system_map.py::test_own_map_loads_and_holds_the_named_parts`,
  `tests/test_system_map.py::test_the_repositorys_own_list_of_records`,
  `tests/test_dashboard_layout.py::test_the_repositorys_map_is_drawn_without_crossed_boxes_or_covered_labels`

After the first gate run: `tests/test_identity.py` and `tests/test_attachments.py` pass, the map
layout test passes at all five widths (on a worker), and
`tests/test_federation_mail.py::test_fsync_500_retries_into_dup` passed 15 solo runs.

After the second gate run: `tests/test_system_map.py` and `tests/test_usage_limits.py` pass, the
map layout test passes at all five widths (on a worker) and `python3 tools/system_map.py` exits 0.

After the review: `tests/test_attachments_e2e.py` passes. Its two new tests fail when the queue
stops recording attachments at the spec review step or on the recovered-run path.

### As shipped (2026-12-29)

Built to the Design, with these details:

- The prompt paragraph is appended right after the generated invariant block, in the prompt and in
  the appended system prompt, for every persona whose answer schema takes the keys, in campaigns.
- The folder setup runs when the run's folder is a git worktree (it has `.git`). A refusal is left
  in the run folder (`attach-setup.txt`) and recorded with the run. For a run on a worker that file
  stays on the worker, so only the "not brought back" note appears.
- The new keys are removed where reviewer verdicts and spec review documents are stored for later
  prompts. The ledger's `run.end` still holds the whole answer.
- Cut text, unknown roles and dropped keys share the run's one `attachment refused` note.
- A record of a campaign without a queued idea takes the idea from its spec's `source_idea`.
- Link lines also carry `ts` and `schema`, and are written only when the index holds records of
  that run or campaign.
- `nw data usage` shows the source's path as `../attachments/**` and counts pictures.
- Besides the links of *Map changes*, the map has Prompt builder using Attachments (it takes the
  answer keys and the prompt paragraph from there), and the `Agent runs` view places Attachments
  in the third column of its last row, beside Stories.

## Clock Log

## Rollout / migration

No migration. The store is created on the first accepted picture. Pictures from runs on a worker are
not kept until the worker part is built. A worker without the new code creates no `.nw-attach/`, so
its agents are told to make no pictures there.

## Split remainders

- IDEA-2453 — Show stored pictures on the run page and list them as JSON — The campaign document gains
  `attachments`. Inside the existing findings list (no new panel, column or card): pictures and
  `about` in finding rows, a `Decisions` group, an `Other pictures` group for unmatched records, all
  text as plain text, repeats joined by `key` and shown once. `GET /api/attachments/<sha256>` serves
  by checksum only, behind the usual access checks, with a fixed image content type, `nosniff` and
  `Content-Security-Policy: default-src 'none'; sandbox`. `nw attachments list` returns JSON records,
  `about` unread, filtered by project, commit (head, run or merge commit), idea, spec, campaign and
  run. Map: Dashboard and Command line and terminal app use Attachments. (needs: this)
- IDEA-2454 — Bring back pictures from runs on a worker — The worker validates and returns accepted bytes and
  notes. The coordinator checks type, size and checksum again, applies the per-finding, per-run and
  per-campaign limits against its index, and stores the files when it records the answer. It uses
  only the bytes the worker sent, never reads the named paths from its own worktree, and keeps the
  bytes in the run folder until recorded, so an adopted run does not lose them. A note says when an
  old worker sent none. Map: Remote runs uses Attachments. Tests in
  `tests/test_remote_attachments.py`. (needs: this)
- IDEA-2455 — Listing on idea and spec pages — show the stored pictures and decisions on the idea and spec pages (needs: this; Show stored pictures on the run page and list them as JSON)
- IDEA-2456 — References in fix briefs, escalations and follow-up ideas — name a finding's stored pictures in the fix brief, in escalations and in follow-up ideas (needs: this; Listing on idea and spec pages)
- IDEA-2457 — Attach option for escalate and idea commands — `--attach` on `nw queue escalate` and `nw idea` (needs: this; References in fix briefs, escalations and follow-up ideas)
- IDEA-2458 — Plan pictures and pictures from remote gates — a picture of the planned layout before a layout change, and pictures produced by remote gates (needs: this; Attach option for escalate and idea commands)

## Post-merge checks

- AC10 — passed 2026-12-30 — IDEA-2442-20261229-bba9 — in the ledger of a campaign started after the merge and after the runner restarted on the merged code, an implementer run and a reviewer run each have `verdict_ok` true. — evidence: Campaign IDEA-2466-20261230-e8a0 opened at 2026-12-30T00:12:47-05:00, about 45 minutes after the merge commit d92c9c79 (2026-12-29T23:27:41-05:00). Its `open` event records nw_sha d92c9c79eebfa393a6be8e08f33504af44ba6ee1, which is the merged commit, so the runner was already on the merged code. In its ledger.jsonl, run.end seq 23 (implementer, run 003-implementer) has verdict_ok true. These reviewer run.end events also have verdict_ok true: seq 34 review_marshal, 41 conformance_reviewer, 43 test_reviewer, 46 adversarial_reviewer, 49 findings_collator and 53 review_triager. Later campaigns confirm it. BOARDWRIGHT-0108 opened on nw_sha d9cf4a9e, which contains d92c9c79. Its implementer and reviewer runs (seq 39, 46, 48, 51, 55, 59) all have verdict_ok true. BOARDWRIGHT-0109 opened on nw_sha f42ebe91, which is the runner's current code_sha, and its implementer run (seq 22) has verdict_ok true.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
