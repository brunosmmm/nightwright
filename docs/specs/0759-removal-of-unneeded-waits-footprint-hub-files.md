---
id: SPEC-0759
title: "Removal of unneeded waits: footprint, hub files, drop_wait and apply"
short_title: "Remove unneeded waits"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling]
depends_on: [SPEC-0741, SPEC-0744, SPEC-0749, SPEC-0751, SPEC-0757]
source_idea: IDEA-1830
parent: SPEC-0651
---

## Context

[SPEC-0741](./0741-queue-order-suggestions-from-known-facts-in-the.md) only suggests added waits. On
2026-12-25 four campaigns were chained one after another although two pairs could run side by side,
and nothing in nw can say so.
[SPEC-0757](./0757-order-scout-and-removal-of-unneeded-waits.md) built the estimates that can: the
order scout caches the files of each campaign and, per waiting pair, whether one needs the other. No
rule reads them yet.

## Goals / Non-goals

**Goals**
- Suggest removing a wait that nothing needs, and apply it on a person's (or the conductor's) command.
- Never lose a wait that is still needed, directly or indirectly.
- When the facts cannot show that two campaigns are independent, leave the wait.

**Non-goals**
- Mode `auto` and undo (IDEA-1793), and the dashboard (IDEA-1792).
- Removing a `depends_on` edge: that is the spec's own statement.
- The scout itself (calls, cache, spending): built by SPEC-0757. Only its `auto` default and the pairs
  it is asked change here.
- A change to the `incomplete_prereq` and priority rules.

## Decision

`ordering.py` gets a footprint per campaign and the rule `drop_wait`. It removes an `after` wait only
when every pair of campaigns that would stop waiting has known disjoint footprints and a `needs`
verdict of `no`, and it keeps still needed indirect prerequisites as direct waits. `nw queue order
apply` makes the removal and the additions in one edit. The scout's tick calls are on by default,
since a rule now reads the answers.

## Design

### 1. Facts

`ordering_facts.gather` also gives:

- `scout_files` per live campaign: the cached files for its current text key, else null;
- `needs`: the cached `yes|no|unsure` verdicts for current text keys, per directed pair of campaign
  ids;
- `waits` per live campaign: for each `after` entry, the refs of the work it still waits for. It is
  empty when `queue.after_whys` returns nothing. Otherwise it holds the ref itself when that work is
  not built, and for an idea wait also each filed, unbuilt part split off its spec, and theirs in
  turn (SPEC-0744): `split_parts.of_spec(...).open` for a merged campaign, the filed lines (idea and
  spec) of the worktree spec's `## Split remainders` before the merge.
  The parts follow `split_parts.holds`: none when X (the waiter) is itself in the split's `family`,
  and never a part that waits for X, directly or through other work. A campaign has no edge to
  itself. Both sources apply these exclusions; `split_parts` gives the held parts to `holds` and to
  the facts from one function, so the two cannot differ.

The cache is read with `ordering_scout.load`, without lock, call or write, also when the scout is
off. An unreadable cache gives no files and no verdicts, and the problem is named.

`agentic.ordering.scout.auto` now defaults to **true** (amends SPEC-0757 §1). The runner tick then
spends up to `daily_usd` (1.0 per day) on its own in projects with mode `suggest`; `auto: false`
turns that off.

### 2. Footprint and hub files

Diff files (branch diff), spec files (`named`) and scout files (`scout_files`) are each filtered:
`docs/specs/`, `docs/LEDGER.md`, the project's `regenerate` paths and hub files are dropped. A **hub
file** is one in the diff, spec or scout files of more than three live campaigns of the project.
`added` is filtered as before.

A **build is finished** when the campaign's state is `GATING`, `TRIAGING`, `REVIEWING`,
`DIVERGENCE_TRIAGE`, `CLOSING` or `HANDED_OFF`. For `WAITING` the state read is
`waiting.resume_to`, and for `PARKED` it is `park.resume_to`. A campaign sent back to
`IMPLEMENTING` is unfinished again.

| Build | Footprint files | Known when |
|---|---|---|
| not finished | union of diff, spec and scout files | a spec or scout file is left |
| finished | diff files | a diff file is left |

So a partial diff alone, or an empty set, is **unknown**.

The SPEC-0741 **shared file** rule intersects these footprint files, known or not: an overlap seen in
a partial diff is still an overlap. Only removal needs a known footprint. *Needs a file* (`named`
against `added`) is unchanged.

### 3. The wait graph

`ordering.wait_graph` (pure) has an edge X → Y for each unmet wait of X: the campaigns that the refs
in `waits` resolve to, and the campaigns of X's `depends_on` ids that are not merged. A ref with no
campaign (a part not queued, an abandoned or unknown prerequisite) stays a node `ref:<id>`. A met
wait gives no edge, and `after` gives none for the kinds in `NO_WAIT_KINDS`.

`ordering.wanted` (the scout's pairs) uses this graph, so split parts are asked too. The graph of the
other SPEC-0741 and SPEC-0749 rules is unchanged.

### 4. Rule `drop_wait`

A candidate is an `after` entry e of a `QUEUED` campaign T (mode `suggest`, not in `NO_WAIT_KINDS`)
that leads to at least one node and to none that T's `depends_on` also names.

A pair (X, Y) is **free** when both are live campaigns of one project, both footprints are known and
disjoint, `needs` for (X, Y) is `no`, and X's text does not name Y as a split remainder
(`incomplete_prereq` would ask for that wait again).

1. Remove e's edges from T, keeping edges that another entry or `depends_on` also gives.
2. **Lost** pairs are all (X, Y) where X waited for Y, directly or indirectly, before and not after.
   This covers campaigns that wait through T.
3. For a lost pair that is not free, Y is added as a direct wait of T and the lost pairs are computed
   again. There is no suggestion when Y is a direct node of e, is not a live campaign, waits for T,
   or is one a person removed from T (`edit_locked(..., "add_wait")`).
4. Added waits that another added wait already implies are left out. There is no suggestion when no
   pair is lost.

There is also no suggestion when removing e, before any addition, loses a pair (X, Y) that went
through an idea wait (e or a later one) to an unmerged campaign Y whose worktree spec's
`## Split remainders` has an unfiled line (no reference, also after `remainders.json`): that part has
no footprint and would join the wait once filed.

The result has `rule: "drop_wait"`, `target: T`, `other: <e's ref>` and
`edit: {"drop_wait": {"campaign": T, "ref": <ref>, "add": [<campaign id>, …]}}`. Additions are
campaign ids, so an added wait holds for that work only. The reason names what is removed and what T
keeps waiting for. `locked` is `provenance.locked(e)`: a person set the wait. `never_automatic` is
false. The id's deciding facts are the sorted additions only, so another removal elsewhere does not
change the id of a removal that stays valid. Dismissed ids are left out as for other results. In
`compute` the removals come after the added waits and before the priority suggestions; a removal does
not loosen the cycle check of the added waits.

### 5. Estimate

`schedule(priorities, waits, removed)` also takes `{campaign: {campaign ids}}` to drop from the job's
`after` before adding `waits`. For `drop_wait`, `removed` holds the nodes of e that no other entry of
T holds, and `waits` the additions. `estimate` follows SPEC-0749 §4 (chain of T), null when unknown.

### 6. `list` and `apply`

`list` prints under a removal the command
`nw queue after <T> --remove <ref> [--add <id>]…`, and marks a locked one. When it shows more than
one removal it says to run `list` again after each: two removals that are safe one at a time can
together lose a needed wait.

`apply` accepts the `drop_wait` edit:

- removal and additions are one `queue.plan_after(add=…, remove=[ref])` and `queue.apply_after`, under
  the item lock, with the actor, `why` and `for_human` of SPEC-0751;
- after any wait edit (added or removed) in the same run, results are computed again before the next
  removal. An id that is no longer computed is reported as skipped (`no longer safe after an earlier
  edit`). With `--yes` the facts are gathered again; a dry run applies the edits to the facts in
  memory (`ordering.with_edit`, pure), so it reports what `--yes` would do;
- without named ids a locked removal is skipped, and the lock of the entry is read again under the
  item lock.

The record, events, `dismiss` and `stats` of SPEC-0751 take the new rule as it is.

## Alternatives considered

- **Refuse a removal when an indirect prerequisite is still needed** — on a chain, that keeps nearly
  every wait after the first.
- **Treat a partial diff as the footprint** — a campaign that has written only its spec would look
  independent of everything.
- **Compare direct pairs only** — removing one link would silently release campaigns further down.
- **Apply all removals from one computation** — two safe removals can together lose a needed wait.
- **Leave the shared-file rule on diff and spec files** — the two rules would read different
  footprints, and `add_wait` could put back a wait that `drop_wait` had just removed.

## Acceptance criteria

- [x] Facts carry the cached scout files and `needs` verdicts of the current texts only, without a
      model call or a write; `agentic.ordering.scout.auto` defaults to true and `false` stops tick
      calls.
- [x] Spec, ledger, `regenerate` and hub files are in no footprint; a file in more than three live
      campaigns (diff, spec or scout) is a hub.
- [x] A footprint follows the table of Design §2: a diff of only spec and ledger, a partial diff
      alone and an empty set are unknown; after a build it is the diff.
- [x] The shared-file rule uses these footprint files.
- [x] `drop_wait` is suggested only for an `after` wait of a `QUEUED` campaign that is not also in
      `depends_on`, and only when every lost pair, direct, indirect or through the target, is free.
      An unknown footprint, an overlap, a missing, `yes` or `unsure` verdict, or two projects keep
      the wait.
- [x] A still needed indirect prerequisite is added as a direct wait; one a person removed is never
      added, and then nothing is suggested.
- [x] A wait on an idea is compared with its unbuilt split parts, and the scout is asked about them.
      As in the real wait, a waiter that is a part of the split has no edge to the parts, no waiter
      has an edge to a part that waits for it, and no campaign has an edge to itself.
- [x] An unfiled split remainder of an unmerged prerequisite, reached through an idea wait that the
      removal would lose, keeps the wait.
- [x] A removal of a wait a person set is marked `locked` and applied only when its id is named.
- [x] `apply` removes and adds in one edit and computes again before a later removal; a dry run
      reports the same outcome.
- [x] After a removal is applied, neither `add_wait` nor `incomplete_prereq` suggests it back on
      unchanged facts.
- [x] A removal has the SPEC-0749 estimate, and `list` prints its command.
- [x] The 2026-12-25 fixture ends with these `after` lists, in chain order: none (IDEA-1627); none
      (IDEA-1628); the idea wait `IDEA-1628` (IDEA-1629, kept); a campaign wait on IDEA-1628's
      campaign (IDEA-1606, added). Its
      schedule runs IDEA-1627 with IDEA-1628, then IDEA-1629 with IDEA-1606.

## Test plan

- **Automated tests:**
  - `tests/test_order_drop_wait.py` (new, `pytestmark = pytest.mark.fast`): the footprint table,
    including a diff of only spec and ledger, and each state including `WAITING` and `PARKED`; hub and
    `regenerate` files, a hub made by scout files; the shared rule; every reason to keep a wait; a
    pair lost downstream of the target; added indirect waits, the person-removed one, implied
    additions; `depends_on` and met waits; idea waits with split parts, queued and not; a waiter that
    is a part of the split and a part that waits for the waiter (no edge and no addition, before and
    after the merge); an unfiled remainder of an unmerged prerequisite, direct and further along the
    chain (the wait is kept); a split part the text names; `locked`; stable ids and dismissal; `with_edit`; two removals that are safe
    alone and not together; no wait suggested back on the facts after a removal; estimate with removals
    and unknown duration.
  - The 2026-12-25 replay in the same module, from `tests/fixtures/order_20261225.json`. The fixture
    states by hand: the original chain in order (IDEA-1627, IDEA-1628, IDEA-1629, IDEA-1606, each
    after the one before; the records keep only the corrected lists), disjoint files per campaign,
    the `needs` verdicts (IDEA-1629 and IDEA-1606 need IDEA-1628 only; every other pair `no`), 2
    slots with equal durations, and the resulting `after` lists, in chain order: none; none; the idea
    wait `IDEA-1628` (IDEA-1629, kept); a campaign wait on IDEA-1628's campaign (IDEA-1606, added).
    It asserts the two suggestions, the lists after applying both, and the two pairs in the schedule.
  - `tests/test_order_drop_wait_integration.py` (new, `pytestmark = pytest.mark.integration`): a
    temporary data dir and repo with the fixture queued and the scout cache written; `list` shows the
    two removals and their commands and writes nothing and calls no model; `apply` as a dry run and
    with `--yes` (locked waits only with named ids), provenance and `after_removed` recorded, one edit
    per campaign; a second removal made unsafe by the first is skipped; the printed command runs.
  - `tests/test_order_scout.py` and `tests/test_order_scout_integration.py`: the new default of
    `auto`, `auto: false`, and the pairs through split parts. Existing tick tests that must make no
    call set `auto: false`.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** on the live queue run `uv run nw queue order scout` and then
  `uv run nw queue order list`. Check each removal by hand against the two specs, and record the
  suggestions and whether each was right here. With no removal shown, record that and why the chained
  pairs are kept. Do not apply.
- **Regression guard:** the existing ordering tests (`tests/test_order_suggestions*.py`, the
  SPEC-0749 and SPEC-0751 ones), the split part and forecast tests and the runner tick tests pass.
  Expectations change only where this spec changes the footprint or the `auto` default.

### Test record (2026-12-27)

- `uv run pytest -q` over `test_order_drop_wait.py`, `test_order_drop_wait_integration.py`,
  `test_order_suggestions.py`, `test_order_suggestions_integration.py`, `test_order_scout.py`,
  `test_order_scout_integration.py`, `test_order_priority.py`, `test_order_provenance.py`,
  `test_split_parts.py`, `test_orders.py`, `test_waits_tick_integration.py`,
  `test_agentic_config_reload.py`, `test_forecast.py`, `test_agentic_split.py`,
  `test_agentic_split_queue.py` and `test_idea_ordering.py`: 551 passed. The affected-test
  selection and the full suite were left to gating.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- Manual, on the live queue: `uv run nw queue order scout` made 3 calls ($0.027) and stored 19
  file lists and 46 `needs` verdicts. `uv run nw queue order list` then showed two `add_wait`
  suggestions, one shared-file notice and **no removal**. There was no candidate:
  none of the 12 `QUEUED` campaigns had an `after` entry, and the only two entries on live
  campaigns were on `IMPLEMENTING` ones and already met. So no chained pair was kept, and no
  removal could be judged against its specs on live data. Nothing was applied.

### Test record (2026-12-27, after review)

- Added tests for a met and an unmet `depends_on` through `gather`, the split parts of an unmerged
  prerequisite read from its worktree and split record, `resume_to` of `WAITING` and `PARKED`,
  `with_edit` on a split idea, the recomputation after an added wait, and a wait a person sets
  between computation and apply.
- `uv run pytest -q` over `test_order_drop_wait.py`, `test_order_drop_wait_integration.py`,
  `test_order_suggestions.py`, `test_order_suggestions_integration.py`, `test_order_scout.py`,
  `test_order_scout_integration.py`, `test_order_priority.py` and `test_split_parts.py`: 284 passed.
  The affected-test selection was left to gating.

### Test record (2026-12-27, after the gate)

- With `auto` on by default a runner tick journals `ordering_scout` records, so the two scout kinds
  are now declared in `schemas.RUNNER_KINDS`. The scout tests count only their own threads.
- `uv run pytest -q` over `test_agentic_logs.py`, `test_order_scout_integration.py` and
  `test_order_scout.py`: 48 passed. The affected-test selection was left to gating.

### As shipped (2026-12-27)

- The unfiled-remainder rule reads "through an idea wait" broadly: the wait is kept when the
  unmerged campaign with the unfiled line is reached from any idea wait on the lost path, not only
  through the last link.
- `ordering.with_edit` gives an added wait in a dry run the ref and the filed, unbuilt idea and
  spec remainders that the facts hold (`remainders`, `spec_parts`). It does not follow the split of
  a part that is already built, which `--yes` does when it gathers again.
- The facts give `dep_waits`, the `depends_on` ids that admission's own rule (`queue._dep_blocker`)
  holds unmet; only those are edges of the wait graph. An `after` entry that leads to anything
  `depends_on` names, met or not, is still no candidate.
- `ordering.wait_graph` reads facts without `waits` (hand-built ones) as each `after` ref waiting
  for itself while its campaign is not merged.
- The split-part exclusions are tested in `tests/test_order_drop_wait.py` through
  `split_parts.waited`, with real idea and spec files.

## Rollout / migration

No data migration. After the merge the runner starts scout calls in `suggest` projects, within the
daily limit. Suggestions change no wait until someone applies them.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; the manual check performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated.

## Open questions

None.
