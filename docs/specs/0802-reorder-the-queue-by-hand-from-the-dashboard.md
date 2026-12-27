---
id: SPEC-0802
title: "Reorder the queue by hand from the dashboard"
short_title: "Reorder the queue by hand"
status: proposed
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1868
parent: SPEC-0651
kind: feature
tags: [agentic, dashboard, scheduling]
depends_on: [SPEC-0740, SPEC-0777, SPEC-0799]
---

## Context

The human asked on 2026-12-27: "I would like to add the capability to arbitrarily reorder the queue
from the dashboard." Today the order of queued items is priority, then age (`queue.admission_key`).
`nw queue prioritize` only moves an item between priority groups, and the dashboard cannot move
anything.

The human approved a mockup the same day,
[`docs/design/time-and-order`](../design/time-and-order/README.md): a queued row can be dragged to
any place or moved with First, Up, Down and Last in its hover, and "You changed the order" next to
Queued lists the moves, with Undo. The note on the idea says: "Keep the layout of the live page: only
add what the mockup adds." and "A place set by a person is never changed automatically; waits still
hold." The mockup keeps the order in the page's memory and does not work out new landing times.

```nw-picture
part: Queue
pictures:
  - type: stored data
    title: A place you set by hand is stored, with your moves kept for Undo
    records:
      - {name: Queued item, where: Queue, fields: [its priority, its place in the list], mark: changed}
      - {name: Your moves, where: Queue, fields: [what was moved, how the list stood before], mark: new}
    links:
      - [Your moves, Queued item, restores places of]
```

## Goals / Non-goals

**Goals**
- A person puts any queued item at any place in the Queued list, and admission follows that order.
- The new order shows at once, and new landing times follow within seconds while the runner runs.
- Each move can be undone.
- nw never changes a place a person set.
- An item that waits for other work keeps waiting wherever it stands, and the page says so.

**Non-goals**
- Automatic reordering with undo (IDEA-1793).
- A CLI command to move an item. `nw queue backlog` shows the hand-set order.
- Moving parked, waiting or running campaigns; the list holds queued ones only.
- The order of gate slots and Slurm jobs. It stays by the item's priority.
- Dragging on a phone-sized screen. First, Up, Down and Last work there.

## Decision

A queued campaign can carry a stored **place**, which comes before its priority in the one admission
order every reader already uses. The dashboard writes places through a checked, audited route, and
keeps a record of the moves for Undo. The runner recomputes the forecast as soon as a place changes.

## Design

### The place (`agentic/order_hand.py`, new; `queue.py`)

A campaign's state may hold `place = {"band": 1..5, "seq": n, "moved": bool, "at": iso}`.

- `admission_key` uses the place only while the campaign is `QUEUED`. A placed one sorts by
  `(band, 0, seq, "", id)`, an unplaced one by `(priority, 1, 0, created_at, id)`. So with no
  place anywhere the order is as today.
- `slot_key` keeps its rules (band where it had priority; `WAITING` before `QUEUED` in one group)
  and takes the rest from this key, so `slot_order`, `pick_admissions`, `backlog_view`, the
  forecast and the restart pick all follow the place.
- **Held** campaigns are `PARKED` or `OPENING` ones that hold a place; both can return to
  `QUEUED`. A held one's key for a move is the placed key above.
- **Move** `(campaign, before)`: take the queued list in admission order, take the campaign out,
  and put it before `before` (`null`: last). It takes the band of the queued item now above it, or
  of the one below when it is first. Every other item keeps its band (its place's, else its
  priority). Held campaigns are merged into the list by their key before the renumbering, so each
  keeps its rank among its neighbours; the moved campaign goes directly after the queued item above
  it (directly before the one below when it is first). Every queued campaign and every held one
  then gets `seq` 1..n in list order; only the moved one gets `moved: true`, and an earlier
  `moved: true` stays. `before` in the move request and the shown positions count queued campaigns
  only.
- So an item that arrives later stands after the placed items whose band is its priority or better,
  and before those with a worse band. No new item changes the order among the placed ones.
- The priority of a moved item does not change.
- A place stays on a campaign that leaves `QUEUED`. One that is parked and returns to the queue
  stands where its rank among its neighbours puts it, after the moves made meanwhile too. Equal
  keys are settled by id.
- Waits, the project cap, park requests and the start of a red project's repair before all others
  (SPEC-0772) are unchanged: an item that may not start is skipped, not moved.
- A move writes under one order lock and each campaign's item lock, only to campaigns still
  `QUEUED` or, for this renumbering, held. A tick that runs at the same time must not write the old
  place back.
- The moved campaign's ledger gets a note "moved in the queue by hand: 5 → 2", by `human`. A move
  is not an order in the sense of SPEC-0701 and sets no `ordered` record.

### The moves and Undo

`<data_dir>/queue_moves.json` holds the moves, oldest first:
`{"id", "campaign", "from", "at", "before": {<campaign>: <place or null>}}`, where `from` is the
position before the move and `before` the places the move overwrote, those of held campaigns
included.

- **Undo the last move** takes the newest entry and removes it; **Undo all** takes the oldest entry
  and empties the record.
- Both restore the chosen entry's `before` on the campaigns that are `QUEUED` or held, and remove
  the place from every `QUEUED` or held campaign that it does not name, so a campaign that arrived
  later stands as an unplaced item again. This holds also after other entries were pruned.
- Each write first removes the entries of campaigns that are neither `QUEUED` nor `PARKED`.
- An unreadable record refuses move and undo. Admission does not read it.

### Priority changes and nw's own changes

- A priority change that alters the priority of a placed campaign removes its place when the change
  is a person's (`provenance.locked` on its record: by `human` or `--for-human`), or when the
  campaign was not moved by hand. It then stands where its new priority puts an unplaced item,
  behind the placed ones of that group. A person's change also removes the campaign from every
  `before` in the moves record and drops its own entries, so that Undo cannot reverse it.
- Any other priority change to a moved campaign is stored and leaves the place. `nw queue
  prioritize` then says "it keeps the place a person gave it".
- An item that was not moved by hand and gets a better priority can pass a moved one of a worse
  band, as a more urgent new item does.
- Order suggestions: `ordering_facts` marks a moved campaign `priority_locked`, so a suggestion that
  would pass it is `locked`, and `ordering` makes no `prioritize` result for a moved campaign. Where
  `ordering.py` reads a priority from `order[0]` it reads the entry's `priority`, and its copy of the
  slot key follows the new shape (a simulated priority change drops an unmoved item's place).
- `ordering.resolve` and `ordering_facts.newest_of_idea`, which read `order[1:]` as age, read the
  entry's `(created_at, id)` instead; `ordering_facts.ref_entries` adds `created_at` to its entries.
- `ordering_facts._schedule`, which simulates the estimates, also removes `place` from an unmoved
  campaign's state when it simulates a priority.

### New landing times (`forecast_log.Recorder`)

The recorder's comparison set also holds each queued campaign's place. A change of a place starts a
computation on the next tick without `MIN_GAP_S`; one already running finishes first and the next
starts after it. Until then the rows keep their previous times. With no runner the times stay as
they are.

### Snapshot and write route (`agentic/dashboard/`)

- The `backlog` section gets `moves`: `[{"campaign", "from"}]` for entries whose campaign is
  `QUEUED`, oldest first; null when the record is unreadable. `watermark()` includes the record.
- New `queue_order_actions.py`; `server.py` routes `POST /api/queue-order/(plan|apply)` through
  `_post_answer`, with the CSRF value, same origin, audit, `no-store` and cache expiry of the other
  writes. The body is `{"form": "move", "campaign": …, "before": … | null}`, `{"form": "undo"}` or
  `{"form": "undo_all"}`, plus `plan_token` on apply. Anything else is a 400.
- The token binds the form and its arguments, and for both undo forms the newest move's id. `plan`
  writes nothing and answers `{summary, effects, plan_token}`; `apply` answers `{summary}`.
- A `campaign` or `before` that is not queued, or an undo with no listed move, is a 409 with a
  reason ("the queue changed: … is no longer queued"), and nothing is written.

### Home page (`static/home.js`, `static/app.js`, `static/app.css`)

Words, places and drag behaviour are those of `docs/design/time-and-order` (`build.py`, `mock.js`).

- **Drag.** A row of the Queued panel and of the whole list can be dragged (not on a phone-sized
  screen): a small label with the title follows the pointer, a line marks the drop place (under a
  row further down, over a row further up), and Escape cancels. A press that moves less than 6px
  stays a click. The page does not redraw the list during a drag.
- **Buttons.** The row's hover gets First, Up, Down and Last under "Place in the queue"; a button
  that would not move the item is disabled. When the item waits for other work, the line "It keeps
  waiting for the work above, wherever it stands." follows.
- **You changed the order.** With at least one listed move the Queued head shows this trigger
  before the suggestions trigger. Its panel lists each move (identity mark, title, "from 5 to 2",
  the second number being the current position), then "nw does not change an order you set.",
  "Undo the last move" and "Undo all".
- A drop or a click posts `plan`, then `apply`, with no confirm step, through the existing write
  helper with its `bad_csrf` retry, then fetches the snapshot. The move controls are disabled
  meanwhile. A refusal or timeout shows the reply's `error` in the Queued head until the next move
  and fetches the snapshot again.

## Alternatives considered

- **Move by changing the priority** — cannot express a place inside a group, and rewrites a value
  that also ranks gate slots.
- **One ordered list file that admission reads** — `admission_key` is a function of one campaign's
  state and has many readers; a field on the state reaches all of them.
- **A place on the moved item only, between its neighbours' ages** — campaigns filed in the same
  second leave no key between them.

## Acceptance criteria

- [ ] A queued campaign can be moved to any position, including across priority groups, and
      `backlog_view`, `pick_admissions`, `slot_order` and the forecast follow it. With no place the
      order is as before.
- [ ] A campaign added after a move changes no order among the placed ones, and stands behind those
      whose band is its priority or better.
- [ ] A moved item that waits for other work is not admitted before that work is done.
- [ ] A moved campaign that is parked keeps its rank among its neighbours through later moves of
      other items, and stands there when it is resumed to `QUEUED`.
- [ ] A priority change that is not a person's leaves a moved campaign where it stands; a person's
      change moves it to its new group and Undo does not reverse that change.
- [ ] No `prioritize` order result is made for a moved campaign, and a suggestion that would pass
      one is `locked`.
- [ ] "Undo the last move" restores the order before that move and "Undo all" the order before the
      listed moves. A campaign that arrived later stands as an unplaced item, also when a later move
      had placed it and that move's entry was pruned.
- [ ] With places present, a ref still resolves to the newest campaign, and a priority estimate for
      a placed, unmoved item reflects the simulated priority.
- [ ] A move or undo through the routes is audited. A `plan`, a bad or missing token or CSRF value,
      another origin, or a campaign that is no longer queued changes nothing.
- [ ] After a move or undo the recorder starts a forecast on its next tick, without the minimum gap,
      and the snapshot shows the new order without waiting for it.
- [ ] A queued row can be dragged to any place and moved with First, Up, Down and Last; a waiting
      item's hover says it keeps waiting.
- [ ] "You changed the order" shows only with a listed move, and its panel has the words of the
      Design.
- [ ] Nothing else on the home page moves, and it fits its existing sizes with both triggers.

## Test plan

- **Automated tests:**
  - New `tests/test_queue_hand_order.py`, with the one module-level marker
    `pytestmark = pytest.mark.fast`: the keys with and without places, move to first, last and
    across groups, later arrivals, waits, the slot order with `WAITING` campaigns, park, move
    another item and resume, both kinds of priority change, both undo forms, both undo forms with a
    campaign that arrived after the oldest move and was placed by a later one (also after that later
    entry was pruned), pruned entries, an unreadable record, a concurrent tick, and the ledger note.
  - New `tests/test_dashboard_order_actions.py`, marker `pytestmark = pytest.mark.fast`: both routes
    for the three forms, token, CSRF and origin refusals, extra fields, a campaign that left the
    queue, audit lines and the cache expiry.
  - `tests/test_order_priority.py`: no `prioritize` for a moved campaign, `locked` when passing
    one, priority read from `priority`, a ref resolves to the newest campaign also when places
    exist (through `resolve` and `newest_of_idea`), and a priority estimate differs from the current
    one for a placed, unmoved item.
  - `tests/test_forecast_log.py`: a changed place starts a computation without the gap, also after
    one that was running.
  - `tests/test_dashboard_snapshot.py`: row order, `backlog.moves`, the unreadable record and the
    rebuild after a change to the record.
  - `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`): the buttons and
    their disabled states, the waiting line, a drop up and down, Escape, a click that is no drag,
    no drag on a phone, the trigger and panel, the two posts, refusal and timeout.
  - `tests/test_dashboard_layout.py`: the home page sizes with both triggers, and the open panels
    inside the window.
  - `tests/test_dashboard_assets.py`: the stylesheet rules hold.
- **Manual verification:** compare the words and places with `docs/design/time-and-order` and note
  the result under `### Test record`.
- **Regression guard:** the test files above pass; `python3 tools/spec_lint.py` exits 0;
  `python3 tools/test_tiers.py --check` exits 0.

## Rollout / migration

No migration. A campaign without `place` orders as before, and a missing moves record means no moves.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; the named tests pass and the project's gates pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
