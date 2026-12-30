---
id: SPEC-1003
title: Plan pictures and pictures from remote gates
short_title: "Plan pictures and gate pictures"
status: accepted
owner: user
created: 2026-12-30
updated: 2026-12-30
source_idea: IDEA-2458
parent: none
kind: feature
depends_on: [SPEC-0993, SPEC-1002]
---

## Context

nw keeps pictures that agents attach to findings and decisions
([SPEC-0993](./0993-agents-attach-pictures-to-review-findings-and.md)), and pictures that a person
or agent attaches to a question or an idea
([SPEC-1002](./1002-attach-option-for-escalate-and-idea-commands.md)). Two sources are still
missing: a picture of the planned layout before a layout change, and pictures that gates make,
for example a render or a screenshot made on a worker.

What the code does today:

- A gate run returns only its logs and JSON sidecars. `gates.run_gate` sets `NW_GATE_REPORT` and
  has no place for pictures. On a worker, `worker.gate_files` sends only `<stem>[.rN].log|json`, and
  `remote_gates._take_gate` refuses any other name under `files`.
- `IMPLEMENTER_SCHEMA` and the reviewer schemas take pictures. `SPEC_WRITER_SCHEMA` does not, so the
  agent that plans a change cannot show the plan. `runner._setup_attach_folder` sets `.nw-attach/` up
  only for a schema with `decisions`.
- `attachments.grouped` treats every record that is not a `finding` or `attached` as a decision.

## Goals / Non-goals

**Goals**
- A gate can hand nw pictures, on a worker or locally, and a campaign's gate pictures are kept in
  the permanent store and shown with its other pictures.
- A spec writer and an implementer are asked for a picture of the planned layout before they change
  a layout, and a spec writer's picture is kept like any other.
- A picture never changes a gate's result, a run's outcome or a campaign's state.

**Non-goals**
- Approval of a planned layout: nothing waits for it, and no gate, review or park reads it.
- Checking that a planned layout picture was made. nw asks and keeps; it cannot tell from a diff
  whether a layout changed.
- Comparing pictures, or showing them to agents in later prompts.
- Making any project's gates produce pictures, nightwright's own layout test included.
- Permanent storage of pictures from `nw gate run` jobs or main-branch checks. They stay in the
  job's folder and go when it goes; the store is indexed by campaign.
- Captions or roles chosen by a gate: the caption is the file name, the role `evidence`.
- Other formats than PNG and JPEG, and any expiry.

## Decision

Every gate gets an empty folder in `NW_GATE_PICTURES`. What it writes there comes back from a worker
with the gate's result, and for a campaign nw stores it under a new owner kind, `gate`. The spec
writer's answer takes the same `decisions` list as the implementer's, and the prompt asks both for a
picture of the planned layout, role `proposed`, before a layout changes.

Local gates get the folder too: it is the same function, and a gate that falls back from a worker to
this machine must not lose its pictures.

## Design

```nw-picture
part: Tests
pictures:
  - type: design change
    title: Campaign gate pictures are kept; two agents are asked for layout plans
    parts:
      - {name: Queue}
      - {name: Agent runs, mark: changed, says: A spec writer can name a planned layout picture}
      - {name: Tests, mark: changed, says: "Gives gates a folder, brings pictures back"}
      - {name: Test server}
      - {name: Attachments, mark: changed, says: Keeps pictures made by gates too, file: attachments.py}
    links:
      - [Queue, Agent runs, starts]
      - [Queue, Tests, runs]
      - [Queue, Attachments, saves pictures]
      - [Tests, Test server, sends jobs]
      - [Tests, Attachments, saves gate pictures]
```

### The gate folder (`agentic/gates.py`)

- `run_gate` uses `<log folder>/pictures/<log stem>/` (for example `gates/pictures/003-ui/`, the
  `failed_first` prelude `003-ui.ff/`, a retry `003-ui.r1/`). It removes what is there, creates it and sets `NW_GATE_PICTURES` to its absolute
  path, replacing an inherited value. An empty folder is removed when the gate ends.
- If the folder cannot be made, the variable is unset and the gate runs as today.
- The contract is documented in `docs/product/loop/profiles-and-gates.md`: write PNG or JPEG files
  directly into the folder; make none when the variable is unset (an older worker).

### Which files are taken (`agentic/attachments.py`)

One function reads a gate's folders: the `failed_first` prelude (`<stem>.ff`), the first attempt
(`<stem>`), then each retry (`<stem>.r<n>`), names sorted within each. So a prelude whose
reproduced failure is the gate's result keeps its pictures. A file is
taken if it is directly in the folder, passes `read_picture` (no symlink, regular file, PNG or JPEG
by content, at most 2 MiB) and is among the first 12 distinct files of that gate in that run. Every
other entry is a refusal with its name and reason. Local recording and the worker both use it.

### From a worker (`agentic/worker.py`, `agentic/remote_gates.py`)

- The `gate` frame gains two optional keys beside `files`: `pictures`, a list of
  `{"folder": "<stem>[.ff|.rN]", "name": "…", "data": "<base64>"}` with the accepted files, and
  `picture_notes`, the refusals. An older coordinator ignores both. An older worker sends neither and
  sets no variable. Today only a local gate is given the previous result that starts a prelude.
- `_take_gate`, when it writes the frame's files, checks each entry again: `folder` is exactly this
  gate's stem, its `.ff` prelude or a retry of it, `name` is a plain file name of at most 200 characters, and the bytes
  are PNG or JPEG of at most 2 MiB, at most 12 per gate. It writes them under `gates/pictures/`.
  Refusals go to `gates/pictures/<stem>.refused`. A bad or wrong-typed picture entry is skipped with
  a refusal line and is never a `RemoteFailure`.
- Where a failed remote run's `<seq>-*` files are removed, its `pictures/<seq>-*` entries are removed
  too, so a local re-run does not keep the worker's pictures.

### Keeping a campaign's pictures (`gates.run_all`)

After a run that was neither interrupted nor yielded, and only for a campaign (never a `GATEJOB-`
state), `run_all` calls `attachments.record_gate` for each gate result. It covers loop and close
gates.

- Files go to the existing store. One index record per gate and run: `owner: "gate"`,
  `source: "<campaign>/gate-<seq:03>-<name>"`, `title` `gate <name>, run <seq>`,
  `run_id: "gate-<seq:03>"`, `persona` null, `head` the run's head, `index` 0, empty `metadata`, and
  files with `role: "evidence"` and the cleaned file name as `caption` and `name`. `project`,
  `campaign`, `idea` and `spec` are filled as for an agent's record; the idea rule of
  `queue._attachment_idea` moves to `attachments.py` and both use it.
- A file already recorded for that `source` is left out, so an adopted job records nothing twice.
- Gate records have their own limit of 20 MiB of distinct files per campaign. They do not count
  against the agents' limit, and agents' files do not count against theirs.
- Once recorded, the gate's `pictures/` folders (`.ff` and retries included) and `.refused` file are
  removed. If storing fails, they are kept.
- Refusals and errors of one gate make one `finding` of severity `info`, persona `gates`, titled
  `attachment refused` (a store error names the kept folder). Nothing here raises: the `GateRun` is
  the same as without pictures.

`grouped` puts `gate` records into the `attached` list, one entry per `source`, never under
decisions or findings. So the run page's `Other pictures` group and the idea page's
`Attached pictures` fold line show them with no page change. `nw attachments list` returns them.

### `nw gate run`

A gate job's pictures arrive in the job's `gates/pictures/` by the same code. The text output prints
one line `pictures: <folder>` for each gate folder that holds some.

### Plan pictures (`agentic/personas.py`, `agentic/attachments.py`)

- `SPEC_WRITER_SCHEMA` gains the optional property `decisions` (`DECISIONS_PROPERTY`). With that,
  the existing code appends the pictures paragraph, sets up `.nw-attach/` before the run, brings the
  files back from a worker and records them (`queue._record_run`), also when the write is rejected.
- The paragraph says an implementer **or spec writer** may list `decisions`. For a schema with
  `decisions` it adds: before a layout changes (something on a page, screen, drawing or board moves,
  is resized, removed or rearranged, or an area is added), list a decision with a picture of the
  planned layout (`role` `proposed`) and, if you can make it, one of the layout as it is (`before`);
  an implementer makes them before editing the layout. Use the tools at hand, leave it out if you
  cannot draw it, and do not wait for approval.
- `SPEC_WRITER_INVARIANT`'s "Edit only the spec file" gains "(new pictures under `.nw-attach/`
  aside)". The folder ignores itself, so the writer's changed-files check does not see it.

The pictures appear as decisions on the campaign's run page.

### Map changes

- `Tests`: does unchanged; uses Attachments: saves gate pictures.
- `Attachments`, `Agent runs`: does unchanged.
- `_records.yaml`: `Test result` gains the field `pictures kept in the data folder`.

## Alternatives considered

- **Name the pictures in the gate's report JSON** — every gate would have to write the report and
  paths; a folder needs one line in any script.
- **Send pictures inside `files`** — an older coordinator refuses unknown names and drops the run.
- **A separate planning run that draws layouts** — another paid run for every campaign; the spec
  writer already plans.
- **Store gate pictures as `attached`** — they would share no limit and could not be told apart from
  what a person attached.

## Acceptance criteria

- [ ] A gate finds an empty, existing folder in `NW_GATE_PICTURES`, also on a `failed_first`
      prelude, on a retry and on a worker; an inherited value or a leftover file of an earlier run is never used; a gate that writes
      nothing leaves no folder, and its result is as before.
- [ ] Pictures a gate writes on a worker arrive on the coordinator and, for a loop or close gate of a
      campaign, are stored by checksum with a `gate` record holding the fields of *Keeping a
      campaign's pictures*; a local gate run gives the same record. This holds for the pictures of
      every attempt, including those of a prelude whose failure is the gate's result.
- [ ] A symlink, a non-regular file, a subfolder, content that is not PNG or JPEG, a file over 2 MiB,
      files beyond 12 per gate and beyond 20 MiB per campaign are refused with one info note; a store
      error gives a note and keeps the folder. The gate result and campaign state are unchanged in
      every case.
- [ ] A frame with a picture entry naming another folder or a path, or of a wrong type, writes no
      file outside the gate's picture folders and is not a remote failure; a frame without the new
      keys is applied as before.
- [ ] Recording the same gate run twice adds no record; gate files and agent files do not count
      against each other's campaign limit; a local re-run after a remote failure keeps none of the
      worker's pictures.
- [ ] `grouped` lists gate records under `attached`, never under decisions or findings, and
      `nw attachments list` returns them.
- [ ] `nw gate run` brings its gates' pictures into the job folder, prints the folder, and adds
      nothing to the permanent store.
- [ ] A spec writer answer with `decisions` passes conformance and is recorded as `agent_decisions`
      with its pictures; before the run `.nw-attach/.gitignore` exists, and the pictures do not fail
      the changed-files check or enter the commit. An answer without the key behaves as before.
- [ ] The prompts of the spec writer and implementer carry the planned-layout sentence, reviewer
      prompts do not, and the spec writer invariant allows new files under `.nw-attach/`.
- [ ] `docs/product/loop/profiles-and-gates.md` describes `NW_GATE_PICTURES`, and the system map has
      the changes of *Map changes* with `python3 tools/system_map.py` exiting 0.

## Test plan

**Automated tests**

- `tests/test_gate_pictures.py` (new, `pytestmark = pytest.mark.fast`): real gate commands through
  `run_gate` and `run_all` (folder, inherited value, leftover, retry, empty folder); each refusal and
  limit; record fields, idempotence, separate limits, store error, `GATEJOB-` state stores nothing;
  `grouped` and `nw attachments list`; a `failed_first` prelude that reproduces the failure, whose
  picture is stored and whose `.ff` folder is removed; `_take_gate` with a `.ff` folder entry; `gate_files` / `_take_gate` with bad, wrong-typed and missing
  picture keys; the spec writer schema, conformance, prompt sentence per persona, invariant and
  folder setup.
- `tests/test_remote_gate_pictures.py` (new, `pytestmark = pytest.mark.remote`): over the loopback
  worker, a campaign gate's picture is stored; a local re-run after a remote failure keeps none of
  the worker's; `nw gate run` puts the picture in the job folder and prints it.
- `tests/test_attachments_e2e.py` (extend): with the fake runner, a spec writer writes a picture
  under `.nw-attach/` and reports a decision; it is stored and not committed.
- `tests/test_attachments.py`: update the folder setup test for the spec writer.
- `python3 tools/test_tiers.py --check` exits 0.
- `python3 tools/system_map.py` exits 0.

**Manual verification:** none.

**Regression guard:** `tests/test_attachments_list.py`, `tests/test_attach_option.py`,
`tests/test_remote_attachments.py`, `tests/test_agentic_gates.py`,
`tests/test_agentic_personas.py` and `tests/test_system_map.py` pass, and the project's gates pass.

## Rollout / migration

No migration. Workers give gates the folder once they run the new code (`nw workers update`); until
then their gates see no variable. The dashboard reads `gate` records correctly once restarted on the
new code.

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
