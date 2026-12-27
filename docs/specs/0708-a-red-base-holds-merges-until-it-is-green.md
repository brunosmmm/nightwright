---
id: SPEC-0708
title: A red base holds merges until it is green, whatever else lands on it
short_title: "Red base really holds merges"
status: done
owner: user
kind: feature
source_idea: IDEA-1724
parent: SPEC-0651
created: 2026-12-26
updated: 2026-12-26
milestone: "M9: agentic workflow"
tags: [agentic, queue, sentinel, close]
depends_on: [SPEC-0420, SPEC-0493, SPEC-0680, SPEC-0686]
supersedes: [SPEC-0469]
---

## Context

[SPEC-0469](./0469-release-red-hold-when-base-moves.md) lifted the red-base hold as soon as the base
tip was not the commit last seen red, taking any newer commit for the fix. A cadence job takes
minutes, so the base has usually moved before its red result arrives, and the hold never applied.

Red episode 34 (`cadence:integration`, 2026-12-26) opened at 17:31 for `512a638f`, two merges behind
the tip. The fix campaign opened at 17:35:28. IDEA-1699 (17:39), IDEA-1703 (17:45), IDEA-1711 (17:48),
MERGE-20261226-069f (18:19), MERGE-20261226-338d (18:22) and MERGE-20261226-e7a7 (18:27) then merged
with no fix merged, and new tests began to fail. The fix, MERGE-20261226-c3b9, merged at 18:44:11.

A strict hold has an opposite risk. When episode 34 closed at 18:47:44, episode 35 opened from a
pending `fast-full` red at `73ec793b`, a commit older than the fix; its tests already passed.

## Goals / Non-goals

**Goals**
- While an episode is open, only its fixes merge.
- A fix that landed outside the queue is noticed at once, not at the next periodic run.
- A red result for an older commit starts no repair, and holds nothing once a fix merged after it.
- A held campaign says that main is failing, which test, and which fix is awaited.

**Non-goals**
- Changing what a gate runs. The measurements are under "Follow-up work".
- Holds for projects that do not merge locally, and for `--docs-only` merges (SPEC-0420, unchanged).

## Decision

An open episode holds every non-fix close until a green of the episode's source closes it. A commit
on the base lifts nothing. When the base moves during an episode, the source is due at once for the
new tip. A red result at a commit behind the tip has to be confirmed at the tip before a fix opens.

**A merged fix lifts the hold only when it is proved green.** The code did lift it at the merge,
through SPEC-0469, although SPEC-0686 says holds do not change while re-checking. The proof is either
the fix's own close gate, which closes the episode at the merge (SPEC-0686, the usual case for a
`fixforward` campaign of a cadence episode), or the forced re-check. A `--fixes-red` merge does not
run the failing job, so nothing has shown that it works. The re-check cost 3 min 1 s for episode 34
and 2 min 48 s for episode 35 on 24 cpus.

**Merges are held while an older red is confirmed, unless a red-base fix merged after its commit.**
Episode 34 itself began as an older red, with no fix since, and was real: not holding would have let
three of the merges in. For episode 35 the result described code that had been repaired. That
exception lasts for one run: if the run ends without a verdict, the hold applies until the retry.

## Design

- `redmain.holding`: the `_base_ahead_of_red` rule is gone. The text is `hold_text(hold_info())`: the
  first failing test of the last red run (`failing_last`), how many more, and the fix awaited, in
  flight or merged and waiting for a green.
- `close.finish_close` asks `close_hold` again after every other check, right before the merge. A
  close held there stays CLOSING and no close attempt is counted. It gates again later.
- `cadence._due_awaited` returns `base_moved` when the base is not the commit last run, and
  `queue._sentinel_due` does the same for a `sentinel` episode (`redmain.base_moved`), also when the
  project's sentinel is disabled or has no clock. The run takes the runner's single sentinel slot at
  the tip of that moment, so commits made during a run cost one more run, not one each. A red at the
  tip itself keeps the hour's retry.
- `redmain._unconfirmed`, for an episode opened by a red at an older commit (a late result, or a
  pending one promoted by `on_green`): sets `awaiting_refresh` (no fix opens), `check_sha` (the tip
  then) and `fixed_since` (a merged fix is missing from the red commit: no hold, and the forecast
  does not count it). A red run that contains `check_sha` confirms it, so further commits cannot
  postpone the fix. `ending_recheck` drops `fixed_since` when a run that began with it on record
  ends; the run that brought the late red does not count. An unconfirmed episode escalates after
  `escalate_after_s` like any other.
- `queue._tick`: held closes keep their campaign slots, so with every slot held a `--fixes-red` merge
  was never admitted and the hold could not end. While the base is red one such merge, new or
  waiting, may take one slot over, as `fixforward` campaigns already do.
- `journey.waiting_for` returns kind `red_base` (cause `merge_held`) when the tick recorded that wait
  and the episode is open. `nw queue`, the dashboard and the TUI show it, for the campaigns queued
  behind the held one too. The recorded `wait` detail stays `red_base`.
- `queue._red_act` passed `kind` to `journal` twice. The TypeError skipped the decision record and put
  off the admission of each fix campaign to a later tick. The field is now `fix_kind`.

## Alternatives considered

- **Lift the hold when a queue fix merges** — saves about 3 minutes, and lets work onto a base nobody
  has seen green. A fix that fails is what the next merges would build on.
- **Never hold for an unconfirmed red** — episode 34 would have merged three campaigns meanwhile.
- **Always hold for it** — freezes merges for a failure already repaired, as in episode 35.
- **Cut a run in flight when the base moves** — frequent commits could keep any run from ending.

## Acceptance criteria

- [x] With an open episode a non-fix close is held whatever the base tip is, also after a merged fix
      without proof; a green of the source, or the fix's proving close gate, releases it.
- [x] A close past `prepare_close` when the episode opens does not merge, parks nothing and counts no
      attempt; a fix in the same position merges.
- [x] A commit made outside the queue during an episode gets one run at the newest tip, one at a time.
- [x] A red for an older commit opens no fix until a run at the tip confirms it, and holds merges
      unless a fix merged after that commit.
- [x] The wait shown names the failing test and the fix awaited.
- [x] With every slot held, a `--fixes-red` merge is still admitted.
- [x] Replaying episode 34, none of the other merges lands and the fix does.

## Test plan

- `tests/test_redmain.py`: the hold per case, the check before the merge, late and promoted reds
  (episodes 34 to 35 with a green, a red and no verdict), the wait text, the slot over.
- `tests/test_redmain_e2e.py`: the replay of episode 34 with real merges and job runs; a base that
  turns red during the re-gate.
- `tests/test_agentic_cadence_run.py`, `tests/test_agentic_sentinel.py`: an outside commit and later
  ones during the run.
- `tests/test_waits.py`: the wait kinds.
- **Regression guard:** the whole fast and integration tiers on the worker, once.
- **Manual verification:** none; the live queue is not touched.

### Test record (2026-12-26)

- The five files above, locally: 292 passed.
- Fast tier on the worker (GATEJOB-5170, commit 0e1fdf82): 10678 passed, 80 skipped.
- Integration tier on the worker (GATEJOB-5171, same commit): 1886 passed, 5 skipped, 1 xpassed,
  **10 failed**, all in `tests/test_agentic_split_queue.py`, all on one xdist process, each with a
  split campaign `PARKED` (`gates_failed`) instead of `MERGED`. That file passes locally on this
  commit and on its base 5f529dfc (22 passed each). Two tests of it failed the same way, on one
  process, in GATEJOB-5103 at 15:51 on commit 8bf070e7, which does not have this change. The cause
  is not found (IDEA-1727); `run_ticks` in `tests/test_agentic_split.py` now prints the gate's log
  when that happens.
- On current main (fa86c53a) with this change: integration passes, 1896 (GATEJOB-5172) and again in
  GATEJOB-5174; `tui` passes, 701 (GATEJOB-5173).

## Follow-up work: every tier at every close

The close gate runs the affected fast tests and stops at the first failure. It missed the breaks in
`test_agentic_queue`, `test_completion`, `test_tui_escalations_tab` and `test_agentic_mvp_integration`.
Measured on the worker (112 cpus, 62 GB), each job with 24 cpus and 12G and without `-x`:

| Job | Wall | Peak memory | Cpu time |
|---|---|---|---|
| fast suite (GATEJOB-5162) | 174 s | 7.3 GB | 2203 s |
| `tui` (GATEJOB-5163) | 112 s | 6.3 GB | 1846 s |
| `integration` (GATEJOB-5148, 5156, 5164) | 204 to 246 s | 7.2 to 7.5 GB | 2522 to 2743 s |

One earlier `integration` run at 24 cpus took 551 s (GATEJOB-5123).

From the ledgers of the 7 days to 2026-12-26 18:50 (134 close gate runs, 226 loop gate runs):

- **Time.** In parallel the three take as long as `integration`, about 4 min 10 s with `spec-lint`.
  The 23 close gates since the 24 cpu request took 184 s at the median, so a close gets about 65 s
  longer (mean 64 s, median 68 s).
- **Load of one close.** 72 of 112 cpus and 36 of 62 GB requested (about 21 GB used), about 6700 cpu
  seconds. At 134 closes a week that is about 250 cpu hours, 1.3% of the worker.
- **Room for others.** Closes of one repository never overlap (the close train). Beside a close one
  24 cpu loop gate still fits, a second does not. Two or more loop gates overlapped a close of that
  length for 27 of 543 minutes, 5%.
- **False reds.** In that week `tui` ended red in 5 of 45 cadence runs, `fast-full` in 2 of 22 and
  `integration` in 12 of 37. Four of the week's episodes (24, 26, 28, 29) cleared at the same commit
  with no fix: three of `tui`, one of `integration`. At a close such a red costs a triage or a park.

**Recommendation:** run all three in parallel at every close that changes code, without `-x`. A minute
per close is less than one red episode, which held or should have held merges for 25 to 90 minutes that
week. It needs its own spec: the gates of one run are executed one after the other today, so they
have to become parallel jobs, each bound to the merged commit. `fast-full`, `integration` and `tui`
then need no merge or path trigger in the cadence.

## Split remainders

- IDEA-1728 — Run all three test suites at every close, in parallel ("Follow-up work" above).

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
