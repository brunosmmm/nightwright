---
id: SPEC-0744
title: "A wait on an idea includes the parts split off its spec"
short_title: "Waits include split-off parts"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
parent: SPEC-0651
source_idea: IDEA-1801
milestone: "M9: agentic workflow"
tags: [queue, scheduling]
depends_on: [SPEC-0423, SPEC-0665, SPEC-0702]
---

## Context

Criterion 4 of [SPEC-0651](./0651-nw-scheduling.md) says that campaigns that depend on an idea wait for
its split-off parts too. An `after` wait on an idea was met as soon as the idea's own campaign was
merged. On 2026-12-27 it was met for IDEA-1631 and IDEA-1636, whose specs still had four and two parts
that nobody had built.

## Goals / Non-goals

**Goals**
- A wait on an idea ends when the idea and every filed part of it are built.
- The reason names the part, by idea and spec number, and what builds it.
- No wait that can never end, and no wait without a visible reason.

**Non-goals**
- Filing or queueing parts ([SPEC-0702](./0702-split-off-parts-of-a-merged-spec-are-never-queued.md)).
- `depends_on` in a spec.
- Releasing one part of a wait; a person removes the whole wait.

## Decision

1. **An idea id means the whole idea.** The wait holds while a filed part is not built, and parts of
   parts count. **A spec id or a campaign id names only that work.** A person who needs only the first
   part waits on its spec or campaign. A part that waits for its parent does the same: the queue gives it
   the parent's campaign id.
2. **Only a filed part holds**: a line that names an idea or a spec, or whose idea carries the matching
   `:REMAINDER:`. It stops holding when it is built, dropped, or closed without a spec. `dropped:` and
   `deferred:` lines never hold.
3. **A line that nobody filed does not hold.** No work can end that wait. It is a note on the waiting
   campaign when it becomes ready, and part of the text of `nw queue add ... --after`.
4. **No deadlock.** A waiter that is itself a part of the split is not held by the other parts. A part
   that waits for the waiter, directly or through other work, does not hold it.
5. **A part whose campaign was abandoned holds**, with a text that wakes the conductor, like an abandoned
   prerequisite. So does a filed part with no campaign once the wait gets long.
6. `nw queue after <campaign> --remove IDEA-n` releases the wait, as before.

This amends the rule of [SPEC-0423](./0423-idea-campaign-ordering-with-after-and-epic.md) that an idea
is met when its campaign is merged. SPEC-0423 stays `done`.

## Design

- `agentic/split_parts.py`: `of_spec` reads the open lines with `specmeta.open_remainders` and asks the
  queue whether each named idea or spec is built. `holds` applies rules 4 and 5, `notices` rule 3. A spec
  without split lines costs one file read.
- `queue.after_whys` returns every reason of one wait, one per part; `after_met` returns the first. The
  text is `waiting on IDEA-r (after: IDEA-n / SPEC-n is built; waiting on its split-off part
  IDEA-r / SPEC-r, campaign C is GATING)`. The forecast, the wait report and the quiet event stream read
  it without a change.
- `identity`: a wait record's `met` follows the same rule. A wait held only by parts also carries
  `open_parts`, and the roadmap map draws the wait to those parts.
- The add preview says `Waits for IDEA-n: its split-off part IDEA-r / SPEC-r is not finished.`
- `skills/nw-conduct/SKILL.md` tells the conductor what to do with such a wait.

## Alternatives considered

- **Hold for unfiled lines too**: nothing would ever end the wait on an old spec.
- **Include the parts in a wait on a spec id**: the spec writer copies prerequisites into `depends_on`
  as spec ids, so each part would wait for its siblings through its parent's spec. It would also leave
  no way to wait for the first part only.

## Acceptance criteria

- [x] A campaign that waits on a merged idea is held by each filed, unbuilt part, and is ready when they
      are built or the wait is removed.
- [x] The reason names the idea, its spec, the part and its campaign.
- [x] A wait on the spec id or the campaign id is met without the parts.
- [x] A part, or a part of a part, that waits on its parent's idea is not held by its siblings.
- [x] A part that waits for the waiter does not hold it, also through other ideas, before it is queued,
      and across two splits.
- [x] Dropped, deferred, closed and unfiled lines do not hold; the unfiled ones are named once on the
      campaign's ledger and in the dry run.
- [x] A part closed as a duplicate (`:FOLDED_INTO:`) counts as the idea it was folded into.
- [x] An abandoned part is reported as such.
- [x] The roadmap map points the wait at the open parts.

## Test plan

- `tests/test_split_parts.py`: one test per rule. `tests/test_roadmap_map.py`: the map.
- **Manual verification:** the live queue of 2026-12-27, read only. No queued campaign changed from ready
  to held: the only two with an `after` wait
  (IDEA-1791 on IDEA-1790, IDEA-1797 on IDEA-1796) wait on ideas that are still being built. Of 211 merged idea
  campaigns, a new waiter would now be held on eight ideas (IDEA-961, 1173, 1631, 1636, 1673, 1682, 1703
  and 1765), and IDEA-1670 gives a notice. IDEA-1682 is held by a part whose campaign was abandoned.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions (the close gate runs every suite).
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated.

## Open questions

None.
