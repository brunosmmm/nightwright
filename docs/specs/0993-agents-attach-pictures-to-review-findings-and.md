---
id: SPEC-0993
title: Agents attach pictures to review findings and decisions; nw keeps them and shows them on the run page
short_title: "Pictures on findings and decisions"
status: proposed
owner: user
created: 2026-12-29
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
folder.

What the code does today:

- Persona answer schemas (`src/nightwright/agentic/personas.py`) do not set
  `additionalProperties`, and `runner._conforms` ignores unknown keys.
- `queue._record_run` turns a finished run's answer into ledger events. The campaign worktree still
  exists at that point.
- `followups.finding_key` is `sha1(spec_id | title | files)`. `files` is part of the follow-up and
  run page finding identity.
- A persona may run on a worker (`remote_personas.py`). A read-only persona's tree is not written
  back, and ignored files never are.
- Nothing in nw deletes a campaign folder or the data folder. `disk_clean` removes only finished
  campaigns' `tmp/` and replay logs, old sentinel logs and gate jobs, and temp folders left by dead
  processes. The other removals are temp folders, and the ntfy folder on the human's command.

## Goals / Non-goals

**Goals**
- A reviewer can attach pictures to a finding, and an implementer can report decisions with
  pictures.
- Accepted pictures outlive the worktree, are never swept, and can be found by project, idea, spec,
  campaign, run and commit.
- The campaign's run page shows them with the finding or decision.
- Agent output is treated as untrusted. A bad attachment never fails or parks a campaign.

**Non-goals**
- SVG, HTML, live JSON and reviewers that draw (the idea leaves them out).
- Expiry or removal of stored pictures.
- Reading or acting on `about` strings.
- Reviews run outside a campaign (`nw spec review`).

## Decision

One optional attachment shape (`path`, `caption`, `role`) is added to reviewer findings, and one
optional `decisions` list to the implementer's answer. nw validates and copies the files at the
moment it records the answer, into a checksum-named store under `<data_dir>/attachments/<project>/`
with an append-only index. The run page and a JSON read command read that index. Everything is
optional, and every problem with an attachment becomes an info note.

## Design

```nw-picture
part: History
pictures:
  - type: design change
    title: Pictures that agents attach are kept after the worktree is gone
    parts:
      - {name: Agent runs, mark: changed, says: Answers may name pictures and decisions}
      - {name: Queue, mark: changed, says: Saves the pictures as it records an answer}
      - {name: Remote runs, mark: changed, says: Brings back pictures made on a worker}
      - {name: Attachments, mark: new, says: "Checks, keeps and lists pictures", file: attachments.py}
      - {name: Dashboard, mark: changed, says: Shows them on the run page}
      - {name: Command line and terminal app, mark: changed, says: Lists the records as JSON}
    links:
      - [Queue, Agent runs, starts]
      - [Queue, Attachments, saves pictures]
      - [Remote runs, Attachments, checks files with]
      - [Dashboard, Attachments, reads]
      - [Command line and terminal app, Attachments, reads]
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
- Before any schema conformance check, a sanitizer drops a new key, or an item of it, whose type is
  wrong and records a note. So a malformed value never makes `verdict_ok` false. Every existing key
  is checked as before.
- The existing `files` list is not reused and `finding_key` does not change.
- Text limits: `caption` 300, `about` 20 strings of 200, `decisions` 20 per run, decision `title`
  200, `reason` 2000 characters. Excess is cut or dropped, with a note. Control characters are
  removed.

### Telling the agent

The generated invariant block of reviewer and implementer prompts (so that project-overridden
templates get it too) has one short paragraph: the keys are optional; only PNG and JPEG inside the
worktree are taken; the limits; pictures the agent makes go under `.nw-attach/`; paths are relative
to the worktree root.

Before an implementer run, nw creates `<worktree>/.nw-attach/.gitignore` containing `*`, on the
machine that runs it. The folder ignores itself, so its files are never committed and never make
the tree look dirty, and no shared git setting changes. A later local reviewer in the same campaign
can attach the implementer's pictures.

### Validation

A new module `src/nightwright/agentic/attachments.py` owns validation, the store and the reads.
A file is accepted only if all of this holds:

- The path is relative and has no `..` component.
- Every component is opened without following symlinks (`O_NOFOLLOW`, relative to the parent's
  descriptor), so no symlink is accepted anywhere in the path.
- The opened file is a regular file (`fstat`; opened `O_NONBLOCK`, so a FIFO cannot hang nw).
- Its first bytes are the PNG or JPEG signature. The name's extension is ignored.
- It is at most 2 MiB (read at most one byte past the limit).
- Limits: 3 files per finding or decision, 12 per run, 20 MiB of distinct files per campaign (bytes
  MiB = 1024²). A file the campaign already stored adds no bytes.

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
run's work, and `{campaign, merged}` when nw merges the campaign. So a lookup by the merge commit
works also when the branch commits were rebased.

### Duplicates and resumed runs

- Equal files are stored once per project, by checksum.
- Recording the same `(campaign, run_id, owner, index)` again (an adopted runner) appends nothing.
- A resumed or retried run has its own `run_id` and gets its own records, also when it repeats a
  finding. The run page joins records with the same `key` and shows each checksum once.
- Findings the collator merges keep their own records. Each run page row shows the pictures of the
  findings it stands for. Follow-up dedup is unchanged.
- A run without a parsed answer (killed, timed out) records nothing.

### Runs on a worker

The job side (`remote_personas.run_job`) runs the same validation on its own tree after the run and
adds the accepted bytes (base64) and notes to the result. The coordinator checks type, size and
checksum again, then stores them. Accepted bytes are not written back into the campaign worktree:
they are in the store, but a later run cannot attach them by path. If an answer names files and the
worker sent none and no note (an old worker), the note says so.

### Run page

The campaign document (`dashboard/campaign.py`) gains `attachments`: this campaign's records, and
no key when there are none. In the existing findings list:

- a finding's opened row shows its pictures (role, caption, a link to the full image) and its
  `about` strings;
- one more group, `Decisions`, lists each decision with title, reason, pictures and `about`;
- records whose `key` matches no row are listed in a group `Other pictures`, so none is hidden.

The list is shown when there are records, also without findings. Captions, titles, reasons and
`about` are set as plain text. No panel, column or card is added.

`GET /api/attachments/<sha256>` (64 lower-case hex, nothing else) serves a stored file behind the
same access checks as other reads. The content type is `image/png` or `image/jpeg` from the stored
content, with `X-Content-Type-Options: nosniff` and
`Content-Security-Policy: default-src 'none'; sandbox`.

### Read command and data usage

`nw attachments list --project NAME [--commit SHA] [--campaign ID] [--idea ID] [--spec ID]
[--run ID] [--json]` is read-only. `--json` prints
`{"schema": "nw.attachments.v1", "project": …, "records": […]}`, each file with its absolute `file`
path. `--commit` takes a SHA or a prefix of at least 7 characters and matches a record's `head`, its
run's commit, or the campaign's merge commit. `about` is returned as stored.

`nw data usage` gains a source `attachments` for `<data_dir>/attachments/**`, with a retention text
saying it is kept for good and never swept. It is included in the total.

### Nothing attached

A project or persona that attaches nothing has the same states, ledger events, run page and data as
before. The only differences are the optional prompt paragraph, the self-ignoring `.nw-attach/`
folder and an empty row in `nw data usage`.

### Map changes

- `Attachments`: Keeps the pictures agents attach, with an index (new; `kind: store`,
  `in: History`, owns `src/nightwright/agentic/attachments.py`).
- `Queue`: does unchanged; uses Attachments: saves pictures.
- `Remote runs`: does unchanged; uses Attachments: checks files with.
- `Dashboard`: does unchanged; uses Attachments: reads.
- `Command line and terminal app`: does unchanged; uses Attachments: reads.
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

- [ ] A reviewer answer with `attachments` and `about` on a finding, and an implementer answer with
      `decisions`, pass conformance and are recorded. Answers without the keys pass as before.
- [ ] A wrong-typed new key or item leaves `verdict_ok` true and produces an info note.
- [ ] `finding_key` is the same with and without `attachments` and `about`, and the collator input
      and fix brief contain none of the new keys.
- [ ] Decisions are written as `agent_decisions` events, never as findings, and change no campaign
      state or triage input.
- [ ] Accepted files are in `<data_dir>/attachments/<project>/` named by checksum and readable after
      the worktree and branch are removed.
- [ ] Refused are: an absolute path, `..`, a symlink as the file or a parent, a non-regular file,
      content that is not PNG or JPEG, a file over 2 MiB, and files beyond the per-owner, per-run and
      per-campaign limits. Each gives one info note per run, and the campaign neither fails nor parks.
- [ ] A store write error leaves the run's outcome unchanged and produces the note.
- [ ] An implementer's `.nw-attach/` files are not committed and do not make the worktree dirty.
- [ ] Recording a run twice adds no record; equal files are stored once; a resumed run's repeat is
      shown once on the run page.
- [ ] A run on a worker, read-only or writing, has its accepted pictures in the coordinator's store.
- [ ] The run page shows pictures and `about` in the finding's row, decisions in a `Decisions`
      group and unmatched records in `Other pictures`, all text as plain text, also after the
      worktree is gone. Without records it looks as before.
- [ ] `GET /api/attachments/<sha256>` returns the file with the fixed content type, `nosniff` and the
      restrictive policy header, and 404 for anything else.
- [ ] `nw attachments list --json` returns the records, `about` unchanged, filtered by project and by
      head, run or merge commit, and by idea, spec, campaign and run.
- [ ] `nw data usage` lists `attachments` with its size and includes it in the total, and a disk
      clean sweep removes nothing from the store.
- [ ] The system map has the entries and record changes of *Map changes*, and
      `python3 tools/system_map.py` exits 0.
- [ ] (post-merge) A real CLI accepts the extended answer schemas. Check: in the ledger of a
      campaign started after the merge and after the runner restarted on the merged code, an
      implementer run and a reviewer run each have `verdict_ok` true.

## Test plan

**Automated tests**

- `tests/test_attachments.py` (new, `pytestmark = pytest.mark.fast`): each refusal rule with real
  files and symlinks in a temporary folder; content check against a wrong extension; each limit;
  role and text rules; sanitizer and conformance for every extended schema; unchanged
  `finding_key`, collator input and fix brief; store dedup, idempotent recording, index filters and
  commit matching; write error; `nw attachments list --json`.
- `tests/test_attachments_e2e.py` (new, `pytestmark = pytest.mark.integration`): a campaign with the
  fake runner where the implementer writes a picture under `.nw-attach/` and reports a decision and
  a reviewer attaches it to a finding; the commit does not contain it; a bad attachment does not
  fail or park; after the merge and worktree removal the campaign document, the image route with its
  headers and the lookup by merge commit work; a disk clean sweep with aged files keeps the store; a
  campaign that attaches nothing writes no `agent_decisions`, no note and no store file.
- `tests/test_remote_attachments.py` (new, `pytestmark = pytest.mark.remote`): a loopback worker run,
  read-only and writing, delivers the files; a tampered checksum is refused; a result without the
  field gives the note.
- `tests/test_data_usage.py` (extend): the `attachments` source and total.
- `tests/test_dashboard_page_logic.py` (extend): the findings list model with pictures, the
  `Decisions` and `Other pictures` groups, no findings at all, and no records.
- `python3 tools/test_tiers.py --check` exits 0.
- `python3 tools/system_map.py` exits 0.

**Manual verification:** none.

**Regression guard:** `tests/test_agentic_personas.py`, `tests/test_dashboard_campaign.py`,
`tests/test_dashboard_assets.py`, `tests/test_remote_personas.py` and `tests/test_disk_clean.py`
pass, and the project's gates pass.

## Clock Log

## Rollout / migration

No migration. The store is created on the first accepted picture. Workers need the new code to send
pictures back (`nw workers update`); until then their runs give the note. Old campaigns have no
records and look as before.

## Split remainders

- Listing on idea and spec pages — show the stored pictures and decisions on the idea and spec pages (needs: this)
- References in fix briefs, escalations and follow-up ideas — name a finding's stored pictures in the fix brief, in escalations and in follow-up ideas (needs: this; Listing on idea and spec pages)
- Attach option for escalate and idea commands — `--attach` on `nw queue escalate` and `nw idea` (needs: this; References in fix briefs, escalations and follow-up ideas)
- Plan pictures and pictures from remote gates — a picture of the planned layout before a layout change, and pictures produced by remote gates (needs: this; Attach option for escalate and idea commands)

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; the named tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
