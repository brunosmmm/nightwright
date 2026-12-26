---
id: SPEC-0683
title: "Repair old records that lack an idea, epic or project link, then require the links"
short_title: "Repair old links"
status: proposed
owner: user
created: 2026-12-26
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

`tools/spec_lint.py` does not require either link, and several writers of new specs omit them.

## Goals / Non-goals

**Goals**
- Fill every missing link that the existing records settle.
- Record a decided absence in specs where no record names a link.
- Make a missing link in a spec a lint error, without breaking spec creation or running campaigns.

**Non-goals**
- Changing a link that already has a value, including the `reused_id_mismatch`,
  `conflicting_epic` and `unresolved_*` findings of `nw links check`.
- Editing any spec's body, including epic Breakdown lines.
- Deciding the epic of an item that no record places in one.
- The rest of SPEC-0677's "Links set at creation" remainder (`nw queue add` options, the warning
  rules for new or changed specs, `nw spec reserve`), and its other remainders.

## Decision

Add `nw links repair`, which prints a plan and writes only with `--yes`, backing up every file it
changes, and `nw links restore`, which puts a backup back. It fills a link only when all sources
that name a value agree. After the repository's specs are repaired, a spec with no idea link or no
epic link is a lint error, and everything that creates a spec writes both keys.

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

- `changes`: `{kind, project, id, path, field, value, sources}`;
- `skipped`: `{kind, project, id, field, reason, candidates}`, with reason `conflict`, `no_source`,
  `reused_id`, `live_campaign`, `foreign_checkout` or `unexpressible`;
- `summary`: counts per record kind and field, and for campaign idea links the counts `both`,
  `spec`, `idea`, `none` and `conflict`.

### Sources

A candidate from an idea id counts only if it passes the date rule (`specs._pick_idea` against the
spec's `created`, or, for a campaign record used as a source, the campaign's creation time no
earlier than the idea's `:CREATED:`). Two different candidates are a `conflict`: nothing is written.

| Target | Condition | Sources | No candidate |
|---|---|---|---|
| campaign `idea` | work campaign with `spec_id` and no `idea.id`, in a terminal state | the spec's `source_idea` (or `source_request` match); ideas whose `:SPEC:` names the spec | left as is, reads `"not recorded"` |
| spec `source_idea` | no `source_idea` and no `source_request` | ideas whose `:SPEC:` names the spec; `idea.id` of the spec's campaigns | write `none` |
| spec `parent` | non-epic spec with no `parent` | epic Breakdown lines naming its idea; its idea's `:EPIC:` | write `none` |
| idea `:PROJECT:` | idea with no `:PROJECT:` | projects of its specs; `project` of its campaigns | left as is |
| idea `:EPIC:` | idea with no `:EPIC:` | `parent` of its specs; epic Breakdown lines naming it | left as is |

- A campaign in a non-terminal state is skipped as `live_campaign`.
- A campaign whose spec names a `source_idea` that fails the date rule is skipped as `reused_id`,
  even if another idea claims the spec.
- Merge and repair campaigns are not targets; they already read `"none"`.
- Members recorded on one side get the other side through the last two epic rows: `parent` and
  `:EPIC:` are filled from each other and from Breakdown lines. Breakdown text is never written.
- A `parent` or `:EPIC:` value is written only if SPEC-0677's resolution rule, applied from the
  target's project, reads it as the intended (project, epic); else `unexpressible`.
- The plan is computed to a fixed point before anything is written: `source_idea` first, then
  `:PROJECT:` and campaign ideas, then `parent` and `:EPIC:`, each step seeing the earlier planned
  values. A second run therefore has no changes.
- `none` is written only when every source was read: if `Index.unreadable` is set or no idea was
  loaded at all, `--yes` refuses with exit 1 and writes nothing.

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

### The lint rule

`spec_links.missing_links(fm)` returns the missing keys:

- `source_idea`, when neither it nor `source_request` has a value;
- `parent`, when it has no value and `kind` is not `epic`.

`none` is a value. `tools/spec_lint.py` and `outbox_lint.py` report each missing key as an error,
for every status, and name the fix (`<key>: none` or an id). `SCHEMA.md` documents the rule.

### Writers of new specs

So that the rule does not fail new work, each writes both keys, `none` when there is no value:

- `nw spec new` and `--from-idea`, internal and outbound, plain and epic (`specs.py`);
- `docs/specs/TEMPLATE.md` and `TEMPLATE-epic.md`, which gain `source_idea: none` and
  `parent: none` (epics need only `source_idea`), replaced by the real values;
- spec writing (`agentic/spec_write.py`): the brief asks for `parent: none` when the idea has no
  epic, the check requires the key, and each split part carries `parent` (the original's, else
  `none`) and `source_idea` (the original's, else `none` when it has no `source_request`).

The close step's `_normalize_spec` comparison, and spec writing in amend mode, accept the addition
of an absent `parent` or `source_idea` key, so a campaign that started before this shipped can add
it. Changing or removing an existing value is still refused.

### Applying it

1. In the implementing campaign's worktree, run `nw links repair --only internal --yes` and commit
   the front matter changes with the lint rule. An internal spec the command skips is filled by
   hand, with the value and reason recorded under *As shipped*. The campaign writes no idea,
   campaign or outbox record, and no other checkout.
2. After merge, run the plan on the real store, then
   `nw links repair --only outbox,ideas,campaigns --yes`.

## Alternatives considered

- **Leave specs without a source unfilled:** the lint error could then never be turned on. `none`
  records that no source names a link.
- **Let the spec's `source_idea` win over a different `:SPEC:` claim:** the resolver reads it that
  way, but a repair that copies the value elsewhere would be guessing between two candidates.
- **Error only for new or changed specs:** the idea asks for any spec, and the repair removes the
  old gaps.
- **Back up through git:** the outbox, ideas files and campaign states are not all in a repository.

## Acceptance criteria

- [ ] Without `--yes`, `repair` and `restore` change no file, and `repair` prints every change and
      every skip with its reason, as text and as `nw.links.repair.v1` JSON.
- [ ] Each row of the source table fills from each of its sources, writes `none` or nothing as
      stated when there is no candidate, and writes nothing on a conflict, a date-rule failure or an
      unexpressible epic.
- [ ] Members recorded only as `parent`, only as `:EPIC:` or only in a Breakdown get `parent` and
      `:EPIC:`, and no spec body changes.
- [ ] A spec edit changes only the two link lines; an idea write keeps `:UPDATED:`; a campaign
      write keeps `updated_at` and every other field.
- [ ] Non-terminal campaigns are not written, and other projects' checkouts only with
      `--include-checkouts`; `--only` limits writes to the named kinds.
- [ ] A second `--yes` run changes nothing and creates no backup.
- [ ] With an unreadable source or no ideas, `--yes` exits 1 and writes nothing.
- [ ] `restore --yes` returns every unchanged file to its exact earlier bytes, also after an
      interrupted run, and leaves and reports a file edited since, with exit 1.
- [ ] `spec_lint` and `nw spec lint` fail a spec of any status that lacks a required link key, and
      pass `none`, a `source_request` spec without `source_idea`, and an epic without `parent`.
- [ ] Specs from `nw spec new` (all variants) and from spec writing (write, amend, split) pass that
      rule, and the close step accepts the addition of an absent link key but no other change to it.
- [ ] Every spec in this repository passes `python3 tools/spec_lint.py`, and the only changes to
      specs other than this one, the templates and `SCHEMA.md` are added link lines.
- [ ] (post-merge) The real outbox, idea and campaign records are repaired. Check: run
      `nw links repair --only outbox,ideas,campaigns --yes`, then the same plan shows no changes,
      and `nw links check` reports no `missing_project` for an idea the plan could fill.

## Test plan

- **Automated tests**
  - New `tests/test_links_repair.py`, with the module-level marker
    `pytestmark = pytest.mark.fast`, on a temporary store: one fixture per source in the table and
    per skip reason; a conflict between spec and `:SPEC:`; a reused id; one-sided epic members of
    all three kinds; a chain that needs the fixed point; the plan writes nothing; byte, `:UPDATED:`
    and `updated_at` preservation; `--only` and `--include-checkouts`; a second run changes nothing;
    the refusal on unreadable sources; restore from the backup, after a simulated failed write, and
    with a later edit.
  - Extend the existing lint, outbox lint, `nw spec new`, spec writing and close step test modules
    for the rule, the writers and the addition exception. Existing fixtures that lack a link key
    gain it.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- **Manual verification:** run `nw links repair --json` (plan only) on the real data before writing
  anything. Compare its campaign counts with 134 / 116 / 62 / 50 / 4 / 18 and with the later
  reading in Context, its spec count with 114 and its idea count with 56. Explain each difference
  under *As shipped*. Then run step 1 of *Applying it* and check with `git diff --numstat` and a
  diff filter that only `source_idea:` and `parent:` lines were added.
- **Regression guard:** the existing `tests/test_identity.py`, `tests/test_links_check.py`, spec,
  queue and close tests pass at the queue's gates.

## Rollout / migration

Land the command, the writers, the close-step exception, the internal spec front matter and the lint
rule together, so the base is never failing its own lint. Then run step 2 of *Applying it*. A live
campaign whose new spec lacks a key adds it when its lint reports it. Undo with `nw links restore`
for the data records, and by reverting the merge for the repository.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
