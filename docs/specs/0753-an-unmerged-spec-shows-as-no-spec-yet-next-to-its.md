---
id: SPEC-0753
title: "Name an idea's unmerged spec in questions, messages and campaign rows instead of 'no spec yet'"
short_title: "Name an idea's unmerged spec"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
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

The names taken from the link map get a gap filler, an **unmerged overlay** kept apart from the map
itself. For an idea with **no spec in the index and no `:SPEC:`**, the overlay supplies the idea's
unmerged specs from two sources:

- spec files on local branches not merged into the checkout's `HEAD`, matched by front matter
  `source_idea`;
- live spec-number reservations that name the idea.

The names functions of the link map use it only where they would otherwise say the idea has no spec.
An idea with a spec in the index or a `:SPEC:` is named as before. The overlay has its own signature
and cache, and refreshing it never rebuilds the link map. Nothing else is stored.

## Design

### Finding unmerged specs (`src/nightwright/spec_numbers.py`)

Read-only functions that take no lock and write nothing:

- `unmerged_heads(specs_dir)`: the `HEAD` sha, and `(ref, sha, commit time)` from one
  `git for-each-ref --no-merged=HEAD refs/heads/`, skipping `nw/<campaign>` branches of campaigns
  that have a state (a live one is already read through its worktree; an abandoned one must not name
  a spec).
- `unmerged_specs(specs_dir, head_sha, heads)`: `(spec_id, front matter)` for each spec id that a
  head holds and `HEAD`'s tree does not. It lists the trees in one batch (`_read_trees`), picks one
  file per id by the rule below and reads only those blobs, in one `git cat-file --batch`.
  `*.contract.md` files are skipped.
- `peek_reservations(cfg, specs_dir)`: the reservations stored under that spec directory's key,
  without pruning them.

A spec directory that is not in a git repository, a failing git command, an unreadable blob or a bad
reservation store yields nothing for that source. It does not raise and does not mark the map
`unreadable`.

### Matching an idea

The spec directories are those `Index` reads for the internal project and each registered project.

- A branch spec belongs to the idea named by its `source_idea` (ids compared with `_canon`); its date
  is its `created`.
- A reservation belongs to the idea in its `idea` field, else to the single distinct `IDEA-n` in its
  `note`; its date is the day of its `at`. A note naming two ideas, or only a campaign id
  (`IDEA-n-date-suffix`), names none. Reservations with a `campaign` are skipped (the campaign state
  carries the number).
- A candidate is dropped when its spec id is already in `links["specs"]` for that project, so the
  checkout wins over a stale branch or reservation.
- A candidate is dropped unless the named heading's `created` in the map entry is on or before the
  candidate's date (the rule of `_idea_predates_spec`; a missing date fails it), so a reused idea id
  does not take an old spec.
- **Order:** each `(project, spec_id)` is listed once. When heads disagree on its front matter, the
  head with the newest commit wins (equal times: first ref name). Reservations are used only for an
  idea that has no matching branch spec. Within one source, the highest number comes first.
- `nw spec reserve --from-idea` now stores the idea's id in the new optional `idea` field of the
  reservation record. Today it stores no idea unless `--for` also names it.

### The overlay (`src/nightwright/identity.py`)

`_build_links`, `_links_signature`, `_holds`, `_LINKS_CACHE_SCHEMA` and `identity-links.json` do not
change, and neither do `links["specs"]` and `Index.specs`.

- A new overlay function returns the candidates by idea id. Its own signature covers, for each spec
  directory, the path, the `HEAD` sha and the `unmerged_heads`, plus the reservation store file. A
  change recomputes only the overlay, never `_build_links`. It is cached in memory and in
  `<data_dir>/cache/identity-unmerged.json` (atomic write, none in a persona run). Finding the spec
  directories uses the project registry and lists or reads no spec file.
- `link_map` returns the map with one more top-level key, `unmerged`, without changing the memoized
  or cached map:
  - after the signature check or a rebuild (`known` is None or not in the cache), with the overlay
    brought up to date;
  - when `known` is an idea answered from the cached map and its entry, or an older heading's, has no
    `specs` and no `spec`: only the overlay is refreshed and the cached map is returned, with no
    signature check and no rebuild;
  - otherwise (a known spec, or an idea that has a number) the overlay is not touched and no git
    command runs.
- `names_of_idea`: the heading is chosen as today (`carrier`, `older`); with no `specs` and no
  `spec`, return one name per candidate that passes the rules above.
- `names_of_campaign`: with no `spec_id` in the state and an idea that has no `specs` and no `spec`,
  use the first such candidate.
- `names_of_wait` needs no change (it falls back to `names_of_idea`).

As today, a message answered from the cached map does not see a spec merged since the map was built;
the next screen that checks the signature does.

No page or formatter changes: `worknames` and `worknames.js` already print what `identity` carries.

## Alternatives considered

- **Reservation only** — pruned at the first commit, so it misses the case that was seen.
- **Put unmerged specs in the link map and its signature** — any commit on an unmerged branch would
  rebuild the whole map, and naming a spec-less idea would have to run the full signature check, also
  on message paths under the campaign lock (SPEC-0693).
- **Scan the worktrees' working trees** — the repository had 171 worktrees on 2026-12-27; listing
  every spec directory on each overlay check costs too much. Committed specs are on branches, and
  uncommitted ones are reserved.
- **Add unmerged specs to `Index.specs`** — would change waits, epic membership and link checks on
  the strength of unmerged work.
- **Store the number on the escalation when it is asked** — does not fix existing records or a spec
  written after the question.

## Acceptance criteria

- [x] An escalation without a campaign, with an idea and no `spec_id`, whose idea has a spec only on
      an unmerged local branch, is named `IDEA-n / SPEC-n` in `nw escalations show`, in its message
      text and in the dashboard row's `identity.spec_id`.
- [x] The same holds for an idea whose only trace is a live reservation made with `--for` naming it,
      or with `--from-idea`.
- [x] A terminal campaign row and a "waiting on" entry for such an idea show the spec number.
- [x] An escalation that carries its own `spec_id` shows that number, whatever branches and
      reservations say.
- [x] An idea with a merged spec or a `:SPEC:` is named as before, even with another spec of it on
      an unmerged branch.
- [x] A branch spec whose id exists in the checkout, a spec on the `nw/<campaign>` branch of an
      abandoned campaign, a reservation naming two ideas and a spec older than a reused idea id's
      current heading name nothing.
- [x] After a map was cached with no number for the idea, committing the spec on a branch or
      reserving a number makes the next `worknames.message_names` call name it.
- [x] Naming an idea that has no spec, after an org or spec file changed, returns from the cached
      map without calling `_build_links`.
- [x] A commit on an unmerged branch that touches no spec file causes no `_build_links` call.
- [x] A spec present on two unmerged branches is named once, matched by the `source_idea` of the
      branch with the newest commit, and an idea with both a branch spec and a higher reserved number
      is named by the branch spec.
- [x] `identity.Index.of_idea` and `nw links check` give the same result with and without the
      unmerged branch.
- [x] A spec directory outside git, or a corrupt reservation store, leaves names as before and
      raises nothing.

## Test plan

- **Automated tests:** new module `tests/test_unmerged_spec_names.py`, with
  `pytestmark = pytest.mark.fast`, over a temporary git repository, data dir and org file. It covers
  every acceptance criterion: the ESC-0093 shape (branch spec, question with `--idea` only) through
  `escalations` naming and the dashboard `identity` annotation; reservation via `--for` and
  `--from-idea`; campaign row and wait entry; each excluded case; overlay staleness; duplicate
  branches and source precedence; unchanged `of_idea` and `check()`; non-git directory and corrupt
  store. A spy on `_build_links` asserts no call when a spec-less idea is named after an org or spec
  file changed, and after a commit that touches no spec file.
- **Affected existing tests:** `tests/test_identity.py`, `tests/test_spec_numbers.py`,
  `tests/test_work_names_messages.py`, `tests/test_work_names_everywhere.py` and
  `tests/test_dashboard_identity.py` pass.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** in the real checkout, pick an idea with no `:SPEC:`, reserve a number with
  `uv run nw spec reserve --from-idea IDEA-n`, confirm with `uv run nw escalations show` on a
  question about that idea (or the dashboard question bar) that both numbers appear, then
  `uv run nw spec release` it. With no org or spec file changed in between, confirm that the
  reservation and the release leave the modification time of `<data_dir>/cache/identity-links.json`
  unchanged, while `identity-unmerged.json` is rewritten by the next screen.
- **Regression guard:** the existing name tables in the tests above are unchanged.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_unmerged_spec_names.py tests/test_identity.py
  tests/test_spec_numbers.py tests/test_work_names_messages.py tests/test_work_names_everywhere.py
  tests/test_dashboard_identity.py tests/test_work_names.py`: 227 passed. The wider affected tests
  were left to gating.
- `python3 tools/test_tiers.py --check`: exit 0.
- Manual verification, run from the campaign worktree against the real repository and its branches,
  with a temporary data dir and org file instead of the user's (a campaign run does not write them):
  IDEA-1732 was named `IDEA-1732 / SPEC-0713` from its unmerged branch; `spec reserve --from-idea`
  named the new number and `spec release --yes` removed it; `identity-links.json` kept its
  modification time while `identity-unmerged.json` was rewritten. Names were read with
  `worknames.message_names`; `nw escalations show` is covered by the automated tests.
- Read-only timing with the real config (6 spec directories): 0.40 s to build the overlay, 0.06 s
  to check an unchanged one.
- After the first gate, which failed on those tests: the changed test files, the four it listed and
  every user of `without_names_files`: 347 passed, 1 skipped.
- After review: the duplicate-branch test now gives the newer commit the later ref name (checked
  to fail when commit time is ignored), with cases added for equal commit times, a missing or
  same-day `created`, a released reservation and a corrupt store beside a branch spec.
  `tests/test_unmerged_spec_names.py`: 30 passed.

### As shipped

- `unmerged_heads(specs_dir, has_state=...)` takes the campaign check as an argument.
- A candidate of a reused idea id goes to one heading only, the newest created on or before its
  date, so an older heading does not also take the newer one's spec.
- A branch spec without a `source_idea` does not hide a reservation of the same number.
- Names taken from the overlay carry `unmerged: true`. The dashboard uses it to ask the resolver
  for the row's `epic` and `waits` by idea, not by a spec id the index does not hold
  (`agentic/dashboard/identity_doc.py`).
- The tests that assert a build writes nothing under the data dir now exempt
  `cache/identity-unmerged.json`, as they already exempted `identity-links.json`
  (`tests/identity_fixtures.py`, `test_dashboard_campaign.py`, `test_tui_digest_tab.py`,
  `test_roadmap_view.py`).

## Split remainders

- IDEA-1823 — Ideas page, ideas tab and roadmap name an idea's unmerged spec — these read `identity.Index` or the
  idea's `:SPEC:` directly, not the link map, and still say "no spec yet" for such an idea
  (needs: this).

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
