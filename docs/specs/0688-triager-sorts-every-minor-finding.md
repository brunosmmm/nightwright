---
id: SPEC-0688
title: "Review triager sorts every minor finding: fix now, later or waive"
short_title: "Triager sorts minor findings"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
milestone: "M9: agentic workflow"
kind: feature
parent: SPEC-0169
tags: [agentic, review, triage, personas, followups]
source_idea: IDEA-1689
depends_on: [SPEC-0203, SPEC-0206, SPEC-0207, SPEC-0239, SPEC-0540, SPEC-0554, SPEC-0555, SPEC-0596, SPEC-0597]
---

## Context

A review with no blocking finding can still fail: `triage_reviews` (`agentic/queue.py`,
[SPEC-0203](./0203-review-triage-score-and-routing.md)) subtracts 4 per `minor` and 1 per `nit`
from 100, so six minors fall below the `balanced` pass score of 80. Per IDEA-1689 this sent work
back 15 times in about two days, at 10 to 19 minutes each to the next review.

The review triager ([SPEC-0206](./0206-review-triager-persona.md)) was meant to prevent that. It
ran in all 15 cases, waived 55 of 175 findings, and never enough to pass:

- Its prompt says "Keep every finding that is a real, in-scope defect, however small: fixing it is
  what the loop is for". A small real defect has only one outlet: another loop.
- `needs_triager` starts it only for a score-only `fix` that waiving everything could lift to the
  pass score. On a pass, nobody asks whether one of the minors is something users would hit.

The recorded campaign `SPEC-0394-20261102-ae5b` (`tests/fixtures/agentic_history/`) shows it. Runs
004 to 006 all returned `pass`, with 6 minors and 4 nits: score 72. The triager (run 007) waived 1
minor and 2 nits: 78. Run 008 is another implementer run.

Follow-up filing ([SPEC-0207](./0207-automatic-review-followups.md),
[SPEC-0239](./0239-grouped-review-follow-ups-one-idea-per-campaign.md)) can lose findings:

- `followups_max` (10): the excess is counted in an overflow line and named only in the close row;
- `followups_nits: false` (every builtin profile): nits are dropped and reported nowhere;
- `followups: false`: everything is dropped, and only waived findings are reported.

## Goals / Non-goals

**Goals**
- G1. When nothing blocks and `minor`/`nit` findings survive, whatever the score, the triager sorts
  each one: `fix_now`, `later` or `waive`.
- G2. Only a `fix_now` finding sends work back on account of minors, and the brief then lists only
  what must be fixed.
- G3. A `later` finding always reaches the campaign's follow-up idea, or is reported by title when
  the write fails.
- G4. A missing, failed or partial sort never drops a finding and never adds an unbounded loop.

**Non-goals**
- Changing weights (100/15/4/1), `pass_score`, `loop_max` or any profile value.
- Changing `must_fix`, blocking majors, unmet ACs, security findings (SPEC-0597), human waivers and
  attestations (SPEC-0235), or demotions (SPEC-0468, SPEC-0596).
- Letting the triager touch a `major`, a `must_fix` or a synthetic finding, or set the outcome:
  code still decides from the sort.
- Spec reviews, and gate or divergence triage.

## Decision

The triager returns one decision per surviving minor/nit. Code validates it and passes it to the
pure `triage_reviews`, which follows one rule: **a sorted finding leaves the score; an unsorted one
stays in it.** Any `fix_now` finding makes the outcome `fix`. `later` findings are filed at close
under a new origin, `later`, that the severity filter, the cap and `followups: false` do not apply
to.

The same rule covers every failure. If the triager is off, fails, is skipped on cost, or omits a
finding, the unsorted findings are scored as they are today.

This spec **amends** SPEC-0206 (its G1 trigger, waive-only output and prompt), SPEC-0207 and
SPEC-0239 (the filters and cap, for origin `later` only). None is superseded. `SCHEMA.md` amends
decisions by superseding, but `superseded` retires a whole spec, and SPEC-0206's persona,
`pending` state, validation, cost-cap skip and profile key all stay in force. SPEC-0596 amended
SPEC-0554 the same way.

## Design

### 1. When the triager runs

`needs_triager(result, profile)` becomes: `review.triager` is on, the result is not hard, and
`result["unsorted"]` is not empty. *Hard* is today's `hard`: a surviving `must_fix`, a surviving
`fix` verdict, an unmet AC or a security block. `_route_reviews` still asks once per verdict set
(`last_review.triage is None`) and still checks the cost cap.

It is skipped when:

| Case | Why |
|---|---|
| no surviving `minor`/`nit` | nothing to sort |
| the review is hard | the loop happens anyway and the next review sees new code; minors stay `advisory`, as today |
| only demoted (delta rule) or out-of-scope minors | they never score and cannot block (SPEC-0554, SPEC-0555) |
| cost cap | `triage: "skipped"` and today's note; the unsorted rule applies |

Majors that do not block (`pass` over a major) do not stop the triager, even when they alone keep
the score below the pass score. The loop is then certain, but a `fix_now` minor must join its
brief, and without a sort every minor would.

**Cost.** One run per non-hard review with minors. The six recorded runs cost $0.09 to $0.13 each
(mean $0.105) with 4 to 11 s of API time, under the persona's $0.50 budget. The new cost falls on
reviews that pass today. With `loop_max` 3 and a deep close there are at most 5 such reviews in a
campaign without human resumes. The prompt now asks for a code check of every finding, so runs may
cost more: the manual run below cost $0.197 for ten findings.

### 2. Verdict shape and validation

`REVIEW_TRIAGER_SCHEMA` requires `sort` and `note`:

```json
{"sort": [{"id": "test_reviewer#0", "decision": "fix_now|later|waive", "reason": "..."}],
 "note": "..."}
```

One list, so an id has one decision. It is not called `findings`, which readers of run results take
for a reviewer's own findings.

`_accept_waivers` becomes `_accept_sort`, returning `(accepted, ignored)`. An item is ignored, with
the reason recorded, when its id is unknown, synthetic, not `minor`/`nit` or not offered, when its
decision is unknown, or when a `waive` has no reason. When an id appears twice the most cautious
decision wins (`fix_now`, then `later`, then `waive`) and the other is ignored.

A verdict with a `waive` list and no `sort` (the old shape) is still valid: its items count as
`waive` decisions and every other finding is unsorted.

`_triage_input` renames `waivable` to `findings` and lists exactly `result["unsorted"]`. Demoted
minors, which were offered although they never score, are no longer offered, nor are findings that
already have a decision (a waiver, or a sort from before a deep close).

### 3. Scoring and routing

`triage_reviews` gains `sorted_=()`: stored decisions, matched to surviving `minor`/`nit` findings by
`followups.finding_key` and not by id. The deep close (SPEC-0553) replaces one reviewer's verdict in
place, so `adversarial_reviewer#0` can then name another finding. If two decisions share a key, the
most cautious applies. The existing `waived` id parameter stays for waivers that have no `waive`
decision in the sort (the SPEC-0540 path and states stored before this change).

1. `waive` findings are removed, as today.
2. `fix_now` and `later` findings survive but do not score.
3. `outcome = "fix"` if hard, or any `fix_now`, or `score < pass_score`; else `pass`.
4. Blocking list of a non-hard `fix`: the `fix_now` findings, plus, only when
   `score < pass_score`, the scored findings (non-blocking majors and unsorted minors/nits). A hard
   `fix` keeps today's list.
5. `score_only` keeps its meaning: not hard and `score < pass_score`.

New result keys: `fix_now`, `later` and `unsorted` (records), and the flags `hard` and `sorted`.
`later` and unsorted findings that are not blocking are also in `advisory`.

| Non-hard review after the sort | Outcome | Blocking |
|---|---|---|
| all minors `later`/`waive`, no major | pass, score 100 | none |
| one `fix_now`, eight `later` | fix, score 100 | the one |
| one non-blocking major (85), no `fix_now` | pass | none |
| two non-blocking majors (70), minors `later` | fix | the two majors |
| two non-blocking majors, one `fix_now` | fix | the majors and the `fix_now` |

**Brief.** `review_brief` with one reviewer copies that reviewer's free text, which would name the
`later` findings too. When the result has any sorted finding and the outcome is a non-hard `fix`,
the brief is built from the blocking list alone, as it already is when the collator scoped findings
out (SPEC-0555). Reviewer free text is left out.

**`loop_max`.** `fix_now` findings with no loop left park `loop_exhausted`, as any fix does. They
are not filed and merged: the triager has just said users would hit them. The detail text stays, so
`_CONFORMANCE_LOOP_EXHAUSTED_RE` still matches and the conductor may still waive them (SPEC-0540).
Auto-resume is unchanged.

**SPEC-0540.** `_waive_triage` passes the stored sort, or `later` findings would return to the
score. `classify_advisory_park` leaves `later` findings out of what it waives.

### 4. Missing, failed or partial sort

| Case | Behavior |
|---|---|
| `review.triager: false` (`frugal`) | as today: minors are scored; follow-ups follow the profile |
| run fails, times out or returns an invalid verdict | note, no retry; every finding is unsorted |
| cost cap | note; every finding is unsorted |
| a finding is omitted, or its item is ignored | that finding is unsorted |
| unknown id | ignored and recorded |

With the triager on, unsorted findings stay in the score. If the outcome is still a fix because of
them, they are in the brief; otherwise they are stored as `later` with `unsorted: true` and filed.
So one omitted finding costs 1 or 4 points and is filed, while a wholly failed run gives today's
outcome (SPEC-0206 G3). Loops stay bounded by `loop_max`, and the triager runs at most once per
verdict set.

### 5. State and resume

`last_review.sort` holds the accepted decisions: `{id, key, severity, title, detail, files,
personas, decision, reason}`. `last_review.waived` keeps holding the waived ones for existing
readers. `_begin_review` clears `sort` with the other per-review keys.

- **Stored `triage: "done"` without `sort`:** nothing is sorted, `waived` applies as before, and the
  route equals today's. On a pass the remaining minors are filed as `later`.
- **Stored `triage: "pending"`:** the triager runs with the new prompt. A run that started before
  the upgrade and returns the old shape is accepted (§2).
- **Parked campaigns:** no `sort`, so the SPEC-0540 classification does not change.
- **Deep close:** `_start_deep_close` first merges the current sort into `review_carry`, then clears
  `triage` and keeps `sort`. Findings whose key is already sorted are not sorted again; the triager
  runs only if the deep verdict adds unsorted minors. Waivers stored without a sort become `waive`
  entries of it, so their ids are not applied to the deep verdict.

### 6. No `later` finding is lost

`_carry_source` and `followups.considered` carry `later` as an origin beside `advisory` and
`waived`. In `followups._file`, entries of origin `later`:

- are filed even with `followups: false`, and whatever `followups_nits` says;
- are listed first, are never capped, and do not use up the room `followups_max` leaves for the
  other findings (their lines are recognized by the origin on their `followup` events, or by the
  entry's key when a crash lost the event);
- keep today's de-duplication against the ledger and other open groups: a finding already listed in
  an open idea is not lost;
- if the write fails, are `unfiled` by title in the close row, as today, plus one `note` event that
  names them.

`merge_entry`: between `later` and `waived` the newer decision wins, because entries arrive in loop
order and the later one judged newer code. Both win over `advisory`. A key that becomes blocking
still leaves the carry (SPEC-0207). A campaign that never merges files nothing, as today: its
defects are not on the base branch.

Filing is at close and not when sorted, because a later loop may fix the finding or block on it.
Merge, split and red-main campaigns skip follow-up filing, but they have no review step, so no
`later` finding can arise there.

For the other origins the settings keep their meaning, but nothing is dropped unreported: the close
row gains `dropped: [{severity, title, origin, why}]`, with `why` `nits_off` or `followups_off`.

**Next loop's reviewers.** `packet.prior_findings` gives `later` findings status `waived` with
evidence `triager: later, filed at close`, as it does for out-of-scope findings. Otherwise delta
reviews would keep reporting them as open.

### 7. What people see

- **Ledger.** The `triage` event (kind `review`) keeps `disposition` (`waive` or `none`) and
  `waive`, and gains `fix_now`, `later` (`[{id, key, severity, title, reason}]`), `unsorted`
  (`[{id, key, severity, title}]`) and `score_before`. `review_outcome` gains `fix_now`, `later` and
  `unsorted` counts when a sort was tried. `followup` events may carry `origin: "later"`. All
  additive, so old readers and old ledgers keep working.
- **Notes.** `triager sorted 10 findings: 1 fix now, 6 later, 3 waived`, with `, N unsorted` when not
  zero. The score note becomes `review score 100/80 fix (1 fix now)` when `fix_now` caused the fix,
  since a full score with a fix would look like a bug.
- **Timeline** (`timeline.py`, `nw campaign`, `tail.py`): the triager line shows those counts, and a
  finding line gets ` — later` or ` — fix now` where it now gets ` — waived by triager`.
- **Dashboard.** Run items list the decisions with their reasons. A `later` finding has status
  `carried` until it is filed and `filed` after (both exist in `schemas.py`); no new status or
  filter. `history.py` reads `later` from the event.
- **Close.** `nw campaign show` and the TUI follow-ups line add `dropped`; `later` findings show as
  ordinary `follow-up` lines.
- **Follow-up idea.** The line shape is unchanged, so de-duplication and
  `nw ideas group-followups` keep working.

### 8. Prompt

`personas/review_triager.md` is rewritten:

- Opening: no reviewer found a blocking problem. Sort **every** listed finding. Judge, do not fix.
- For each finding, open the code it names and check the claim before deciding.
- `fix_now`: true, and users would hit it in normal use, or it gives wrong results, or it loses or
  exposes data. Say in the reason what goes wrong and for whom.
- `later`: true but small, such as a missing test for code that works, unclear wording, a rare edge
  case with a harmless outcome, or cleanup. It is filed and not forgotten, so do not use `fix_now`
  only to keep it from being lost.
- `waive`: mistaken, a matter of taste, or outside the spec. Say what you checked.
- Unsure between `fix_now` and `later`: choose by what a user would see if it shipped. Unsure
  between `later` and `waive`: choose `later`.
- The score is shown for information; do not aim for a result.

The sentences "Keep every finding …" and "When in doubt, waive nothing" go away.

### Files

`agentic/queue.py`, `personas.py`, `personas/review_triager.md`,
`persona_defs/review_triager.yaml`, `followups.py`, `packet.py`, `schemas.py`, `history.py`,
`timeline.py`, `flowread.py`, `runfacts.py`, `tail.py`, `cli_campaign.py`, `tui/agentic_model.py`,
`dashboard/static/runitems.js`, `dashboard/static/app.js`.

## Alternatives considered

- **Change the weights or lower `pass_score`** — ruled out by the requirement. It also only moves
  the pile size at which work bounces, and still never asks whether one minor matters.
- **Only rewrite the prompt so more is waived** — real defects would be recorded as "not a defect",
  and passing reviews would still go unsorted.
- **Treat unsorted findings as `later` and pass** — a broken triager would switch the score off for
  minors without anyone noticing.
- **Treat unsorted findings as `fix_now`** — one omitted nit would cost a loop, the problem this
  spec removes.
- **Retry a failed triager** — more state for a case whose fallback is already safe.
- **Raise `followups_max` and turn on `followups_nits`** — still a limit, still lossy under
  `followups: false`, and it would also file every unsorted advisory nit.
- **One idea per `later` finding, or a separate idea for them** — SPEC-0239 grouped follow-ups to
  stop that noise.
- **Refuse `later` when `followups: false`** — each small defect would become a loop or a false
  waiver. The setting predates `later`; it now governs the findings nobody sorted.
- **Supersede SPEC-0206** — see Decision.

## Acceptance criteria

- [x] AC1. With the triager on and no hard finding, `needs_triager` is true whenever an unsorted
      `minor`/`nit` survives, for scores above and below `pass_score`, including two non-blocking
      majors that alone score 70. It is false for a hard review, for no minors, for only demoted or
      out-of-scope minors, and with the triager off.
- [x] AC2. Any accepted `fix_now` gives outcome `fix` at any score. When `score >= pass_score` the
      blocking list and the brief contain only `fix_now` findings, and with one reviewer the brief
      has none of that reviewer's `fix_brief` text.
- [x] AC3. With every minor/nit sorted and no `fix_now`, the score counts only majors: no major
      passes at 100, and two non-blocking majors give a `fix` whose blocking list is those majors.
- [x] AC4. For `must_fix`, surviving `fix` verdicts, unmet ACs, security majors, human waivers,
      attestations and demotions, `triage_reviews` without a sort returns the same outcome, score,
      blocking and advisory as before this change.
- [x] AC5. A failed run, invalid verdict, cost-cap skip, omitted finding, ignored item and unknown
      id each leave the affected findings unsorted and scored. On a pass each is stored as `later`
      with `unsorted: true`; on a fix they cause, each is in the brief. The triager is not rerun for
      the same verdict set.
- [x] AC6. With `followups_max: 2`, `followups_nits: false` and 12 `later` findings (nits
      included), all 12 are lines in the campaign's idea and `capped` has no `later` finding. The
      same 12 are filed with `followups: false`.
- [x] AC7. `later` lines do not reduce the room `followups_max` leaves for advisory findings. A
      finding dropped by `followups_nits` or `followups` is in the close row's `dropped` with its
      title.
- [x] AC8. When the ideas write fails, every `later` finding is in `unfiled` and in a `note` event,
      by title.
- [x] AC9. `fix_now` findings at `loop_max` park `loop_exhausted` with a detail that
      `_CONFORMANCE_LOOP_EXHAUSTED_RE` matches. The SPEC-0540 command waives them and leaves
      `later` findings `later`.
- [x] AC10. A stored `triage: "done"` with only `waived` routes to the same outcome and brief as
      before this change. A stored `pending` runs the new prompt, and an old-shape verdict is
      accepted as waivers.
- [x] AC11. After a deep close, findings sorted before it keep their decision and none is filed
      twice or lost; a new finding with a reused `adversarial_reviewer#0` id does not inherit one.
- [x] AC12. In the next loop's packet a `later` finding has status `waived` with the `later`
      evidence.
- [x] AC13. The `triage` and `review_outcome` events carry the fields of §7; the timeline, run
      items, `nw campaign show` and the TUI show the counts; ledgers without them render as before.
- [x] AC14. The recorded SPEC-0394 review (runs 004 to 006) scores 72 with outcome `fix` unsorted
      and 78 with outcome `fix` with run 007's old waivers. With the recorded new-prompt sort it
      follows the rules of §3, and every finding is in exactly one of the brief, the follow-up idea
      or the waived list.
- [x] AC15. The prompt asks for a decision on every finding after checking the code, defines the
      three decisions, and has neither removed sentence.

## Test plan

- **Automated tests:**
  - `tests/test_agentic_review_triage.py`: AC1 (extends `test_needs_triager_truth_table`), AC2 to
    AC4 (the §3 table as a parametrized test; the existing cases stay unedited as the no-sort
    guard, except those that assert the old trigger or the `waivable` input), AC5 (`_accept_sort`:
    unknown id, synthetic, major, bad decision, waive without reason, duplicate), AC6 to AC8
    (filer: cap, nits off, follow-ups off, write failure, rerun after a crash) and `merge_entry`
    precedence both ways.
  - `tests/test_agentic_queue.py`: whole-loop routing with fake runs: sort then pass, sort then fix,
    failed run, partial sort, cost cap, `loop_max` park, resume from stored `done` and `pending`
    (AC2, AC5, AC9, AC10), deep close with a reused id (AC11).
  - `tests/test_advisory_waiver.py`: AC9, `later` findings are not waived.
  - `tests/test_agentic_packet.py`: AC12.
  - `tests/test_agentic_reviewers.py`: AC15 and the schema, old shape included.
  - `tests/test_campaign_timeline.py`, `tests/test_history.py`, `tests/test_run_facts.py`,
    `tests/test_agentic_stream.py`, `tests/test_flow_node_metrics.py` (the flow, instead of
    `tests/test_flow.py`), `tests/js/runitems.test.js` and `tests/js/page_logic.test.js` (run by
    `tests/test_dashboard_run_items.py` and `tests/test_dashboard_page_logic.py`),
    `tests/test_tui_campaign_model.py`: AC13, with new and old events.
  - Added on request: `test_no_finding_ever_vanishes` (every full and partial sort of three
    findings, with and without majors) and `test_without_the_triager_nothing_changes`.
  - `tests/test_review_sort_replay.py` (new): AC14. It reads the reviewers' `result.json` of runs
    004 to 006 and run 007's waivers from
    `tests/fixtures/agentic_history/agentic/campaigns/SPEC-0394-20261102-ae5b/runs/`, uses the
    `balanced` review settings (the campaign itself ran `thorough`, pass score 90, where 78 fails
    too), and applies `tests/fixtures/review_sort/spec-0394-loop1.json`, the verdict recorded by the
    manual step.
- **Manual verification:** run the rendered new prompt once through the real `claude` CLI, with the
  persona's model and the read-only flags, on the SPEC-0394 case in a scratch worktree at the
  reviewed commit (or the nearest available one, named in the spec). Save the unedited verdict as
  the fixture above. Record here the split, the cost and the time, and check by hand that each
  `fix_now` meets the definition. Fakes do not prove that the prompt sorts well.
- **Regression guard:** AC4 and AC10. No profile file changes. `python3 tools/spec_lint.py` exits 0.

## As shipped

**Manual run (2026-12-26).** One run of the real `claude` CLI, with the request `build_request`
renders for the `balanced` profile: model `sonnet` (served by `claude-sonnet-5-6`), effort
`medium`, budget $0.50, `--permission-mode dontAsk --restricted`. It ran in a scratch worktree at
`97e512b2`, the implementer commit that runs 004 to 006 reviewed. It cost $0.197 and took 22 s
(8 turns); the old prompt's runs cost $0.09 to $0.13. The verdict is the fixture, unedited.

- Split: 0 `fix_now`, 8 `later`, 2 `waive`; all ten findings were sorted and none was ignored. The
  review now passes at 100, and the loop of run 008 would not have happened.
- There was no `fix_now` to check by hand, so this run does not show how the prompt behaves on a
  finding that users would hit. Rollout step 3 watches that.
- Checked by hand in the code instead: the two waivers hold (the spec's own As shipped records the
  extra `trigger`, and its AC9 is checked with `git diff --stat main`). `.nan` and `.inf` do pass
  `<= 0`, and `profiles.py` has the same gap. The registry is loaded twice. No test covers a
  reviewer from the user layer. `later` fits these: they need odd input or are missing tests.
  Not checked: `adversarial_reviewer#2` and `test_reviewer#2`.

**Decisions made while building**

- Unsorted findings are not written to `last_review.sort`: they keep scoring, and a triager run
  after a deep close may still sort them. The close files them from `last_review.later`.
- With the triager on, an unsorted finding on a pass is filed even when the profile turns
  follow-ups or nits off (§4). Score and outcome are as before; the filing is new.
- `later` and `fix_now` with an empty reason are accepted. Only a waiver needs one.
- An unknown decision word fails the schema's enum, so the whole verdict is invalid and every
  finding stays unsorted and scored. `_accept_sort` checks the word as well.
- `_previous_runs` leaves the reviewers' summaries out of the implementer's prompt once a review is
  sorted. They name the `later` findings too.
- `review_outcome` has the sort counts only when the triager run was accepted (`triage: "done"`).

**Existing tests whose expectations changed**

- `test_flag_off_triage_result_shape_unchanged`: five new result keys.
- The triager input tests: `findings` in place of `waivable`, without findings already waived.
- The follow-up summary and close row: the new `dropped` key.
- The pins on the triager's prompt and schema.
- `tests/test_agentic_e2e.py`: score-only cases turn the triager off or script a sort.

**Test runs (2026-12-26).** On the worker box: the changed test files and the persona, flow and run
item files, 1238 passed and 1 skipped (GATEJOB-5111); `tests/test_dashboard_page_logic.py`, 16
passed (GATEJOB-5107). On the loaded local host one page logic case exceeded its 60 s limit; it
passed there when run alone. The close gates ran on the worker box at `165b186a` and passed: 6379
tests passed and 75 skipped, plus 260 docs tests and spec-lint (GATEJOB-5115).

## Rollout / migration

1. Built by an agent outside the queue (human decision of 2026-12-26 in IDEA-1689).
2. No data migration: state and events only gain keys, and §5 covers campaigns in flight. The
   change takes effect when the runner restarts on the new code.
3. After about a week, compare with the 15 send-backs in two days of IDEA-1689: count
   `review_outcome` fixes with no major and no must-fix, and the share of `fix_now` decisions. If
   most reviews still get a `fix_now`, tune the prompt, not the score.
4. Rollback: revert the commit. Old code ignores the new keys. A campaign caught mid-review would
   score its `later` findings again, and one with `later` entries in its carry would file them under
   the old limits.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
