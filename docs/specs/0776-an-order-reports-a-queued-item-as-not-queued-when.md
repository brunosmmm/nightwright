---
id: SPEC-0776
title: "An order judges a wait on a built idea by its open split-off parts"
short_title: "Orders judge waits on split-off parts"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1862
parent: SPEC-0651
kind: feature
milestone: "M9: agentic workflow"
tags: [queue, scheduling]
depends_on: [SPEC-0739, SPEC-0744]
---

## Context

On 2026-12-27 at 08:59:50 an order reported IDEA-1845 and IDEA-1844 late as `not_queued`
(`order_late` events 23674 and 23675, subject IDEA-1788), although both campaigns were `QUEUED`.
IDEA-1845 waits on IDEA-1788, which merged at 08:44:23. The wait went on because the parts split off
its spec, IDEA-1858 and IDEA-1846, were still open
([SPEC-0744](./0744-a-wait-on-an-idea-includes-its-split-off-parts.md)). IDEA-1844 waits on IDEA-1845.

The queue names those parts in `blocked_by`, but `order_late._blockers`
(`src/nightwright/agentic/order_late.py`) returns the ref of the wait itself. `_Order.resolve` looks
only at unfinished campaigns and the order's parts, so for a merged idea it can return a unit without
a campaign, which `reasons()` reports as `not_queued`. A campaign behind such a waiter takes the same
verdict.

## Goals / Non-goals

**Goals**
- A wait whose target is built and whose split-off parts are open is judged on those parts, the same
  ones the queue names in `blocked_by`.
- The built target is never reported as `not_queued` or late in that case.

**Non-goals**
- Which parts hold a wait. SPEC-0744 decides that, and `blocked_by` does not change.
- A wait on an idea that is not built yet: it is judged on the idea, as before.
- What counts as a needed or an unneeded wait
  ([SPEC-0739](./0739-late-orders-raise-order-late.md), section 3).

## Decision

When a needed `after` wait names an idea that is itself built, lateness judging replaces the idea
with the split-off parts that keep the wait open. Each part is judged like any other blocker and
inherits "needed" from the wait. An unneeded wait still names the idea, because that is the ref
`nw queue after <campaign> --remove` takes. This amends section 3 of SPEC-0739, which stays `done`.

## Design

**`agentic/split_parts.py`.** A new `held_after_built(cfg, waiter, idea_id) -> list[dict]` returns
`held(cfg, waiter, of_spec(cfg, at, spec))` when `queue._idea_itself_met` says the idea is built and
has a spec, else `[]`. It applies the same `held` rule as `holds`, so the judged parts are the ones
in `blocked_by`: parts of parts count, a part that waits for the waiter does not, and a waiter inside
the split is held by none.

**`order_late._blockers`.** It returns `(ref, needed, project, spec)`; `project` and `spec` are
`None` except for a part. For an unmet entry of kind `idea`:

- `needed` is computed from the wait's entry, as before.
- If the wait is needed and `held_after_built` returns parts, the result holds one item per part and
  none for the idea: `ref` is the part's ref, `project` the project of `part["at"]`, `spec` the
  part's spec id when it has one, and `needed` is true.
- Otherwise the result holds the idea's ref, as before.

A ref that two waits lead to appears once, and is needed if either wait needs it.

**`order_late._Order.resolve`** takes the optional `project` and `spec`:

- A spec ref is looked up in `project`, not in the waiter's project, so a part of an idea from
  another project is not confused with a spec of the same number here.
- When `ref` finds no order part and no unfinished campaign, and `spec` is given, the same two
  lookups run with `spec`. An idea part that a spec campaign without an idea link builds is judged on
  that campaign.
- Only then is a unit without a campaign returned, keyed by `ref` in `project`. A filed part that
  nobody queued, or whose campaign was abandoned, is so reported as `not_queued` with the part as
  subject.

`judge` passes both values through. The rest of the verdict logic does not change: a progressing
part keeps the waiter and everything behind it quiet, a stopped part gives its reason and subject,
and a part of the same order reports itself.

No data moves. A key already fired as `not_queued` for a built idea is in no new evaluation's rows,
so `latenesses()` no longer yields it.

## Alternatives considered

- **Parse the part ids out of `blocked_by`.** The text of an abandoned part has no `waiting on`, and
  it carries neither the part's project nor its spec. Both sides call `held` instead.
- **Give `resolve` the merged campaign of the built idea.** The waiter would be judged on finished
  work, not on what it waits for.
- **Drop `not_queued` for every merged target.** It hides the event and still leaves the parts that
  stopped unjudged.

## Acceptance criteria

- [x] A `QUEUED` campaign that waits on a merged idea with one open split-off part, whose campaign
      progresses, raises no `order_late`, and neither does a campaign that waits on that waiter.
- [x] When the part's campaign stops moving, the events raised for the waiter and for the campaign
      behind it take their reason and subject from the part, and none has the built idea as subject.
- [x] With the open part filed and not queued, the event is `not_queued` with the part's id as
      subject.
- [x] The parts judged are those `after_whys` names: a part that waits for the waiter is not judged,
      and a part of a built part is.
- [x] An unneeded wait on a built idea with an open part still raises `unneeded_wait` with the idea
      as subject.
- [x] A part whose spec is built by a campaign without an idea link is judged on that campaign, not
      reported as `not_queued`.
- [x] `resolve` for a spec part of another project does not return the same-numbered spec of the
      waiter's project.
- [x] A wait on an idea that is not built yet is judged on the idea, as before.

## Test plan

- **Automated tests:** extend `tests/test_order_late.py` (it already has its `fast` marker; no new
  module). Fixture: an idea whose campaign is `MERGED` with a `done` spec, with no `:CAMPAIGN:` or
  `:SPEC:` link left on the idea, and a `## Split remainders` line naming one open part idea; waiter
  A in the order with an `after` entry of kind `idea` set by a human; waiter B in the order behind A.
  - Part campaign with a run in flight: `env.raised` is empty at 0 and 60 minutes.
  - Run ended, 900 s later: the events for A and B name the part's campaign, not the idea.
  - Part without a campaign: `not_queued` with the part idea as subject.
  - A second part that waits for A is not named; a part of a built part is.
  - The same wait set `by` an agent: `unneeded_wait` with the built idea as subject.
  - Part idea with a spec that an unlinked spec campaign builds: that campaign is the subject.
  - `resolve(..., project=other)` with the same spec number in both projects returns the unit of
    `other`.
  - The built idea replaced by an unbuilt one: the subject is as before this change.
- **Manual verification:** none.
- **Regression guard:** the existing tests of `tests/test_order_late.py` and
  `tests/test_split_parts.py` pass unchanged; `python3 tools/test_tiers.py --check` and
  `python3 tools/spec_lint.py` exit 0.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_order_late.py tests/test_split_parts.py`: 84 passed. The new tests
  are at the end of `tests/test_order_late.py`.
- With `order_late.py` as before this change, 5 of the new tests fail; the unneeded-wait and
  unbuilt-idea tests pass, as they keep the old behavior.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- The affected tests were left to gating. No manual verification.
- After review: added a test where the built idea and its split-off spec part are in another
  project, and one where a needed and an unneeded wait lead to the same part (both orders). The same
  two files: 87 passed. Each of these changes to `order_late.py` makes a new test fail: no project
  for a part in `_blockers`, `judge` not passing the project on, and a later wait overwriting
  `needed`.

## Rollout / migration

One change to the two modules; the runner uses it after its restart.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass (`uv run pytest`); manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
