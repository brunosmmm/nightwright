---
id: SPEC-0696
title: "Ideas and specs commands read each spec and org file once"
short_title: "One read per spec and org file"
status: done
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

## As shipped

- **Spec repository** (`specmeta.read_spec`, `list_specs`, `spec_by_number`): one read and parse per
  file, one listing per directory. Entries are keyed by `(mtime_ns, ctime_ns, size, inode, device)`
  and kept only when the file or directory was at least 100 ms old, so two writes in one timestamp
  tick cannot go unseen. The whole file is read, not only the frontmatter: `hub` and `next` need the
  body for split remainders, and a second read would cost more.
- **Parent-to-children map:** not built. With parsing and listing cached, the per-epic walk costs
  only stat calls (7,237 of them, 0.15 s on real data). `_child_specs` now resolves paths only for
  actual children.
- **Checkout discovery:** one package walk per process.
- **Reconcile:** `specs.idea_sync_counts` gives `hub` both counts from one plan; no plan is stored.
- **Org files:** `open_question_counts` reads through `_file_lines` too.
- **`next`:** `idea_row(..., with_next=False)` for the ideas table and tree.
- **Tag pattern:** `_split_tag_cookie` (SPEC-0687) already covers both call sites; the orgparse
  wrappers are now installed only where the attribute exists.
- **Org cache:** `<path sha256>.<stamp sha256, 12 hex>.json`, three versions per org file.
- **`identity.link_map`** (work names, SPEC-0682), used by the `next` and `ideas` tables, reads specs
  through `read_spec` too. Its index lists only live campaigns, and `next` finds the campaigns of an
  idea by the filter keys of the listing, not by parsing every campaign.
- **Tables:** `rowtable.RowTable` writes the plain rows of the `next` and `ideas` tables itself and
  leaves anything else to Rich.
- **Checked 2026-12-29** on the real data with a counter on every file open: a repeated `hub`, `next`
  or `ideas` parses no spec and opens no spec file twice. CPU seconds before and after that change:
  `next` 1.84 and 1.17, `ideas` 1.44 and 0.79.

CPU seconds (user + sys) on real data, installed Python with libyaml, against the base that already
has SPEC-0687; one run each on a busy machine:

| command | before | after |
|---|---|---|
| `hub --json` | 7.66 | 2.99 |
| `next --json` | 3.52 | 1.73 |
| `next --plain` | 9.62 | 6.55 |
| `ideas` | 8.97 | 4.73 |
| `ideas --json` | 3.54 | 1.86 |
| `ideas --query cache --json` | 1.23 | 1.26 |

`next --json`, `ideas --json` and search output were byte-identical; the `next` table was identical
and the `ideas` table identical apart from relative ages; `hub --json` differed only in the live
`agentic` section.

## Alternatives considered

- **Port the prototype as monkeypatches** - fragile; its ideas go into the modules.
- **One slot with a smarter key** - two installs still overwrite each other.

## Acceptance criteria

- [x] `hub`, `next` and `ideas` parse each spec file at most once and list the specs directory once,
      whatever the number of epics.
- [x] A changed, added or removed spec is seen by a long-lived process on the next call.
- [x] `reconcile_ideas` runs once per `hub` / `next`.
- [x] Each org file is read at most once per command by the summary and question-count walk.
- [x] The ideas table does not call `next_step_for_idea`.
- [x] A heading not ending in `:` never reaches the tag pattern; results equal orgparse's own.
- [x] Two parser stamps keep separate cache files (the second load of either parses no file); the
      number of stale versions is bounded.
- [x] `hub --json`, `next --json`, `ideas --json` and idea search output equal the previous code on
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

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated.

## Open questions

None.
