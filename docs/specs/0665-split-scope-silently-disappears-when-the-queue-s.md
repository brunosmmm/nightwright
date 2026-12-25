---
id: SPEC-0665
title: "Split scope stays tracked: remainders become ideas, and an epic cannot close over them"
short_title: "Split scope stays tracked"
status: proposed
source_idea: IDEA-961
owner: user
created: 2026-12-25
kind: feature
tags: [agentic, process, specs, epic]
---

## Context

When the queue's spec writer narrows or splits a piece of work, the left-over scope survives only
as prose. SPEC-0403 became the inbox payload only, and SPEC-0404 listed the systemd unit under
Non-goals as "siblings to be captured". Nothing files or queues such text. Every written slice can
reach `done` while part of the human's plan was never built.

Where scope is narrowed or lost today:

- The writer narrows on its own in write mode. Nothing asks it to declare what it left out.
- In revise mode after a `split` review, `agentic/spec_write.py` `write_rules` tells the writer to
  "narrow the spec to the first suggested split … and list the rest under Non-goals".
- `tools/spec_lint.py` accepts a `done` epic with unticked `## Breakdown / sub-specs` boxes. Only
  `nw spec verify` refuses it.
- The ledger rollup counts written children only, so SPEC-0400 reads `(10/10 done)` with every
  Breakdown box unticked.

Split campaigns ([SPEC-0290](./0290-automatic-spec-splitting-from-a-split-review.md),
[SPEC-0294](./0294-queue-a-split-campaign-s-child-specs-on-merge.md)) already turn each part into a
spec, so their parts are tracked. Narrowing is not.

## Goals / Non-goals

**Goals**
- Every piece of scope a queue writer leaves out is declared in the spec in a machine-read form.
- Each declared piece becomes a tracked idea automatically, under the epic when there is one.
- An epic cannot be `done`, and is not reported as fully delivered, while declared remainders or
  Breakdown boxes are open.

**Non-goals**
- Queueing remainder ideas automatically. What gets built next stays a human priority decision.
  `nw queue add --epic` already picks up an open, spec-less idea of the epic.
- Matching Breakdown bullets to child specs by text, or detecting an omission that no writer
  declared and no reviewer noticed.
- Backfilling remainders into existing specs (SPEC-0400's children included).
- Scope deferred by an implementer during a campaign. The acceptance criteria gates cover that.
- Outbound specs (`PROJ-NNNN`) and their linter.

## Decision

1. A spec declares left-over scope in a `## Split remainders` section. Queue writers must always
   write it, with `None.` when nothing was left out.
2. When nightwright commits an accepted or amended spec, it files one INCUBATE idea per unfiled
   remainder and stamps the idea id into the line.
3. Only a human drops a remainder or moves it out of an epic, by editing its line.
4. A remainder is **accounted** when it was dropped, moved out, or its tracking idea or spec has
   been decided (`done`, `superseded` or `rejected`, as in
   [SPEC-0644](./0644-spec-lint-an-epic-with-a-rejected-child-can-never.md)).
5. A `done` epic with an unaccounted remainder or an unticked Breakdown box fails the linter. The
   ledger, `nw spec verify`, the next hint and the Roadmap report the open scope.

## Design

### 1. Section grammar

The section body is either the single line `None.` or one bullet per remainder (indented lines
continue a bullet; no other text):

| Line | Meaning | Written by |
|---|---|---|
| `- TITLE — SCOPE` | unfiled; optional `(project: Name)` | writer or human |
| `- IDEA-NNN — TITLE — SCOPE` | tracked by an idea | filer, or writer citing an existing idea |
| `- SPEC-NNNN — TITLE` | tracked by a spec | writer or human |
| `- dropped: REASON — TITLE` | will not be built | human only |
| `- deferred: IDEA-NNN — REASON` | tracked, no longer part of this epic's plan | human only |

`src/nightwright/specmeta.py` gains `parse_remainders(body)` (returns entries `{kind, ref, title,
scope, reason, line}`, with `kind` one of `unfiled`, `idea`, `spec`, `dropped`, `deferred`, plus
the grammar problems) and `open_remainders(spec_id, specs)`, where `specs` maps id to
`(front matter, body)`.

`open_remainders` covers the spec and, for an epic, its `parent:` children. It returns the
unaccounted `(spec id, line)` pairs:

- `unfiled` is always unaccounted, as is a malformed line (an empty `dropped:` reason, a
  `deferred:` without an idea id).
- `dropped` and `deferred` are accounted.
- `spec` is accounted when that spec exists and is decided.
- `idea` is accounted when at least one spec has that `source_idea` and every such spec is decided.
- A referenced spec's own remainders (direct or through `source_idea`) are followed the same way,
  with a visited set, even when that spec is not a child of the epic.

A spec without the section has no remainders. Editing a remainder line to `dropped:` or
`deferred:` in an accepted or `done` spec is permitted bookkeeping, like ticking a box.

`tools/spec_lint.py` stays standalone, so it keeps its own copy of the parser and the accounting.
A test holds the copy equal to `specmeta`, as SPEC-0644 does for `epic_tally`.

### 2. Writer and reviewer

- `agentic/spec_write.py` `write_rules`: write, revise and split modes require the section and say
  that every part of the source idea, epic bullet or split scope this spec leaves out goes there,
  not only under Non-goals. The revise-after-split sentence says to list each other suggested split
  there. Split mode does not list the other parts of the same split, which are already specs.
  Amend mode says that narrowing adds a line.
- `_content_problems` rejects the write (the normal `write_problems` retry) when:
  - the mode is not `amend` and the section is missing;
  - the section breaks the grammar, is empty, or mixes `None.` with bullets;
  - a `dropped:` or `deferred:` line is not in the spec at the run's starting commit;
  - a line refers to the spec's own id or its own `source_idea`;
  - in revise or amend mode, an `IDEA-`, `SPEC-`, `dropped:` or `deferred:` line present at the
    starting commit is gone;
  - in revise mode with `brief["suggested_splits"]`, there are fewer bullets than
    `len(suggested_splits) - 1`.

  `snapshot()` records what these comparisons need (the starting remainders and the minimum count).
- `REQUIRED_HEADINGS` is unchanged, so hand-written and older specs stay valid.
- `personas/spec_writer.md` states the same rule. `personas/spec_reviewer.md`: scope of the source
  idea or epic bullet that the spec leaves out without a remainder line is a `major` finding.

### 3. Filing the ideas

A new `file_remainders(cfg, spec_path, *, project)` in `src/nightwright/specs.py`, run under
`org_write_lock`:

- For each `unfiled` entry it adds an idea: heading TITLE, state `INCUBATE`, `:PROJECT:` from the
  `(project: Name)` annotation, else the source idea's project, else `project`; `:EPIC:` the
  spec's `parent` (the spec's own id when it is an epic), else none; Summary naming the spec, its
  `source_idea` and SCOPE.
- Identity is the property `:REMAINDER: SPEC-NNNN:key12`, where `key12` is the first 12 hex digits
  of the SHA-1 of spec id and casefolded, whitespace-collapsed title. An idea already carrying it,
  in any state, is reused, so a retry or a rolled-back commit files nothing twice.
- It rewrites the line to `- IDEA-NNN — TITLE — SCOPE` and changes nothing else in the file.
- For an existing `idea` line whose id is in no org file, it reports the line as a problem.

Callers in `agentic/queue.py`, each before regeneration and in the same commit:

- `_commit_accept` (every accept path goes through it);
- the writer's commit in `amend` mode;
- `_do_finalize_split`, for each part spec.

Each filed idea is recorded as a `note` ledger event. A filing failure or an unknown idea id never
blocks the commit: the line stays as it is and a `major` `bookkeeping` finding names it. The line
remains unaccounted for the linter, so the scope cannot vanish silently.

`nw spec file-remainders SPEC-NNNN` runs the same function on a hand-written spec, or to retry
after a failure. It edits the file and does not commit.

### 4. Epic gates and reporting

- **Linter** (`tools/spec_lint.py`): a `done` epic fails with one error naming its unticked
  Breakdown box count, and one naming each `open_remainders` pair. No existing `done` epic has an
  unticked box (checked 2026-12-25).
- **Ledger rollup:** the epic line adds `· B breakdown open` (unticked boxes) and
  `· U remainders open` when non-zero, for example `(10/10 done · 5 breakdown open)`.
  `docs/LEDGER.md` is regenerated.
- **`nw spec verify`** (`verify.py`): new check `epic_remainders`, `fail` for a `done` epic and
  `warn` otherwise, listing the pairs; `skip` for a non-epic. `epic_breakdown` is unchanged.
- **Next hint** (`workflow.py` `_epic_needs_extend`): true while `open_remainders` is non-empty.
- **Roadmap** (`agentic/roadmap_view.py`): an epic's `parts` gains `open_scope`, the number of open
  remainders. `closable` is false while it is non-zero, and `action_blocker` says
  `SPEC-NNNN has N open remainders`. Unticked boxes do not block the close offer, because they are
  ticked during closing and the close check refuses any left. Bodies of closed child specs are read
  in full only for epics and their children.

### 5. Docs

`docs/specs/TEMPLATE.md` and `TEMPLATE-epic.md` gain the section with `None.`. `SCHEMA.md`
documents the grammar, who may drop or defer, and the new epic rules.

## Alternatives considered

- **A `remainders` list in front matter or the writer's verdict** — a schema change for text people
  must read and edit; a verdict-only list leaves no record in the repo for the linter.
- **File ideas at close (like review follow-ups)** — the spec could not be stamped without another
  commit on the close path, and an abandoned campaign would leave the accepted spec unfiled.
- **Queue remainders automatically** — spends money on scope the human has not prioritised.
- **Refuse narrowing altogether** — narrowing oversized work is correct; losing the rest is not.
- **Have the linter read idea states from org files** — the linter must run in a tree without the
  private ideas file.

## Acceptance criteria

- [ ] `parse_remainders` reads each of the five line forms and `None.`, and reports malformed
      lines, in both `specmeta` and the `tools/spec_lint.py` copy with equal results.
- [ ] A write, revise or split run without the section is rejected with a `write_problems` entry;
      an amend of an older spec without it is not.
- [ ] A writer adding a `dropped:` or `deferred:` line, referring to its own id or `source_idea`,
      or removing a tracked line in revise or amend mode is rejected.
- [ ] A revise after a `split` review with N suggested splits and fewer than N-1 remainder lines is
      rejected.
- [ ] The writer prompts, `spec_writer.md` and `spec_reviewer.md` carry the rules of Design 2.
- [ ] Accepting a spec with two unfiled remainders creates two INCUBATE ideas with the specified
      project, `:EPIC:`, Summary and `:REMAINDER:`, and the accept commit contains the stamped ids.
- [ ] Running the filer again, including after a rolled-back accept, creates no further idea.
- [ ] Amend and split-finalize commits file and stamp unfiled remainders the same way.
- [ ] A filing failure or unknown idea id leaves the commit successful and adds a `major`
      `bookkeeping` finding.
- [ ] `nw spec file-remainders` files and stamps a hand-written spec without committing.
- [ ] A filed remainder of an epic child is listed by `nw queue add --epic` expansion.
- [ ] The linter fails a `done` epic with an unticked Breakdown box.
- [ ] The linter fails a `done` epic with an unfiled remainder, an open idea remainder or an
      undecided spec remainder, in itself, a child or a referenced follow-on spec; it passes once
      each is decided, `dropped:` or `deferred:`.
- [ ] The ledger rollup shows the breakdown-open and remainders-open counts only when non-zero.
- [ ] `nw spec verify`, the next hint and the Roadmap report open remainders as in Design 4.
- [ ] The templates and `SCHEMA.md` document the section, and `tools/spec_lint.py` exits 0 on the
      repo.

## Test plan

- **Automated tests:**
  - `tests/test_spec_remainders.py` (new, `pytestmark = pytest.mark.fast`): the grammar table,
    accounting cases including transitive and cyclic references, parity of the standalone copy,
    the two linter rules, ledger labels, `epic_remainders`, the next hint, and
    `file_remainders` / `nw spec file-remainders` against a temporary org ideas file (properties,
    idempotency, unknown id, epic expansion).
  - `tests/test_agentic_remainders_e2e.py` (new, `pytestmark = pytest.mark.integration`): with a
    fake writer and reviewer, a split-review, revise, accept campaign files the ideas and commits
    the stamps; a filer that raises yields the finding and still accepts; amend and split-finalize
    stamp too.
  - `tests/test_agentic_spec_writer.py` (extend): each rejection rule and the prompt text. Its
    fake writers' specs gain the section.
  - `tests/test_roadmap_view.py` (extend): `open_scope`, `closable` and the blocker words.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** run `python3 tools/spec_lint.py --write-ledger` and
  `python3 tools/spec_lint.py`; confirm exit 0 and that SPEC-0400's rollup line shows its open
  Breakdown count.
- **Regression guard:** existing `tests/test_spec_lint_epic_children.py` and
  `tests/test_docs_epic_rejected.py` pass; specs without the section lint as before.

## Rollout / migration

One change, no data migration. Specs already written have no section and no remainders. A campaign
whose writer run is in flight at upgrade is retried once by the normal `write_problems` path if it
omits the section. Running runners pick up the change through the normal code reload.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected tests pass at the queue's gates; manual step performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` regenerated.

## Open questions

None.
