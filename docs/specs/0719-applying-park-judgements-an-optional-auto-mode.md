---
id: SPEC-0719
title: "Applying park judgements: an optional auto mode that carries out the park judge's allowed choices, with undo"
short_title: "Park judge, auto mode"
status: proposed
owner: user
created: 2026-12-27
kind: feature
source_idea: IDEA-1683
parent: none
depends_on: [SPEC-0710, SPEC-0675]
tags: [agentic, queue, close]
---

## Context

[SPEC-0710](./0710-park-judge-in-suggest-mode-a-read-only-deep-tier.md) added the park judge in
`suggest` mode: for each `spec_status` park cause it records `defer`, `implement`, `rework` or
`escalate`, and code checks the verdict. Nothing is applied, so a person or the conductor still
has to act and a parked campaign does not resolve by itself. This spec is the third part of
[SPEC-0675](./0675-optional-configurable-automatic-decisions-for.md).

[SPEC-0468](./0468-stop-queue-thrash.md) lets a plain resume of a
`spec_status` park go only to `CLOSING` (`RESUME_ALLOWLIST`, `agentic/queue.py`). Carrying out
`implement` or `rework` therefore needs its own checked path.

## Goals / Non-goals

**Goals**
- With nothing configured, behavior is what it is today.
- Optionally, the queue applies the choices a configured list names, once each, after checking
  that the judgement is still current.
- A person or the conductor can apply a recorded suggestion with one command and undo it.
- Every applied judgement is listed with the judge's reason and how to undo it.

**Non-goals**
- Ticking a box, attesting a check, dropping a criterion, or adding a `(post-merge)` marker.
- Applying `escalate`, or answering a scope or product question.
- Judging any park reason other than `spec_status`.
- Changing a spec that is already on the base branch; that needs a superseding spec.
- Undoing a merge.

## Decision

Add `agentic.auto_decisions.mode: auto` and an `apply` list, empty by default. In `auto` mode the
queue carries out a current, accepted suggestion whose choice is listed: `defer`, `implement` or
`rework`. Anything else stays a suggestion. `nw queue apply-judgement` applies a suggestion by
hand and `nw queue undo-judgement` undoes one.

Each choice applies at most once per campaign. An undone judgement stops all further auto-apply
on that campaign. Unmarked criteria are never deferred, by the queue or by command. No
configuration changes these rules.

## Design

### Settings

```yaml
agentic:
  auto_decisions:
    mode: auto                      # off (default) | suggest | auto
    apply: [implement, rework]      # default []; any of defer, implement, rework
  project_auto_decisions: {}        # key by key, as in SPEC-0710
```

`mode` also accepts `auto`. `apply` accepts a list whose entries are all in `defer`,
`implement`, `rework`; anything else (`escalate` and unknown words included) makes the whole key
a listed problem and reads as `[]`, for the host and for a project. `apply` has no effect unless
`mode` is `auto`. Both are read live from the user config only. Everything SPEC-0710 does in
`suggest` mode (judging, escalation, filing retries) happens in `auto` mode too.

### Apply check

A new module `agentic/park_apply.py` holds the check, the actions and the undo.
`apply_blockers(cfg, state, record, by)` is read-only and returns codes; `by` is `queue`,
`conductor` or `human`. An empty list means the judgement may be applied.

| Code | Blocks when |
|---|---|
| `not_suggested` | the record's status is not `suggested` |
| `escalate` | the choice is `escalate` |
| `human_choice` | the record has a non-null `human` block |
| `stale` | not PARKED `spec_status`, or `_park_key` or `cause_key` differs from the record's |
| `held` | a hold or a pending park request |
| `escalation_open` | the campaign has an open escalation |
| `red_base` | `park.red_main`, or a red-base fix campaign |
| `already_applied` | this choice was applied on this campaign, undone or not |
| `campaign_kind` | `implement` or `rework` on a `merge`, `split` or `revert` campaign |
| `defer_unmarked` | `defer` and an unticked criterion has no `(post-merge)` marker |
| `defer_not_recordable` | `defer` and SPEC-0675's record conditions would yield no record for some unticked criterion |
| `implement_post_merge_only` | `implement` and every named criterion is marked `(post-merge)` |
| `rework_no_ac` | `rework` and `acs` names no existing criterion |
| `rework_on_base` | `rework` and the spec file exists on the base branch |
| `mode` | `by: queue` and the effective mode is not `auto` |
| `not_listed` | `by: queue` and the choice is not in `apply` |
| `auto_stopped` | `by: queue` and a judgement was undone on this campaign |

The last three bind only the queue. So `apply-judgement` works in `suggest` mode too.

**Unmarked criteria.** They are never auto-deferred. That a criterion cannot be observed before
merge is only the judge's assertion (SPEC-0710), and the marker is governing text. A person who
agrees adds the marker themselves.

### The tick

After `park_judge.settle`, a tick that is admitting work considers each PARKED campaign's latest
record with `by: queue`. With no blocker it applies it. A blocked or failed attempt writes
nothing, and a later tick checks again. Apply never raises a cost cap and never resets a loop
counter.

### Actions

Every action re-runs the check under the item lock and writes, in one state write with the
transition, an entry in `state.applied_judgements`:
`{choice, cause, run_id, at, by, status: "applied", reason, acs, to, park, head, spec_before,
undone_at, undone_by}`. `park` is the park it replaced, `head` the branch head at apply time.

| Choice | Transition | What the queue does |
|---|---|---|
| `defer` | `CLOSING` | stores `state.judge_defer = {cause, sha256: [<unticked criteria>]}` |
| `implement` | `IMPLEMENTING` | adds a brief note from the judgement |
| `rework` | `SPEC_WRITING` | adds a brief note, snapshots the spec in `spec_before` |

The transition goes through the resume path. Only this action skips the SPEC-0468 allowlist;
`nw queue resume` of a `spec_status` park is unchanged.

**defer.** Wherever SPEC-0675 reads `accept_postmerge` for a campaign (review marking, close
records, prompts), a `judge_defer` grant counts as on while every unticked criterion's hash is
in the grant. All other SPEC-0675 rules hold: its records, `## Post-merge checks` lines,
follow-up ideas and `nw spec postmerge`. The `how_to_check` of a record is the spec's `Check:`
text, not the judge's.

**implement.** The note starts `Park judge (a model, not a person):`, gives the reason and the
named criteria, and says: meet them by more work or by running the check; do not tick or attest
a check that was not run; do not edit, remove or mark a criterion. The queue ticks nothing, and
the campaign passes gates and review again as usual.

**rework.** The note carries the reason, the named criteria, and the rules below. The rewritten
spec goes through `SPEC_WRITING` and `SPEC_REVIEW` as after a `round_budget` resume, and the
copy the spec-change guard compares against becomes the one that review accepts. A code check
runs when the spec write is adopted and again when review accepts it, against `spec_before`:

- every criterion the judgement did not name is still there, with the same text;
- there are at least as many criteria as before;
- no `(post-merge)` marker is added;
- no box is ticked that was unticked before, and a reworded criterion is unticked.

A violation is a failed spec write that names the lines; the usual retries and park follow.
Code cannot tell whether a reworded named criterion is weaker. Review checks it, and the entry
keeps its text before and after so the listing shows both.

A rework that needs a scope or product change is not the writer's to make; the note says to
answer `blocked`.

### Commands

```
nw queue apply-judgement <campaign> [--by human|conductor] [--yes] [--json]
nw queue undo-judgement  <campaign> [--by human|conductor] [--yes] [--json]
```

Without `--yes` each prints what it would do and writes nothing. A blocked command exits 1 and
prints the codes. `--by` defaults to `human`. Both register shell completion.

`apply-judgement` applies the latest judgement. `undo-judgement` acts on the latest applied
entry that is not undone:

| Campaign state | Undo |
|---|---|
| `PARKED`, `QUEUED`, `WAITING` | full undo, below; the campaign ends `PARKED` |
| `HANDED_OFF` | record only: marks it undone and stops auto-apply; the PR is not touched |
| any active state | refused: park it first (`nw queue park`) |
| `MERGED` | refused: record the check with `nw spec postmerge`, or revert the merge |
| `ABANDONED` | refused: nothing will merge |

A hold binds `--by` as it does for `resume`, and undo is refused while a run is open.

Full undo removes an unused brief note, and then by choice:

- `defer`: removes the grant, its records and section lines and restores the earlier spec
  status, in a commit. Records that `accept_postmerge` itself now supports stay, and the output
  says so.
- `implement`: commits stay on the branch.
- `rework`: restores the spec file and the guard's accepted copy from `spec_before`, in a
  commit. Other commits stay.

The campaign then returns to the replaced park. If a commit since `head` changed any file other
than the spec and the ledger, it instead parks `judgement_undone` with `resume_to: GATING`, and
a resume allows only `GATING`, so unreviewed work cannot go straight to close. An open
escalation is withdrawn.

For `HANDED_OFF` the output names the manual step: close the PR or edit its branch. A `defer`
keeps its records, so the check still gets a follow-up idea if the PR merges.

### Records and surfaces

- Each apply and undo adds one decision record (SPEC-0301): apply is kind `resume`, rule
  `park_judge.apply.<choice>`, undo is kind `other`, rule `park_judge.undo`. The apply text
  holds the judge's reason and the undo command.
- Events `judgement_applied` (`choice, cause, run_id, by, to, undo`) and `judgement_undone`
  (`choice, cause, run_id, by, manual_step`), registered in `schemas.py` and `events.py`, and
  held by the conductor's quiet stream.
- `nw queue auto-decisions` (text and `--json`), `nw campaign show` and the campaign page list
  the effective `apply` list and every applied entry: choice, who, when, status, the named
  criteria, the reworded text before and after, and `undo:` with the command or manual step for
  the current state. The reason is shown whole, newlines collapsed, as `judge's reason:`; a
  `defer` also carries "judge's assertion: not observable before merge". A judgement not
  applied shows its blocker codes for `by: queue` when the mode is `auto`.
- `skills/nw-conduct/SKILL.md` gets two rows. `parked.spec_status`: if the judge is still
  running, wait; else run `nw queue apply-judgement <id> --by conductor`, add `--yes` on exit 0,
  and otherwise take the human route. `parked.judgement_undone`: the human decides; do not
  resume or apply.
- `docs/product/loop/operate.md` describes the mode, the two commands and the limits.

## Alternatives considered

- **Auto-defer unmarked criteria by adding the marker** — it lets a model's unverifiable claim
  move a check past merge.
- **Widen the `spec_status` resume allowlist** — it would let any resume skip SPEC-0468.
- **Apply inside the judge's own adoption step** — a restart or a busy tick would lose the
  apply; a separate tick step repeats safely.
- **Undo by resetting the branch** — it destroys work.

## Acceptance criteria

- [ ] With no config, `mode: off` or `mode: suggest`, a tick applies nothing, whatever `apply`
      holds.
- [ ] `mode` and `apply` follow *Settings*: per-project override, a bad `apply` read as `[]`
      with a listed problem, and a change applies without a restart.
- [ ] In `auto` mode judging and escalation behave as in `suggest`, and a listed choice with no
      blocker is applied once; an unlisted choice and `escalate` stay suggestions.
- [ ] Each row of the *Apply check* table blocks with its code, and a blocked attempt changes
      nothing.
- [ ] A park, spec, gate or review that changed after the judgement, including between check and
      write, prevents the apply.
- [ ] Each choice applies at most once per campaign, `defer` included, across restarts and
      after an undo.
- [ ] An applied `defer` reaches close with `accept_postmerge` off and produces SPEC-0675's
      records, section and follow-up ideas; it never defers an unmarked or ungranted criterion.
- [ ] An applied `implement` enters `IMPLEMENTING` with the note, and no box, criterion, cost
      cap or loop counter is changed by the queue.
- [ ] An applied `rework` enters `SPEC_WRITING`; each of the four rework rules rejects a
      violating spec, and a compliant rework passes the spec-change guard at close.
- [ ] `nw queue resume` of a `spec_status` park still allows only `CLOSING`.
- [ ] `apply-judgement` and `undo-judgement` write nothing without `--yes`, and undo accepts
      exactly `PARKED`, `QUEUED`, `WAITING` and `HANDED_OFF` (record only).
- [ ] A full undo of each choice restores what *Commands* lists; with other files changed it
      parks `judgement_undone`, which resumes only to `GATING`.
- [ ] After an undo the queue applies nothing more on that campaign.
- [ ] Every apply and undo has its decision record and event.
- [ ] `nw queue auto-decisions`, `nw campaign show` and the campaign page list each applied
      judgement with the judge's reason and its undo, and a `defer` with the assertion words.
- [ ] The conductor skill has the two rows and `operate.md` describes the mode.

## Test plan

- **Automated tests:**
  - New `tests/test_park_apply.py` (`pytestmark = pytest.mark.fast`), with a temporary repo,
    data dir and the fake runner: the settings table and live reload; off and suggest parity;
    one case per blocker code; a park changed between check and write; once per choice across a
    restart and an undo; each action end to end, including `defer` through close and `rework`
    through review and close; one case per rework rule; the resume allowlist; undo in every
    campaign state and for each choice, with and without other changed files; decision records,
    events and the three listings in text and `--json`; a preview that writes nothing.
  - Extend the existing event-schema, completion, dashboard campaign, post-merge, park judge and
    conductor-skill tests for the new settings, events, commands, park reason and rows.
  - `python3 tools/test_tiers.py --check` exits 0 (when `tools/test_tiers.py` exists).
  - `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** on a scratch config, data dir and repo, with `mode: auto` and
  `apply: [defer]`, park a campaign `spec_status` with one open `(post-merge)` criterion and run
  `uv run nw queue tick` with the real model backend until the judgement is applied. Confirm the
  close writes the pending line and `nw queue auto-decisions` shows the reason and undo. On a
  second such campaign, park it after the apply and before close, run
  `nw queue undo-judgement <id> --yes`, and confirm the park, spec status and clean worktree.
  Record the model, cost and results here.
- **Regression guard:** `tests/test_park_judge.py`, `tests/test_postmerge_checks.py`,
  `tests/test_agentic_close.py` and `tests/test_agentic_config_reload.py` pass.

## Rollout / migration

Ship with `mode: off` and `apply: []`. No state migration: `applied_judgements` and
`judge_defer` are new and optional. A suggestion recorded before this change can be applied if
it is still current. The human turns `auto` on per project, one choice at a time, after
comparing suggestions with their own decisions.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
