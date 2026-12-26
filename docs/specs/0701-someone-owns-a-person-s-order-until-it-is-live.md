---
id: SPEC-0701
title: "Someone owns a person's order until it is live: late orders wake the conductor, which must act"
short_title: "Orders tracked until live"
status: proposed
owner: user
created: 2026-12-26
parent: SPEC-0651
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling, conductor]
source_idea: IDEA-1703
depends_on: [SPEC-0664, SPEC-0665, SPEC-0669, SPEC-0671]
---

## Context

On 2026-12-26 the human had to ask four times before anyone looked at why agreed work was not
live. The conductor reacts to single campaign events, and its rows for `red_main`,
`red_main_fix_opened` and `close_held` in `skills/nw-conduct/SKILL.md` say the queue owns the
matter. It recorded `no_action` while finished work was held by red episode 33, whose fix then
lost 22 minutes to an unreliable test. The steward answers mail and does not follow an order
after it is queued. No event says that something a person asked for is late.

The same day both also missed: every gate using 3 of 112 cpus for weeks, three independent steps
queued one behind the other for 100 minutes, a roadmap page left as an unfiled split remainder
with an empty backlog (IDEA-1699), two unreliable tests failing campaign after campaign, and a
park waiting for the human that nobody reported for an hour.

`--for-human` (SPEC-0669) is only kept when a wait or a priority is given with it
(`agentic/queue.py`, `_stamp_provenance`), so a plain `nw queue add --for-human` leaves no trace.
Forecasts (SPEC-0671) are computed and not recorded.

## Goals / Non-goals

**Goals**
- Every order from a person is tracked until all its parts, split-off parts included, are live.
- Each order has one owner.
- A late order raises one event naming one reason, and the conductor must record what it did.
- A failing test or a slow stage that repeats becomes queued work.
- The human is told, without asking, when an order is late and when it is live.

**Non-goals**
- Weakening a gate, merging past a red base, or raising a cost cap.
- Changing a wait, a priority or a setting that a person set.
- Reordering the queue on its own (IDEA-1631) or showing orders on the dashboard.
- Recording and checking forecast history beyond the one first forecast of each order.

## Decision

nw keeps an **order register**. A new module computes, for each open order, its parts and whether
each is progressing. An order that stalls for 15 minutes, or passes its first forecast, raises one
`order_late` event with one reason. The event always wakes the conductor, which acts from a fixed
reason table and records the action. "The queue owns it" is accepted once, for 15 minutes. The
queue itself files repeated failures as work and sends the human the late and live lines.

## Design

### 1. Orders

New module `agentic/orders.py`. Register: `<data_dir>/agentic/orders.json` (`nw.orders.v1`),
written atomically under its own lock. An order has `ref`, `project`, `source`
(`for_human` | `epic` | `manual`), `opened_at`, `why`, `first_forecast`, `fired`, `actions`,
`links` (remainder title to idea), `live_at` and `dropped`.

Orders open in three ways:
- **`--for-human`.** Every queue command that takes the flag (add, add from an idea, batch add,
  merge, after, prioritize) also sets `state["ordered"] = {by, at, why}` on the campaign, whatever
  else it was given. The order's `ref` is the campaign's idea id, else its spec id, else its
  campaign id. Split children inherit `ordered`.
- **Approved epics.** Every `kind: epic` spec with status `accepted` or `in-progress` in a project
  the queue serves is an order. Accepting the epic is the approval, so no agent has to remember to
  register it.
- **`nw order add REF --why TEXT`** for anything else the human asks for.

`nw order drop REF --why TEXT` closes an order the human no longer wants. `nw order status
[REF] [--project P] [--json]` prints each open order with owner, parts, reason and last action.

**Parts** are recomputed on every evaluation:
- the order's campaigns, including split children;
- its specs, and for an epic every `parent:` child that is not rejected;
- every open split remainder, found with `specmeta.open_remainders` (SPEC-0665);
- for an epic, every unticked *Breakdown / sub-specs* line: the idea or spec it names, or an
  unfiled part when it names none.

`dropped:` and `deferred:` lines are not parts.

**Live.** A part is merged when its campaign is `DONE` with a merged commit (a hand-off only once
reconciled as merged), or, without a campaign, when its spec is `done`. A merged part is live,
except when its project's checkout is the dashboard server's `code_root`. Then it is live only if
the server in `server.json` is running and either the merged commit is an ancestor of its
`code_sha` or the commit changed nothing under `src/`. Without a `code_sha`, the server must have
started after the merge. An order is live when all its parts are.

**Owner.** `steward:<Project>` while a steward follower is armed for the project, else
`conductor`. It is computed at each evaluation and carried in the event. The conductor runs the
queue actions in both cases. An armed steward also gets the order's lines by mail, relays them to
the human and asks the human its questions.

### 2. Progress and lateness

A part **progresses** when either is true:
- a persona run or gate job of its campaign is running and not overdue (the `run_overdue` limit);
- within `stall_s` (900) it reached a milestone: a state transition other than into `PARKED` or
  `WAITING`, a run that finished without error, a passed gate, a merge, or being filed or queued.

A campaign whose last two failed gates share a failing test id does not progress by this rule,
whatever is running, unless a gate has passed since.

A part that waits on a dependency it **needs** takes the blocker's verdict: not late while the
blocker progresses, else late with the blocker's reason and the blocker as `subject`. A wait is
needed when the blocker is in the spec's `depends_on` closure, or the wait came from the idea's
`:AFTER:`. Parts with no campaign (unfiled, or filed and not queued) are considered only when no
queued part of the order progresses, so later steps of an epic are not reported early.

An order is late on a part that has not progressed for `stall_s`. It is also late when `now`
passes `first_forecast`, even if it is progressing. `first_forecast` is the latest `high` landing
time over the queued parts from `forecast.build`, stored the first time every queued part has one
and never changed. An order with no forecast has only the stall trigger.

**Reasons.** The first that matches wins. `cause` is always a key of `waits.CAUSES` (the epic's one
list of wait causes); `reason` refines it and adds no second list of wait causes.

| `reason` | Matches when | `cause` | Conductor action |
|---|---|---|---|
| `waiting_human` | open escalation, or a park only a person can clear | `parked` | ask at once through `steward:<P>`, or `nw queue escalate` without one |
| `unfiled_remainder` | a part with no idea or spec | `other` | `nw order file`, queue it, land the rewritten line |
| `not_queued` | a filed part with no campaign | `other` | `nw queue add … --for-human` |
| `red_main` | the project has an open red episode and the part is closing or held | `merge_held` | check `nw queue sentinel status`; if the fix is stuck or failing on another test, dispatch a sub-agent to fix that test on a branch and `nw queue merge <branch> --fixes-red` |
| `merge_held` | held by the close train | `merge_held` | find the holder; resolve its park or failed run |
| `repeat_test` | the same test id in its last two failed gates | `other` | run the test on the base; if it fails there, dispatch a sub-agent to fix it and `nw queue merge <branch>`; else leave it to the fix loop and say so |
| `runner_restart` | the runner is draining or dead | `runner_restart` | `nw queue runner status`; restart a dead runner; name what a drain waits on |
| `unneeded_wait` | waits on an item it does not need | `dependency` | `nw queue after <id> --remove <blocker>`; if a person set the wait (`provenance.locked`), ask |
| `no_slot` | waits for a campaign or gate slot | `campaign_slot` or `gate_slot` | `nw queue prioritize` if no person set the priority, else ask |
| `parked` | any other park | `parked` | decide the park by its existing row |
| `past_forecast` | past `first_forecast` and no row above matches | the largest wait cause of `waits.totals`, else `other` | name the slow part and stage; file it if a stage is slow |
| `stalled` | none of the above | `other` | read the campaign ledger and runner journal; act or ask |

### 3. Events

`orders.tick(cfg, now)` runs from the runner tick and from `events.sync`, so a dead runner is
still seen. It is idempotent under the register lock. A failure in it is logged and never breaks
the runner or a follower.

- `order_late`: `order`, `owner`, `reason`, `cause`, `part`, `subject` (episode number, blocker,
  test id or park), `since`, `action` (from the table), and optionally `after_wait`. It fires once
  per `(order, part, reason, subject)`. When several parts of one order are late for the same
  `(reason, subject)`, one event lists them.
- `order_live`: `order`, `owner`, `took_s`. It fires once.

In `agentic/quiet.py`, `order_late` is `wake` and is never held in a digest; `order_live` is
`hold`. The first evaluation after an install opens orders from the current state with their
clocks starting then, and opens none that is already live.

### 4. Acting

`nw order act REF --reason R --did TEXT` records an action on a fired lateness.
`nw order act REF --reason R --queue-owns` records that the queue is handling it. It is accepted
only for `red_main`, `merge_held` and `runner_restart`, once per `(order, part, reason,
subject)`, and lasts `stall_s`. A second one exits 1. If the part has not progressed when it
expires, `order_late` fires again with `after_wait: true`. A fired lateness with no recorded
action after `stall_s`, whose part is still late, is listed in `conductor_ping` as
`order_unanswered`, and the ping wakes the conductor.

`nw order file REF "<title>"` handles an unfiled part: it creates the idea (with the marker lookup
of `agentic/followups.py`, so it is filed once), records the link in the register, and prints the
rewritten remainder or Breakdown line. The conductor queues the idea with `--for-human` and lands
the line as a docs-only merge. The close step's rules on editing remainder lines are unchanged.

`skills/nw-conduct/SKILL.md` gets rows for `order_late` (the table above) and `order_live`. Its
`red_main`, `red_main_fix_opened` and `close_held` rows say that they need no action only until an
`order_late` names them. `skills/nw-steward/SKILL.md` gets the owner's duties: relay the lines,
ask the human, and report the answer.

### 5. Repeats become work

On each tick, per project:
- **Test:** the same test id failed a gate in 2 different campaigns within 7 days.
- **Stage:** the median time of a stage over the last 7 days is at least twice that of the 7 days
  before, with at least 5 samples in each, using the stage samples of `agentic/forecast.py`.

nw creates one `bug` idea with the evidence (campaign ids, gate times, or both medians) and queues
it through the normal idea add, at default priority. A marker (test id, or stage and project)
prevents a second filing while that idea is open. At most 3 are filed per project per day. A
refused queue add leaves the idea filed and reports a `note` event with the refusal.

### 6. Telling the human

One line per lateness, `<ref> late: <reason>, <part/subject>; <action>`, and one per live order,
`<ref> is live (<duration>)`. The late line is sent when the first `nw order act` is recorded, with
that action; after 300 s with none, it is sent with `conductor has not acted`. The queue sends
each line once through the desktop notifier escalations use (`notify.auto_argv` / `run_argv`) and
mails it to an armed steward. A failed notification is kept on the order and shown by
`nw order status`.

### 7. Settings

`agentic.orders`: `enabled` (true), `stall_s` (900), `file_repeats` (true). With `enabled: false`
no order event, line or filing happens. No order command changes a gate, a merge hold, a cost cap,
or a value a person set.

## Alternatives considered

- **Stricter conductor rules only** — the conductor already had the facts and recorded
  `no_action`; without an event naming the order nothing forces a second look.
- **A separate watching agent** — a third session with the same blind spot; the facts are in the
  ledgers and code can read them.
- **Register epics by hand** — relies on the memory that failed; an accepted epic is already the
  approval.
- **A second cause list** — the epic forbids it; `reason` refines `waits.CAUSES`.

## Acceptance criteria

- [ ] `--for-human` on each command listed in section 1 opens or joins an order, also with no wait
      and no priority given; split children stay in it.
- [ ] An `accepted` or `in-progress` epic is an order; `nw order add` and `drop` open and close
      one; `nw order status` shows owner, parts, reason and last action in text and JSON.
- [ ] Open split remainders and unticked Breakdown lines are parts, and `dropped:` and `deferred:`
      lines are not.
- [ ] A merged part of the dashboard's project is not live until the running server serves it, and
      is live at once when the merge changed nothing under `src/`; other projects' parts are live
      when merged.
- [ ] The owner is the armed steward, else the conductor.
- [ ] Each reason of the section 2 table is produced by its case with the stated `cause`, once per
      `(order, part, reason, subject)`.
- [ ] A part with a running, not overdue run or a milestone in the last 15 minutes raises nothing
      before the forecast passes, nor does a part behind a needed blocker that progresses.
- [ ] An order past its first forecast is late even while progressing, and the first forecast is
      never overwritten.
- [ ] `order_late` wakes a quiet conductor stream and is never folded into a digest.
- [ ] `--queue-owns` is accepted once for the three named reasons, refused otherwise, and an
      expiry without progress raises `order_late` again with `after_wait`.
- [ ] A late part with no recorded action after 15 minutes appears in `conductor_ping` and wakes
      the conductor.
- [ ] `nw order file` creates one idea for a remainder, however often it is run, and prints the
      rewritten line.
- [ ] A test failing in 2 campaigns and a doubled stage median each file and queue one bug with
      evidence; no second one while it is open, and at most 3 per project per day.
- [ ] The human gets one late line with reason and action per lateness and one line when the order
      is live, with or without a conductor running.
- [ ] With `agentic.orders.enabled: false` nothing is raised, sent or filed; no order command
      changes a gate, a merge hold, a cost cap or a person's wait or priority.
- [ ] The conductor skill has a row for every reason, and the steward skill states the owner's
      duties.
- [ ] A replay of the 2026-12-26 ledgers (IDEA-1673 to IDEA-1697, red episode 33) raises
      `order_late` for each cause present that day, once, with the right reason.
- [ ] (post-merge) A driven conductor session records an action for every `order_late` it receives.
      Check: run `/nw-conduct` for one working day, then `nw order status --json` shows no fired
      lateness without an action.

## Test plan

- **Automated tests:**
  - `tests/test_orders.py`, with the one module-level marker `pytestmark = pytest.mark.fast`:
    order opening and dropping; parts from split children, remainders and Breakdown lines; the live
    rule with a stale, current, absent and `code_sha`-less server record; owner; one case per
    reason, including its precedence over the next; progressing cases that stay silent (running
    run, recent milestone, needed blocker progressing, later epic step); forecast trigger;
    fire-once; `--queue-owns` limits and expiry; `order_unanswered`; quiet classification; idea
    filing and its dedup and daily cap (both repeat rules); human lines with a fake notifier;
    disabled setting; `nw order` CLI output; a skill-table test that every reason has a row.
  - `tests/test_orders_replay_integration.py`, with `pytestmark = pytest.mark.integration`: a
    trimmed fixture under `tests/fixtures/orders_2026_12_26/` taken from the live ledgers, events
    and red record (no personal data; a case whose ledger is gone is rebuilt from the Context
    above). `orders.tick` is stepped minute by minute. It asserts the exact list of
    `(minute, order, reason)` events, including the red-main hold, the chain of three needless
    waits, the unfiled roadmap remainder, the repeating tests and the unreported human park, and
    that nothing fires for work that was progressing. A scripted conductor then runs each event's
    table command against the fixture queue and records it.
  - Existing tests of the queue's `--for-human` provenance, `quiet.RULES` with its skill mirror,
    and event types are extended for the new key and types.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** queue one small idea with `--for-human` and an `--after` it does not
  need; after 15 minutes check the `order_late` event, the desktop line and `nw order status`;
  remove the wait, let it merge, and check the live line only appears once the server serves it.
- **Regression guard:** the affected tests at the queue's close gate; `python3 tools/spec_lint.py`.

## Rollout / migration

1. Land the register, evaluation, events and CLI together with the skill rows; no data migration,
   and campaigns without `ordered` are not orders unless their epic is.
2. Restart the runner and re-arm the conductor and steward followers.
3. Read the first tick's epic orders; drop any the human no longer wants.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass (`uv run pytest`); manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
