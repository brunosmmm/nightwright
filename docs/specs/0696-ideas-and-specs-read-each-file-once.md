---
id: SPEC-0696
title: "Ideas and specs commands read each spec and org file once"
short_title: "One read per spec and org file"
status: accepted
owner: user
created: 2026-12-26
source_idea: none
tags: [performance, specs, org]
parent: SPEC-0694
---

## Context

`nw hub` took 42.7 s CPU; a prototype (monkeypatches, outside the repo, in the session scratch
directory as `backlog/proto.py`) took it to 2.3 s with identical JSON. `nw ideas` took 23 s and
idea search 19 s for the same reasons. Owned files:
`src/nightwright/{specmeta,workflow,explore,specs,report,org}.py` and their tests.

Findings (line numbers from before SPEC-0687; current ones in brackets):

1. `workflow.py:74`, `:104`, `:123` rescan every spec per epic idea: 8,175 parses of 712 files
   (`_child_specs`, `_epic_needs_extend` with `read_spec_map`). `specs.py:427` `_find_spec` and
   `specs.py:58` `_specs_dir` (checkout discovery) repeat per call.
2. `reconcile_ideas` runs twice (`specs.py:1526`, `:1535`).
3. `explore.py:240`, `:259` re-read the whole org file per idea for summary and question count
   (about 12 s).
4. `next` is computed where it is not shown (ideas table).
5. The heading-tag pattern `(.*?)\s*:([\w@:]+):\s*$` backtracks badly; it is used at `org.py:189`
   and inside orgparse `node.py:57`.
6. The org task cache (`org.py:62`, `:430`) [:406-:506] has one slot per org file but a key that
   includes the orgparse version, so installs with orgparse 0.5 and 0.4 overwrite each other
   (about 15 s per flip).

[SPEC-0687](./0687-fast-cli-and-watchers.md) has since shipped parts: one parse per distinct
frontmatter text (files are still read and listed again), `explore._file_lines` cached by stat
signature (item 3), and `org._speed_up_orgparse` with a linear `_split_tag_cookie` (item 5). Those
are kept; this spec finishes what they leave.

## Goals / Non-goals

**Goals**
- One parse and one read per spec and org file per command.
- `hub`, `next`, `ideas` and idea search output equals today's.

**Non-goals**
- A cache of specs across processes (that is [SPEC-0700](./0700-derived-sqlite-index-for-ideas-and-specs.md)).
- Changing selector, sorting or search semantics.

## Decision

A per-process spec repository revalidated by stat, one reconcile per command, one read per org
file, `next` only where shown, and a parser stamp in the org cache file name.

## Design

**Common rules** (from [SPEC-0694](./0694-speed-the-nw-cli-on-large-data.md)): output
unchanged unless stated; a corrupt, missing, locked or old-version cache falls back to the source
files and never fails the command; writes are atomic; the schema or parser version is in the cache
file name; Python 3.12 keeps working.

- **Spec repository:** one parse per file, a parent-to-children map, one directory listing and one
  checkout discovery per command. Entries revalidate by `(mtime_ns, size)` and the listing by the
  directory's stat, because the dashboard and runner are long-lived. Where the body is not needed
  read only the frontmatter bytes, parsed through `yamlio.safe_load`.
- **Reconcile:** `open_question_idea_count` and `stale_idea_count` share one plan per command; no
  plan outlives a write.
- **Org files:** summary and question count come from one read per file per command (keep
  `_file_lines`; remove any remaining per-idea read).
- **`next`:** not computed for surfaces that do not show it.
- **Tag pattern:** every use of it first checks that the right-stripped heading ends with `:`
  (`_split_tag_cookie` already splits in linear time; verify both call sites go through it). The
  orgparse functions are wrapped in place at one spot, only when the attribute exists, with
  identical results. SPEC-0652 made patching orgparse a non-goal; SPEC-0687 patched it and this
  spec keeps that, on purpose.
- **Org cache:** file name `<sha256 of real path>.<stamp hash>.json`; keep at most a few (3) stamp
  versions per org file and remove older ones on write, ignoring errors.

## Alternatives considered

- **Port the prototype as monkeypatches** - fragile; its ideas go into the modules.
- **One slot with a smarter key** - two installs still overwrite each other.

## Acceptance criteria

- [ ] `hub`, `next` and `ideas` parse each spec file at most once and list the specs directory once,
      whatever the number of epics.
- [ ] A changed, added or removed spec is seen by a long-lived process on the next call.
- [ ] `reconcile_ideas` runs once per `hub` / `next`.
- [ ] Each org file is read at most once per command by the summary and question-count walk.
- [ ] The ideas table does not call `next_step_for_idea`.
- [ ] A heading not ending in `:` never reaches the tag pattern; results equal orgparse's own.
- [ ] Two parser stamps keep separate cache files (the second load of either parses no file); the
      number of stale versions is bounded.
- [ ] `hub --json`, `next --json`, `ideas --json` and idea search output equal the previous code on
      the same data, timestamps aside.

## Test plan

- **Automated tests:** counting tests (parses, listings, reads, reconcile calls) over a synthetic
  data dir with several epics; invalidation by edit, add and delete; two stamps; old-versus-new
  equality of the JSON; heading cases against unpatched orgparse.
- **Manual verification:** on real data read-only (`uv run nw ...` with `NW_CACHE_DIR` under a
  scratch directory), one heavy command at a time, compare CPU time and JSON before and after.
- **Regression guard:** existing workflow, specs, explore, report and org tests.

## Rollout / migration

Old `<hash>.json` cache entries are ignored and may be left or removed by the pruning.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated.

## Open questions

None.
