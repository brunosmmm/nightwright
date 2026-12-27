---
id: SPEC-0753
title: "Name an idea's unmerged spec in questions, messages and campaign rows instead of 'no spec yet'"
short_title: "Name an idea's unmerged spec"
status: proposed
owner: user
created: 2026-12-27
source_idea: IDEA-1805
parent: none
kind: feature
---

## Context

On 2026-12-27 the question bar of ESC-0093 read `IDEA-1732 / no spec yet`, while the question itself
named SPEC-0713. That spec existed, committed on the local branch `worktree-agent-abe916fd4bde1d7d6`
with `source_idea: IDEA-1732`, and was not merged.

The record has `idea_id: IDEA-1732`, no campaign and `spec_id: null`, so its name comes from the
link map (`identity.link_map`, then `names_of_idea`). The map is built from `identity.Index`, which
reads specs from the configured checkouts, the outbox and the worktrees of live campaigns. A spec
written by an agent outside the queue is in none of these, and the idea had no `:SPEC:`.

The idea suggests the spec reservation (`nw spec reserve --for`) or the question's own spec field as
the source of the number:

- The question's `spec_id` already wins over the links (`worknames.record_names`). ESC-0093 had none.
- A reservation is pruned once its number is committed on a branch (`spec_numbers._prune`). It
  covers a spec that is reserved and not yet committed, and it would not have covered ESC-0093.

So the committed branch has to be read too.

## Goals / Non-goals

**Goals**
- An idea whose only spec is unmerged is named `IDEA-n / SPEC-n` wherever the name comes from the
  link map: questions, messages, terminal campaign rows, "waiting on" entries and the dashboard rows
  that carry `identity`.
- Both sources count: a spec committed on an unmerged local branch, and a live reservation that
  names the idea.
- Existing records such as ESC-0093 get the number without being rewritten.

**Non-goals**
- Changing what counts as delivered. `identity.Index`, and so waits being met, epic membership,
  `nw links check`, `nw links repair` and the resolver records of `--json` documents, ignores
  unmerged branches and reservations as before.
- Parsing spec numbers out of a question's text.
- Writing `:SPEC:` on the idea or `spec_id` on an escalation record.
- Remote-tracking branches: a branch that exists only on another host or a remote is not read.

## Decision

The link map gets a gap filler. For an idea with **no spec in the index and no `:SPEC:`**, it records
the idea's unmerged specs, found in this order of authority:

1. spec files on local branches not merged into the checkout's `HEAD`, matched by front matter
   `source_idea`;
2. live spec-number reservations that name the idea.

The names functions of the link map use that list only where they would otherwise say the idea has
no spec. An idea with a spec in the index or a `:SPEC:` is named as before. The result is computed at
display time and stored nowhere but the link cache.

## Design

### Finding unmerged specs (`src/nightwright/spec_numbers.py`)

Two read-only functions that take no lock and write nothing:

- `unmerged_heads(specs_dir)`: `[(ref, sha)]` from one
  `git for-each-ref --no-merged=HEAD refs/heads/`, skipping `nw/<campaign>` branches of campaigns
  that have a state (a live one is already read through its worktree; an abandoned one must not name
  a spec).
- `unmerged_specs(specs_dir, heads, have_ids)`: the spec files of those heads whose spec id is not in
  `have_ids`, as `(spec_id, front matter)`. It lists the trees in one batch (`_read_trees`) and reads
  only the remaining blobs, in one `git cat-file --batch`. `*.contract.md` files are skipped.

`have_ids` makes the checkout win: a stale branch cannot rename or replace a spec that is already
there.

A third, `peek_reservations(cfg, specs_dir)`, returns the reservations stored under that spec
directory's key without pruning them.

A spec directory that is not in a git repository, a failing git command, an unreadable blob or a bad
reservation store yields nothing for that source. It does not raise and does not mark the map
`unreadable`.

### Matching an idea

The spec directories are those `Index` already reads for the internal project and each registered
project.

- A branch spec belongs to the idea named by its `source_idea` (ids compared with `_canon`), if
  `_idea_predates_spec` accepts the heading, so a reused idea id does not take an old spec.
- A reservation belongs to the idea in its `idea` field, else to the single distinct `IDEA-n` in its
  `note`. A note naming two ideas, or only a campaign id (`IDEA-n-date-suffix`), names none.
  Reservations with a `campaign` are skipped (the campaign state carries the number). A reservation
  whose id is in the index or was found on a branch is skipped.
- `nw spec reserve --from-idea` now stores the idea's id in the new optional `idea` field of the
  reservation record. Today it stores no idea unless `--for` also names it.

Several unmerged specs of one idea are all listed, highest number first, so single-name surfaces show
the newest.

### Link map (`src/nightwright/identity.py`)

- `_build_links` adds `"unmerged": [[project, spec_id], …]` to each idea entry (older headings of a
  reused id included). It is empty when the entry has `specs` or `spec`. `links["specs"]` and
  `Index.specs` are not changed.
- `names_of_idea`: with no `specs` and no `spec`, return one name per `unmerged` pair.
- `names_of_campaign`: with no `spec_id` in the state and an idea that has no `specs` and no `spec`,
  use the first `unmerged` spec.
- `names_of_wait` needs no change (it falls back to `names_of_idea`).
- `_links_signature` also covers each spec directory's `unmerged_heads` and the reservation store
  file, so a new commit or reservation rebuilds the map. `_LINKS_CACHE_SCHEMA` goes to
  `nw.identitylinks.v3`.
- `_holds`, for an idea id, is true only when the cached entry has `specs`, `spec` or `unmerged`.
  An idea cached without a number therefore goes on to the signature check, so a message sent after
  the spec was committed names it. Unchanged files still cost no rebuild.

No page or formatter changes: `worknames` and `worknames.js` already print what `identity` carries.

## Alternatives considered

- **Reservation only** — pruned at the first commit, so it misses the case that was seen.
- **Scan the worktrees' working trees** — the repository had 171 worktrees on 2026-12-27; listing
  every spec directory on each signature check costs too much. Committed specs are on branches, and
  uncommitted ones are reserved.
- **Add unmerged specs to `Index.specs`** — would change waits, epic membership and link checks on
  the strength of unmerged work.
- **Store the number on the escalation when it is asked** — does not fix existing records or a spec
  written after the question.

## Acceptance criteria

- [ ] An escalation without a campaign, with an idea and no `spec_id`, whose idea has a spec only on
      an unmerged local branch, is named `IDEA-n / SPEC-n` in `nw escalations show`, in its message
      text and in the dashboard row's `identity.spec_id`.
- [ ] The same holds for an idea whose only trace is a live reservation made with `--for` naming it,
      or with `--from-idea`.
- [ ] A terminal campaign row and a "waiting on" entry for such an idea show the spec number.
- [ ] An escalation that carries its own `spec_id` shows that number, whatever branches and
      reservations say.
- [ ] An idea with a merged spec or a `:SPEC:` is named as before, even with another spec of it on
      an unmerged branch.
- [ ] A branch spec whose id exists in the checkout, a spec on the `nw/<campaign>` branch of an
      abandoned campaign, a reservation naming two ideas and a spec older than a reused idea id's
      current heading name nothing.
- [ ] After a map was cached with no number for the idea, committing the spec on a branch or
      reserving a number makes the next `worknames.message_names` call name it.
- [ ] `identity.Index.of_idea` and `nw links check` give the same result with and without the
      unmerged branch.
- [ ] A spec directory outside git, or a corrupt reservation store, leaves names as before and
      raises nothing.

## Test plan

- **Automated tests:** new module `tests/test_unmerged_spec_names.py`, with
  `pytestmark = pytest.mark.fast`, over a temporary git repository, data dir and org file. It covers
  every acceptance criterion: the ESC-0093 shape (branch spec, question with `--idea` only) through
  `escalations` naming and the dashboard `identity` annotation; reservation via `--for` and
  `--from-idea`; campaign row and wait entry; each excluded case; cache staleness; unchanged
  `of_idea` and `check()`; non-git directory and corrupt store.
- **Affected existing tests:** `tests/test_identity.py`, `tests/test_spec_numbers.py`,
  `tests/test_work_names_messages.py`, `tests/test_work_names_everywhere.py` and
  `tests/test_dashboard_identity.py` pass.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** in the real checkout, pick an idea with no `:SPEC:`, reserve a number with
  `uv run nw spec reserve --from-idea IDEA-n`, confirm with `uv run nw escalations show` on a
  question about that idea (or the dashboard question bar) that both numbers appear, then
  `uv run nw spec release` it. Note the time of the first and second `nw queue list` after it, to
  confirm only the first rebuilds the map.
- **Regression guard:** the existing name tables in the tests above are unchanged.

## Split remainders

- Ideas page, ideas tab and roadmap name an idea's unmerged spec — these read `identity.Index` or the
  idea's `:SPEC:` directly, not the link map, and still say "no spec yet" for such an idea
  (needs: this).

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
