---
id: SPEC-0787
title: "Pictures in specs, step 1: the block in the spec text and its check"
short_title: "Picture block and its check"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1892
parent: SPEC-0785
kind: feature
milestone: "M9: agentic workflow"
tags: [specs, dashboard, architecture]
---

## Context

SPEC-0785 has agents write the content of a picture as a short YAML block and the dashboard draw it. No spec has such a
block today, and nothing reads or checks one. This spec is the first step: the block, the one reader for it, and the check.
The drawing (IDEA-1894), the system map (IDEA-1893) and telling agents to write blocks (IDEA-1895) come separately.

The format comes from the 2026-12-27 test (`docs/design/spec-pictures/writer-rules.md`). Today:

- The queue validates what its spec writer left with `_content_problems`
  (`src/nightwright/agentic/spec_write.py`) and sets a spec `accepted` in one place, `_commit_accept`
  (`src/nightwright/agentic/queue.py`).
- `tools/spec_lint.py` checks internal specs and loads shared parsers by path (`_load_postmerge`);
  `src/nightwright/outbox_lint.py` checks outbound specs.
- The dashboard's idea details are built by `src/nightwright/agentic/dashboard/ideas_build.py`.
- A fenced block written to an idea's Summary is stored as an org source block and read back as a fence
  (`src/nightwright/org_markup.py`).

## Goals / Non-goals

**Goals**
- One block format that names the part and holds no picture, one picture or two, as content only.
- One reader, used by every check and by the dashboard's data, so they cannot disagree.
- A spec with a broken block is not accepted.
- An idea can hold the same block as a sketch.

**Non-goals**
- Drawing, placing boxes, or showing anything new on a page (IDEA-1894).
- The system map, and checking part names against it (IDEA-1893). A part name is only checked as text.
- Telling any agent to write a block, or changing prompts and review steps (IDEA-1895).
- Judging whether a picture is true or needed: reviewers do that.
- Blocks for specs that already exist.

## Decision

The block is a fenced code block with the info string `nw-picture` that holds YAML. A new module,
`src/nightwright/pictures.py`, finds it, checks it and returns its content. The queue's writer validation and accept step,
`tools/spec_lint.py`, `nw spec lint` and the idea summary writer refuse a block with problems. The dashboard's idea details
carry the content of the linked spec's block, or else of the idea's sketch. A spec or idea without a block behaves as
before.

## Design

### The block

````markdown
```nw-picture
part: Agent runs
pictures:
  - type: design change
    title: Each agent now gets its own /tmp, removed with the run
    inside: Agent runs
    parts:
      - {name: Launcher}
      - {name: Run wrapper, mark: changed, says: Starts the agent inside it, file: runproc.py}
      - {name: Private /tmp, mark: new, says: Puts the run's own folder in place of /tmp, file: private_tmp.py}
    links:
      - [Launcher, Run wrapper, starts]
      - [Run wrapper, Private /tmp, sets up]
```
````

A block with no picture is two lines, `part: Queue` and `picture: none`.

Top level: `part` (required) and exactly one of `picture: none` or `pictures` (a list of 1 or 2). Every picture has `type`
and `title`, plus the keys of its type:

| `type` | keys (required unless marked optional) |
|---|---|
| `design change` | `parts` (3 to 10 of `name`, optional `mark`, `says`, `file`); optional `links`, `inside` |
| `stored data` | `records` (2 to 8 of `name`, optional `where`, `fields`, `mark`); optional `links` |
| `order of events` | `actors` (2 to 4 names); `steps` (3 to 9, each `from`, `to`, `says` or `at`, `says`; optional `mark`) |

Limits, in characters unless said otherwise:

| Item | Limit |
|---|---|
| the whole block's content | 8000 |
| `part`, `inside`, a part, record or actor `name` | 1 to 40 |
| `title` | 1 to 70 |
| `says` (part or step) | 1 to 60 |
| `where`, one of `fields` | 1 to 60 |
| `fields` | at most 6 |
| `file` (a file or folder, or a file name) | 1 to 120 |
| `links` | at most 20, each `[from, to]` or `[from, to, label]` |
| link `label` | at most 4 words and 40 characters |

Further rules:

- `mark` is `new`, `changed` or `removed`.
- Both ends of a link name a part or record of the same picture and differ. A step's `from`, `to` and `at` name an actor of
  that picture, and `from` differs from `to`.
- Names are unique within a picture's `parts`, `records` or `actors`.
- Every text value is a single-line string; a number, boolean, list or mapping in its place is an error.
- An unknown key is an error at every level. For a key about looks (`color`, `colour`, `style`, `size`, `width`, `height`,
  `x`, `y`, `position`, `col`, `row`, `shape`, and `at` outside a step) the message says that the dashboard decides the
  look.

### Where it stands

- **Spec:** anywhere in the body. At most one block outside an `As shipped` section and at most one inside it (heading
  `## As shipped` or `### As shipped`, up to the next heading of level 2 or 3). The one under As shipped, when present, is
  the effective block: it is how an implementer corrects a picture. A second block in either place is a problem.
- **Idea:** in the `** Summary` section of the entry, as `#+begin_src nw-picture` (what `nw idea explore --summary` stores
  for a block fenced with exactly three backticks). At most one.
- A fence is found as in CommonMark: three or more backticks or tildes, indented at most three spaces, closed by the same
  character at least as long. A `nw-picture` fence inside another fence is an example and is ignored. A block that is never
  closed is a problem.

### The reader (`src/nightwright/pictures.py`)

Standard library and PyYAML only, so `tools/spec_lint.py` can load it by path. It parses with a safe YAML loader and never
raises on bad input.

- `read(text)` takes Markdown and returns the effective block's content and the problems of all its blocks. The content is
  `{"part": …, "pictures": [...]}` with an empty list for `picture: none`; it is `None` when there is no block or the
  effective block has a problem. A broken As shipped block does not fall back to the older one.
- `strip(text)` returns the text without its `nw-picture` blocks, leaving examples inside other fences.
- `sketch_problems(text)` returns a problem for each `nw-picture` fence in Markdown that the org conversion cannot store as
  written: one not opened and closed by exactly three backticks, or one inside another fence.

Each problem is one sentence that names the block's line, the field and the limit or rule broken. Author text is returned
unchanged and is never turned into HTML here.

### Where it is checked

- `_content_problems` (`agentic/spec_write.py`) adds the problems, in every writer mode, so the writer is sent back.
- `_commit_accept` (`agentic/queue.py`) reads the spec before `set_spec_status`. With problems it raises `ValueError` with
  them as the message, and the existing accept-failure handling applies: no status change and no commit. This covers a spec
  that no queue writer wrote.
- `tools/spec_lint.py` reports the problems for every internal spec, at any status. A tree without the module is not
  checked, as with `_load_postmerge`.
- `outbox_lint.lint_file` reports each as an error with code `picture`.
- `explore.set_summary` refuses, with a `ValueError` that lists the reasons, and writes nothing: a summary whose block has
  problems; an `nw-picture` fence that is not opened and closed by exactly three backticks; and an `nw-picture` fence inside
  another fence (the last two from `sketch_problems`). A block typed into the org file by hand is not refused; while it is
  broken it yields no picture.

  The reason for the fence rules: `set_summary` stores text through `to_org_body` (`org_markup.py`), which recognizes only
  three-backtick fences. It would store another form as ordinary text, rewriting emphasis and backticks, and would turn a
  three-backtick example inside a longer or tilde fence into a real block. The block's problems are therefore those of
  `read(from_org_body(…))` of the text about to be stored, which also covers an `#+begin_src nw-picture` block passed in as
  is. A summary whose valid block would not read back from that text with the same content (for example, swallowed by an
  earlier unpaired three-backtick line) is refused too. A summary with no `nw-picture` fence or block is stored as before.

### The sketch is not copied into a spec

The Context that `src/nightwright/specs.py` prefills from an idea's entry, or from a public request's summary, goes through
`strip`. A sketch therefore never becomes a new spec's block by accident; the spec's writer writes the spec's own.

### Dashboard data

An idea's detail document gains an optional key:

`picture: {"source": "spec" | "sketch", "stage": "sketch" | "planned" | "built", "part": …, "pictures": [...]}`

- The linked spec (internal or outbound) with a block wins: `source: spec`, `stage: built` when its status is `done`, else
  `planned`. `SpecInfo` (`ideas_board.py`) gains the spec file's `path` for this.
- With no linked spec, or one without a block, the idea's sketch is used: `source: sketch`, `stage: sketch`. The sketch is
  `read(from_org_body(summary))` of the idea's Summary.
- With no valid effective block the key is absent. A linked spec whose block is broken does not fall back to the sketch.

The list rows, the `summary` text and the schema names do not change. The build already re-runs when a spec or org file
changes (`watermark`).

### Documentation

`docs/specs/SCHEMA.md` gains a short section on the optional block: the format, the limits, where it stands, and one example
inside an outer fence.

## Alternatives considered

- **Front matter key** — it would need a nested JSON Schema, cannot be corrected under As shipped, and an idea's entry has
  no front matter.
- **A side file per spec** — SPEC-0785 keeps the picture in the spec's text so it is reviewed, locked and exported with it.
- **A JSON Schema for the block** — `jsonschema` is not a runtime dependency, and links that must name existing ends need
  code anyway.
- **Check only in `tools/spec_lint.py`** — other projects run nightwright's queue without that tool.

## Acceptance criteria

- [x] `read` returns the content of a valid block of each of the three types, of a two-picture block and of
      `picture: none`, and returns no content and no problem for text without a block.
- [x] Each of these is a problem: an unknown `type`; a title, name, `says` or link label over its limit; a count outside its
      range (including three pictures); a link or step end that does not exist or a link from a name to itself; a duplicate
      name; an unknown key, with the looks message for `color`, `size` and `position`; both or neither of `picture` and
      `pictures`; invalid YAML; an unclosed block; a second block in one place.
- [x] A block under As shipped is the effective one, and a `nw-picture` fence inside a longer fence is ignored.
- [x] The queue's writer validation reports a broken block, and the accept step leaves such a spec `proposed` with no commit.
- [x] `tools/spec_lint.py` fails on an internal spec with a broken block, `nw spec lint` reports error `picture` for an
      outbound one, and specs without a block lint as before.
- [x] `nw idea explore --summary` stores a valid sketch so that it reads back with the same content, and refuses a broken
      one without changing the org file. It also refuses a tilde, four-backtick or nested `nw-picture` fence, one closed by a
      longer fence, and a block that would not read back from the stored text.
- [x] The Context prefilled from an idea or a request holds no `nw-picture` block.
- [x] An idea's detail has `picture` from its spec's block (`planned` or `built`), else from its sketch (`sketch`), and no
      such key with neither or with a broken spec block.
- [x] `docs/specs/SCHEMA.md` describes the block.

## Test plan

- **Automated tests:**
  - New `tests/test_pictures.py` with `pytestmark = pytest.mark.fast`: the reader's valid cases, one case per problem above,
    the effective-block and nested-fence rules, `strip`, the Context prefill from an idea and from a request, and that the
    example in `docs/specs/SCHEMA.md` reads without problems.
  - `tests/test_agentic_spec_writer.py`: the writer validation with a broken and a valid block.
  - `tests/test_agentic_spec_review_loop.py`: an approved review of a spec with a broken block does not accept it.
  - `tests/test_spec_lint_validator.py` and `tests/test_outbox_lint.py`: a broken block fails; a spec without one passes.
  - `tests/test_explore.py`: the sketch round trip; the refusal of a broken block and of a tilde, four-backtick,
    longer-closed, nested and swallowed one, each leaving the org file unchanged.
  - `tests/test_dashboard_ideas_integration.py`: the `picture` key for a spec block, a `done` spec, a sketch only, neither,
    and a broken spec block beside a sketch.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** `python3 tools/spec_lint.py` exits 0 on the repository's own specs.
- **Regression guard:** the existing cases of the modules above stay unchanged and pass; the project's gates pass.

### Test record (2026-12-27)

Run with `uv run pytest -q`, all passing: `tests/test_pictures.py`, `tests/test_explore.py`,
`tests/test_outbox_lint.py`, `tests/test_spec_lint_validator.py`, `tests/test_dashboard_ideas_integration.py`,
`tests/test_agentic_spec_writer.py`, `tests/test_agentic_spec_review_loop.py`. `python3 tools/test_tiers.py --check` and
`python3 tools/spec_lint.py` (the manual step) exit 0. The affected tests were left to gating.

- AC1: `tests/test_pictures.py::test_a_valid_block_reads_back`, `::test_picture_none_and_no_block`
- AC2: `tests/test_pictures.py::test_each_broken_picture_is_a_problem`, `::test_each_broken_block_is_a_problem`,
  `::test_three_pictures_are_a_problem`, `::test_an_unclosed_block_is_a_problem`,
  `::test_a_second_block_in_one_place_is_a_problem`, `::test_the_values_at_the_limits_are_valid`
- AC3: `tests/test_pictures.py::test_the_as_shipped_block_is_the_effective_one`,
  `::test_a_fence_inside_another_fence_is_ignored`
- AC4: `tests/test_agentic_spec_writer.py::test_the_writer_validation_reports_a_broken_picture_block`,
  `tests/test_agentic_spec_review_loop.py::test_an_approved_spec_with_a_broken_picture_block_is_not_accepted`
- AC5: `tests/test_spec_lint_validator.py::test_a_broken_picture_block_fails_and_none_passes`,
  `tests/test_outbox_lint.py::test_a_broken_picture_block_is_error_picture`
- AC6: `tests/test_explore.py::test_a_sketch_is_stored_and_reads_back`,
  `::test_a_summary_with_an_unstorable_sketch_is_refused`, `::test_an_org_sketch_passed_as_is_is_stored_and_checked`
- AC7: `tests/test_pictures.py::test_context_prefilled_from_an_idea_holds_no_block`,
  `::test_context_prefilled_from_a_request_holds_no_block`
- AC8: `tests/test_dashboard_ideas_integration.py::test_detail_picture_comes_from_the_spec_else_the_sketch`,
  `::test_a_spec_file_that_cannot_be_read_gives_no_picture`
- AC9: `tests/test_pictures.py::test_the_schema_example_reads_without_problems`

### As shipped (2026-12-27)

- `nw idea explore` had no `--summary`. The hidden alias gained it; `--note` is now optional and one of the two is
  required. `nw idea summary --set` and `nw idea capture --summary` go through the same writer and refuse the same way.
- Dashboard stage: `built` for a `done` or `shipped` spec, else `planned`. A `rejected` spec counts as no linked spec. For
  a superseded spec the live successor is read. A linked spec file that cannot be read gives no `picture`.
- An `As shipped` heading may carry a suffix such as a date.
- `strip` removes only the opening line of a block that is never closed, so the idea's later notes are not lost from the
  Context.
- The summary writer also refuses a sketch after a line that would end the Summary section (a `*` or `** Log` line), as
  part of the read-back rule.

## Rollout / migration

One change, with no data to move. No agent is told to write a block until IDEA-1895 lands, so running work is not affected.
An installed `nw` checks blocks once it is updated.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual step performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
