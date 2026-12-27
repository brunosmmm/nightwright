---
id: SPEC-0683
title: "Repair old records that lack an idea, epic or project link"
short_title: "Repair old links"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
milestone: "M9: agentic workflow"
tags: [cli, specs, ideas]
kind: feature
parent: SPEC-0676
depends_on: [SPEC-0677]
source_idea: IDEA-1674
---

## Context

[SPEC-0677](./0677-one-checked-record-of-project-epic-idea-spec-and.md) added one resolver
(`identity.Index`) and the read-only `nw links check`. Old records still read `"not recorded"`.

Figures from the source idea (2026-12-26, 468 campaigns): 134 campaigns have a spec but no idea;
116 can be filled (62 from the spec and the idea alike, 50 from the spec's `source_idea`, 4 from
the idea's `:SPEC:`) and 18 cannot. 114 internal specs name no idea. 56 ideas have no project. Some
epic members are recorded on one side only.

A later reading of the same store, the same day, found 475 campaigns, 167 of them (all `MERGED` or
`ABANDONED`) with a spec and no `idea.id`: 108 with both sources, 44 with the spec only, 15 with
neither. It also found 337 internal non-epic specs with no `parent` key, and none of the 114 specs
without `source_idea` claimed by any idea's `:SPEC:`.

## Goals / Non-goals

**Goals**
- Fill every missing link that the existing records settle.
- Record a decided absence in a spec where no record names a link.
- Make each repair reviewable before it is written and reversible after.

**Non-goals**
- Requiring the links: the lint error, the writers of new specs, the close-step exception, and
  committing the repaired front matter of this repository's specs (see *Split remainders*).
- Changing a link that already has a value, including the `reused_id_mismatch`,
  `conflicting_epic` and `unresolved_*` findings of `nw links check`.
- Editing any spec's body, including epic Breakdown lines.
- Deciding the epic of an item that no record places in one.
- SPEC-0677's own split remainders.

## Decision

Add `nw links repair`, which prints a plan and writes only with `--yes`, backing up every file it
changes, and `nw links restore`, which puts a backup back. It fills a link only when all sources
that name a value agree, writes `none` in a spec only when no source names anything, and never
writes a record that a live campaign is working on. After merge it repairs the real outbox, idea
and campaign records.

## Design

### Command

```
nw links repair [--only internal,outbox,ideas,campaigns] [--include-checkouts] [--json] [--yes]
nw links restore BACKUP_DIR [--yes]
```

The logic lives in `src/nightwright/links_repair.py`; the CLI is beside `links check`. It reads
through `identity.Index`. `--only` limits what is written, never what is read; the default is all
four. `internal` is the internal specs directory, `outbox` the data-dir outbox. Specs in another
project's checkout are planned and reported as `foreign_checkout`, and written only with
`--include-checkouts`.

The plan (JSON schema `nw.links.repair.v1`) has:

- `changes`: `{kind, project, id, path, field, value, sources}`, `path` absolute;
- `skipped`: `{kind, project, id, field, reason, candidates}`, with reason `conflict`, `no_source`,
  `reused_id`, `live_campaign`, `foreign_checkout` or `unexpressible`;
- `summary`: counts per record kind and field, and for campaign idea links the counts `both`,
  `spec`, `idea`, `none` and `conflict`.

### Live campaigns

A record that a campaign in a non-terminal state is working on is never written. It is skipped as
`live_campaign`:

- that campaign's state;
- every copy of the spec it names (base, outbox or checkout);
- any spec that is `branch_only`, or whose file is inside a campaign worktree other than the
  current checkout;
- the idea it names, and the idea of its spec.

### The date rule

An idea id counts only if the idea passes the date rule: `specs._pick_idea` against the spec's
`created`, or against the epic's `created` for a Breakdown `existing IDEA-NNN` line, or, for a
campaign used as a source, the campaign's creation time no earlier than the idea's `:CREATED:`.

A value that a source gives only through an idea failing the rule is not a candidate, and it blocks
`none`: if no other source gives a value, the field is skipped as `reused_id` and nothing is
written. `none` is written only when no source names anything at all.

### Idea and project links

Two different candidates are a `conflict`: nothing is written. The recorded value `none` counts as
a candidate when it disagrees with an id.

| Target | Condition | Sources | No candidate |
|---|---|---|---|
| spec `source_idea` | no `source_idea` and no `source_request` | ideas whose `:SPEC:` names the spec; `idea.id` of the spec's campaigns | write `none` |
| campaign `idea` | work campaign with `spec_id` and no `idea.id`, in a terminal state | the spec's `source_idea` (or `source_request` match); ideas whose `:SPEC:` names the spec | left as is, reads `"not recorded"` |
| idea `:PROJECT:` | idea with no `:PROJECT:` | projects of its specs; `project` of its campaigns | left as is |

- A campaign whose spec names a `source_idea` that fails the date rule is skipped as `reused_id`,
  even if another idea claims the spec.
- Merge and repair campaigns are not targets; they already read `"none"`.
- The repair never writes `source_idea: none` in a spec that has `source_request`.

### Epic links

Epic links are decided per group: one idea with all its non-epic specs, or a single spec that has
no idea. The group's candidates are every value from:

- the recorded `parent` of each of its specs, `none` included;
- the idea's recorded `:EPIC:`, `none` included;
- epic Breakdown lines naming the idea (`existing IDEA-NNN`);
- epic Breakdown lines whose item starts with the id of one of its specs (the older form
  `- [x] SPEC-0005 — …`). The resolver does not read these; the repair does.

Each value is a (project, epic) pair under SPEC-0677's resolution rule. All candidates are collected
before anything is decided, so `none` is never planned ahead of a value that another member has.

| Group's candidates | Missing spec `parent` | Missing idea `:EPIC:` |
|---|---|---|
| one epic | filled with it | filled with it |
| only a recorded `none` | write `none` | left as is |
| two or more different values | `conflict` | `conflict` |
| none, and nothing blocked by the date rule | write `none` | left as is |
| none, something blocked by the date rule | `reused_id` | left as is |

So members recorded on one side get the other side. A value is written only if the resolution rule,
applied from the target's project, reads it as the intended (project, epic), and it names a known
epic; else the field is skipped as `unexpressible`. Epic specs are not group members and get no
`parent`.

### Order and safety

- The plan is computed before anything is written, in three steps that each see the earlier planned
  values: spec `source_idea`; then campaign ideas and `:PROJECT:`; then the epic groups. A second
  run therefore has no changes.
- `--yes` refuses with exit 1 and writes nothing if any source could not be read or no idea was
  loaded at all, and names each unreadable source. `Index.unreadable` is extended to a registered
  project whose configured root does not exist or whose context cannot be resolved, and the index
  records which source failed.

### Writing

- **Specs:** only the `source_idea` and `parent` front matter lines are added (or an empty one
  replaced), before the closing `---`. Every other byte is unchanged, `updated` included. This
  holds for every status. A file without front matter is skipped.
- **Ideas:** `org_write.set_property(..., touch=False)`, under the org write lock, re-reading the
  heading first. `:UPDATED:` does not change.
- **Campaigns:** under `store.item_lock`, re-read `state.json`, require a still terminal state and
  no `idea.id`, and merge `id` and `heading` into `idea`. `updated_at` is preserved, so this does
  not go through `store.write_state`'s stamping.

Exit 0 for a plan or a complete write; 1 if a write failed or `--yes` was refused.

### Backup and restore

With `--yes`, `<data_dir>/link-repair/<UTC timestamp>/` holds a copy of each file as it was and
`manifest.json` (`nw.links.backup.v1`: path, copy name, SHA-256 before and after). Each copy and
manifest entry is on disk before its file is replaced, so an interrupted run can be restored. The
command prints the directory. A run with no changes creates none.

`nw links restore` prints what it would restore and writes only with `--yes`. It restores a file
only if its current hash equals the recorded "after" hash (under the same locks as above). A file
edited since is left alone, listed, and makes the exit code 1. A file that already equals "before"
is counted as restored.

### Applying it

The implementing campaign writes no real record: it only runs the plan. After merge, run the plan
on the real store, then `nw links repair --only outbox,ideas,campaigns --yes`. This repository's
specs are left for the remainder, which commits them together with the lint rule.

## Alternatives considered

- **Leave specs without a source unfilled:** the links could then never be required. `none` records
  that no source names one.
- **Let the spec's `source_idea` win over a different `:SPEC:` claim:** the resolver reads it that
  way, but a repair that copies the value elsewhere would be guessing between two candidates.
- **One spec with the lint requirement:** two separable deliverables, and a mistake in either is
  costly. The repair ships and is checked on the data records first.
- **Back up through git:** the outbox, ideas files and campaign states are not all in a repository.

## Acceptance criteria

- [x] Without `--yes`, `repair` and `restore` change no file, and `repair` prints every change and
      every skip with its reason, as text and as `nw.links.repair.v1` JSON.
- [x] Each link fills from each of its sources, including a Breakdown line naming the spec id.
      `none` is written only when no source names anything. A conflict, a date-rule failure with no
      other value (including a spec whose only claimant fails the rule) and an unexpressible epic
      write nothing.
- [x] Members recorded only as `parent`, only as `:EPIC:` or only in a Breakdown (by idea or by
      spec id) get `parent` and `:EPIC:`; of two specs of one idea where one has `parent`, the other
      gets the same epic, never `none`; no spec body changes.
- [x] A spec edit changes only the two link lines; an idea write keeps `:UPDATED:`; a campaign
      write keeps `updated_at` and every other field.
- [x] No record of a live campaign is written, including a branch-only spec and the base or outbox
      copy of its spec. Other projects' checkouts are written only with `--include-checkouts`, and
      `--only` limits writes to the named kinds.
- [x] A second `--yes` run changes nothing and creates no backup.
- [x] With an unreadable source, a registered project with a missing root, or no ideas, `--yes`
      exits 1 and writes nothing.
- [x] `restore --yes` returns every unchanged file to its exact earlier bytes, also after an
      interrupted run, and leaves and reports a file edited since, with exit 1.
- [x] (post-merge) The real outbox, idea and campaign records are repaired. Check: run
      `nw links repair --only outbox,ideas,campaigns --yes`, then the same plan shows no changes.

## Test plan

- **Automated tests:** new `tests/test_links_repair.py`, with the module-level marker
  `pytestmark = pytest.mark.fast`, on a temporary store:
  - one fixture per source and per skip reason, and a conflict between spec and `:SPEC:`;
  - a spec whose only claimant fails the date rule gets nothing, not `none`;
  - a `source_request` spec never gets `source_idea: none`;
  - one-sided epic members of each form, a Breakdown line naming a spec id, and two epics for one
    member;
  - two specs of one idea, one with `parent` and one without, and an idea with no `:EPIC:`;
  - a live campaign with a branch-only spec, and one with a base and an outbox spec: none written;
  - the plan writes nothing; byte, `:UPDATED:` and `updated_at` preservation; `--only` and
    `--include-checkouts`; a second run changes nothing;
  - the refusals on unreadable sources, a missing project root and no ideas;
  - restore from the backup, after a simulated failed write, and with a later edit.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- **Manual verification:** run `uv run nw links repair --json` (plan only, never `--yes`) on the
  real data. Compare its campaign counts with 134 / 116 / 62 / 50 / 4 / 18 and with the later
  reading in Context, its spec count with 114 and its idea count with 56. Explain each difference
  under *As shipped*.
- **Regression guard:** the existing `tests/test_identity.py`, `tests/test_links_check.py`, spec
  and queue tests pass at the queue's gates.

### Test record (2026-12-26)

- `uv run pytest -q tests/test_links_repair.py tests/test_completion.py tests/test_links_check.py
  tests/test_identity.py tests/test_docs_two_pillars.py`: all passed. The affected tests were left
  to gating.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0.
- After review, tests were added to `tests/test_links_repair.py` (text output, `--only` per kind,
  records changed between plan and write, a file edited between two writes, recorded `none`,
  campaign-time date rule, unreadable sources, restore errors): 36 passed.
- Manual, `uv run nw links repair --json` on the real data (plan only, 34 s, no unreadable source):
  - Campaigns: 152 would be filled (108 from both sources, 44 from the spec only, 0 from `:SPEC:`
    only), 15 have no source, 0 conflicts. This equals the later reading in Context
    (167 = 108 + 44 + 15). It differs from 134 / 116 / 62 / 50 / 4 / 18 because that is an earlier,
    smaller store (468 campaigns, now 475 or more).
  - Internal specs: 114 missing `source_idea`, all planned (112 `none`, 2 ids), equal to the 114
    in Context. 337 missing `parent`, equal to Context: 298 planned and 39 `reused_id`.
  - Ideas: 56 without `:PROJECT:`, equal to Context: 37 planned and 19 `no_source`.
  - Also planned: 39 `:EPIC:` values, 1 outbox `source_idea` and 19 outbox `parent`. 52
    `source_idea` and 34 `parent` values in other projects' checkouts are skipped.
- A second plan on the real data with the first plan's 660 changes applied in memory only (nothing
  written) has 0 changes.

### As shipped (2026-12-26)

- The 39 internal specs skipped as `reused_id` for `parent` name a `source_idea` whose id was later
  reused by an idea that records `:EPIC:`. The date rule blocks `none` for them, so they are left
  for the split remainder to fill by hand.
- A spec `source_idea` taken from a campaign's `idea.id` must pass both the campaign-time rule and
  the spec-date rule, so no written value reads back as `reused_id_mismatch`.
- In the plan, `kind` is `internal`, `outbox`, `checkout`, `idea` or `campaign`. `checkout` follows
  `--only outbox` and is written only with `--include-checkouts`.
- A spec file with no usable front matter is listed as `unexpressible`.
- Ideas that share a spec because of a `source_idea` conflict are decided as one epic group.
- A campaign idea link counted as `spec` or `both` uses the spec's recorded value, or a planned one
  that does not merely repeat a `:SPEC:` claim. A `reused_id` campaign is counted under `none`.
- A configured internal specs directory that does not exist also counts as an unreadable source.
- The manifest has one entry per write, so a file written twice has two; `restore` groups them by
  path. A file that someone else edited between two of those writes is listed as edited since and
  left alone.
- An unreadable project directory inside the outbox also counts as an unreadable source.
- The post-merge repair has not run. `accept_postmerge` is off for this campaign, so that criterion
  is unticked and the status stays `in-progress`.

## Rollout / migration

Land the command, then run it on the real store as in *Applying it*. Undo with `nw links restore`.

## Split remainders

- Require idea and epic links in specs — after this spec. `spec_lint` and `outbox_lint` report a
  missing `source_idea` (unless `source_request` has a value) or `parent` (unless the spec is an
  epic) as an error for every status, `none` being a value; `SCHEMA.md` says so. Every writer of
  new specs writes both keys (`nw spec new` in all variants, both templates, spec writing including
  amend and split). A spec with `source_request` and no local idea omits `source_idea`: no writer or
  template substitution writes `source_idea: none` beside `source_request`. The close step and
  amend mode accept the addition of an absent link key. This repository's specs are repaired with
  `uv run nw links repair --only internal` and land with the rule, with `specs_dir` set to the
  campaign worktree's docs/specs, every planned path checked to be under the worktree before
  `--yes`, and the main checkout not read as a second project. Specs the repair skips are filled by
  hand with the reason recorded. Effects on spec review hashes and on exports are checked.

## Post-merge checks

- AC9 — passed 2026-12-26 — IDEA-1674-20261226-1a65 — run `nw links repair --only outbox,ideas,campaigns --yes`, then the same plan shows no changes. — evidence: 2026-12-26 22:39: 255 changes applied with the human's OK (ESC-0091), backup link-repair/20261227T033920Z; the same plan then showed 0 changes, 874 skipped

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
