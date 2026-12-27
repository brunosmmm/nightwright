---
id: SPEC-0701
title: "Someone owns a person's order until it is live: the order register and live status"
short_title: "Order register and live status"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
parent: SPEC-0651
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling, conductor]
source_idea: IDEA-1703
depends_on: [SPEC-0665, SPEC-0669]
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
Nothing records what a person ordered, what its parts are, or whether it is live.

IDEA-1703 is delivered in four specs. This is the first: the record the others build on. The other
three are listed under Split remainders.

## Goals / Non-goals

**Goals**
- Every order from a person is recorded and tracked until all its parts, split-off parts included,
  are live, not merely merged.
- One piece of work is in one open order.
- Each order has one owner.

**Non-goals** (each is a split remainder below)
- Deciding that an order is late, the `order_late` and `order_live` events, and the replay of
  2026-12-26.
- The conductor's actions, the skill rows, and the lines sent to the human.
- Filing repeated test failures and doubled stage times as work.

Also out of scope: showing orders on the dashboard, and changing any gate, merge hold, cost cap,
wait or priority.

## Decision

nw keeps an **order register**. A new module opens an order for what a person asked for, computes
its parts and whether each is live, and names one owner. `nw order` shows and edits the register.
This spec raises no event and takes no action on the queue.

## Design

### 1. Register

New module `agentic/orders.py`. Register: `<data_dir>/agentic/orders.json` (`nw.orders.v1`),
written atomically under its own lock. An order has `ref`, `project`, `source`
(`for_human` | `epic` | `manual`), `opened_at`, `why`, `live_at` and `dropped`.

`orders.refresh(cfg, now)` opens orders, recomputes parts and sets `live_at`. It runs from the
runner tick and at the start of every `nw order` command. A failure is logged and never breaks the
runner. The first refresh after an install opens orders from the current state and opens none that
is already live.

### 2. Opening, joining and closing

Orders open in three ways:
- **`--for-human`.** Every queue command that takes the flag (add, add from an idea, batch add,
  merge, after, prioritize) also sets `state["ordered"] = {by, at, why}` on the campaign, whatever
  else it was given. Split children inherit `ordered`.
- **Approved epics.** Every `kind: epic` spec with status `accepted` or `in-progress` in a project
  the queue serves is an order, with the epic's id as `ref`. Accepting the epic is the approval, so
  no agent has to remember to register it.
- **`nw order add REF --why TEXT`** for anything else the human asks for.

**Joining.** A campaign or `REF` joins an open order, and opens none, when its idea, spec or split
origin is already that order or a part of it (an epic child, a Breakdown line or a remainder).
Otherwise it opens an order with `ref` = idea id, else spec id, else campaign id. An epic's
`source_idea` names the epic's own order. When an open order's ref becomes a part of an epic order
(the epic was accepted later), it is folded into the epic order and removed.

**Closing.** `live_at` closes an order. So do `nw order drop REF --why TEXT`, for an order the human
no longer wants, and an epic becoming `superseded` or `rejected`. A later `--for-human` command or
`nw order add` on a closed ref reopens it. Opening epics automatically never reopens one.

### 3. Parts

Parts are recomputed on every refresh:
- the order's campaigns, including split children;
- its specs, and for an epic every `parent:` child that is not rejected;
- every open split remainder, found with `specmeta.open_remainders` (SPEC-0665);
- for an epic, every unticked *Breakdown / sub-specs* line: the idea or spec it names, or an
  unfiled part when it names none.

`dropped:` and `deferred:` lines are not parts. One idea and its spec and campaign are one part.

**Which campaign counts.**
- A spec with status `done` is merged, whatever its older campaigns say.
- Otherwise a part is judged by its newest campaign that is not abandoned. An older failed or
  abandoned campaign is ignored.
- With only abandoned campaigns, it is a part with no campaign. This never drops the order; only
  `nw order drop` does. The part records `abandoned_by`.
- A `DONE` split campaign is replaced by its child parts. A `DONE` campaign that merged no product
  and has no children (a spec written or reviewed only) does not make its part merged; the part is
  judged as one with no campaign.

A part's `state` is `unfiled`, `not_queued`, `queued`, `active`, `parked`, `merged` (merged and not
live) or `live`.

### 4. Live

A part is merged when its campaign is `DONE` with a merged commit (a hand-off only once reconciled
as merged), or when its spec is `done`. A merged part is live, except in the **dashboard's
project**: the one whose checkout holds `src/nightwright/agentic/dashboard/`. There it is live only
when one of these holds:
- the merge changed nothing under `src/`;
- the server in `server.json` is running and the merged commit is an ancestor of its `code_sha`;
- the server is running without a `code_sha` and started after the merge.

A stopped server or a missing `server.json` leaves such a part `merged`. A part that is `done` by
spec status with no known merged commit is judged by the time the status reached the base branch
against the server's `started_at`. An order is live when it has at least one part and all its parts
are live.

### 5. Owner and CLI

**Owner.** `steward:<Project>` while that steward's mailbox follower holds its reader lock
(`events.reader_holder(cfg, "mailbox:steward:<Project>")`), else `conductor`. It is computed when
read, not stored.

`nw order status [REF] [--project P] [--json]` prints each open order with its owner, age and parts
with their states. `REF` also finds a closed order, and the order that holds a part. The JSON is
`nw.order.status.v1`. `nw order add` and `nw order drop` are the other two commands.

### 6. Settings

`agentic.orders.enabled` (default true). With `false`, `refresh` does nothing and no order opens;
`ordered` is still recorded on campaigns, and `nw order` says that tracking is off.

## Alternatives considered

- **Register epics by hand** — relies on the memory that failed; an accepted epic is already the
  approval.
- **Count merged as live** — the case the idea names is a merged page that the running server did
  not serve.
- **One spec for the whole idea** — too large for one campaign.

## Acceptance criteria

- [x] `--for-human` on each command of section 2 opens or joins an order, also with no wait and no
      priority given, and split children stay in it.
- [x] Every `accepted` or `in-progress` epic is an order; `nw order add` and `drop` open and close
      one; a dropped or live epic order is not reopened automatically.
- [x] Queuing an epic child with `--for-human` leaves exactly one open order containing it, also
      when the child was queued before the epic was accepted.
- [x] Split children, open split remainders and unticked Breakdown lines are parts; `dropped:` and
      `deferred:` lines are not.
- [x] Abandoned-then-requeued, abandoned-only, spec-`done`, split and no-product campaigns give the
      part state section 3 states.
- [x] A merged part of the dashboard's project is `merged` while the server is stopped or does not
      serve it, and `live` once it does or when the merge changed nothing under `src/`; other
      projects' parts are live when merged; an order is live only when all its parts are.
- [x] `nw order status` shows owner (the armed steward, else the conductor), age, parts and states
      in text and JSON.
- [x] With `agentic.orders.enabled: false` no order opens; a failing refresh does not stop the
      runner tick; no order command changes a gate, merge hold, cost cap, wait or priority.

## Test plan

- **Automated tests:** `tests/test_orders.py`, with the one module-level marker
  `pytestmark = pytest.mark.fast`:
  - opening by each `--for-human` command, epics, `add`, `drop`, reopening, and no order for work
    already live at the first refresh;
  - joining and folding: one open order per part;
  - parts from split children, remainders and Breakdown lines;
  - each case of "which campaign counts";
  - the live rule with a stale, current, stopped, absent and `code_sha`-less server record, a
    merge with no `src/` change, and another project;
  - owner with and without a steward follower; CLI text and JSON; the disabled setting; a refresh
    that raises inside the runner tick.

  Existing tests of the `--for-human` provenance are extended for `state["ordered"]`.
  `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** against a temporary data dir, queue one idea with `--for-human`, run
  `nw order status`, and check the order, its owner and its part state.
- **Regression guard:** the affected tests at the queue's close gate; `python3 tools/spec_lint.py`.

### Test record (2026-12-26)

- `uv run pytest tests/test_orders.py tests/test_order_provenance.py -n 4`: passed, again after
  the review fixes (`tests/test_orders.py`: 46 passed).
- `python3 tools/test_tiers.py --check`: exit 0.
- Manual, temporary data dir: queued with `--for-human`, then `nw order status` showed one order,
  owner `conductor`, one part `queued`. A spec (SPEC-0001) was queued instead of an idea: a
  campaign agent may not write the org, which queuing an idea does. Idea queuing is covered by
  the automated tests.
- The affected tests were left to gating.

### As shipped (2026-12-26)

- `agentic/orders.py`, `agentic/cli_orders.py`, `provenance.ordered`. `ordered.at` carries
  microseconds: a command whose `at` the order has not seen reopens a closed one.
- **The merged range.** A local merge is fast-forward only, so a merged commit's first parent
  is the branch's previous commit, often ahead of bookkeeping alone. "What the merge changed"
  (no change under `src/`, no product) is read from `close.target_sha`, the base it
  fast-forwarded from. A PR merge also records `target_sha`, but others may land before it
  merges: it is read against the first parent (merge commit, squash), below the branch's own
  commits (rebase), or from the pushed branch while the merge commit is not fetched.
- Only a product merge supplies the commit of a spec that is `done`.
- A server without `code_sha` is compared with the time of the campaign's `close` event.
- `nw order add` joins by the spec's source idea too. An idea that joins an order is a member of
  it, so the idea's other specs are parts.
- `nw order drop` takes the order's own ref. A part's id is refused and the message names the
  order, because a dropped order is not reopened automatically.
- "Merged no product" means nothing outside `docs/specs/`, `docs/reviews/` and `docs/LEDGER.md`.
  A merge request always counts as product.
- An epic whose parts are all live is not opened; it opens when an unlive part appears.
- Only campaigns that carry `ordered` open orders: one queued with `--for-human` before this
  shipped opens none.
- A spec remainder filed as a spec or idea stays a part after it is done, so it too must be live.

## Rollout / migration

1. Land the module, the `ordered` key and the CLI. No data migration: campaigns without `ordered`
   open no order of their own.
2. Restart the runner.
3. Read `nw order status`; drop any epic order the human no longer wants.

## Split remainders

- IDEA-1796 — Late orders raise order_late — Depends on SPEC-0701. A part progresses while a run or gate is
  running and not overdue, or within 15 minutes of a milestone, and not when its last two failed
  gates share a test. A part behind a needed blocker takes the blocker's verdict. An order is late
  on 15 minutes without progress or past its first forecast (stored once). One `order_late` event
  with `reason` and a `cause` from `waits.CAUSES`, never held in a digest, and one `order_live`,
  raised from the runner tick and `events.sync`. Reasons, first match wins: `waiting_human`
  (also a part abandoned by a person), `unfiled_remainder`, `not_queued`, `red_main`, `not_served`
  (merged and the dashboard server is stopped or does not serve the commit; cause `other`; subject
  the merged sha; action: check `nw dashboard status`, restart the server, ask the human if that
  fails or the checkout is not on the commit), `merge_held`, `repeat_test`, `runner_restart`,
  `unneeded_wait`, `no_slot`, `parked`, `past_forecast`, `stalled`. A part with no campaign is late
  only when every part in its spec's `depends_on` is merged, one per order at a time (lowest spec
  id, then Breakdown order). Epic orders found at the first refresh after install are reported once
  and raise no `not_queued` or `unfiled_remainder` until confirmed with `nw order add`. It fires
  once per (order, part, reason, subject) while the lateness lasts; progress clears it, so a new
  stall fires again; `past_forecast` fires once per part. A replay of 2026-12-26 raises exactly
  `red_main` (episode 33), `repeat_test` (each of the two unreliable tests), `unneeded_wait` (the
  three queued steps), `unfiled_remainder` (the roadmap page, IDEA-1699) and `waiting_human` (the
  unreported park), naming the order ref of each, and nothing for progressing parts; the fixture is
  hand-built from these facts when the ledgers cannot be read. The weeks of gates using 3 of 112
  cpus are not detected.
- IDEA-1797 — The conductor acts on late orders and the human is told — Depends on the late orders part.
  `nw order act` records each action; `--queue-owns` is accepted once, for 15 minutes, only for
  `red_main`, `merge_held` and `runner_restart`, then `order_late` fires again. A lateness with no
  action appears in `conductor_ping` and wakes the conductor. `nw order file` files an unfiled part
  once. The conductor skill gets one action per reason (a stuck red-base fix: a sub-agent fixes the
  test and `nw queue merge <branch> --fixes-red`), its `red_main`, `red_main_fix_opened` and
  `close_held` rows yield to `order_late`, and the steward skill states the owner's duties. The
  queue sends the human one line when an order is late, with reason and action, and one when it is
  live, by desktop notifier and steward mail, with or without a conductor. It never weakens a gate,
  merges past a red main, raises a cost cap or changes a person's setting. Post-merge check: a
  driven conductor session records an action for every `order_late`.
- IDEA-1798 — Repeated test failures and doubled stage times file bugs — Independent of the order register. The
  same test failing in 2 campaigns within 7 days, or a stage whose 7-day median is at least twice
  the previous 7 days' (5 samples each), files one bug idea with the evidence and queues it at
  default priority; deduplicated by marker, at most 3 per project per day, switched by
  `agentic.orders.file_repeats`.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass (`uv run pytest`); manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
