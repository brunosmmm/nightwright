---
id: SPEC-0772
title: "A campaign slot means Claude is working on it: a real limit, a cap on finished work waiting to merge, and counts that say what the rest are doing"
short_title: "A real campaign limit"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1853
parent: SPEC-0651
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling, slots]
depends_on: [SPEC-0666]
supersedes: [SPEC-0395]
---

## Context

The profile limit (`slots`, 4 by default) only decides whether something new may start.
[SPEC-0395](./0395-gating-does-not-hold-a-profile-slot.md) gives the slot back on `GATING` and lets
the campaign count again when it leaves, without waiting. It calls the excess transient. It is not
rare: 24 of the 55 `admission_blocked` journal records of 2026-12-27 (to about 08:27) were over the
limit, up to 7/4.

The number also mixes unlike things. A campaign Claude works on, one running its closing tests, and
a finished one held behind another merge or a red main each count as 1 (`SLOT_STATES`,
`queue.py:107`). At 08:26 that day 6 were counted against 4, all in `CLOSING`: three Meta-Tools
items held by a red main, the repair, and two boardwright closes. BOARDWRIGHT-0026 could not start
although its project was green and little or no Claude work was running.

## Goals / Non-goals

**Goals**
- A slot is held only while Claude works on the campaign.
- The number held never exceeds the limit through anything the queue starts.
- A campaign that needs a slot again gets one before new work of its priority, and is never stranded.
- Finished work of one project cannot pile up without bound, and never blocks another project.
- nw says what every campaign is doing, in the same words and numbers everywhere.

**Non-goals**
- Changing the limit, or the gate slot pools ([SPEC-0309](./0309-faster-gates-parallel-pytest-affected-tests-only.md)).
- Stopping running work to get back under the limit.
- Which merges a red main holds (IDEA-1851) and drawing wait causes on the dashboard (IDEA-1799).

## Decision

A slot is an explicit **grant** on the campaign, given only by the queue tick and only while fewer
than `slots` are held. An agent run is started only for a campaign that holds one. The grant is
kept across consecutive Claude phases and dropped when the campaign stops needing Claude.

| Campaign | Needs a slot |
|---|---|
| `OPENING`, `SPEC_WRITING`, `SPEC_REVIEW`, `IMPLEMENTING`, `TRIAGING`, `REVIEWING`, `DIVERGENCE_TRIAGE` | yes |
| `CLOSING` with a conflict to resolve (`closing.resolve`) | yes |
| `CLOSING` otherwise (closing tests, merge queue, red-main hold) | no |
| `GATING`, `QUEUED`, `WAITING`, `PARKED`, terminal | no |
| a `merge` or `revert` campaign outside conflict resolution, `OPENING` included | no |

- A campaign that needs a slot and holds none **waits for a slot**. It keeps its state. Slots are
  handed out in the SPEC-0666 order: priority first; among equals the waiting campaigns, longest
  first, ahead of new work.
- A **repair of a red project** (`_fixes_red_base` and the project is red) ranks first in that
  order, ahead of priority. This replaces the bullet of
  [SPEC-0708](./0708-a-red-base-holds-merges-until-it-is-green.md) that let it take one slot over
  the limit. That existed because held closes filled every slot, and they hold none now. A
  `--fixes-red` merge request needs no slot and is admitted even when every slot is held.
- A project with `merge.max_finished` (default **4**) campaigns in `CLOSING` starts no new work.
  The repair, merge requests and reverts are exempt. Work already started is not affected.
- Closing tests take no slot, also on a project with no worker box. There they load this machine,
  but the close gate goes through the host gate pool (`gates.run_all` → `gate_slots.acquire`), so
  `agentic.gates.slots` already bounds them.
- Every surface shows `Claude working 3 of 4 · testing 2 · waiting to merge 3 · waiting for a slot 1`.

## Design

### Grant (`src/nightwright/agentic/queue.py`)

- `needs_claude(state) -> bool`: the table above. It replaces `SLOT_STATES`.
- Campaign state carries at most one of `slot: {since}` and `slot_wait: {since}`. Every write of
  campaign state by the queue (`_transition`, and the places that set or clear `closing.resolve`)
  keeps this true: `needs_claude` false drops both; true with no `slot` sets `slot_wait` unless it
  is already there. No transition gives a grant.
- `slot_ids(rows, flying)`: campaigns with `slot` and `needs_claude`, plus campaigns with an agent
  run in flight (a parked one included, as today). Gate, close and park-judge flights
  (SPEC-0710) never count. `_Pool.slot_flights()` returns the agent-run flights only, and the
  runner publishes them in the lease as `agent_flights` for readers outside the tick.

### The tick

A campaign **waits without a grant** when `needs_claude` is true and it holds no `slot`, with or
without `slot_wait`. The tick selects these by that predicate, not by the field.

Before handing out slots, every tick, admitting or not, goes over them:

- one with an agent run in flight gets the grant, whatever the count (it starts nothing new);
- any other that lacks `slot_wait` gets `slot_wait: {since: now}`, so states written before this
  change, or by a path that missed the invariant, are picked up.

Step 1 (hand out free slots) takes one list: `WAITING` campaigns, the campaigns that wait without a
grant (park-requested ones left out, as for `WAITING`), and ready `QUEUED` ones, ordered by
`slot_order` with the repair of a red project first. `slot_key` reads `slot_wait.since` where it
reads `waiting.since` for a `WAITING` one.

- Waiting without a grant: give the grant, which removes `slot_wait`. No transition.
- `WAITING`: transition to `resume_to`; give the grant if that state needs one. A `resume_to` that
  needs none continues even with no slot free.
- `QUEUED` idea or spec campaign: skip it if its project is at `merge.max_finished` and it is not
  the repair. A skipped item takes no slot and the walk goes on to the next. Otherwise admit and
  grant.
- `QUEUED` `merge` or `revert`: admit, with no slot needed or counted.

When `_tick` is called with `admit=False`, or the runner is stopping, step 1 gives no grant, as
`WAITING` campaigns are not continued today. A draining tick still hands out grants; the drain rules
([SPEC-0229](./0229-runner-exit-paths-and-draining-ticks-with-detached-runs.md),
[SPEC-0678](./0678-spec-0229-code-changed-drain-starves-freshly.md),
[SPEC-0750](./0750-a-conflict-resolver-survives-a-runner-restart.md)) decide which steps of a grant
holder may start. Temporary-space pressure stops new admissions only.

Step 2 (plan) starts an agent step (`write_spec`, `spec_review`, implement, triage, `review`,
`divergence`, `resolve`) only for a campaign with `slot`. Steps with no agent run (`park`, `gate`,
`close`, `open`, `finalize_split`) need none, so a waiting campaign can still be parked.

A campaign left unstarted gets the wait row `campaign_slot`; an item held by the project cap gets
`other` / `merge_pile`, added to the wait ranking (`queue.py:7866`). No new cause is added to the
epic's list.

A grant holder whose run the dispatch gate holds back (persona cap, rate limit, usage pause:
SPEC-0345, SPEC-0756) keeps its grant.

`_enter_slot_or_wait` (resume, spec accept, config recovery) keeps its `WAITING` path, compared
against the new count. `plan_resume`'s `waits_for_slot` is true when `needs_claude` for the target
and held plus waiting is at least the limit. The auto-resume `taken` count is no longer needed for
the grant, which only step 1 gives.

### Never stranded

Step 1 visits every campaign that needs a slot and holds none, and every `WAITING` one, on every
admitting tick. A holder never waits
for another campaign: gates, the merge queue and holds all release the slot first. Claude phases
are bounded by the run timeout, the loop limit and the cost cap. So a slot frees, and within one
priority the longest wait gets it. A higher priority can still go first, as today.

States from before the deploy have neither `slot` nor `slot_wait`. On the first tick, those with an
agent run in flight get a grant, whatever the count; the others get `slot_wait` and compete in
step 1. A campaign adopted with a running agent run (SPEC-0750) is treated the same way. Until such
runs end, or after the limit is lowered, `working`
may exceed `total` (shown as `over`); no new grant is given meanwhile.

### Project cap

`finished(project)` counts its campaigns in `CLOSING`, merge requests included (closing tests,
waiting to merge, resolving a conflict). Parked ones do not count. `merge.max_finished` is read
from the project config; anything but an integer of at least 1 means 4.

The default comes from the campaign ledgers of 2026-12-20 to 2026-12-27. Meta-Tools had 1, 2, 3, 4
and 5 campaigns in `CLOSING` for 18.8, 8.7, 2.9, 1.5 and 0.3 hours; boardwright never more than 2.
A cap of 4 acts in the real pile-ups only (1.8 of 32 hours); 3 would have stopped new work for 4.7.

### One summary

`slot_summary(cfg, rows)` puts each campaign in at most one bucket, first match:

1. `working`: in `slot_ids`. `held` is the part with no run because the dispatch gate holds it.
2. `slot_waiting`: `WAITING`, or waiting without a grant.
3. `testing`: `GATING`, or `CLOSING` with a close step in flight (from the lease).
4. `merge_waiting`: any other `CLOSING`. With the runner down, all of `CLOSING` is here.

It returns `{total, busy, free, over, testing, merge_waiting, slot_waiting, held, text}`, where
`busy` is `working` (the key keeps its name for readers). `text` is the line in the Decision, with
`(2 held)` after the working part when `held` is not 0. With a project filter the counts are that
project's and `total` stays the host's limit.

Every consumer uses it, or `slot_ids` / `needs_claude`:

| Place | Change |
|---|---|
| `queue_payload`, `nw queue status` and watch (`cli_queue.py`) | show `text` |
| Dashboard snapshot and `dashboard/static/home.js` (header fact, slot panel, queued wait line) | show `text` in the existing elements; no layout change. The wait line names the project cap when that is the reason |
| TUI (`agentic_model.py`), `cli_conduct.py` | the same `text` and counts |
| `events.py`: `_occupied`, `_SlotWatch`, `ready_not_admitted`, `waiting_not_admitted` | `active` = working; add `testing`, `merge_waiting`, `slot_waiting` to the payload |
| `admission_blocked` journal record | `occupied` = working, `holders` = grant holders, plus the three counts |
| `slot_counts` (`roadmap_view.py`), dashboard add previews | from `slot_summary` |
| `forecast.py`, `ordering_facts.py` | a job holds a slot only in stages that need Claude |

Stuck and not-admitted alarms: a campaign waiting for a slot is not stuck or dead for having no
run. `waiting_not_admitted` covers campaigns waiting without a grant as it covers `WAITING`, and fires only when a slot
is free. `ready_not_admitted` does not fire for an item held by the project cap.

## Alternatives considered

- **Move a returning campaign to `WAITING`** — a conflict in `CLOSING` would have to leave
  `CLOSING`, which resets the close attempts and its place in the close train; and every path into a
  Claude state would need the check.
- **Count states, check at each transition** — any new path into a Claude state silently exceeds
  the limit. With a grant, such a path only waits.
- **Keep one slot over for the repair** — the limit would not be real, and the reason for it is gone.
- **Keep a slot reserved for repairs** — a quarter of the capacity idle while main is green.
- **Cap finished work across all projects** — one red project would stop the others.
- **A cap of 3** — see Project cap.

## Acceptance criteria

- [x] AC1. Campaigns in `GATING`, or in `CLOSING` with no conflict to resolve, hold no slot: with
      four of them and a limit of 4, a ready item is admitted (project cap aside).
- [x] AC2. A campaign that returns from `GATING` or `CLOSING` to a Claude state while all slots are
      held starts no agent run and keeps its state. No sequence of ticks raises the held count over
      the limit, outside the deploy and lowered-limit cases of the Design.
- [x] AC3. It gets the next free slot before new work of the same priority, the longest waiting
      first; a higher-priority item goes before it.
- [x] AC4. A conflict resolution in `CLOSING` starts only with a slot, and waiting for it keeps the
      campaign's `closing` record.
- [x] AC5. With every slot held, the repair of a red project gets the first slot that frees, ahead
      of higher priorities, and the count stays within the limit. A `--fixes-red` merge request is
      admitted at once.
- [x] AC6. A project with `merge.max_finished` campaigns in `CLOSING` starts no new idea or spec
      campaign, while another project's item, the repair and a merge request are admitted. The
      default is 4.
- [x] AC7. A grant is dropped on `GATING`, on `CLOSING` without a conflict, on a park and on a
      terminal state, and kept between consecutive Claude states.
- [x] AC8. `nw queue status`, watch, the dashboard, the TUI, `nw conduct` and the events report the
      same working, testing, waiting-to-merge and waiting-for-a-slot numbers, with the same words
      where they print text; no campaign is in two buckets.
- [x] AC9. A campaign waiting for a slot raises no stuck or dead alarm, and its wait is recorded as
      `campaign_slot`; an item held by the project cap is recorded as `other` / `merge_pile`.
- [x] AC10. Forecast, order suggestions, roadmap counts and resume previews give gating and closing
      campaigns no slot.
- [x] AC11. A campaign that needs a slot, has neither `slot` nor `slot_wait` and has no run in flight
      (`IMPLEMENTING`, or `CLOSING` with a conflict) gets a grant on the first admitting tick with a
      free slot.
- [x] AC12. A draining tick grants a free slot to a campaign back from gating; a tick with
      `admit=False` grants none.

## Test plan

- **Automated tests:**
  - `tests/test_campaign_limit.py` (new, `pytestmark = pytest.mark.fast`): `needs_claude` over every
    state and kind; the `slot` / `slot_wait` invariant on state writes; `slot_order` with a repair;
    `slot_summary` buckets and `text`, with and without a lease; the `merge.max_finished` fallback;
    `plan_resume`, `slot_counts`, forecast and ordering facts (AC7, AC8, AC10).
  - `tests/test_campaign_limit_integration.py` (new, `pytestmark = pytest.mark.integration`): a fake
    persona queue driven tick by tick: AC1 to AC7, AC9, AC11 and AC12, the held count checked after
    every tick; the 08:26 case of the Context (the boardwright item is admitted); pre-change states
    (no `slot`, no `slot_wait`, no run in flight) in `IMPLEMENTING` and in `CLOSING` with
    `closing.resolve`, each given a grant on the first tick with a free slot.
  - Updated: `tests/test_agentic_gating_slots.py` (the transient excess of SPEC-0395 is gone),
    `test_agentic_waiting.py`, `test_agentic_events.py`, `test_agentic_quiet.py`,
    `test_agentic_watchdog_gaps.py`, `test_forecast.py`, `test_roadmap_view.py`,
    `test_tui_events_model.py`, `test_dashboard_idea_actions.py`,
    `test_dashboard_roadmap_actions.py`, and the SPEC-0708 take-over test.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** open the dashboard from a copy of the live data with `home.js` changed
  and confirm the header fact and slot panel show the line at desktop and phone width.
- **Regression guard:** the queue's close gate (fast, tui, integration); `python3 tools/spec_lint.py`.

### Test record (2026-12-27)

- New: `tests/test_campaign_limit.py` (92 passed) and `tests/test_campaign_limit_integration.py`
  (13 passed).
- The updated files the Test plan lists, run together: 446 passed. After that, `test_redmain.py`,
  `test_redmain_e2e.py`, `test_agentic_queue_cli.py`, `test_tui_queue_model.py` passed with their
  updates, as did the three `admission_blocked` tests of `test_agentic_exit_paths.py`.
- Last run, all the files above together with `test_agentic_exit_paths.py`: 767 passed.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- Manual: `nw serve --dashboard` on a copy of the live data, headless Chromium at 1440 and 390
  wide. The header fact and the slot panel show the line. The first pass clipped it on the phone and
  cut the running summary on the desktop; both are fixed in `app.css`.
- The affected-test selection and the close suite were left to gating.

### Test record (2026-12-27, after the first gate)

- The gate found three tests that still counted slots by state. A wider run of the slot, resume,
  waiting and tick test files, with their integration and TUI tests, found more of the same: fake
  pools without `slot_flights`, fixtures without a grant, and the old `Active (n/m)` header and
  `{total, busy}` shape (the `queue_visibility` snapshots were regenerated; only the header moved).
- It also found one product bug, now fixed: the project-cap helper had taken `backlog_view`'s
  `@read_once()`, so every queued idea reloaded the org files (`test_dashboard_cache.py`).
- Every changed test file, run together: 24 files, 1210 passed. The tier check exits 0.
- The affected-test selection as a whole was not run; it is left to gating.

### Test record (2026-12-27, after review)

- Review found that `queue_payload` dropped `project_cap`, so the dashboard's project-cap wait line
  never showed. Fixed: the flag reaches `dashboard_payload`, the snapshot and `home.js`, and the
  row's `why` names the cap.
- Tests added for that flag (payload, snapshot and a `queueWaits` case), for order suggestions
  (AC10), for no silent or stuck alarm while waiting for a slot (AC9) and for the grant of a run
  already in flight (AC2).
- The changed test files and the dashboard payload files, run together: 1346 passed, 1 failed.
  The failure, `test_tui_queue_tab.py::test_paint_error_keeps_the_app_alive`, passed when its file
  was run alone (38 passed). `test_dashboard_page_logic.py` passed in an earlier run.

### Test record (2026-12-27, after the rebase onto SPEC-0771)

- The close gate failed two SPEC-0268 `admission_blocked` tests. The branch had been rebased onto a
  `main` with SPEC-0771, where a draining tick starts a spec writer instead of deferring it. The
  tests' idle grant holders relied on that deferral, so they started a writer with no worktree and
  were parked. The product was right; the holders are now in `SPEC_REVIEW`, which the drain still
  defers.
- `test_agentic_exit_paths.py`, `test_campaign_limit_integration.py` and `test_campaign_limit.py`,
  run together with `-n 4`: 151 passed. The `admission_blocked` tests then passed three more times.
  The tier check and `spec_lint.py` exit 0.

### As shipped

- The stuck and silent alarms skip a campaign that has `slot_wait` (the field), not every campaign
  that needs a slot and holds none. The tick writes the field on its first pass, so the two differ
  only for a state no tick has seen, which should still alarm.
- The forecast treats a campaign with `slot_wait` as `waiting`: it is planned to take a slot and is
  not counted as holding one.
- The dashboard header fact with the line wraps (`dashboard/static/app.css`): it does not fit on one
  row at phone width.
- `tui.agentic_model.header_line` and the watch header keep the `n/m` form for a payload without
  `text`.
- A backlog row held by the project cap carries `project_cap`; the dashboard wait line reads
  "<project> has too much finished work to merge".

## Rollout / migration

1. Land in one change. No data migration: the first tick picks up states without `slot` by the
   predicate and writes `slot_wait` on those without a run (see The tick).
2. Set [SPEC-0395](./0395-gating-does-not-hold-a-profile-slot.md) to `status: superseded`,
   `superseded_by: SPEC-0772`.
3. The runner restarts on the code change as usual.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual step performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
