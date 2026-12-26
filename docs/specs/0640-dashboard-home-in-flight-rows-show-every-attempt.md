---
id: SPEC-0640
title: "Dashboard home: In flight rows show every attempt and send-back with its review score"
short_title: "In flight rows show every attempt"
status: done
owner: user
created: 2026-12-23
updated: 2026-12-23
kind: feature
source_idea: IDEA-1587
depends_on: [SPEC-0639]
tags: [dashboard]
parent: none
---

## Context

An In flight row on the home page draws a six-box flow card
([SPEC-0610](./0610-flow-v2-run-cards-on-the-dashboard.md),
[SPEC-0616](./0616-dashboard-campaign-card-mini-flow-graphs-drop.md),
[SPEC-0621](./0621-dashboard-home-status-line-first-in-flight-rows.md)). The drawing does not show
that a campaign was sent back for fixes. The only trace is the text `loop 0/3`, which a resume
resets. Of 144 merged idea campaigns, 49 were never sent back, 45 once, 15 twice, 9 three times
and 26 four times or more. One send-back is normal, so a row must show how many there were and
whether they help.

The reference layout is
[`docs/design/in-flight-attempts-mockup.html`](../design/in-flight-attempts-mockup.html). The ledger
already holds everything (`transition` and `review_outcome` events). The snapshot does not.

## Goals / Non-goals

**Goals**
- A glance at a row tells the attempt number, the phase, how often the work was sent back, whether
  the review score is improving, and the fix rounds left.
- The row matches the mockup's layout at phone and desktop widths, light and dark.

**Non-goals**
- The drilldown and "Across all campaigns" graphs do not change. `flow.js` does not change.
- The Delivered strip, Needs you, the status line, roadmap lanes and footer do not change.
- The snapshot keys `flow` and `flow_definition` stay. Nothing on the queue side changes, and no
  new ledger event is written.

## Decision

On the home page only, each In flight row replaces the mini flow graph, its staggered labels, the
badge, the loop text and the caption with: id and title; a headline in words with the send-back
count, score trend and fix rounds left; and a left-to-right track of Spec, one chip per sent-back
attempt, the current attempt (Build, Tests, Review), Close and Delivered. The facts (who, cost,
age) stay at the right, or go under the track on a narrow card. The server derives the attempts
from the ledger and adds them to each in-flight row of the snapshot, cached per campaign. This
replaces the card drawing rules of SPEC-0610 and SPEC-0616 on the home page only. It is one change.

## Design

### What an attempt is

A new pure module `src/nightwright/agentic/dashboard/attempts.py` reads `state` and `ledger` and
writes nothing. It walks the ledger in `seq` order and takes review outcomes from
`cost_policy.review_outcomes` (which also reads the legacy `review score S/P` notes).

- **Start.** A `transition` to `IMPLEMENTING` starts an attempt when none is open. So a retry, a
  wait for a slot, or a park and resume while an attempt is open starts nothing.
- **Sent back by review.** A review outcome `fix` ends the open attempt: `end: "review"`. A later
  `pass` outcome before the next entry to `IMPLEMENTING` (a human waiver) reopens that attempt with
  the new score. A `pass` outcome on an open attempt sets its `score` and `to_fix`. Any other
  outcome with no open attempt is ignored.
- **Sent back after failed tests or a closing check.** Entering `TRIAGING` from `GATING` (`tests`)
  or from `CLOSING` (`closing`) marks the open attempt as failed. The mark is dropped if the
  campaign then enters `GATING`, `REVIEWING` or `CLOSING` (retry or waiver). It ends the attempt if the campaign
  then enters `IMPLEMENTING` (triage fix, automatic resume, or a human resume of a triage park) or
  `DIVERGENCE_TRIAGE`. An entry to `IMPLEMENTING` that ends an attempt this way also starts the next.
- **Sent back by a limit.** A transition to `PARKED` with reason `loop_exhausted`, `round_budget`
  or `diverging` ends the open attempt, with `end` taken from the failure mark, or `review` when a
  review `fix` already ended it.
- **Reopened.** An attempt that was sent back, by a limit or otherwise, is reopened (`end`, `score`
  and `to_fix` all `null`) when the campaign then enters `GATING`, `REVIEWING` or `CLOSING` before
  the next entry to `IMPLEMENTING`, as after a human or conductor resume. A campaign in `WAITING`
  whose `resume_to` is one of those three counts as entering it. No new attempt starts and the
  number of attempts is unchanged. A later `fix` outcome or triage send-back ends it again.
- The count covers the whole life of the campaign. A resume does not reset it.

### Snapshot data

`flowcards.decorate` adds `progress` to each row of `needs_you`, `active`, `conductor_handling` and
`waiting` (not `delivered`). The keys `flow` and the rest of the row are unchanged.

When a row's `waiting_for` is not null, `flowcards.decorate` also sets
`wait_text = journey.waiting_text(row["waiting_for"])` on the row, outside the `progress` cache.
This covers waits in states other than `WAITING`: a `CLOSING` campaign queued in the close train,
and a `GATING` or `CLOSING` campaign waiting for a gate slot.

```json
{"stages": ["spec", "build", "tests", "review", "close", "delivered"],
 "spec_rounds": 2, "pass_score": 80, "fix_rounds_left": 2,
 "at": "tests", "park_reason": null,
 "attempts": [{"n": 1, "end": "review", "score": 44, "to_fix": 2},
              {"n": 2, "end": null, "score": null, "to_fix": null}]}
```

- `end` is `"review"`, `"tests"`, `"closing"`, or `null` for an attempt not sent back.
- `to_fix` is `major + must_fix` of the outcome. `score` and `to_fix` are `null` with no outcome.
- `spec_rounds` is 0 when the campaign never entered a spec state, else 1 plus the number of
  `spec_revise` transitions.
- `pass_score` comes from the campaign's resolved profile (`queue.review_params`). If the profile
  cannot be resolved it is the pass score of the latest review outcome, else `null`. It is never a
  literal 80.
- `fix_rounds_left` is `max(0, loop_max - counters.loops)`, or `null` when `loop_max` is unknown.
- `stages` depends on the campaign kind, plus any stage its ledger visited:

  | Kind | Base stages |
  |---|---|
  | `idea` | spec, build, tests, review, close, delivered |
  | `merge`, `revert` | close, delivered |
  | `split` | spec, close, delivered |
  | `fixforward` | build, tests, close, delivered |
  | any other | build, tests, review, close, delivered |

- `at` is the stage of the current working state (`TRIAGING` is `tests`); while parked or waiting it
  is the stage where the campaign stopped or will resume; `null` for queued and opening.
- `park_reason` is the park reason of a `PARKED` campaign.

`progress` is kept in the `flowcards` per-campaign cache entry. It is recomputed only when the
campaign's `state.json` or `ledger.jsonl` signature, or its resolved limits, change; for an
unchanged campaign `flowcards.decorate` neither rereads nor recomputes. The ledger reads the
queue-side view already does are unchanged. The value holds no age or clock, so it does not move
`rev`. A failure yields `{"error": "<Type>: <message>"}` for that row alone.

### Row text (`static/app.js`)

A pure exported function `progressModel(row)` returns the headline, phrases, chips and track; the
DOM code only draws it. `N` is the number of attempts and `sent` the number with `end`.

**Headline.** Ordinals are `First` to `Tenth`, then `Attempt 11`. The ordinal is `N` when the last
attempt is open, else `N + 1`.

| State | Headline |
|---|---|
| `SPEC_WRITING` / `SPEC_REVIEW` | `Spec, being written` / `Spec, in review` |
| `QUEUED` / `OPENING` | `Queued` / `Opening` |
| `IMPLEMENTING` | `Second attempt, building` |
| `GATING` / `TRIAGING` | `…, running tests` / `…, in triage` |
| `REVIEWING` / `CLOSING` | `…, in review` / `…, closing` |
| `DIVERGENCE_TRIAGE` | `After N attempts, in triage` |
| `WAITING`, or `GATING` / `CLOSING` with `wait_text` | `…, waiting` (`Spec, waiting` when `at` is spec) |
| `PARKED` | `Parked after N attempts` (`Parked before the first attempt` when N is 0) |
| `ABANDONED` | `Abandoned after N attempts` |

Singular is `1 attempt`. A campaign with no build stage, or with `N = 0` in `CLOSING`, says
`Closing`, `Waiting` or `Parked`.

**Send-back phrase** (only when `N >= 1`): `Not sent back` in plain text; `Sent back once`,
`Sent back twice`, `Sent back 3 times` in the repetition colour. When `sent >= 1` and at least two
attempts have a score, add `, getting better` if the last score is higher than every earlier one,
else `, not getting better`. The trend is left out once the open attempt has a score, because it
passed review.

**Fix rounds** (only when `sent >= 1` and `fix_rounds_left` is not `null`): `N fix rounds left`,
`1 fix round left` or `no fix rounds left`.

### Track

An `ol.track` with an `aria-label` naming the campaign. Items, left to right, only for stages in
`stages`:

1. **Spec**, with `N rounds` when `spec_rounds >= 2`.
2. **Chips**, one per sent-back attempt. With more than four, all but the last three become one
   dashed chip: `N earlier` / `all sent back`. A chip shows the attempt number, then:
   - for `end: "review"` with a score: a gauge, `Review 44`, and `2 to fix`, or
     `below <pass_score>` when `to_fix` is 0 (`sent back` when `pass_score` is `null`);
   - for `tests` or `closing`: a hatched placeholder with no fill and no pass line, `Tests failed`
     or `Closing check failed`, and `sent back`.
3. **Current box.** Only when `stages` has `build`; a campaign with no build stage has no box,
   the idle one included.
   - Open attempt: its number and Build, Tests, Review (only those in `stages`), each done, current
     or not started. In `ABANDONED` none is current and the box adds `Abandoned`.
   - Every attempt sent back, in `PARKED`, `WAITING`, `DIVERGENCE_TRIAGE` or `ABANDONED`: no number
     or steps, only the parked or waiting line below, `Triage: fix rounds not converging` or
     `Abandoned`.
   - No attempt yet, or every attempt sent back in `SPEC_WRITING`, `SPEC_REVIEW`, `QUEUED` or
     `OPENING` (a spec rework after the chips): a dashed idle box with the three steps not started.
4. **Close** and **Delivered**.

**Parked and waiting.** A row is parked when its state is `PARKED`. Otherwise it is waiting when it
has `wait_text`, in any state, or its state is `WAITING`.

- The step at `at` is marked parked or waiting, in amber, when that step is drawn: Spec, a step in
  the current box, or Close. A waiting step is not also marked current.
- The line is `Parked: <reason>`, or the wait line: `wait_text` with its first letter upper-cased
  (`Waiting to close behind X`, `Waiting for a gate slot (…)`), or `Waiting` when there is none.
- The line is written in the current box. With no current box, it is written in the Spec item when
  `at` is spec, else in the Close item.

So a merge campaign parked on a rebase conflict has Close marked parked and
`Parked: rebase conflict` in the Close item. An idea campaign parked at close has Close marked
parked and the line in its current box. A `CLOSING` row behind a close train reads `…, waiting`
with Close marked waiting; a `GATING` row waiting for a gate slot reads `…, waiting` with Tests
marked waiting.

`<reason>` is `no fix rounds left` for `loop_exhausted`, else the reason code with underscores as
spaces. The owner (`Needs you` or `Conductor`) is shown in the facts.

**Gauge.** An SVG with `aria-hidden="true"`: the fill is a `rect` whose `y` and `height` attributes
come from the score (0 to 100), and the pass line is a `line` at `pass_score`, omitted when it is
`null`. No element of the page carries a `style` attribute.

**Words and colour** (tokens of [SPEC-0620](./0620-dashboard-colour-tokens-one-meaning-per-hue-time.md)):
`--c-repeat` (orange) only for the send-back phrase, chips and gauges; `--c-wait` (amber) only for
waiting and parked; `--c-ok` (green) only for the current step. Each step has a glyph (`✓` done,
ring current, empty circle not started, `!` parked, `…` waiting) and visually hidden words saying
the same. Each chip has hidden text `Attempt` before its number. Connector lines are CSS only.

### Row layout and facts

Each `div.flight-row` holds a main column and a `div.flight-facts`. The main column has the
drilldown control (id, title as in SPEC-0627, headline and phrases) and, as its sibling, the
`ol.track`, so the list is not flattened inside a button. A click on the track also opens the
drilldown. A row with no campaign has plain text in place of the control.

Facts, three lines:
- **who:** for a parked row `Needs you` / `Conductor`; else `Waiting` for a waiting row (see
  Track), even while its state is `GATING` or `CLOSING`; else the running persona's name, `Tests`
  or `Closing` while gates run, or `Idle`;
- **cost:** `$2.63 of $15.00` (`formatUsd`), or `$2.63 · no cap`; `, at cap` when spent reaches the
  cap. In-flight rows no longer draw the cost bar;
- **age:** the ticking age, waiting time or park age, as today.

The state line of SPEC-0621 is dropped; the headline says it.

Wide cards use two columns (`minmax(0,1fr) 170px`). At a card width of 760 px or less (a container
query) there is one column: facts go under the track in a wrapping line, chips wrap, Spec, the
current box and the Close/Delivered group each take the full width, and connectors are hidden.
There is no sideways scroll at 390 px.

### Redraw and failures

Rows are redrawn only when their content changes (the signature includes `progress`, `wait_text`, state,
`why`, label and title), so focus survives ticks and ages keep ticking, as today. When `progress` is
missing or `{error}`, the row shows id, title, state, `flow not available`, the wait line when it
has `wait_text`, and the facts. A failed
list still shows its error line, and an empty page still says `Nothing in flight.`

The home-only card code in `app.js` (`flowCard`, `badgeText`) and its `.flow-card` /
`.flight-row .flow-graph` rules in `app.css` are removed. `loopText` stays for the drilldown.

## Alternatives considered

- **Add the send-back count beside the six boxes** — does not show whether fixes help, and keeps a
  drawing that hides the repetition.
- **Derive attempts in the page from the edge counts in `flow`** — counts lack order and scores.
- **Count `counters.loops`** — it resets on resume and would undercount.
- **A new ledger event per attempt** — old campaigns would have none; the existing events suffice.

## Acceptance criteria

- [x] An In flight row has no mini flow graph, badge, loop text or caption; it has id, title,
      headline and track in the mockup's order, with the facts beside or under them.
- [x] A retry of the same tests, a wait for a slot, and a park and resume during an open attempt do
      not change the attempt count.
- [x] A review `fix`, a triage fix after failed tests, a triage fix after a failed closing check,
      and a limit park each end an attempt as sent back; a `retry_gate` or waiver does not.
- [x] The count survives a resume that resets the loop counter.
- [x] After a limit park, a resume to `GATING`, `REVIEWING` or `CLOSING` reopens the last attempt
      with no new attempt; a later `fix` or triage send-back ends it again.
- [x] IDEA-1573-20261222-798a gives five attempts: 29, 72, 85, 70 sent back, then 81 passed. Cut
      before the fourth attempt's review it reads three times, getting better; cut at its park it
      reads `Parked after 4 attempts`, `not getting better`, `no fix rounds left`.
- [x] IDEA-1160-20261110-5c16 gives ten attempts, all sent back; after its seventh send-back the row
      reads `Eighth attempt, building` with `4 earlier` and chips 5, 6 and 7.
- [x] Headlines, send-back phrases, trend and fix-rounds text are as in the tables and rules above,
      including `Not sent back` as plain text and no fix-rounds text before a send-back.
- [x] Chips show score, gauge and `N to fix` or `below <pass score>`; other endings show
      `Tests failed` or `Closing check failed` with no gauge fill; at most four chip items show.
- [x] Spec shows `N rounds` only when revised.
- [x] `pass_score` and the gauge line follow the campaign's profile (70 for `frugal`, 90 for
      `thorough`).
- [x] Merge, revert, split, fix-forward and idea campaigns show only their stages.
- [x] Parked (owner and reason), waiting (and on what), queued, abandoned and
      `flow not available` rows are each still shown in words.
- [x] A `CLOSING` row behind a close train reads `…, waiting`, marks Close and says
      `Waiting to close behind X`; a `GATING` row waiting for a gate slot reads `…, waiting`, marks
      Tests and says `Waiting for a gate slot (…)`; both facts say `Waiting`.
- [x] A parked merge campaign shows the mark and `Parked: <reason>` on Close; an idea campaign
      parked at close marks Close and shows the reason in its current box.
- [x] On a second build over unchanged campaigns, `flowcards.decorate` reads no ledger and derives
      no `progress`, and `rev` is unchanged. One broken campaign does not fail its section.
- [x] The facts show who, cost against cap and a ticking age.
- [x] The track is an `ol` outside any button, states have glyphs and hidden words, the gauge is
      `aria-hidden`, and the page has no inline style.
- [x] Orange, amber and green are used only as stated under "Words and colour".
- [x] An unchanged snapshot does not redraw rows; focus and ticking ages survive.
- [x] At 390 px chips wrap, the current box is full width and nothing scrolls sideways; at 390 px
      and about 1500 px, light and dark, the page matches the mockup's layout.
- [x] The drilldown and "Across all campaigns" graphs are unchanged.

## Test plan

- **Automated tests:**
  - New `tests/test_dashboard_attempts.py`, with `pytestmark = pytest.mark.fast`.
    `python3 tools/test_tiers.py --check` exits 0. Fixtures under
    `tests/fixtures/dashboard_attempts/` are cut from real ledgers and keep only the fields the
    module reads (`seq`, `type`, transition `from`/`to`/`reason`, review outcome numbers, and the
    state's kind, profile, counters, state and park): a campaign never sent back, one with one
    review send-back, one with a failed-tests send-back, IDEA-1573-20261222-798a and
    IDEA-1160-20261110-5c16. It asserts the attempts lists, including the cuts named in the
    criteria. Small synthetic ledgers cover: closing-check send-back, `retry_gate`, wait and
    resume, waiver `pass` after `fix`, limit park from triage, a limit park resumed to `REVIEWING`
    (then `pass`, and then `fix`), to `GATING`, and waiting with `resume_to` `GATING`, legacy notes,
    `spec_rounds`, `stages` per kind (`revert` included), `pass_score` per profile and its fallbacks, and `fix_rounds_left`.
  - `tests/test_dashboard_flow_cards.py`: `progress` on the four in-flight sections and not on
    `delivered`; `wait_text` for close-train and gate-slot rows, following `waiting_for` without a
    ledger change; the cache (a second `decorate` over unchanged campaigns makes no
    `store.read_ledger` call and no derivation, counted by stubs); stable `rev`; and the per-row
    error.
  - `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`): `progressModel`
    for every row of the headline table, the phrases, trend, chip folding and box variants,
    including a parked merge campaign, an idea campaign parked at close, a `CLOSING` row behind a
    close train, a `GATING` row waiting for a gate slot and a spec rework after chips; DOM
    cases for the `ol`, gauge attributes, `aria-hidden`, hidden words, no `style` attribute, facts,
    drilldown clicks, `flow not available`, and no redraw on an unchanged snapshot. Cases that
    assert the old flow card are rewritten.
  - `tests/test_dashboard_assets.py` and `tests/test_dashboard_page_logic.py`: replace the
    assertions on the removed card rules with ones for the container query, the colour tokens and
    the wrap rules.
- **Manual verification:** serve this branch's dashboard against the real data dir
  (`uv run nw dashboard serve`). Check the five campaigns above against their ledgers (finished
  ones by loading their fixtures, cut as above, into a temporary data dir). Take screenshots at
  390 px and about 1500 px, light and dark, compare them with the mockup, check there is no
  sideways scroll and no CSP error in the console, and note the result here.
- **Regression guard:** `python3 tools/affected_tests.py --run uv run pytest -q`; the drilldown and
  aggregate flow tests pass unchanged; `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-23)

- `tests/test_dashboard_attempts.py` and `tests/test_dashboard_flow_cards.py` pass. So do all
  `tests/test_dashboard*.py`, including the node page tests on a real snapshot fixture.
  `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- Manual: this branch's server (`dashboard.server.make_server`, loopback) driven with headless
  Chromium at 390 px and 1500 px, light and dark. Real data dir: the two in-flight campaigns (a
  fix-forward and this one) showed their own stages. Temporary data dir with real campaigns cut
  mid-way: IDEA-1585, IDEA-1572, IDEA-1461, IDEA-1573 (before the fourth review and at its park)
  and IDEA-1160 (after the seventh send-back) read as their ledgers and the criteria say. Layout
  matched the mockup, no sideways scroll, no console or CSP message.
- The full suite was left to gating.
- After review: `tests/test_dashboard_layout.py` measures the page in headless Chromium at 390 px
  (no sideways scroll, facts under the track, full-width items, wrapping chips) and at 1500 px
  (facts beside the track). It passes here and skips on a box with no Chromium.
  Affected tests (`affected_tests.py --guards`, slow marks excluded): 2141 passed, 3 skipped
  (manual stub, a busy port, no IPv6). `test_tiers.py --check` and `spec_lint.py` exit 0.

### As shipped

- Manual verification used `make_server` from a small script: there is no `nw dashboard serve`
  command.
- Cases the Design leaves open: `at` is `review` in `DIVERGENCE_TRIAGE`, and the last working
  stage in `ABANDONED` (so earlier steps show done). A review send-back with no score shows
  `Review` / `sent back` with the hatched placeholder.
- A limit park on an open attempt with no failure mark ends it as `tests` when it stopped in
  `GATING` or `TRIAGING`, as `closing` in `CLOSING`, and otherwise as a fourth `end` value,
  `"limit"`, drawn as `Sent back` / `limit reached`, so no chip claims a review that did not run.
- A limit park recorded as `human_decision` (an escalation was pending) is read from the `park`
  event's `escalated_from`. A `resume` event to `GATING`, `REVIEWING` or `CLOSING` also reopens
  the attempt, so a resume that waited for a slot stays reopened if parked again.
- A `WAITING` row's wait line is the campaign-slot wait (`Waiting for a campaign slot …`).
- The `progress` CSS rules stay: the colour-token tests name them, although no page element draws
  a `<progress>` now.

## Rollout / migration

No data migration. Attempts are derived from existing ledgers. The snapshot key is additive, so an
old page ignores it; a reload picks up the new assets.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed and noted.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
