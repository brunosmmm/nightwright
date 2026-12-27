---
id: SPEC-0728
title: "Park judge auto mode: the queue and the conductor apply the judgement choices a person listed"
short_title: "Park judge auto mode"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
source_idea: IDEA-1762
parent: none
depends_on: [SPEC-0719, SPEC-0722]
tags: [agentic, queue, dashboard]
---

## Context

[SPEC-0710](./0710-park-judge-in-suggest-mode-a-read-only-deep-tier.md) records a suggestion for
each `spec_status` park. [SPEC-0719](./0719-applying-park-judgements-an-optional-auto-mode.md)
and [SPEC-0722](./0722-apply-and-undo-the-rework-park-judgement.md) let a person apply and undo
`defer`, `implement` and `rework`. A campaign still waits until that person runs
`apply-judgement`, even for a kind of choice they would always accept.

This is the second split remainder of SPEC-0719: an opt-in mode in which the listed choices are
applied without the person.

## Goals / Non-goals

**Goals**
- With no config, or `mode: off` or `suggest`, only a person applies, as today.
- With `mode: auto`, the queue applies a current suggestion whose choice is in `apply`, once, and
  a restart neither loses nor repeats it. The conductor may apply under the same limits.
- One undo stops all automatic applying on that campaign.
- Applied judgements are visible on the campaign page, and the mode is documented.

**Non-goals**
- Applying `escalate`, or answering a scope or product question.
- Letting the queue or the conductor undo, or waive a reworked spec's review.
- Deferring a criterion that has no `(post-merge)` marker.
- Changing what `defer`, `implement`, `rework` or undo do.
- Apply or undo buttons in the dashboard.

## Decision

Add the value `auto` to `agentic.auto_decisions.mode` and a list `agentic.auto_decisions.apply`
of `defer`, `implement` and `rework`, empty by default. A new tick step applies, as `queue`, a
current suggestion that passes the apply check. The check gains `mode`, `not_listed` and
`auto_stopped`, which bind the queue and the conductor; only `--by human` skips them. `not_human`
is relaxed for `queue` and `conductor` in `auto` mode and nowhere else. This extends SPEC-0719's
"for a person only" rule for apply; undo stays for a person only.

## Design

### Settings

`agentic/auto_decisions.py`:

| Key | Values | Default |
|---|---|---|
| `mode` | `off`, `suggest`, `auto` (YAML `false` still reads as `off`) | `off` |
| `apply` | a list whose items are `defer`, `implement`, `rework` | `[]` |

```yaml
agentic:
  auto_decisions: {mode: auto, apply: [defer, implement]}
```

A value of `apply` that is not a list, or has any other item (`escalate` included), reads as the
empty list as a whole and adds a config problem. Both keys are overridden key by key in
`project_auto_decisions`, only the user config is read, and changes apply to the next tick, as
for the other keys.

`auto` includes everything `suggest` does. The two `== "suggest"` checks in
`agentic/park_judge.py` (`candidate`, and the refiling branch of `settle`) accept both values.
`settings_text` adds `apply <items>` (or `apply (none)`) in `auto` mode only.

### Apply check

`park_apply.apply_blockers` gains these rows. All other rows of SPEC-0719 and SPEC-0722 bind
every actor, a person included.

| Code | Blocks when |
|---|---|
| `not_human` (changed) | `by` is not `human`, unless `by` is `queue` or `conductor` and `mode` is `auto` |
| `mode` | `by` is not `human` and `mode` is not `auto` |
| `not_listed` | `by` is not `human`, there is a judgement, and its choice is not in `apply` |
| `auto_stopped` | `by` is not `human` and any `applied_judgements` entry of the campaign is `undone` |

`mode` and `apply` are the effective settings of the campaign's project, read at each check,
including the re-check under the item lock. `auto_stopped` covers every undo, a record-only one
on a `HANDED_OFF` campaign included, and every choice. A person can still apply another choice
(SPEC-0719's once-per-choice rule stays). `defer_unmarked` binds the queue and the conductor, so
an unmarked criterion is never deferred. `undo_blockers` is unchanged: `queue` and `conductor`
get `not_human`. `_HINTS` gets a line for each of the three new codes.

### Apply by a non-person

`park_apply.apply(cfg, cid, by=..., write=True)` is the one path for all three actors, with the
same entry, events and `park_judge.apply.<choice>` decision record, carrying `by`.

`plan_resume` today refuses a `conductor` resume with no earlier decision record
(`_require_decision`). With `skip_allowlist=True`, which only apply passes, it asks for none:
apply writes its own record after the state write, so a blocked attempt still leaves none.

`nw queue apply-judgement --by` keeps the choices `human|conductor` and its default
(`$NW_MAILBOX_ADDR`, then `human`); `queue` is not a command-line value. The help text of the
option says when a conductor may apply.

### Tick step

`park_apply.auto_apply(cfg, flying)` is called by `_tick` (`agentic/queue.py`) inside the
`admit_new and not draining` block, before the judge is started. For each `PARKED` campaign that
is not in `flying`, it applies with `by="queue"` when all of these hold:

- the park reason is `spec_status` and the effective `mode` is `auto`;
- the latest judgement is `announced` (so `park_judged` and any escalation filing come first);
- `apply_blockers(cfg, state, record, "queue")` is empty.

The step keeps no state of its own: it decides from `judgements` and `applied_judgements`. The
entry is written in the same state write as the transition, so a tick that dies before that write
applies on a later tick, and one that dies after it does not apply again. Snapshot files left by
an interrupted `rework` apply are overwritten by the next one. A death between the state write
and the decision record loses only that record, as for a person's apply; the entry and the
`judgement_applied` event remain.

`Blocked` is skipped silently. Any other error is journaled as `park_judge_apply_failed` with the
campaign, never fails the tick, and the next tick tries again. A suggestion recorded in `suggest`
mode is applied after a switch to `auto` if it still passes the check.

The once-per-choice rule bounds a campaign to at most three automatic applies. Apply never raises
a cost cap or resets a loop counter.

### Conductor wake rule

The conductor acts only on events, and `park_judged` is held today. In `agentic/quiet.py`,
`park_judged` becomes conditional (`cond`). `classify` answers `wake` when the campaign's
effective `mode` is `auto`, the campaign is still `PARKED` `spec_status`, and
`apply_blockers(cfg, state, latest, "queue")` is non-empty: the queue will not apply it.
Otherwise it holds the event, as today: in `off` or `suggest`, for a suggestion the queue will
apply, and for one it has already applied (the campaign has left the park). A state or check that
cannot be read wakes.

A tick that is draining or not admitting, or an apply error, does not wake: a later tick applies.

### Conductor skill

`skills/nw-conduct/SKILL.md`:

- The `parked.spec_status` row keeps today's handling for `off` and `suggest`, and adds for
  `auto` (shown by `nw queue auto-decisions`):
  - On `parked`, while this park's judgement (one made since the park) is missing or `running`,
    do not resume and record no decision. `park_judged` now wakes you in `auto` mode when the
    queue will not apply it. At `park_undecided`, if the park still has no judgement record, use
    today's handling; if the record is `running`, wait for `park_judged`.
  - Once the judgement is no longer `running`, run `nw queue apply-judgement <id> --by conductor`
    (a preview) and read the blockers. None: add `--yes`, or leave it to the queue; do not
    resume. `auto_stopped`, `human_choice` or `escalation_open`: the human decides; do not
    resume. Any other block: today's handling. Never pass `--by human`.
- A new `park_judged` row (it arrives only in `auto` mode, when the queue will not apply the
  judgement): follow the preview step of the `parked.spec_status` row.
- The *Quiet stream* paragraph moves `park_judged` from **Always held** to **Held while a fact
  says so**, with the fact above.
- The `parked.judgement_undone` row no longer says the conductor never applies: it says
  `undo-judgement` is the human's command and `apply-judgement` is allowed only as in the
  `parked.spec_status` row.

### Campaign page

`dashboard/campaign.py` adds `applied_judgements` to the campaign document when the state has
entries: the rows of `park_apply.listing(cfg, st)` (choice, by, at, status, run id, criteria,
reason, assertion, undo), cleaned as the `judgement` section is, and failing alone like other
sections. `dashboard/static/app.js` draws them next to the judge block on live and finished
campaign pages: choice, who, when, status, criteria, `judge's reason:`, the assertion line for a
`defer`, and the undo command or manual step as text. The page's re-render signature includes
the section.

### Documentation

`docs/product/loop/operate.md`, *Applying a park judgement*, describes the three modes, the
`apply` list with the YAML above, the three new codes, that only `--by human` skips them, that any
undo stops automatic applying on that campaign, and that undo stays a person's. It replaces
"Both are for a person only".

## Alternatives considered

- **A separate `auto_apply` switch beside `mode`** — two settings that can contradict each other.
- **Keep the valid items of a partly bad `apply` list** — a typo would still apply choices; an
  empty list is the safe reading.
- **Apply inside the judge's result handling** — a crash after the record would lose the apply.
- **Stop only the undone choice after an undo** — the undo says the judge was wrong on this
  campaign, so a person looks at what follows.

## Acceptance criteria

- [x] `mode: auto` is accepted and judges parks and files escalations as `suggest` does; `apply`
      defaults to `[]`, and a non-list or a list with any other item reads as `[]` with a config
      problem, per project too.
- [x] With no config, `off` or `suggest`, or `auto` with an empty `apply`, a tick applies nothing,
      and in `off` or `suggest` a `conductor` apply is blocked with at least `not_human` and
      `mode` (also `not_listed` when the choice is not in `apply`).
- [x] In `auto` mode one tick applies a current, announced, listed `defer`, `implement` or
      `rework` suggestion as `queue`, with the entry, event and decision record.
- [x] `queue` and `conductor` are blocked by `not_listed` for an unlisted choice and by
      `auto_stopped` after any undo, a record-only one included; `--by human` passes `mode`,
      `not_listed` and `auto_stopped`.
- [x] In `auto` mode a `conductor` apply of a listed choice succeeds without an earlier decision
      record; a blocked one writes nothing; any actor but `human`, `queue` and `conductor` gets
      `not_human`; undo by `queue` or `conductor` is blocked.
- [x] Every other apply-check code still blocks `queue`; an unmarked criterion is never deferred.
- [x] A tick interrupted before the state write applies on a later tick; a restart after it does
      not apply again; an apply error is journaled and the tick completes.
- [x] A draining or non-admitting tick applies nothing.
- [x] `nw queue auto-decisions` and `nw campaign show` show the `apply` list in `auto` mode.
- [x] The campaign document and page list every applied judgement with its reason and undo, a
      `defer` with the assertion words, on live and finished campaigns.
- [x] `park_judged` wakes the conductor only as in *Conductor wake rule*; the skill's
      `parked.spec_status`, `park_judged` and `parked.judgement_undone` rows, its *Quiet stream*
      paragraph and `operate.md` describe the mode as in *Design*.

## Test plan

- **Automated tests:**
  - New `tests/test_park_auto.py` (`pytestmark = pytest.mark.fast`), with a temporary repo, data
    dir and the fake runner: the settings table (bad `apply` values, project override, YAML
    `false`); judging and escalation in `auto`; a tick in each mode and with an empty list; each
    choice applied by a tick; each new code for `queue` and `conductor` and passed by `human`;
    `auto_stopped` after a full and a record-only undo; a `conductor` apply with no decision
    record; an unmarked `defer`; a setting changed between check and write; an interrupted state
    write then a second tick; a second tick after an apply; a raising apply; a draining tick.
  - `tests/test_park_apply.py`: update the cases that assert the exact codes for `conductor`.
  - `tests/test_dashboard_campaign.py`: the `applied_judgements` section for a live and a
    finished campaign, its absence with no entry, and that `app.js` draws it.
  - `tests/test_agentic_quiet.py`: `quiet.classify` of `park_judged` wakes in `auto` for an
    unlisted, a `refused`, a `failed` and an escalated judgement and for an unreadable state;
    holds in `off` and `suggest`, for a suggestion the queue will apply and for one already
    applied. Its existing skill-mirror test covers the *Quiet stream* paragraph.
  - Extend the existing conductor-skill test (`tests/test_thrash_brakes.py`) for the three rows.
  - `python3 tools/test_tiers.py --check` exits 0 (when `tools/test_tiers.py` exists).
  - `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** on a scratch config, data dir and repo with `mode: auto` and
  `apply: [defer]`, park a campaign `spec_status` with one open `(post-merge)` criterion and run
  `uv run nw queue tick` with the real model backend until the queue applies the `defer`. Confirm
  `nw queue auto-decisions` shows `by queue`, and that the campaign page served by the dashboard
  lists it. On a second such campaign, park it before close, run
  `nw queue undo-judgement <id> --yes`, and confirm
  `nw queue apply-judgement <id> --by conductor` reports `auto_stopped`. Record the model, cost
  and results here.
- **Regression guard:** `tests/test_park_judge.py`, `tests/test_park_rework.py`,
  `tests/test_park_apply.py` and `tests/test_postmerge_checks.py` pass.

### Test record (2026-12-27)

- New `tests/test_park_auto.py` (`fast`); updated `test_park_apply`, `test_park_rework` (codes of
  a `conductor` apply), `test_park_judge` (`auto` is no longer a bad `mode` value),
  `test_dashboard_campaign`, `test_agentic_quiet` and `test_thrash_brakes`.
- Last run, 606 passed: `test_park_auto`, `test_park_apply`, `test_park_rework`,
  `test_park_judge`, `test_postmerge_checks`, `test_dashboard_campaign`, `test_agentic_quiet`,
  `test_thrash_brakes` and `test_skills` (the skill-mirror test).
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- The affected-test selection and the full suite were left to gating.
- Manual verification on scratch config, data dirs and repos with `mode: auto`,
  `apply: [defer]` and the real `claude` backend (`claude-opus-5-5`, judge budget $1). The
  `spec_status` parks were set up directly, not reached through a real close. Each of two
  campaigns was judged `defer` on the first `nw queue tick` ($0.08, $0.07) and applied `by queue`
  on the second. First: `auto-decisions` showed `by queue`, reason and undo, and the document of a
  served dashboard listed the entry, drawn by the served `app.js`'s `appliedBlock` run under
  `node` (no browser rendering). Second: `park`, `undo-judgement --yes` (back to the
  `spec_status` park), then `apply-judgement --by conductor` reported `auto_stopped` (with
  `stale`, `held`, `already_applied`), and a further tick applied nothing. A later tick tried to
  close the first campaign and parked `open_failed`: the scratch worktree was a clone, so the
  root repo had no campaign branch. A finished campaign's page is covered by the automated test
  only.

- After review (loop 1): added to `test_park_auto` the refiling of a failed escalation in `auto`,
  and tick tests with `project_auto_decisions` opting a project out (with the wake rule) and in.
  `test_park_auto`: 69 passed. The new tests fail when the refiling check is put back to
  `suggest` only, or the apply check or tick step reads the host's settings instead of the
  project's. The manual run above was not repeated.

### As shipped

- `park_apply.auto_apply` journals `park_judge_apply_failed` itself; `_tick` also guards the call.
  An automatic apply adds no step line to the tick report.
- The *Quiet stream* paragraph states `park_judged`'s fact without backticks, because the mirror
  test reads every backticked word there as an event type.
- `AD.JUDGING` names the modes in which the judge runs, and `AD.APPLY_CHOICES` the values of
  `apply`.

## Rollout / migration

No state migration. The new mode and list are opt-in; existing configs behave as before.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
