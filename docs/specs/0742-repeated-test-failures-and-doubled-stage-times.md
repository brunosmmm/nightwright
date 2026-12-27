---
id: SPEC-0742
title: Repeated test failures and doubled stage times file bugs
short_title: "Repeated failures file bugs"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1798
parent: SPEC-0651
kind: feature
tags: [agentic, queue, scheduling]
depends_on: [SPEC-0622, SPEC-0701]
---

## Context

nw records every gate run with its failing and flaky test ids, and the time of every agent run and
gate visit. Nobody reads these across campaigns: a test that fails campaign after campaign, or a
stage that has become twice as slow, costs time until a person notices. This was split from
[SPEC-0701](./0701-someone-owns-a-person-s-order-until-it-is-live.md) and does not depend on its
order register.

On the live ledgers, 2026-12-20 to 2026-12-27, at least 14 tests failed in two or more campaigns.
The daily limit will therefore be reached at first.

## Goals / Non-goals

**Goals**
- A test that keeps failing, and a stage that has doubled, become a queued bug with its evidence,
  with no person or session involved.
- The same problem is filed once, and a project gets at most 3 such bugs a day.

**Non-goals**
- Late orders and their `repeat_test` cause (IDEA-1796, IDEA-1797).
- Retrying, skipping or quarantining a test, or changing what a gate accepts.
- Showing these figures on the dashboard or adding a CLI command.
- Finding the cause; the queued campaign does that.

## Decision

A new module `agentic/repeats.py` runs from the runner tick. It reads the campaign ledgers of the
last 14 days, per project, and files one `bug` idea with the evidence, queued at default priority,
for each of:

- a test that failed or flaked in 2 distinct campaigns within 7 days;
- a stage whose median time over the last 7 days is at least twice that of the 7 days before, with
  at least 5 samples in each.

A marker deduplicates, at most 3 are filed per project per day, and
`agentic.orders.file_repeats` (default `true`) switches it off.

## Design

### Pass

`repeats.tick(cfg)` is called in `agentic/queue.py` after `orders.tick`. It does nothing when
`agentic.orders.file_repeats` is `false` (independent of `agentic.orders.enabled`), and runs at
most once every 15 minutes (`checked_at` in the state file). Any failure is logged and never breaks
the tick. It reads only campaigns whose `ledger.jsonl` was written in the last 14 days, grouped by
the campaign's `project`; a campaign with no project or an unreadable ledger is skipped.

### Failing tests

A campaign failed test `T` at time `ts` when a result of a `gate` event of that ledger, other than
a result with `interrupted: true` (recorded per result, not on the event), names `T` in
`summary.failing`, `attempts[].failing` or `flaky`. Ids are compared as recorded. A result with more than 20 distinct ids is a broken tree, not a repeating test, and is
not counted. Sentinel and cadence runs on the base are not campaigns and do not count.

`T` qualifies when 2 distinct campaigns of one project failed it within `(now - 7 days, now]`.

Red base: a test listed in `failing` or `failing_last` of the project's red episode
(`redmain.read`) already has a fix under way. While the episode is open it is not filed; after it,
only failures later than `closed_at` count. The pass stores that time as the marker's `cutoff`, so
it outlives the episode record.

Qualifying tests of the same test file (the id up to the first `::`) that failed in exactly the
same set of campaigns are one bug, so one breakage does not use up the day's limit. Each of them
has its own marker, all pointing at that idea.

### Doubled stage times

A stage is a flow leaf node, as SPEC-0622 defines it (`spec_write`, `implement`, `gate_run`,
`reviewers` for all reviewer personas together, and so on). `flow.py` gets `node_samples(ledger, runs, leaf_of_persona) ->
{leaf: [(ended_at, seconds)]}`: one sample per ended agent run and per ended GATING visit.
`node_durations` becomes its seconds-only projection, so there is one definition of a stage time.

For each window, current `(now - 7 days, now]` and previous `(now - 14 days, now - 7 days]`, a
campaign gives one sample per stage: the median of its samples that ended in the window. So one
looping campaign cannot make a stage look slow. The stage qualifies when both windows have at least
5 samples, `current median >= 2 * previous median` and `current - previous >= 60` seconds. The 60
second floor (the same as the drilldown's `slow` mark) stops a 3 s stage that takes 6 s from
filing a bug.

### Markers and state

A marker is `nwrep:` plus the first 12 hex characters of the SHA-1 of `project`, `test` or `stage`,
and the test id or stage name, joined with newlines.

`<agentic_dir>/repeats.json` (schema `nw.repeats.v1`, written atomically under `repeats.lock`):
`{"checked_at": ..., "markers": {marker: {"project", "idea_id", "filed_at", "campaign", "cutoff"}},
"filed": [{"project", "idea_id", "date"}]}`. An unreadable file is moved aside, as `flaky.py` does.

One `filed` entry is appended for each idea the pass adds. Closing an idea never removes it;
entries older than the current local date may be pruned.

- A marker whose idea is open is never filed again, and its idea's text is not rewritten.
- When a pass first finds that idea closed or gone from the ideas file, it sets `cutoff` to now and
  clears `idea_id`. A test then needs 2 campaigns with failures after `cutoff`; a stage needs its 5
  current samples after `cutoff` (the previous window is not cut).
- A lost state file or a crash between filing and saving does not double-file: before adding an
  idea, `followups.find_marker(cfg, marker, open_only=True)` adopts an open idea whose headline
  has the marker.

### Filing and queuing

Candidates of one pass are taken in this order: tests (most campaigns, then latest failure, then
id), then stages (largest ratio, then name). A project gets no new idea once `filed` has 3 entries
for it on the current local date. What is left over is found again by a later pass if it still
qualifies.

Each bug is added with `org_write.add_idea(..., project=<project>, epic=<none>, kind="bug")`, with
the headline:

- `Test fails across campaigns: <first test id> (+N more) <marker>` (no `(+N more)` for one);
- `Stage <stage> doubled: <previous> to <current> <marker>`.

The headline carries the marker of the first test id in sorted order. The idea's Summary holds the
evidence:

- tests: every test id; per campaign the latest failing gate (campaign id, time, gate number,
  `failed` or `flaky`, log path);
- stage: both windows' dates, medians and sample counts, and the current window's samples as
  campaign id and duration, slowest first, at most 10.

The state entry is saved, then the idea is queued with `queue.plan_add_idea` (project,
`PRIORITY_DEFAULT`, `set_epic` none) and `queue.apply_add_idea(by="queue")`. A queue failure is
logged, leaves `campaign` empty and is retried on later passes while the idea is open and has no
spec and no campaign.

### Config

`agentic.orders.file_repeats: true`, documented where `agentic.orders.enabled` is.

## Alternatives considered

- **Use `flaky-tests.json` as the source** — it holds only flakes and no times per campaign.
- **Count only flaky tests** — less noise, but the idea asks for failures; a test that real changes
  break again and again is also worth a bug. The evidence says which it was.
- **Compare per-run samples** — five runs of one looping campaign would fill a window.
- **Run it from the conductor** — it would stop when no conductor is running.

## Acceptance criteria

- [x] A test failed or flaked by 2 campaigns of one project within 7 days yields one `bug` idea
      whose Summary has the test id and both campaigns, and one `QUEUED` campaign at default
      priority.
- [x] One campaign failing a test twice, 2 campaigns more than 7 days apart, 2 campaigns of
      different projects, an interrupted gate result, and a result with more than 20 ids file nothing.
- [x] A test of an open red episode is not filed, and after the episode closes only later failures
      count, also once the episode record is replaced by the next one.
- [x] Tests of one file that failed in the same campaigns yield one idea; none of them is filed
      again while it is open.
- [x] A stage with 5 campaign samples in each window, a current median at least twice the previous
      one and at least 60 s above it, yields one queued bug with both medians and counts.
- [x] 4 samples in either window, a ratio under 2, a rise under 60 s, or 5 runs from one campaign
      file nothing.
- [x] A second pass files nothing new; so does a pass after `repeats.json` is deleted while the
      ideas are open.
- [x] After the idea is closed, old samples file nothing and new ones file a new idea.
- [x] No project gets more than 3 new ideas on one local date, also when one of those 3 is closed
      the same day; the rest is filed on a later date if it still qualifies.
- [x] With `agentic.orders.file_repeats: false` nothing is filed; with it unset or with
      `agentic.orders.enabled: false` filing works.
- [x] A queue failure leaves one idea, which a later pass queues.
- [x] A pass runs at most once every 15 minutes, and an error in it does not break the runner tick.
- [x] `node_durations` returns the same values as before.

## Test plan

- **Automated tests:** new `tests/test_repeats.py` with the one module-level marker
  `pytestmark = pytest.mark.fast`: a temporary data dir and ideas file, hand-written ledgers,
  states and red records, and an injected `now`. It covers every criterion above, and that
  `repeats.tick` is called from the runner tick and swallows an exception.
- **Regression guard:** the existing flow tests (`node_durations`, `compare_durations`) pass
  unchanged; `python3 tools/test_tiers.py --check` exits 0 when that tool exists;
  `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** run one pass against a copy of the live data dir and ideas file (never
  the live ones) and check that at most 3 ideas per project are added and that each one's evidence
  matches its ledgers. Note the result here.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_repeats.py tests/test_flow.py tests/test_flow_medians.py
  tests/test_flow_node_metrics.py tests/test_flow_aggregate.py`: 175 passed.
- `python3 tools/test_tiers.py --check`: exit 0. `python3 tools/spec_lint.py`: exit 0.
- The affected-test selection and the full suite were left to the queue's gates.
- Manual: one pass over copies of the live ideas file and the live campaign ledgers, states, run
  records and red records. The persona-run guard (SPEC-0272) refuses org writes from a campaign
  agent and was left on, so the second run captured the idea, Summary and queue writes in memory
  instead of writing them to the copy (the first run stopped at the guard, with nothing written).
  It would add 3 ideas, all for Meta-Tools and all for tests. Their 20 per-campaign evidence rows
  (9, 6 and 5) matched the live ledgers, checked with separate code. Writing and queuing an idea
  is covered by the automated tests only.

- After review, `tests/test_repeats.py` gained cases for an open stage bug, the per-project limit,
  `failing_last`, same-file grouping, the queue-retry guards and skipped ledgers: 44 passed. With
  each of those guards removed in turn, at least one test failed. No source change.

### As shipped

- A red-episode marker carries an extra `red` field, the episode number, while the episode is
  open. The first pass that no longer finds it open sets `cutoff` to its `closed_at`, or to now
  when a later episode has replaced it. An episode that opened and closed between two passes cuts
  at its `closed_at` while the record still holds it.
- An open `nwrep:` idea that covers a test or stage with no state entry is adopted; it counts
  towards today's limit when it was created today.
- The Summary is written without org markup conversion, which would rewrite `__init__` or `**`
  inside test ids; `explore.set_summary` got an `apply_markup` argument for this.
- Markers with no open idea, no red episode and no cutoff of the last 14 days are pruned.
- A result with a host failure (`infra_error` or `infra`) is not counted.
- `agentic.orders.file_repeats` is documented on `orders.enabled`, next to its neighbour.

## Rollout / migration

1. Land the module, `node_samples` and the tick call. No data migration.
2. The runner restarts on the code change; the first pass reads the last 14 days, so up to 3 bugs
   per project are filed that day.
3. To stop it, set `agentic.orders.file_repeats: false`.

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
