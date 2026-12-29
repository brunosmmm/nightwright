---
id: SPEC-0876
title: "Small faults a GPT review found in the close and in queue events"
short_title: "Close and queue event fixes"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2195
parent: SPEC-0865
kind: feature
tags: [queue, observability]
---

## Context

A GPT review found five small faults. IDEA-2195 records that each was checked on main on 2026-12-28.

1. `close._restore_writes` (`src/nightwright/agentic/close.py`, SPEC-0866) hands a file name to
   `git checkout` and `git rm` as a pathspec. A name with wildcard characters also matches other
   files, and their edits are lost.
2. The same clean-up treats every changed file under the gates' `writes:` paths as output of the
   interrupted run, and overwrites or deletes it.
3. `nw queue events --tail 0` prints every event (13,719 lines on that day): `0` is read as "no
   limit".
4. `nw queue events` without `--follow` accepts `--campaign` with `--for`, which the help of
   `--campaign` forbids.
5. `events.summary_line` puts event text on the output as it is, so one mail event can be several
   lines in a watch, where every line reads as an event.

**Can an edit the interrupted run did not write be there (fault 2)?** Yes. The campaign worktree is
a folder on disk, and a person or a session can edit it while the runner restarts. A file changed
by the interrupted runner (a gate that ran here, or a half-applied result of the server's job) looks
the same as one changed by someone else, and no record tells them apart.

## Goals / Non-goals

**Goals**
- The close clean-up touches exactly the files it names.
- No content the clean-up overwrites or deletes is lost.
- `nw queue events` does what its options say: `--tail 0` prints no event, and `--campaign` with
  `--for` is refused.
- One event is one line of text output.

**Non-goals**
- Finding out who wrote a changed file.
- Changing which files the clean-up restores, when it runs, or when a close job is adopted.
- The `--tail` option of other commands (`nw queue decisions`, `nw campaign log`).
- Line breaks in JSON output, and wrapping of long lines at the terminal width.

## Decision

The clean-up runs git with `--literal-pathspecs`. It still restores every changed file under
`writes:`, but first copies what it is about to overwrite or delete into the campaign's data folder
and writes a note that names the files and the folder. `--tail 0` prints no event and a negative
`--tail` is refused. `--campaign` with `--for` is a usage error in every mode. The one-line forms
write a line break as a visible escape.

## Design

```nw-picture
part: Merging
picture: none
```

### Close clean-up (`agentic/close.py`)

`_restore_writes(worktree, gate_defs, keep)` takes the folder to keep copies in and returns what it
did: the folder used and the restored paths, or nothing when no changed path matches.

- Every git call that takes a path as a pathspec (`checkout HEAD --`, `rm --cached`) runs with
  `--literal-pathspecs`, as `main_dirty._git_literal` and `remote_personas` already do.
- The status listing and the matching against `writes:` stay as they are.
- `keep` is `store.campaign_dir(cfg, cid) / "restored-writes"`. Each call that has something to
  restore makes a new subfolder there, named from the job id plus a unique suffix, so a second
  clean-up (a deferred adoption runs it again) never overwrites an earlier copy.
- Before a path is restored or removed:
  - the file as it is in the worktree is copied to `<folder>/worktree/<path>` (bytes; a symlink is
    copied as a symlink);
  - when the staged content differs from both `HEAD` and the worktree file, it is also written to
    `<folder>/staged/<path>` (`git checkout-index --prefix=`, which takes file names and is safe
    for binary files);
  - a path deleted in the worktree has no file to copy; the note still names it.
- A copy that cannot be written raises before that path is changed. The close step then fails as it
  does today for a failed git call, and the close job is cancelled.
- `_prepare_close` appends the note with `store.append_event` right after the clean-up (author
  `queue`), not through the close's `events` list, so it survives a discarded worktree phase. The
  note names the job id, the folder and the paths.

The copies stay outside the worktree, so they are never committed, and the tree that the adoption
compares is the same as today.

### `nw queue events` (`agentic/cli_conduct.py`)

- `--tail` becomes `click.IntRange(min=0)`; its help says that `0` prints none. In history mode
  `--tail 0` reads no events: JSON output is `{"schema": "nw.events.v1", "events": []}`, and
  `--text` prints no event line. `--follow` without `--for` keeps refusing `--tail`.
- One check before the `--ack` branch raises `click.UsageError` when both `--campaign` and `--for`
  are given. It replaces the narrower check in the `--follow --for` branch, so nothing is
  committed or printed.

### One line per event

A helper `one_line(text)` in `nightwright/worknames.py` replaces every character that
`str.splitlines` breaks on (`\n`, `\r`, `\x0b`, `\x0c`, `\x1c` to `\x1e`, `\x85`, `\u2028`,
`\u2029`) with its backslash escape and leaves all other text unchanged.

- `events.summary_line` passes every line it returns through it, whatever the event type. This
  covers `--follow` (quiet mode included) and the dashboard text that calls it.
- `render.queue_event` (the `--text` history lines, "same words as `events.summary_line`") escapes
  the data values and names it appends.
- `mailbox.summary_line` keeps turning `\n` into a space, then passes the line through the helper
  for the other break characters.

## Alternatives considered

- **Leave the other person's edit in the worktree** - the tree then differs from the tested one, so
  the job is dropped, and the next close's snapshot commits the file into the branch.
- **Restore only files whose content matches the job's output** - the job's result is not fetched
  when the clean-up runs, and a half-run local gate leaves no record to compare with.
- **`git stash` for the copies** - the stash list is shared by every worktree and session.
- **Replace line breaks with a space in event lines** - the idea asks for escaping, and an escape
  shows the reader that the text had several lines.

## Acceptance criteria

- [x] With tracked files `a[b].txt` and `ab.txt` both edited and `writes: ["a[b].txt"]`, the
      clean-up restores `a[b].txt` and keeps the edit in `ab.txt`.
- [x] With new staged files `n[x].gen` and `nx.gen` and `writes: ["n[x].gen"]`, the clean-up removes
      `n[x].gen` and leaves `nx.gen` in the worktree and the index.
- [x] Every file the clean-up overwrites or deletes has its earlier content under the campaign's
      `restored-writes` folder, including a staged version that differs from the worktree file, and
      a second clean-up keeps the first copies.
- [x] When an adoption restores a file, the campaign's ledger has a note that names the folder and
      the file.
- [x] When a copy cannot be written, the file is left as it was.
- [x] `nw queue events --tail 0` prints no event, with and without `--text`; `--tail -1` is a usage
      error; `--tail 2` prints the last two events.
- [x] `nw queue events` with `--campaign` and `--for` is a usage error with and without `--follow`
      and with `--ack`, and the reader's cursor does not move.
- [x] `events.summary_line`, `render.queue_event` and `mailbox.summary_line` return one line
      (`splitlines()` has length 1) for text that holds `\n`, `\r\n` or `\u2028`.

## Test plan

- **Automated tests**, added to modules that already have their speed-tier marker:
  - `tests/test_remote_close_adopt.py`: the two bracket-name cases; copies of a modified, a new and
    a staged-then-edited file; two clean-ups in a row; a copy that fails leaves the file; the
    ledger note after an adoption with a changed `writes:` file.
    `test_restore_writes_keeps_other_paths` is updated for the new argument.
  - `tests/test_agentic_events.py`: `--tail` `0`, `-1` and `2`; the `--campaign` with `--for`
    refusals and the unmoved cursor; `summary_line` and `render.queue_event` on a mail event and on
    a `code_changed` or digest line with line breaks.
  - `tests/test_agentic_mailbox.py`: `mailbox.summary_line` with `\r\n` and `\u2028`.
- **Manual verification:** none.
- **Regression guard:** the named test files pass, including their existing tests, and the
  project's gates pass.

### Test record (2026-12-28)

`uv run pytest -q -n 4 tests/test_remote_close_adopt.py tests/test_agentic_events.py
tests/test_agentic_mailbox.py` passed (136 tests); the clean-up tests (`-k restore`) passed again
after the last change to the clean-up. With `--literal-pathspecs` taken out, the two bracket-name
tests failed. The affected tests were left to gating.

After review, the staged-then-deleted cases and the note after a failed close were added:
`uv run pytest -q -n 4 tests/test_remote_close_adopt.py -k restore` passed.

- AC1: `tests/test_remote_close_adopt.py::test_restore_writes_reads_a_tracked_name_literally`
- AC2: `tests/test_remote_close_adopt.py::test_restore_writes_reads_a_new_name_literally`
- AC3: `tests/test_remote_close_adopt.py::test_restore_writes_keeps_a_copy_of_all_it_changes`,
  `::test_restore_writes_copies_what_stands_in_the_way`,
  `::test_restore_writes_never_reaches_through_a_symlinked_folder`,
  `::test_restore_writes_twice_keeps_the_first_copies`
- AC4: `tests/test_remote_close_adopt.py::test_adoption_that_restores_leaves_a_note`,
  `::test_restore_note_survives_a_failed_worktree_phase`
- AC5: `tests/test_remote_close_adopt.py::test_restore_writes_changes_nothing_when_a_copy_fails`
- AC6: `tests/test_agentic_events.py::test_cli_events_tail`,
  `::test_cli_events_tail_zero_with_one_campaign_and_without_a_cursor`
- AC7: `tests/test_agentic_events.py::test_cli_events_refuses_campaign_with_for`
- AC8: `tests/test_agentic_events.py::test_one_event_is_one_text_line`,
  `::test_text_lines_keep_other_text_and_trim_the_end`,
  `tests/test_agentic_mailbox.py::test_summary_line_is_one_line`

### As shipped (2026-12-28)

Built to the Design, with these additions:

- `_restore_writes` also takes `job_id` (keyword), for the name of the copy folder.
- All copies are written before the first path is changed, so a failed copy changes no file.
- A folder standing where a restored file belongs, or a file or symlink standing where its folder
  belongs, is copied too, because the restore replaces it.
- A new file behind such a symlink or file is not unlinked, so nothing outside the worktree is
  deleted.
- `git rm --cached` runs with `-f`: without it git refuses a new file that was staged and then
  edited. Its copies are taken first.

## Rollout / migration

No data moves. The `restored-writes` folder appears only when a clean-up restores something.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named test files pass.
- [x] No regressions: the project's gates pass.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
