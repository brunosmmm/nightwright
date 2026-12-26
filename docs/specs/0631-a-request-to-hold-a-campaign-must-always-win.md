---
id: SPEC-0631
title: A request to hold a campaign always wins
status: done
owner: user
created: 2026-12-22
updated: 2026-12-22
kind: feature
source_idea: IDEA-1569
tags: [agentic, conductor, queue]
depends_on: [SPEC-0232, SPEC-0302, SPEC-0540, SPEC-0629]
parent: none
---

## Context

The independent review of SPEC-0540 found that a request to hold a campaign is silently
overridden. All references are to `src/nightwright/agentic/`.

1. **A hold is overridden by an automatic resume.** `nw queue park` during `CLOSING`, followed by
   a `base_moving` close result, parks with the step's own reason. SPEC-0540 records the request
   as `park.park_request`, but `queue._park` still schedules `park.auto`, and 60 s later the
   campaign is back in `CLOSING` and can merge. Other queue paths that leave `PARKED`
   (`config_recovered`, the cost-cap policy, `restart._resume`) ignore the request too.
2. **A request can be overwritten.** `_park_row`, the tick's admission and slot transitions, the
   run-start write and the interrupted-step writes store a snapshot read earlier, so a request
   written in between is lost (found by reading).
3. **Holds are invisible and partly honoured.** Escalating a held park re-parks it as
   `human_decision` without the request, so a withdrawal loses it. A conductor's
   `nw queue resume` does not look for a hold. CLI, TUI and dashboard park views do not show it.

## Goals / Non-goals

**Goals**
- A park made from, or during, a request to hold is never left by an automatic resume.
- No tick write loses a pending request.
- The hold survives re-parks and escalations; other agents' resumes refuse and name who asked.
- Park views say who asked for the hold and why.

**Non-goals**
- **Unread resume notes**, the second part of IDEA-1569. It gets its own spec, which depends on
  this one. That spec covers: recording each note's author; counting a note as read only when an
  implement or spec-write run returns a valid verdict (`verdict_ok`) that is not `blocked`, and
  otherwise carrying it into the next brief; refusing waivers and diverting `CLOSING` to
  `IMPLEMENTING` while a human's note is unread; a held park for `merge`, `revert` and split
  campaigns; and dashboard note text that matches each resume target (implementer, spec writer,
  or implementer before close). This spec leaves note handling and its page text unchanged.
- A new command to hold an already parked campaign (`plan_park` still refuses `PARKED`; only the
  race in Design §3 attaches a hold to a park).
- Refusing an agent's `abandon` of a held campaign.

## Decision

1. **A hold is `park.park_request`.** Every park that results from a request to park carries
   `{reason, detail, at, by}`, and it stays on the campaign until a resume or abandon.
2. **Who may release it.** A human always. An agent may release a hold it placed itself, or one
   the queue placed (`by: queue`, SPEC-0420 red-base rules). Every other agent is refused and told
   who asked and why. The queue never resumes a held park by itself, whoever placed the hold.
3. **A pending request is never lost** to a tick write, a re-park or an escalation.

Letting an agent release its own hold reads "agents' resumes refuse while it stands" as "may not
override somebody else's hold": otherwise every conductor park would need the human to undo it.

## Design

### 1. One rule in `_park`

`queue.hold_of(state) -> dict | None` returns `park.park_request` when `PARKED`, else the request
in `park_requested`. A `human_decision` request is not itself a hold (the open escalation already
guards it); its `replaces` entry, when present, is.

`queue._park` computes the hold from `state["park_requested"]` (through the rule above) and, when
the campaign is already `PARKED`, from the existing `park.park_request`. When both exist, a
human's wins. It writes `park.park_request` and, when held, never sets `park.auto`. This covers
the deferred park, the step-parked-itself paths in `_apply` (which drop their own `extra`
copying), `_park_row`, the `apply_error` park and the escalation re-park. `apply_park`'s immediate
park passes its own request as `park_request`.

`apply_park` never lets an agent's request replace a human's pending `park_requested`; it records
the second request as a ledger `note` only.

### 2. Releasing

`plan_resume` and `apply_resume` (the latter under the item lock) call one check: with a hold and
`by` neither `human` nor the hold's `by`, and the hold's `by` not `queue`, raise `ValueError`:
`<campaign>: <who> asked to hold it (<at>): <detail>; only <who> or a human can resume it`.
`by == "queue"` is refused for any hold. `apply_resume` clears the park and so releases the hold.

The other exits from `PARKED` skip a held park and leave it unchanged: the `config_recovered` loop
in the tick, `_cost_policy_parked` (no resume, no decision record) and `restart._resume`.
`_auto_resume_step` gives up (`_auto_give_up`, error `the park holds a request`) on a park that has
both `auto` and a hold, which state written before this change can have.
`_waive_classification` keeps refusing any held park, as SPEC-0540 does.

### 3. Writes and races

Every tick write of a campaign snapshot re-reads the campaign and writes under one item lock hold.

- **Writes that keep the state.** One helper, `_write_snapshot(cfg, cid, state) -> bool`, writes
  nothing when the on-disk `state` differs from the snapshot's. Otherwise it first takes
  `park_requested` from disk (set, or removed when disk has none), then writes. It replaces the
  direct `store.write_state` of a snapshot in `_record_backlog`, `_notify_steward`,
  `_prepare_run` (run start), `_prepare_marshal`, the interrupted-step branches of `_apply_step`,
  `_apply_spec_write`, `_apply_spec_review`, `_apply_triager`, `_apply_reviews`, `_apply_marshal`
  and `_apply_collator`, and the unknown-kind path. Writes that already re-read the campaign under
  the lock and modify that copy stay as they are. A new tick write of a snapshot uses the helper.
- **Writes that change the state.** `_park_row` and the listing-snapshot transitions (`slot_free`,
  `admitted`, `red_main_admitted`, `config_recovered`) write nothing when `state` or
  `park_requested` on disk differs from the snapshot; the next tick decides.
- **A park that wins the race.** When `apply_park` finds the campaign `PARKED` although its plan
  saw it live, it no longer raises: it attaches the request as `park.park_request` (human
  precedence as above), removes `park.auto`, appends a `note` and returns the state.

### 4. Escalations

Because `_park` preserves the hold, escalating a held park keeps `park_request`, and withdrawing
the escalation leaves it standing. A deferred escalation's `replaces` request becomes the hold
when it parks. An answered escalation does not release a hold; the human resumes.

### 5. Views

One formatter, `held by <by> (<at>): <detail>`, used by:
- `nw queue` list and show (`cli_queue.py`), including the parked tables with a detail column; a
  pending request shows as `park requested by <by>: <detail>`;
- the TUI campaign detail (`tui/agentic_model.py`) and overview "why parked" line
  (`tui/campaign_overview.py`);
- the dashboard handover block (`dashboard/parked.py`); with a human's hold, `waits_on` is `you`.

A parked row's `owner` is `human` when the hold is a human's.

`skills/nw-conduct` gains a row: a held park is left to its holder; tell the human who asked and
why.

## Alternatives considered

- **Only the human may release any hold** — conductor parks would all become human work.
- **Guard only `_park_row` and the admission transitions** — a request made while a step runs
  would still be erased when that step is interrupted.
- **Make `store.write_state` always keep the on-disk request** — resume, abandon and withdrawal
  remove it on purpose, and the store cannot tell those from a stale snapshot.

## Acceptance criteria

- [x] A park requested during `CLOSING` followed by a `base_moving` result parks with
      `park_request`, has no `auto`, and is still `PARKED` after ticks past the resume delay.
- [x] `config_recovered`, the cost-cap policy, `restart` resume and `_auto_resume_step` (with
      pre-existing `auto`) each leave a held park `PARKED`.
- [x] A request written between the tick's listing read and its park, admission or slot write is
      still honoured; `apply_park` on a campaign that parked after planning attaches the hold.
- [x] A park requested while a step runs survives the run-start write and that step being
      interrupted, and the campaign then parks with the hold.
- [x] A conductor's or steward's resume of another's hold fails at plan and at apply, naming who
      asked and why; a human's succeeds; an agent can resume its own or a `queue` hold.
- [x] An agent's park request does not replace a human's pending one.
- [x] Escalating a held park (immediate and deferred) keeps the hold, also after withdrawal.
- [x] CLI list and show, TUI detail and overview, and the dashboard block show who asked and why.

## Test plan

- **Automated tests:** new `tests/test_campaign_hold.py`, with the single module marker
  `pytestmark = pytest.mark.fast`, using the queue fixtures of `tests/test_advisory_waiver.py`:
  - hold in `CLOSING` + `base_moving`, then ticks past `resume_at` (fails today);
  - each other queue exit from `PARKED` against a held park; `auto` left over from before;
  - a request injected after the listing read, for park, admission and slot writes; the
    `apply_park` parked-meanwhile case;
  - a request injected after a run starts and before its interrupted result is applied, for an
    implement step and a review step; one injected before the run-start write (fails today);
  - resume permission by actor and hold owner, at plan and apply; request precedence;
  - escalate then withdraw, immediate and deferred (fails today);
  - CLI output, TUI detail, overview line and dashboard handover text show the hold.
- `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none beyond the automated cases; they drive the real tick.
- **Regression guard:** affected tests
  (`python3 tools/affected_tests.py --run uv run pytest -q`) and `python3 tools/spec_lint.py`.

### Test record (2026-12-22)

- `tests/test_campaign_hold.py`: 47 passed (all the automated cases above).
- `python3 tools/test_tiers.py --check`: exit 0.
- Affected tests (232 files), run with `-n 8` in two batches because one run exceeds 10 minutes.
  Failures found were fixed and their files re-run green: the `nw-conduct` row wording, three
  existing tests whose expected output this spec changes (`test_agentic_dashboard.py`,
  `test_tui_campaign_model.py`, `test_tui_queue_tab.py`), and tests that run a step for a
  campaign with no `state.json`. `test_history_fixture.py` exceeded its 20 s file budget once
  under parallel load; it passed without `-n`.
- After review: `tests/test_campaign_hold.py` 72 passed; `tests/js/parked.test.js` 12 passed
  under `test_dashboard_parked.py`. Removing any one of the park-key, snapshot-helper,
  state-moved, red-fix, attach or cost-escalation guards fails a test. Queue, events,
  conductor, dashboard, federation, waiver and TUI queue/campaign tests pass;
  `test_federation_mail.py` failed once under parallel load and passed without `-n`.
- The full suite was left to gating.

### As shipped

- An agent's request replaces no other agent's or human's pending or standing request (not
  only a human's); it is a ledger `note` only. It does replace the queue's, which any agent
  may release, so the agent's own hold stands. A human's replaces any.
- The `parked` event and the `conductor_ping` digest's parked items carry `park_request` when
  the park is held, so the `nw-conduct` row can match.
- `config_recovered` records its `resume` decision after the transition, so a skipped one
  records none.
- `_red_abandon` leaves a parked, queued or waiting campaign with a human's hold unchanged.
- When `apply_park` attaches to a park, the plan's `decision` becomes
  `park.decision_request` if the park has none.
- `_write_snapshot` still writes when the campaign has no `state.json` yet. The unknown-kind
  path already re-read the campaign under the lock and is unchanged.
- `_park_key` includes `park_request`, so a `waive-advisory` planned before a hold was attached
  does not release it. `apply_resume` also checks the hold before it records the decision.
- "Show" is `nw campaign show` (`cli_campaign.py`); `nw campaign list` shows the hold too. The
  hold goes first in a detail cell, so a narrow terminal cuts the park detail before it.
- The TUI's pending-request lines now name who asked.

## Rollout / migration

No data migration; `park_request` already exists and stays optional. Parks written before this
change with both `park_request` and `auto` are given up by `_auto_resume_step`. Restart the runner
and dashboard to load the change.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated and `python3 tools/spec_lint.py` exits 0.

## Open questions

None.
