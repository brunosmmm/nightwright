---
id: SPEC-0762
title: "An order follows a folded idea to the idea it went into and leaves out a dropped one"
short_title: "Orders follow folded ideas"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
parent: SPEC-0651
source_idea: IDEA-1833
milestone: "M9: agentic workflow"
tags: [queue, scheduling]
depends_on: [SPEC-0701, SPEC-0744]
---

## Context

On 2026-12-27 order IDEA-1682 reported SPEC-0720 as `not_queued` and late. SPEC-0720 is the spec id
that the campaign of IDEA-1752 reserved. That campaign was abandoned, the spec never reached the base
branch, and IDEA-1752 was closed as a duplicate with `:FOLDED_INTO: IDEA-1683`, which is built
(SPEC-0719).

The order still reaches IDEA-1752, through a split remainder line of SPEC-0710.
`agentic/orders.py`, `_expand`, never reads the state of an idea: it takes the spec id of the
abandoned campaign and makes a part of it. Nobody will build that part, so the order can never be
live. Waits on an idea already follow a folded idea
([SPEC-0744](./0744-a-wait-on-an-idea-includes-its-split-off-parts.md), `agentic/split_parts.py`).

## Goals / Non-goals

**Goals**
- The part of a folded idea is the part of the idea it went into.
- A dropped idea with no target is no part.
- Work of such an idea that is still running or already landed stays visible.

**Non-goals**
- Changing what a wait follows.
- Following `:SUPERSEDED_BY:`. As for waits, such a dropped idea has no target.
- Merging two orders that come to hold the same part through a fold.
- A spec id that an abandoned campaign reserved for an idea that is still open: it stays a part as
  today.

## Decision

1. **An order follows `:FOLDED_INTO:`** by the same rule as a wait, from one shared helper: through
   at most five ideas, whatever the folded idea's state.
2. **A closed idea with no target is no part.** Closed means what it means for a wait: `DROPPED`, or
   neither open nor holding a `:SPEC:`.
3. **Real work is not hidden.** A folded or closed idea keeps its own parts while it has a campaign
   that is not finished, a merged campaign that changed the product, or a spec file that names it.
4. **A reserved spec id goes with its idea.** A spec with no file, whose campaigns are all abandoned
   and whose ideas are all folded or closed, is no part.
5. **An order with nothing left is closed.** An order that is not an epic's, and has no part because
   its ideas were folded or closed, is closed as dropped by the queue. Otherwise it would stay open
   for ever with nothing to report. This is the rule that already closes the order of a rejected epic.

## Design

### Shared rules (`agentic/split_parts.py`)

Two functions, taken from the loop and the condition in `_of_spec`, which then calls them:
- `folded(lookup, ref, task) -> (ref, task)` follows `:FOLDED_INTO:` while it names an idea that
  `lookup` finds, at most five times.
- `closed(task) -> bool`: state `DROPPED`, or neither a `:SPEC:` nor `queue.idea_is_open`.

Waits behave as before.

### Orders (`agentic/orders.py`)

An idea is **set aside** when `folded` leads to another idea, when its `:FOLDED_INTO:` names a spec,
or when it is `closed`. The task comes from `_World.ideas()`. An id with no task is not set aside.
The world records each set-aside id it meets.

A **dead reserved spec** is a spec id with no spec file in its project, with at least one campaign,
all of them `ABANDONED`, naming at least one idea, every one of them set aside.

`_expand`, idea node:
- A set-aside idea with a target adds the target to the nodes to expand: `idea:<id>`, or, for a
  `SPEC-` target, `spec:<the idea's project>:<id>`. A wait does not follow a spec target; an order
  does, because the idea has a target.
- Before the `if specs` branch, dead reserved specs are removed from the idea's `specs`. An idea
  with real work (next bullet) and no other spec therefore makes its own part from its campaigns,
  instead of expanding only the dead spec node and losing that work.
- If the idea has no unfinished campaign (state outside `store.TERMINAL_STATES`), no campaign for
  which `_merged_product` is true and no spec in `_World.by_idea`, it makes no part and its specs
  are not expanded. The split children of its campaigns (`by_origin`) are still expanded.
- Otherwise it is expanded as today, in addition to its target.
- A spec id of the idea that is not expanded, dead or not, goes into `joins` (the join keys
  `_expand` already adds to the returned nodes) as `spec:<project>:<id>`.

`_expand`, spec node: a dead reserved spec makes no part. It adds the ideas its campaigns name to
the nodes to expand, so a fold is followed. Its split children are still expanded.

The folded idea and the reserved spec stay in `order["nodes"]`, expanded or as join keys, so
`nw order status` and `nw order drop` that name either still find the order. A late record left
under a part that is gone is not read, because lateness and `nw order status` go by the current
parts.

### Closing an empty order

`_refresh`, and `add` for the order it opens or changes, apply one check to each open order whose
`source` is not `epic`: with no part, and with an `idea:` node recorded as set aside, it gets
`dropped = {"by": "queue", "at": now, "why": "no part left: IDEA-n folded or closed"}`. A later
`--for-human` command or `nw order add` reopens it as SPEC-0701 says, and it is closed again if it
still has no part. No event is added.

Nothing else changes: no register migration, since every refresh recomputes the parts of the open
orders, and closed orders keep the parts they had.

## Alternatives considered

- **Remove only the reserved spec id**: a folded idea with no campaign would still be a
  `not_queued` part, and the idea it went into would not be tracked.
- **Leave out every set-aside idea, also with work running**: a queued campaign of a folded idea can
  still merge, and the order would not show it.
- **Leave an empty order open**: it is never live and never late, so no one is told about it.

## Acceptance criteria

- [x] With the shape of IDEA-1682 (a remainder line that names an idea folded into another, whose
      only campaign is abandoned and reserved a spec id with no file), the order's parts hold the
      target idea's part and neither the reserved spec nor the folded idea.
      `nw order status <reserved spec id>` still finds the order.
- [x] That order is live once all its remaining parts are live.
- [x] A fold through two ideas gives the last idea's part, a `SPEC-` target gives that spec, and a
      fold cycle ends.
- [x] A dropped idea with no target, and an idea closed without a spec, is no part when named by a
      split remainder line or an epic's Breakdown line.
- [x] An order opened by `--for-human` on the folded idea's campaign has the target's parts.
- [x] A folded or dropped idea with an unfinished campaign, a merged product campaign or a spec file
      keeps its part, and a folded one also gives the target's part. This holds also when an older
      abandoned campaign of that idea reserved a spec id with no file and the unfinished campaign has
      none yet: the idea then gives exactly one `queued` or `active` part.
- [x] An open idea whose only campaign is abandoned, with a reserved spec id and no spec file, is
      still a `not_queued` part.
- [x] An order that is not an epic's and has no part left is closed as dropped by `queue`, also when
      opened by `nw order add`; an epic order with no part stays open.
- [x] Waits behave as before: `tests/test_split_parts.py` passes unchanged.
- [ ] (post-merge) Order IDEA-1682 no longer lists SPEC-0720 and lists the part of IDEA-1683. Check:
      after the runner restarted on the merged code, `nw order status IDEA-1682 --json`.

## Test plan

- **Automated tests:** new tests in `tests/test_orders.py`, which keeps its one module-level marker
  `pytestmark = pytest.mark.fast`; no second tier is added. Idea states and `:FOLDED_INTO:` are set
  with `org_write.set_state` and `set_property`.
  - the IDEA-1682 shape, through to `live_at`, and `nw order status <reserved spec id>` still
    finding the order;
  - two-step fold, spec target, fold cycle;
  - dropped and closed-without-spec ideas named by a remainder line and by a Breakdown line;
  - `--for-human` on the folded idea's campaign;
  - the three kinds of real work that keep a part, and, for a folded and for a dropped idea, an
    older abandoned campaign with a reserved spec id and no file beside a newer queued or active
    campaign with no spec id: one `queued` or `active` part;
  - the open idea with a reserved spec id;
  - the empty order closed (refresh and `add`) and the empty epic order left open.

  `tests/test_split_parts.py` runs unchanged. `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none before merge; the live register is checked by the post-merge
  criterion.
- **Regression guard:** the affected tests at the queue's close gate; `python3 tools/spec_lint.py`.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_orders.py tests/test_split_parts.py tests/test_order_late.py`:
  144 passed. `tests/test_split_parts.py` is unchanged.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- The affected tests were left to gating.
- After review, tests were added for a set-aside idea's reserved spec in flight, its spec file
  beside an abandoned campaign, and a specs-only merge. `uv run pytest -q tests/test_orders.py`:
  76 passed, and each of the three guards, removed in turn, failed them.

### As shipped (2026-12-27)

- A `:FOLDED_INTO:` chain that returns to an idea already visited gives no target, so such an idea
  is set aside only when it is closed: open ideas folded into each other stay parts. The whole
  chain is checked, not only five steps. Waits are unchanged.
- A `:FOLDED_INTO:` naming an outbound `PROJ-NNNN` id counts as no target.
- `nw order add` also prints `dropped: <why>` when the order it returns was closed as empty.
- The idea node also expands the split children of the reserved specs it removes.

## Rollout / migration

No migration. The first refresh by the restarted runner recomputes the open orders.

## Split remainders

None.

## Post-merge checks

- AC10 — pending — IDEA-1833-20261227-e05d — after the runner restarted on the merged code, `nw order status IDEA-1682 --json`.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
