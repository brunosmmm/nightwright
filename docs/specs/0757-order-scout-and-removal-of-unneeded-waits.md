---
id: SPEC-0757
title: "Order scout and removal of unneeded waits"
short_title: "Order scout and unneeded waits"
status: proposed
owner: user
created: 2026-12-27
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling]
depends_on: [SPEC-0741, SPEC-0749, SPEC-0751]
source_idea: IDEA-1791
parent: SPEC-0651
---

## Context

[SPEC-0741](./0741-queue-order-suggestions-from-known-facts-in-the.md) suggests added waits from
known facts, [SPEC-0749](./0749-queue-order-priority-rules-and-time-estimate.md) adds priorities and
a time estimate, and [SPEC-0751](./0751-apply-dismiss-stats-and-tick-events-for-queue.md) records and
applies suggestions. None can say that a wait is not needed. The epic
[SPEC-0651](./0651-nw-scheduling.md) asks for exactly that: on 2026-12-25 four campaigns were chained
one after another although two pairs could run side by side.

The known facts cannot show that two campaigns are independent. A queued campaign often has no diff
and its text names few files, and nothing says whether one needs the other's result.

## Goals / Non-goals

**Goals**
- A cheap read-only model pass (the **scout**) estimates the files of a campaign and whether one
  campaign needs another.
- Suggest removing a wait only when nothing that loses it shares a file or needs the other.
- Bound what the scout spends per day.
- The chain of 2026-12-25 yields the two pairs.

**Non-goals**
- Queue order suggestions from known facts, priority rules, apply and dismiss: part of the split of
  SPEC-0669 (built by SPEC-0741, SPEC-0749, SPEC-0751).
- The dashboard (IDEA-1792) and mode `auto` with undo (IDEA-1793): part of the split of SPEC-0669.
- New added waits from the scout's `needs` verdicts.
- Scout calls through the `cursor` or `pi` runner.

## Decision

A new module `agentic/ordering_scout.py` asks a cheap model, with no tools, for the files of each
campaign and for `needs` verdicts on waiting pairs, caches the answers under the texts they were
made from, and stops at a daily limit. `ordering.py` stays pure and gains the rule `drop_wait`, which
suggests removing a wait only when every pair that loses a direct or indirect wait has known disjoint
footprints and the verdict `no`. It is a suggestion like the others: listed, recorded, applied with
`nw queue order apply`.

## Design

### 1. Settings

`agentic.ordering.scout`, read from the user config only:

| Key | Default | Meaning |
|---|---|---|
| `model` | `haiku` | the model of a scout call |
| `daily_usd` | `1.0` | the most the scout spends per local day; `0` turns it off |
| `call_usd` | `0.10` | the budget of one call |

The scout runs only for projects whose ordering mode is `suggest`, and only with the runner `claude`
(or the test fake). An invalid value or another runner turns the scout off and `list` names the
problem. With the scout off, cached answers are still used.

### 2. Cache

`<data_dir>/ordering_scout.json`, written atomically under `<data_dir>/ordering_scout.lock`:

```json
{"schema": "nw.queue.order_scout.v1",
 "files": {"<text key>": ["src/a.py"]},
 "needs": {"<waiting text key>:<waited-on text key>": "no"},
 "spend": {"date": "2026-12-27", "usd": 0.04}}
```

The **text key** of a campaign is a SHA-256 over its project, title, summary and body. Title is the
idea heading, else the spec title; summary is the idea's summary or empty; body is the spec text,
else empty. A `needs` entry is directional and keyed on both texts. The repo file list is not part of
any key, so a commit on the base asks nothing again. A file that cannot be parsed is not overwritten:
the scout is off and the problem is named.

### 3. What is asked

`ordering.wanted(facts)` (pure) returns:

- every live campaign of a `suggest` project (for the files), and
- every pair (X, Y) of live campaigns of one such project where X waits for Y directly or indirectly
  (`after` and `depends_on`).

Only entries missing from the cache are sent. One call covers one project and holds at most 20
campaigns to estimate and 40 pairs; the rest goes in a later call. The prompt carries the repo's
file list on the base (without specs, ledger and `regenerate` paths, at most 3000 paths) and each
campaign's title, summary and body (body cut to 8000 characters; the key uses the whole text).

The call is a `RunRequest` through the configured runner, as in `spec_review.py`: persona
`order-scout` with its prompt in the module, `read_only`, no allowed tools, `max_budget_usd =
call_usd`, run files under `<data_dir>/ordering_runs/<run id>/`, and this answer schema:

```json
{"campaigns": [{"id": "…", "files": ["…"]}],
 "pairs": [{"waits": "…", "on": "…", "needs": "yes|no|unsure"}]}
```

`needs` asks whether `waits` cannot be built correctly without the result of `on`. The prompt says to
answer `unsure` when in doubt. Of the answer, only requested ids and pairs are stored. A file is
kept when it, or its directory, exists on the base (at most 50 per campaign). Entries the answer
leaves out stay missing. When the cache is written, entries whose text key no live campaign has are
dropped.

### 4. Spending and when it runs

Before a call, holding the lock, the scout checks `spent today + call_usd <= daily_usd` and adds
`call_usd` to `spend`. After the call it replaces that reservation with the run's `cost_usd`; when
the cost is unknown (killed, crashed) the reservation stays. A failed, timed out or invalid answer
caches nothing.

- **Tick:** after a refresh (SPEC-0751) that leaves wanted entries missing, the runner starts one
  scout call in a daemon thread, at most one at a time. The thread gets the prepared texts and reads
  no org or campaign data. The tick does not wait for it, it holds no slot, and a restart does not
  wait for it. It never takes the ordering lock. An error is journaled as `ordering_scout_failed`
  and never stops the tick.
- The `files` and `needs` maps (not `spend`) are part of the SPEC-0751 change key, so the answer
  causes a refresh, which starts the next call if entries are still missing. A failed call changes
  neither, so it is not retried until the queue changes.
- **`nw queue order scout [--project P] [--json]`** makes the calls now until nothing is missing, one
  fails or the limit is reached, and prints the calls, the entries stored, the cost and what is
  still missing. `list` and `apply` never call the model.

Each call is journaled as `ordering_scout` with the counts and the cost.

### 5. Footprint

`ordering_facts` adds to each entry `scout` (the cached files or empty) and `built` (state is
`GATING`, `TRIAGING`, `REVIEWING`, `DIVERGENCE_TRIAGE`, `CLOSING`, `HANDED_OFF` or `MERGED`), and to
the facts `needs` (`(X, Y) -> verdict` for the current texts).

- Specs, ledger, `regenerate` paths and hub files are removed from `diff`, `named`, `added` and
  `scout` before anything else. A **hub file** is one in the `diff`, `named` or `scout` of more than
  three live campaigns of the project.
- Footprint before the build finishes: `diff` + `named` + `scout`. It is **known** only when `named`
  or `scout` has a file left; a diff alone (a partial one) or an empty set is **unknown**.
- Footprint after: `diff`. It is known when not empty.

The SPEC-0741 *shared file* rule uses this footprint; its reason says when a shared file is only
estimated. *Needs a file* keeps using `named` and `added`.

### 6. Rule `drop_wait`

**Independent** (X, Y): same project, both footprints known and disjoint, and `needs(X, Y)` is `no`.
A missing verdict, `unsure`, `yes`, another project or a reference with no campaign is not
independent.

For a `QUEUED` target B (not a `merge`, `fixforward` or `revert`) and each entry A of its `after`
that names an unmerged campaign and is not also in its `depends_on`:

1. No result unless (B, A) is independent.
2. **Keep** what B still needs behind A: walk A's prerequisites; at each unmerged one, if B is not
   independent of it, keep it and stop there, else go on to its prerequisites. A kept campaign B
   would no longer wait for otherwise is added to B's `after`.
3. Compare the transitive closure of the `after` + `depends_on` graph before and after the edit.
   Every pair (X, Y), Y unmerged, that is in the first and not in the second must be independent,
   including pairs of campaigns that wait through B. Else no result.
4. No result when `provenance.edit_locked(B, Y, "add_wait")` refuses an added wait.

The edit is `{"drop_wait": {"ref": "<the after ref>", "add": ["<ref>", …]}}`. The result is marked
`locked` when `provenance.edit_locked(B, A, "remove_wait")` holds (a person set the wait); `apply`
without ids and IDEA-1793 leave it alone. `other` is A. The id's deciding facts are the added refs
and the text keys of B and A. Each result is computed against the current graph, not against other
suggestions. `drop_wait` results follow the added waits and come before priorities. Dismissed ids
are left out as for the other rules.

The estimate (SPEC-0749) is made with the removed wait taken off and the added ones put on:
`schedule` also takes removals.

### 7. CLI and apply

`list` prints for a `drop_wait` the command `nw queue after <target> --remove <ref> [--add <ref>…]`
and, when entries are missing, how many. `apply` makes the edit with one `queue.plan_after` /
`queue.apply_after` call (remove and add together), so provenance and `after_removed` are recorded.
Because two removals that are each safe can together lose a needed indirect wait, `apply` computes
again after each applied wait edit and applies a later `drop_wait` only while the same id with the
same edit is still suggested; else it reports it as skipped. A dry run does the same on the facts in
memory. The record, events and `stats` take the new rule unchanged.

## Alternatives considered

- **Infer independence from files alone** — two campaigns can touch different files and still need
  each other.
- **Call the model inside `list`** — makes a read command slow and able to spend money.
- **Call the model on the tick thread** — a slow call would stall admission.
- **Put the file list in the cache key** — every merge would pay for every campaign again.

## Acceptance criteria

- [ ] The scout settings have the defaults above; `daily_usd: 0`, an invalid value, mode `off` or
      another runner make no call, and `.nw/project.yaml` changes none of them.
- [ ] A scout call is read-only with no tools and the per-call budget.
- [ ] Answers are cached under the campaign's title, summary and body, and per directed pair under
      both texts; a change of one text asks only for what depends on it, and a changed file list asks
      nothing.
- [ ] Only missing entries are sent; unrequested ids and files with no directory on the base are not
      stored; a failed call stores nothing.
- [ ] No call starts that would pass `daily_usd`; a call with unknown cost counts as `call_usd`; the
      count starts again the next day.
- [ ] The tick runs the call off its thread, one at a time, is not stopped by its errors, and does
      not retry a failed call on unchanged facts; `list` and `apply` call no model.
- [ ] Hub, spec, ledger and `regenerate` files are removed from diff, spec and scout files.
- [ ] Before a build finishes the footprint is their union; a diff alone, an empty set and a diff of
      only the spec and the ledger are unknown.
- [ ] `drop_wait` is suggested only when every pair that loses a direct or indirect wait has known
      disjoint footprints and needs `no`; `unsure`, `yes` or a missing verdict suggests nothing.
- [ ] A needed indirect wait is kept by adding it; a wait a person set is marked `locked`; no added
      wait is one a person removed; `depends_on` waits are never removed.
- [ ] `apply` removes and adds in one edit with provenance, only on `QUEUED` campaigns, and skips a
      second removal that is no longer safe after the first.
- [ ] The 2026-12-25 fixture yields suggestions whose application gives the `after` lists
      IDEA-1627 `[]`, IDEA-1628 `[]`, IDEA-1629 `[IDEA-1628]`, IDEA-1606 `[IDEA-1628]`, and a
      schedule with two slots that runs IDEA-1627 with IDEA-1628, then IDEA-1629 with IDEA-1606.
- [ ] `nw queue order scout` with the real model stores a valid answer within the call budget.

## Test plan

- **Fixture:** `tests/fixtures/order_20261225/facts.json`. The records keep only the lists as
  corrected, so it states the original chain by hand: IDEA-1627, then IDEA-1628 after it, IDEA-1629
  after IDEA-1628, IDEA-1606 after IDEA-1629. The waits are set by a steward, not for a person. It
  states files per campaign (IDEA-1629 and IDEA-1606 each share a file with IDEA-1628 and none with
  each other; IDEA-1627 shares none), the `needs` verdicts (IDEA-1629 and
  IDEA-1606 need IDEA-1628; every other pair `no`), two slots, equal durations, and the four resulting `after` lists.
- **Automated tests:**
  - `tests/test_order_scout.py` (new, `pytestmark = pytest.mark.fast`): `drop_wait` on hand-built
    facts and the fixture (lists and schedule); indirect pair with each of unknown footprint, shared
    file and each non-`no` verdict, also for a campaign waiting through B; kept wait; diamond of two
    removals; `locked`, removed and `depends_on` waits; footprint cases, including a diff of only
    spec and ledger, a partial diff alone, and hub files from each source at three and four;
    text keys, missing entries, batch caps, answer filtering; spend limit at and below, unknown cost
    and new day with a fake runner and a given date; settings.
  - `tests/test_order_scout_integration.py` (new, `pytestmark = pytest.mark.integration`): a
    temporary data dir and git repo with a fake runner. `scout` then `list` and `apply` (dry run and
    `--yes`); the tick starts one call, does not block on a held fake, refreshes on the answer and
    does not retry a failure; `list` calls no model; the run request has no tools.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification (one live run of the real model):** with a temporary data dir, queue two
  campaigns on this repo, one after the other, and run `uv run nw queue order scout` with the
  `claude` runner. Check that both have plausible files, the pair has a verdict, the cost is at most
  `call_usd`, and a second run makes no call. Record the model, cost and answer here.
- **Regression guard:** the existing ordering tests (`tests/test_order_suggestions*.py` and the
  SPEC-0749 and SPEC-0751 ones) and runner tick tests pass. The only expected changes are cases
  where the new footprint or hub rule differs. The test fake answers an unscripted scout call with
  no entries, so other runner tests are unchanged.

## Rollout / migration

No migration. The scout is on with mode `suggest` and spends at most $1 a day;
`agentic.ordering.scout.daily_usd: 0` turns it off. No wait changes without `nw queue order apply`.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; the live run performed and recorded.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` regenerated.

## Open questions

None.
