---
id: SPEC-1002
title: Attach pictures to a question or an idea with --attach
short_title: "Attach pictures to questions and ideas"
status: done
owner: user
created: 2026-12-30
updated: 2026-12-30
kind: feature
source_idea: IDEA-2457
parent: none
depends_on: [SPEC-0993, SPEC-1001]
---

## Context

nw keeps pictures that agents attach to review findings and decisions
([SPEC-0993](./0993-agents-attach-pictures-to-review-findings-and.md)) and names them where a
finding is passed on ([SPEC-1001](./1001-references-in-fix-briefs-escalations-and-follow.md)). Only
an agent's **answer** can put a picture in the store. Someone who files a question with
`nw queue escalate`, or records an idea with `nw idea`, has no way to hand over a picture, so the
screenshot or drawing that would explain it stays in a temporary folder and is lost.

What the code does today:

- `nw queue escalate` (`agentic/cli_queue.py`, `escalations.plan_escalate` and `apply_escalate`)
  takes text only. An open record that already asks the same question is joined (`_join`).
- `nw idea` captures with `idea_capture_cmd` and adds to the Log with `idea_log_cmd` (`cli.py`).
  `IdeaGroup.resolve_command` holds the list of options that take a value.
- `agentic/attachments.py` owns the store. `read_picture` takes only a path inside a worktree. An
  index line with an `owner` is a record; `grouped` treats every record that is not a `finding` as a
  decision.

## Goals / Non-goals

**Goals**
- `--attach FILE` on `nw queue escalate`, `nw idea` (capture) and `nw idea log` keeps the picture
  in the permanent store, tied to the question or the idea.
- The person who answers a question sees its pictures on the dashboard's question and in
  `nw escalations show`.
- An idea's pictures are listed by `nw idea show` and shown on the idea page.

**Non-goals**
- Plan pictures and pictures from remote gates (IDEA-2458, part of the split of SPEC-0993).
- A caption or role chosen by the caller: the caption is the file name, the role `evidence`.
- Attaching to an existing question or idea by another command than the three above.
- Removing an attached picture, or any expiry.
- Handing attached pictures to agents: briefs and prompts are unchanged.
- Other formats than PNG and JPEG.

## Decision

The three commands take a repeatable `--attach FILE`. nw checks every file before it writes
anything, and a refused file fails the command (unlike an agent's answer, the caller is there to fix
it). Accepted files go into the existing store with a record of a new owner kind, `attached`, so
`nw attachments list`, the run page and the idea page find them. A question also holds its own
pictures and names them in its facts.

## Design

```nw-picture
part: History
pictures:
  - type: stored data
    title: A person or agent can attach pictures to a question or an idea
    records:
      - {name: Idea, where: ideas file, fields: [attached pictures], mark: changed}
      - {name: Question, where: escalations folder, fields: [options, attached pictures], mark: changed}
      - {name: Stored picture, where: data folder, fields: [image file, what it belongs to], mark: changed}
    links:
      - [Stored picture, Idea, attached to]
      - [Stored picture, Question, attached to]
```

### Reading and storing (`agentic/attachments.py`)

- `read_named(path) -> (bytes, mime, ext, name)`: `path` is the caller's own, absolute or relative
  to the current folder. The file is opened with `O_NOFOLLOW | O_NONBLOCK` (the file itself may not
  be a symlink; parent folders may), must be a regular file, at most `MAX_FILE_BYTES`, and PNG or
  JPEG by its first bytes. Otherwise `Refused`, which names the path and the reason.
- `read_all(paths) -> list`: `read_named` of each, one entry per checksum, at most `MAX_PER_OWNER`
  (3) paths per command.
- `store_attached(cfg, *, project, files, source, title, campaign=None, idea=None, spec=None)`:
  writes the files (`_write_file`) and, under `store.attachments_lock`, appends one record with
  `owner: "attached"`, `source` (`ESC-NNNN` or `IDEA-N`), the given fields, `run_id`, `persona` and
  `head` null, `index` 0, `title` cut to 200 characters, empty `metadata`, and `files` of the usual
  shape (`role: "evidence"`, `caption` and `name` the cleaned file name). A file already recorded
  for that `source` is left out; with none left, nothing is appended.
- The 20 MiB per campaign limit of agent runs does not count `attached` records, and has no part in
  `--attach`.
- `grouped` adds `"attached": [{source, title, metadata, files}]`, one entry per `source`, only when
  there is one. An `attached` record is never a decision or a finding. Output without such records
  is as today. `finding_pictures` is unchanged.

### `nw queue escalate --attach`

It works with a campaign, without one, and with `--defer`.

- `plan_escalate(..., attach=())` calls `read_all`, so a dry run already refuses a bad file. The
  plan and `--json` hold `attachments: [{source_path, sha256, role, caption}]` and no bytes. One
  fact per picture is added after the other facts:
  `picture "<name>": <stored path>`.
- `apply_escalate` reads the files again and fails if a checksum differs from the plan. It writes
  the files to the store before the record and park, so a store error leaves no record. The record
  gets `attachments: [{sha256, role, caption}]`. After the record is written, `store_attached` adds
  the index record with the record's project, campaign, idea, spec and question. An error there does
  not undo the question; it is reported on stderr.
- When the question joins an open record (both join paths), the pictures that record does not hold
  yet are added to its `attachments` and facts and to the index. Nothing is announced again. Such a
  record may then hold more than 3.
- The mail to `human` gets one line, `pictures: <n> (nw escalations show ESC-NNNN)`, when the record
  has pictures.
- Without `--attach`, the plan, record, facts and mail are as today.

### `nw idea --attach` and `nw idea log --attach`

- `--attach` joins the value options of `IdeaGroup.resolve_command`, so
  `nw idea --attach shot.png Some text` captures.
- `read_all` runs before anything is written: a refused file means nothing is captured or logged.
- After the capture or log write, `store_attached` runs with the idea's id as `source` and `idea`,
  its headline as `title`, and its project and linked spec. If it fails, the command exits non-zero
  and says that the idea was captured (or the note written) but the pictures were not stored.
- The command prints each stored picture's name and path. The idea's org text is not changed by
  `--attach`, so attaching moves no state.
- `nw idea show` lists the `attached` pictures whose `idea` is this one (same `idea_key`), from idea
  commands and from questions about it: name and stored path, and `pictures` in `--json`. The key and
  the lines are absent without pictures. A store that cannot be read leaves them out and does not
  fail the command.

### Dashboard

- **Question** (`dashboard/inbox.py`, `static/app.js`): an entry carries `pictures` from the
  record's `attachments`. The question draws them as thumbnails under its facts, with the existing
  `strip` function of `static/runpanels.js`, inside the question's own box.
- **Idea page** (`static/ideas_reader.js`): one more closed fold line, `Attached pictures, <n>`,
  with the two existing ones; each entry shows its title, its `source` and its pictures.
  `ideas_build._attachments` also gives an idea every `attached` record whose `source` is that idea,
  whatever project the record names (an idea's project may be set or changed after the capture).
- **Run page** (`static/runpanels.js`): `attached` entries of the campaign stand in the existing
  `Other pictures` group.

No box, panel, column or card is added or moved.

### Map changes

- `Attachments`: Checks and keeps attached pictures, with an index
- `Command line and terminal app`: does unchanged; uses Attachments: lists and stores.
- `Questions`: does unchanged; uses Attachments: reads and stores.
- `_records.yaml`: `Question` gains the field `attached pictures`; `Idea` gains the field
  `pictures kept in the data folder`.

## Alternatives considered

- **Skip a bad file and go on** — the caller would believe the picture is there.
- **Store it as a decision** — the pages would call a person's screenshot an agent's decision.
- **Write picture paths into the idea's Log** — a log note moves an `IDEA` to `INCUBATE`, so
  capturing with a picture would change the state.
- **Text references only, no thumbnails on the question** — the dashboard is where questions are
  answered, and a path cannot be opened from there.

## Acceptance criteria

- [x] `nw queue escalate --attach FILE --yes`, with a campaign, without one and with `--defer`,
      stores the file by checksum under the project's store, puts `attachments` and one
      `picture "<name>": <path>` fact per picture on the record, adds the mail line, and appends an
      `attached` index record with the question's id, project, campaign, idea and spec. The dry run
      writes nothing.
- [x] A missing file, a symlink, a non-regular file, content that is not PNG or JPEG, a file over
      2 MiB and a fourth file each make all three commands exit non-zero with the path and reason,
      with no question, park, idea, log note or index line written.
- [x] An `--attach` question that joins an open record adds only the pictures it does not hold, to
      the record and the index, and sends nothing again.
- [x] `nw idea --attach` (before or after the text) and `nw idea log --attach` store the pictures
      with an `attached` record of that idea and leave the idea's text and state as without
      `--attach`. `nw idea show` and its `--json` list them, and are unchanged for an idea without.
- [x] Without `--attach`, a question's plan, record and mail and an idea capture are as before.
- [x] `nw attachments list` returns `attached` records; `grouped` puts them under `attached` and
      never under decisions or findings; they do not count against an agent run's campaign limit.
- [x] The dashboard's question entry carries the pictures and the page draws them; the idea page has
      the `Attached pictures` fold line, also for an idea whose project was set after the capture;
      the run page lists a campaign question's pictures under `Other pictures`.
- [x] The system map has the changes of *Map changes*, and `python3 tools/system_map.py` exits 0.

## Test plan

**Automated tests**

- `tests/test_attach_option.py` (new, `pytestmark = pytest.mark.fast`), with real PNG and JPEG files,
  symlinks and a FIFO, through the CLI commands:
  - escalate: dry run, apply for a parked campaign, a deferral and a question without a campaign,
    record, facts, mail line, index record, join of an open record, a file changed between plan and
    apply, a store write error leaving no record, `--json`;
  - idea: capture with `--attach` before and after the text, `log --attach`, state and text
    unchanged, `show` and `show --json` with and without pictures, a store error after capture;
  - refusals for all three commands with nothing written;
  - `grouped`, `nw attachments list`, the campaign limit;
  - the data side of the pages: the inbox entry's `pictures`, and the ideas build's `attached` for an
    idea with a changed project.
- The dashboard scripts: extend the existing test modules that run `app.js`, `ideas_reader.js` and
  `runpanels.js` for the thumbnails, the fold line and the `Other pictures` entry, adding
  `tests/test_attach_option.py` cases only for what they cannot reach.
- `python3 tools/test_tiers.py --check` exits 0.
- `python3 tools/system_map.py` exits 0.

**Manual verification:** none.

**Regression guard:** `tests/test_attachments.py`, `tests/test_attachments_list.py`,
`tests/test_attachments_e2e.py`, `tests/test_picture_refs.py`,
`tests/test_agentic_escalations.py`, `tests/test_agentic_escalations_cli.py`,
`tests/test_dashboard_answers.py`, `tests/test_dashboard_answer_page.py`,
`tests/test_dashboard_ideas_integration.py`, `tests/test_system_map.py` and
`tests/test_dashboard_layout.py` pass, and the project's gates pass.

### Test record (2026-12-30)

Run and passing: `tests/test_attach_option.py` (new) and the regression-guard files
`tests/test_attachments.py`, `test_attachments_list.py`, `test_attachments_e2e.py`,
`test_picture_refs.py`, `test_agentic_escalations.py`, `test_agentic_escalations_cli.py`,
`test_dashboard_answers.py`, `test_dashboard_answer_page.py`,
`test_dashboard_ideas_integration.py`, `test_system_map.py`, plus `test_dashboard_page_logic.py`
(which runs the page's node tests); `tests/test_dashboard_layout.py` on a worker (GATEJOB-5986).
`python3 tools/test_tiers.py --check`, `python3 tools/system_map.py` and
`python3 tools/spec_lint.py` exit 0. The affected tests were left to gating.

Tests per criterion:

- AC1: `tests/test_attach_option.py::test_a_question_keeps_its_pictures`, `tests/test_attach_option.py::test_the_dry_run_names_the_pictures_and_writes_nothing`
- AC2: `tests/test_attach_option.py::test_a_refused_file_writes_nothing`,
  `tests/test_attach_option.py::test_a_read_error_is_refused_and_a_long_question_is_cut_as_the_title`
- AC3: `tests/test_attach_option.py::test_a_joined_question_gets_only_the_pictures_it_does_not_hold`
- AC4: `tests/test_attach_option.py::test_capture_and_log_leave_the_idea_as_without_attach`,
  `tests/test_attach_option.py::test_capture_and_log_print_and_record_project_and_spec`,
  `tests/test_attach_option.py::test_show_lists_the_pictures_of_commands_and_questions`
- AC5: `tests/test_attach_option.py::test_without_attach_a_question_is_as_before`,
  `tests/test_attach_option.py::test_capture_and_log_leave_the_idea_as_without_attach`
- AC6: `tests/test_attach_option.py::test_attached_records_are_listed_and_grouped_apart`,
  `tests/test_attach_option.py::test_attached_bytes_do_not_count_against_a_campaigns_runs`
- AC7: `tests/test_attach_option.py::test_the_inbox_entry_carries_the_pictures`,
  `tests/test_attach_option.py::test_the_idea_page_has_the_pictures_after_the_project_changed`; `tests/js/page_logic.test.js`
  "SPEC-1002: a question draws its pictures…" and "…stand under Other pictures";
  `tests/js/ideas_reader.test.js` and `tests/js/runpanels.test.js` "SPEC-1002: …"
- AC8: `tests/test_system_map.py::test_the_repositorys_own_list_of_records`,
  `tests/test_system_map.py::test_own_map_loads_and_holds_the_named_parts`

Failure cases: `tests/test_attach_option.py::test_a_file_changed_since_the_plan_is_refused`,
`tests/test_attach_option.py::test_a_store_error_leaves_no_record_and_no_park`,
`tests/test_attach_option.py::test_an_index_error_keeps_the_question_and_is_reported`,
`tests/test_attach_option.py::test_a_store_error_after_the_write_says_what_was_written`,
`tests/test_attach_option.py::test_a_failed_summary_still_stores_the_pictures`,
`tests/test_attach_option.py::test_show_leaves_out_a_store_that_cannot_be_read`,
`tests/test_attach_option.py::test_a_printed_picture_line_keeps_brackets_and_is_not_wrapped`,
`tests/test_attach_option.py::test_concurrent_stores_of_one_file_add_one_record`.

After the first gate run, the two new raw output calls go through `warn` and the console;
`tests/test_rich_output_guard.py` and `tests/test_attach_option.py` pass.

### As shipped

As designed, with these additions:

- Adding `--attach` to the value options of `IdeaGroup.resolve_command` was not enough: the
  group's own parser refuses an option it does not know before that runs. `IdeaGroup.parse_args`
  therefore moves a leading `--attach` behind `capture`, or behind the subcommand that follows it.
- A capture whose `--summary` or `--note` write fails still stores the pictures, then reports
  that failure; when storing fails too, both are named.
- `nw idea show` adds the pictures in the show command only, not in `idea_show_payload`, which
  other readers use for every idea.
- `tests/test_system_map.py` expects the new map texts and record fields.

## Clock Log

## Rollout / migration

No migration. Questions and ideas filed before the merge have no pictures.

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
