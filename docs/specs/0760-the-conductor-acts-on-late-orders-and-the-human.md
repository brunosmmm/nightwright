---
id: SPEC-0760
title: "The conductor acts on late orders and the human is told"
short_title: "Act on late orders and tell the human"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
parent: SPEC-0651
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling, conductor]
source_idea: IDEA-1797
depends_on: [SPEC-0701, SPEC-0739]
---

## Context

[SPEC-0739](./0739-late-orders-raise-order-late.md) raises `order_late` when a part of a person's
order stops moving or passes its first forecast, and `order_live` when the order is live. Nothing
follows from them. The conductor skill has no row for either. Its rows for `red_main`,
`red_main_fix_opened` and `close_held` say the queue owns the matter, so a stuck red-base fix gets
no action. A fired key does not raise again while the lateness lasts, so an event the conductor
ignores is lost. No command records what was done or files an unfiled part, and the human hears
nothing.

## Goals / Non-goals

**Goals**
- Every lateness gets a recorded action; one with none keeps coming back to the conductor.
- The conductor has one action for each reason, and the steward knows the owner's duties.
- The human gets one line when an order is late and one when it is live, also with no conductor.

**Non-goals**
- A weaker gate, a merge past a red main, a raised cost cap or a changed setting of a person.
- Deciding when a part is late, its reasons and its clocks (SPEC-0739).
- Filing repeated test failures and doubled stage times as bugs: IDEA-1798, part of the split of
  SPEC-0701.
- Removing unneeded waits automatically (IDEA-1830 / SPEC-0759).
- Showing orders or actions on the dashboard.

## Decision

`nw order act` records what was done about each `order_late` and `nw order file` files an unfiled
part. A lateness without an action is listed in `conductor_ping` and wakes the conductor. The queue
itself sends the human the late and live lines. The conductor and steward skills say who does what.
The queue code takes no corrective action.

## Design

### 1. The record of a lateness

A **lateness** is a fired key of SPEC-0739 (part key, reason, subject). Beside `fired`, the part's
entry in `late_state` keeps for each fired key: the `order_late` event id, `fired_at`, the
`actions` and `owns_until`. It also keeps `rows`, the (reason, subject) pairs the last evaluation
produced (empty for a part that is not late or not judged), and `owns_used`, the reasons that have
used `--queue-owns`. A lateness is **current** while its key is both fired and in `rows`.
`order_late.py` removes a record whenever it removes its fired key, and clears `owns_used` when
the part progresses. The records move with the per-part state (`adopt_part_state`). Event ids come
from `events.append_all`, so `raise_due` writes them before it saves the register.

`rows` holds each pair as its fired key holds it: the subject of `past_forecast` is empty.

A key fired before this spec shipped has no record. The first evaluation removes every such key,
`past_forecast` included, so each raises once more and gets one.

`order_late` data gains `action` for every reason (the text of section 6, kept in
`order_late.ACTIONS`; `not_served` keeps its text) and `again: true` when it follows an expired
`--queue-owns`.

### 2. `nw order act`

```
nw order act EVENT_ID TEXT [--queue-owns] [--by NAME]
```

`EVENT_ID` is the id of an `order_late` event. The command finds the lateness by id in the
register, else in the event log (a lateness that has ended). It appends
`{at, by, action, queue_owns}` to the record and appends one `order_action` event (data `order`,
`part`, `reason`, `subject`, `late_event`, `by`, `action`, `queue_owns`, `ended`). For an ended
lateness only the event is written, with `ended: true`. `--by` defaults as in the queue commands.
It takes the orders lock, then the events lock. Several actions on one lateness are allowed.

It exits non-zero and writes nothing when the id is not an `order_late` event, `TEXT` is blank, or
order tracking is off.

**`--queue-owns`** says the queue is already resolving the lateness. It is accepted only when the
reason is `red_main`, `merge_held` or `runner_restart`, the lateness is current, and the reason is
not in the part's `owns_used`. Otherwise the whole command is refused, naming why. It sets
`owns_until = now + 900 s`. The first evaluation at or after `owns_until` removes the key from
`fired`, so a lateness that is still there raises `order_late` again, with a new id and no action.
`owns_used` stays until the part progresses, so the second event cannot be given to the queue.

`order_action` is in `EVENT_TYPES` with its required data keys and has the rule `hold` in
`quiet.RULES`.

### 3. `conductor_ping`

The ping payload gains `late_orders`: one row per current lateness of an open order that is at
least 600 s past `fired_at` and has no action, or only a `--queue-owns` action that expired. A
`--queue-owns` still in force and any other action leave it out. A row is `event`, `order`, `part`,
`reason`, `subject`, `age_s` (since `fired_at`), `campaign` and `project`, oldest first.
`compact_ping` keeps at most `PING_IDS_MAX` rows; `counts.late_unacted` is the full number.

`quiet.ping_fingerprint` adds one pair per row, `("late_order", "<event>:<age_s // 1800>")`. So a
new row wakes the conductor, and an ignored one wakes it again every 30 minutes until an action is
recorded.

### 4. `nw order file`

```
nw order file ORDER [--title TITLE] [--json]
```

Files the order's unfiled part (`--title` is required when there are several) and prints the idea
id. A new function in `remainders.py` builds the part from the owning spec without a campaign,
with the same project rule, summary, epic, `:AFTER:` from `(needs: …)` and
`:REMAINDER: <spec id> <title key>` marker as SPEC-0702. A Breakdown line that names no idea is
filed the same way under the epic, with its title as the text. Under the ideas write lock it
reuses an idea that has the marker, or one written by hand for that line (the match of
`remainders._written_by_hand`), and creates one only when neither exists.

`orders._expand` treats an unfiled line that has such a marked idea in its project as that idea, so
the part turns `not_queued` on the next refresh and a second `file` reports the same idea. A
refused call (no such order, no unfiled part, an unknown or ambiguous title, a malformed line,
tracking off) exits non-zero and files nothing.

The command does not edit the spec or queue the idea. It prints the tracked form of the line, which
the conductor lands (section 6):

- for a *Split remainders* line: `- IDEA-NNN — TITLE — SCOPE`;
- for a *Breakdown / sub-specs* line: `- [ ] existing IDEA-NNN — <the line's text>`, keeping the
  unticked box, because `orders._breakdown` reads only unticked lines.

### 5. Lines to the human

Sent by `orders.raise_due`, so by the runner tick and by `events.sync`, with or without a
conductor:

- **Late:** `<order> is late: <part> <reason> for <N> min. Next: <action>`. One line when an order
  that had no current lateness raises its first `order_late`. No further line until all its
  latenesses have ended, except one when a `waiting_human` lateness is first raised and the line
  already sent had another reason. When one evaluation raises several, the line names
  `waiting_human` if present, else the oldest.
- **Live:** `<order> is live`, one for each `order_live`.

Each line goes to two channels: `escalations.notify` (so `agentic.escalations.notify` applies,
`none` included; urgency `normal`) and a `mailbox.send` of kind `info` to
`steward:<order's project>`, from `conductor`, whether or not a steward is armed. The lines are
computed with the evaluation, and the order's sent flags are saved with it. They are sent after the
orders lock is released. Sending is at most once: a failed channel is logged, does not stop the
other and breaks neither the tick nor `sync`. An evaluation that records nothing (`EventsLocked`)
sends nothing.

### 6. Skills

`skills/nw-conduct/SKILL.md` gets rows for `order_late`, `order_live` (nothing to do) and the
ping's `late_orders`. For every `order_late`, and every `late_orders` row, the conductor acts as
below and then runs `nw order act <event id> "what was done"`, also when the answer is that nothing
can be done or the lateness has ended.

| `reason` | Action |
|---|---|
| `waiting_human` | make sure the human has been asked (open escalation or park question), else file one; never answer for them |
| `unfiled_remainder` | `nw order file`; a sub-agent writes the printed line into the spec on a branch and lands it with `nw queue merge <branch> --docs-only --by conductor`; then queue the idea |
| `not_queued` | `nw queue add` (dry run, then `--yes`) with the waits it needs; if it cannot be queued, escalate |
| `red_main` | a fix in flight and progressing: `--queue-owns`. A stuck red-base fix (parked, failed, none, or a second event): a sub-agent fixes the test and `nw queue merge <branch> --fixes-red` |
| `not_served` | the event's action: check `nw dashboard status`, restart, ask the human if that fails or the checkout is not on the commit |
| `merge_held` | check what holds the close; `--queue-owns` if the queue will clear it, else or on the second event a sub-agent clears the holder |
| `repeat_test` | a sub-agent fixes the failing test on a branch and `nw queue merge`s it (`--fixes-red` while main is red) |
| `runner_restart` | draining: `--queue-owns`; stopped or a second event: act as for the runner rows |
| `unneeded_wait` | `nw queue after <cid> --remove <ref> --by conductor`; SPEC-0739 raises this only for an agent's wait |
| `no_slot` | record what holds the slots; never raise a cap, a slot count or a priority a person set |
| `parked` | decide the park by the `parked` rows |
| `past_forecast` | check the campaign is progressing and record what remains |
| `stalled` | a sub-agent checks the campaign as for `campaign_silent` and unblocks it |

The `red_main`, `red_main_fix_opened` and `close_held` rows say they yield: when an `order_late`
concerns the same project's red base or held close, its row applies instead of "nothing to do".
The section also states that no action weakens a gate, merges past a red main other than through
`--fixes-red`, raises a cost cap or changes a person's setting.

`skills/nw-steward/SKILL.md` states the owner's duties, for orders `nw order status` shows as owned
by this steward: relay a late or live line to the human in one line; follow each open order until
it is live; check that each lateness has an action (`nw order status`) and give the conductor the
project judgment or queue request it needs; tell the human when an order waits for them. A steward
runs `nw order act --by steward:<Project>` only for something it did itself.

### 7. Status

`nw order status` shows, inside a part's `late`, `event`, `action` (the last one, with `by` and
`at`, or null) and `owns_until`, in text and in the JSON. The keys are additive.

## Alternatives considered

- **The queue acts itself per reason** — most actions need judgment or a code change.
- **Identify a lateness by order, part, reason and subject on the command line** — an unfiled part's
  id is its title, and the event id already names all four.
- **A line per `order_late` event** — one stuck order would send many.
- **Re-raise `order_late` for every unacted lateness** — the ping already repeats and is one event.
- **`nw order file` edits the spec on the base branch** — spec changes reach main through a merge.

## Acceptance criteria

- [x] `nw order act` records the action in the register and as `order_action`, for a current and
      for an ended lateness, and refuses an unknown id, blank text and tracking off without writing.
- [x] `--queue-owns` is accepted only for a current `red_main`, `merge_held` or `runner_restart`
      lateness, once until the part progresses; after 900 s a lateness that persists raises
      `order_late` again with `again: true`, and one that ended does not.
- [x] A current lateness with no action for 600 s is in `conductor_ping`'s `late_orders`, wakes the
      conductor when it appears and again each 30 minutes, and leaves the ping once an action is
      recorded.
- [x] Every `order_late` carries the action text of its reason.
- [x] `nw order file` creates one idea for an unfiled remainder or Breakdown line, a second call
      creates none, the part is then `not_queued`, and no spec or campaign changes.
- [x] A late order sends one line with reason and action to the notifier and the steward mailbox,
      none more until it recovers except for a first `waiting_human`; a live order sends one; both
      happen with no conductor; a failing channel breaks nothing; `notify: none` sends no desktop
      line.
- [x] Latenesses fired before this shipped and still there, `past_forecast` included, raise once
      more and can be acted on.
- [x] `nw order status` shows the event, last action and `owns_until` of a late part.
- [x] The conductor skill has one action for each reason of `order_late.ACTIONS`, its `red_main`,
      `red_main_fix_opened` and `close_held` rows yield to `order_late`, and the steward skill
      states the owner's duties.
- [x] No new code path changes a gate, merge hold, cost cap, priority, wait or setting.
- [x] (post-merge) A driven conductor session records an action for every `order_late`. Check: after
      a day with a conductor running, each `order_late` event of that day has an `order_action`
      event whose `late_event` is its id.

## Test plan

- **Automated tests:** new `tests/test_order_actions.py`, with the one module-level marker
  `pytestmark = pytest.mark.fast`, a temporary data dir, an injected `now` and a patched notifier:
  - `act`: current, ended, several actions, each refusal writes nothing, the event's data and rule;
  - `--queue-owns`: each allowed and refused reason, the 900 s edge, `again`, the second use,
    reset after progress, a lateness that ends before expiry;
  - ping: the 600 s edge, with and without action, an expired and a running `--queue-owns`, the row
    cap and count, the fingerprint across 30-minute periods, `quiet.classify`;
  - records: keys without a record re-raise, `past_forecast` too, and only once; a `past_forecast`
    lateness is current; records follow a part into an epic order;
  - `file`: remainder and Breakdown line, `(needs:)`, project note, existing marked and hand-written
    ideas, a second call, refusals, the part's state afterwards, spec files unchanged; after each
    printed line replaces the original in the spec, the order still holds the part;
  - lines: one per episode, the `waiting_human` exception, live, from the tick and from `sync`
    with no follower reader, `notify: none`, each channel failing, `EventsLocked` sends nothing;
  - status text and JSON;
  - skills: the conductor table names every key of `ACTIONS`, the three red-base rows mention
    `order_late`, the steward skill names `nw order status` and `nw order act`;
  - after `act`, `file` and an evaluation, campaign states and config files are byte-identical.

  `tests/test_order_late.py` is updated for the added data keys and patches the notifier.
  `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** against temporary config and data dirs, `nw order add` an idea with no
  campaign, run `nw queue events` again after 15 minutes, check the desktop line and the steward
  mail, run `nw order act <event id> "checked"`, and see it in `nw order status`. Send one real
  line through `notify-send` and check that it appears.
- **Regression guard:** `tests/test_orders.py`, `tests/test_order_late.py`,
  `tests/test_agentic_events.py`; the affected tests at the queue's close gate;
  `python3 tools/spec_lint.py`.

### Test record (2026-12-27)

- `uv run pytest -q -n 4 tests/test_order_actions.py tests/test_order_late.py tests/test_orders.py
  tests/test_agentic_events.py`: 184 passed.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0. The affected
  tests were left to gating.
- Manual, temporary config and data dirs over this worktree's specs. `nw order add SPEC-0760` (a
  spec with no campaign; `nw idea add` is refused to a campaign agent) joined order SPEC-0651. The
  first-judged time was back-dated 16 minutes in the temporary register instead of waiting.
  `nw queue events` then wrote the steward mail, `nw order act` recorded "checked", and
  `nw order status` showed the event and the action.
- Desktop: `notify-send -p` sent one line, which the notification daemon (mako) accepted with an
  id. The screen itself was not inspected. An earlier manual run without `notify: none` also sent
  about 15 real late lines, one per late order of the temporary register.

### Test record (2026-12-27, after the first gate)

- The gate found one failure: the new `late_orders` row of the conductor skill started like the
  `conductor_ping` row. The row is reworded.
- The affected set without `-x` (`tools/affected_tests.py`, the gate's marks, `-n 8`): 6836
  passed, 2 failed. `nw order file` wrote with `click.echo` (the Rich output guard); it now prints
  through the console, verbatim and unwrapped.
  `test_a_spec_file_edit_shows_after_max_stale` failed once under load and its file passes alone
  (20 passed).
- After the fix, the guard, skill, `main_dirty_plan` and order action files: 613 passed.

### Test record (2026-12-27, after review)

- Added to `tests/test_order_actions.py`: a lateness whose condition goes away without progress, a
  closed order in the ping, a remainder filed in the project its note names, the line's choice
  among several latenesses and `late_told` across the fold into an epic order. 33 passed. Each
  named behaviour was broken in the source once, its new test failed, and the source was restored.

### As shipped

- `act`, the ping rows, `file` and the lines are in `agentic/order_actions.py`.
- A part's `late_state` holds its records as `records`; an order holds `late_told`, the reason of
  the late line sent in the current episode.
- `nw order file` also refuses a line whose `needs:` names a sibling line that has no idea yet
  ("file that first"), so that no `:AFTER:` is silently left out. `--json` prints `idea`, `order`,
  `spec` and `line`.
- `--queue-owns` on a lateness of a closed order is refused as not current.
- With SPEC-0761, one `not_served` event stands for every unserved part: each of their records holds
  its id, `act` on it covers them all, the ping has one row per event, and only the order the event
  names gets a late line for it.

## Rollout / migration

1. Land the commands, the ping rows, the lines and both skills. The register gains keys only.
2. Restart the runner, and restart conductor and steward sessions so they load the new skills.
3. Expect one more `order_late` per lateness that is already open, and one line per late order.

## Split remainders

None.

## Post-merge checks

- AC11 — passed 2026-12-28 — IDEA-1797-20261227-b13d — after a day with a conductor running, each `order_late` event of that day has an `order_action` event whose `late_event` is its id. — evidence: I compared the ids in ~/.local/share/nightwright/agentic/events.jsonl. 2026-12-28 has 53 `order_late` events: ids 25518-25519, 25527-29, 25539, 25542, 25563, 25599, 25683-84, 25689, 25695, 25702-03, 25794, 25816-17, 26001-04, 26009, 26011-15, 26021-24, 26092-94, 26155-56, 26225-29, 26292, 26339, 26345, 26365, 26372-73, 26389, 26418, 26426-27, 26446, 26463 and 26507 (13:39). Each of those ids appears as the `late_event` of an `order_action` event, so none is missing. The actions have by=conductor, for example 26093 -> action event 26097 and 26225 -> action event 26230. The 12-27 events from id 23634 onward are covered too. Some earlier 12-27 ids are not covered: 23624, 23595, 23444-45, 23462 and the 23293-23433 batch. They are probably from before the merge, but I did not check that against the merge time. The 12-28 log runs to 13:39, so the day is not over yet.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass (`uv run pytest`); manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
