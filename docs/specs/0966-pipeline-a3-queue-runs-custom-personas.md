---
id: SPEC-0966
title: "Pipeline A3: the queue runs a project's declared reviewers"
short_title: Queue runs project reviewers
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
kind: feature
parent: SPEC-0348
source_idea: IDEA-717
milestone: "M9: agentic workflow"
tags: [agentic, queue, personas]
depends_on: [SPEC-0908, SPEC-0394]
---

## Context

A project can declare reviewers (SPEC-0371, SPEC-0394) and list them in a `.nw/profiles/`
profile (SPEC-0908), but the queue leaves them out: `profiles.reviewers_of` returns only the
builtin ones. A trial showed that a board reviewer finds known faults (IDEA-2303), and the human
decided on 2026-12-29 (ESC-0163, boardwright) to change nightwright for it.

What exists and is reused: `_prepare_reviews` loops over `step.personas`;
`personas.build_request` resolves a declared persona from the main checkout and forces it
read-only; `persona_defs.reviewer_names` lists the reviewers of a repo; the dashboard flow view
already accepts extra reviewer names.

What still assumes the builtin list:

- `profiles.persona_settings` raises for a declared reviewer without a `personas.<name>` entry,
  so cost cap checks and cost projections would fail.
- Fixed name sets in `queue.py`, `sessions.py`, `divergence.py`, `cost_policy.py`,
  `campaign_export.py`, `collator.py`, `runfacts.py`, `flow.py` and `cli_queue.py`.
- Name-suffix tests (`_reviewer`) in `timeline.is_reviewer` and `tui/campaign_overview.py`; a
  declared name need not end that way.
- Some profile resolutions pass no project root, so they cannot see a project's profile.

## Goals / Non-goals

**Goals**
- G1. The queue runs the declared reviewers a campaign's profile lists, next to or in place of
  builtin ones, with any builtin left out (for example the test reviewer).
- G2. A required declared reviewer's findings count exactly as a builtin reviewer's: score,
  must-fix, triage, follow-ups, collation, cost, waits, timeline and dashboard.
- G3. `required: false` and `when` (SPEC-0394) take effect.
- G4. A broken declaration parks the campaign `config_invalid`.
- G5. Projects without declared reviewers behave as before.

**Non-goals**
- Pipeline definitions and selection (B1 to B4).
- Writable reviewers, spec-phase reviewers, new roles or output schemas.
- Declared reviewers from the user config dir: still refused in profiles (SPEC-0908).
- Letting a reviewer run commands or read the campaign folder. An analysis a reviewer needs runs
  as a gate, and its result reaches the reviewer in the review context, as today.
- Accepting declared names in the `nw campaign` persona-argument commands.

## Decision

The queue takes its review set from the profile's `reviewers:` list, declared names included.
Membership ("is this persona a reviewer?") is the builtin reviewers plus the names the campaign
recorded when it built its review sets, so readers need no project files and history survives a
removed declaration.

The epic SPEC-0348 ordered A3 after B2 only because both edit `queue.py`. B2 is not planned now,
so **this spec replaces that ordering**: A3 waits only for A2b (SPEC-0908), and a later B2
rebases onto A3.

```nw-picture
part: Queue
picture: none
```

## Design

### Settings of a declared reviewer

`profiles._resolve` adds, only when the profile lists a declared reviewer, the key
`declared_reviewers: {name: {settings, required, when}}`, with `settings` from
`personas.declared_settings`. `profiles.persona_settings` reads it first, so the cost cap,
cost reservations, model lookups and projections get complete settings. Nothing is added under
`personas`, so SPEC-0394's layering is unchanged.

Every resolution of a campaign's profile passes the campaign's `repo.root` as `project_root`
(today missing at least in `history.py`, `escalations.py` and some `queue.py` callers). The
root is the main checkout.

### Review set

A new module `agentic/review_set.py` owns the set and the membership; add it
to the `owns` list of `docs/specs/map/queue.yaml`.

`ensure(cfg, state, profile)` does nothing unless the profile has `declared_reviewers`. The tick
calls it for a campaign in REVIEWING before planning or adopting, when `state.review_set` is
missing, is of another loop, or was built from another `reviewers` list. It writes

- `state.review_set = {loop, listed, personas, left_out, dropped, note}` (`dropped` starts
  empty, see *Advisory reviewers*),
- `state.reviewer_names`: every declared reviewer ever selected (accumulated),
- a ledger event `review.set {loop, personas, left_out, advisory, note}`.

Selection, in the profile's order: a builtin is always in; a declared reviewer without `when` is
in; with `when.paths` it is in if a file of `gitops.changed_files(root, base, head=branch)`
matches (the matcher of a gate's `paths`); with `when.labels` if a label is among the `tags` of
the campaign's spec; with both, both must match. If `changed_files` fails, a `when.paths`
reviewer is selected (its `labels` still apply) and `note` says why. A selected set that holds
no required reviewer (empty, or advisory only) gets `conformance_reviewer` added as a required
member, so every review has at least one reviewer that can block; `note` says so. A set is kept
on re-entry in the same loop, so stored verdicts still match it.

`profiles.reviewers_of(profile, state=None)` returns the current loop's `personas` without the
`dropped` names when `state` has a matching set, else the whole listed set. Every caller that has a campaign passes `state`
(planning, pending and valid verdicts, cost checks, retries, adoption, chips, waits,
escalations, the TUI and dashboard rows). Chips still list a dropped reviewer.

`review_set.names(state_or_events)` returns the builtin reviewers plus `state.reviewer_names`
(or the names in `review.set` events). It replaces the fixed sets and suffix tests listed in
Context, including:

- the previous-run evidence of a review (`queue.py`, the `REVIEWER_PERSONAS` branch), so a
  declared reviewer sees the same earlier runs as a builtin;
- lean reviewer sessions (`sessions.py`);
- divergence counting, review cost history, campaign export, timeline and flow grouping,
  chips of a campaign whose profile cannot be read, and the reserves line of `cli_queue.py`.

`_adopt_request` takes a declared persona's schema through `get_persona` with the root.

### Advisory reviewers (`required: false`)

The review waits for every run of the set, advisory ones included, and a restart adopts open
advisory runs like required ones. In `triage_reviews`, an advisory reviewer's verdict never
makes the outcome `fix`: no synthetic findings, its `ac_assessment` is ignored, its `fix_brief`
is left out of the brief, and a finding reported only by advisory reviewers is not scored and
not blocking; it is listed under `advisory` with its severity and follows the follow-up rules.
Such findings do not count for divergence. One exception, keeping SPEC-0597: a security
`major` / `must_fix` blocks whoever reports it. An advisory reviewer that returns no usable
verdict after its retries is added to `state.review_set.dropped` (current loop) with a ledger
`note`; it does not park. `reviewers_of(profile, state)` leaves dropped names out, so planning,
collation, triage, retries and adoption no longer wait for it. This applies to the full pass and
to the held fan-out path (SPEC-0345). A usage-limit cut still uses no retry.

### Broken declaration

A broken or removed declaration already fails profile resolution and parks `config_invalid`
with `profile: <message>`, then resumes once it resolves (SPEC-0908). In addition, if preparing
a declared reviewer's run fails because its definition or template cannot be loaded,
`build_request` raises a `ValueError` subclass whose message starts `profile: reviewer
'<name>'`; `_prepare_reviews` marks it a config error for one or several reviewers, so the
campaign parks `config_invalid` instead of using up review retries.

Reviewers of the same fan-out that were already prepared still run, and their valid verdicts are
stored before the park, so a resume does not repeat them. Today `_apply_reviews` parks before
`_store_verdicts`; the order changes for this error. That also holds when the profile no longer
resolves at the time the siblings are harvested: their runs are recorded, their valid verdicts
stored, and the park carries the profile error. The park detail is the error itself
(`profile: reviewer '<name>' …`, without the `project config:` prefix), and like other `profile:`
errors it is never held as `config_stale`.

### Cleanup of SPEC-0908's filter

Remove the `not_run` field of `check_all` and the "declared reviewers not run yet" line of
`nw profiles check`. Update *Declared personas* in `docs/product/loop/persona-runs.md`: the
queue runs listed reviewers, and what `required` and `when` do.

## Alternatives considered

- **Look up the registry wherever a name is tested** — readers of old ledgers would depend on
  the project's current files, and a removed reviewer's runs would vanish from cost and
  timeline.
- **Compute `when` inside `reviewers_of`** — it would put git calls into pure planning and view
  code, and the set could change between a run and its verdict.
- **Copy settings into `personas.<name>`** — ruled out in SPEC-0394.

## Acceptance criteria

- [x] AC1. With a profile listing `conformance_reviewer` and a declared `board_reviewer` (no
      test reviewer, no `personas.board_reviewer` entry), a campaign runs exactly those two,
      the board reviewer read-only from the main checkout's definition, and reaches MERGED.
- [x] AC2. A `must_fix`, a `major` under the pass score and a `minor` from the board reviewer
      give the same outcome, score, blocking list, implementer brief and follow-ups as the same
      findings from `test_reviewer`.
- [x] AC3. Cost cap checks count the board reviewer's `max_budget_usd`; its run cost appears
      in the campaign's review cost, cost history and campaign export.
- [x] AC4. The review triager, the collator, divergence counting and lean reviewer sessions
      treat the board reviewer as they treat a builtin reviewer.
- [x] AC5. A restart with an open board reviewer run adopts it; no second run starts.
- [x] AC6. Watch chips, waits, timeline, flow and TUI rows show the board reviewer as a
      reviewer, also for a declared name not ending in `_reviewer`, and still after its
      declaration is removed.
- [x] AC7. `when.paths` and `when.labels` select as designed, both together as AND; a failing
      `changed_files` selects the `when.paths` reviewer and notes it; an empty or advisory-only
      set also runs `conformance_reviewer`; each review of such a profile writes `review.set`.
- [x] AC8. A `required: false` reviewer's `must_fix` (not security) and `fix` verdict do not
      cause a fix loop and are listed as advisory; its security `major` does; two unusable
      verdicts from it do not park, in a full pass and in a held fan-out; after it is left out, a
      pending triage or collation of that review still runs and the reviewer is not started again
      in that loop.
- [x] AC9. Breaking the declaration between runs parks `config_invalid` with a `profile:`
      detail and starts no run; restoring it resumes. A load failure while preparing that
      reviewer's run starts no run for it, keeps the sibling verdicts, parks `config_invalid` with
      a `profile:` detail and counts no review retry.
- [x] AC10. A campaign whose profile lists no declared reviewer writes no `review_set`,
      `reviewer_names` or `review.set`, and runs, triages and shows as before.
- [x] AC11. `nw profiles check` no longer says declared reviewers are not run.

## Test plan

- **Automated tests:**
  - `tests/test_agentic_review_set.py` (new, `pytestmark = pytest.mark.fast`): selection and
    reuse of a set, empty and advisory-only selections (AC7), `reviewers_of` with and without a
    set and with a dropped name, `persona_settings` for a
    declared reviewer (AC3), advisory triage and the security exception (AC8), equality of
    triage results between `board_reviewer` and `test_reviewer` (AC2), `names` from state and
    from events including a name not ending in `_reviewer` (AC6).
  - `tests/test_agentic_declared_reviewers_queue_integration.py` (new,
    `pytestmark = pytest.mark.integration`): fake-runner campaigns in a temp repo for AC1 to
    AC5, AC7 to AC10, asserting state, ledger, run requests and queue rows; AC6 on the chip,
    waits, timeline, flow and TUI-row functions over the resulting ledger. AC8 includes a held
    fan-out and a pending collation after the drop; AC9 uses two reviewers, one of which fails to
    load while the other runs, once with the profile still resolving at harvest and once not.
  - `tests/test_agentic_declared_reviewers_integration.py` (changed): drop the assertions that
    the queue leaves declared reviewers out; assert AC11.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Regression guard:** `tests/test_agentic_reviewers.py` and
  `tests/test_agentic_review_triage.py` pass without edits (AC10); the project's gates pass.
- **Manual verification:** none.

### Test record (2026-12-29)

Run: `uv run pytest -q` on `tests/test_agentic_review_set.py`,
`tests/test_agentic_declared_reviewers_queue_integration.py`,
`tests/test_agentic_declared_reviewers_integration.py`, `tests/test_agentic_reviewers.py` and
`tests/test_agentic_review_triage.py` (the last two unedited): all passed.
`python3 tools/test_tiers.py --check` and `python3 tools/system_map.py` exit 0. The affected
tests were left to gating. `tests/test_campaign_timeline.py` was added to the run after the first
gate failed on its standard-library import check, and passed.
After the second gate, `tests/test_usage_levels.py` and `tests/test_system_map.py` were also run
and passed; the latter now expects the new "Queue item" wording of `_records.yaml`. The unedited
`test_usage_levels.py::test_a_stale_run_closed_by_the_queue_is_collected_with_the_config` covers
closing a stale run of a campaign whose state cannot be read.

Below, `S` is `test_agentic_review_set.py`, `Q` is
`test_agentic_declared_reviewers_queue_integration.py` and `D` is
`test_agentic_declared_reviewers_integration.py`.

- AC1: Q::test_the_queue_runs_the_listed_reviewers_and_every_reader_knows_them
- AC2: S::test_triage_of_a_required_declared_reviewer_equals_a_builtin_one,
  Q::test_a_finding_of_a_required_reviewer_routes_and_counts
- AC3: S::test_persona_settings_of_a_declared_reviewer,
  Q::test_the_queue_runs_the_listed_reviewers_and_every_reader_knows_them,
  S::test_export_and_legacy_review_history_count_a_recorded_reviewer,
  Q::test_loop_max_and_the_merge_preview_read_the_project_profile,
  Q::test_a_partial_profile_override_reserves_the_merged_budget
- AC4: S::test_a_recorded_reviewer_gets_the_lean_session_behaviour_of_a_reviewer,
  S::test_a_recorded_reviewer_sees_the_same_earlier_runs_as_a_builtin_one,
  S::test_a_reviewer_without_an_earlier_verdict_reads_the_whole_diff,
  Q::test_later_reviews_stay_delta_except_for_a_reviewer_without_an_earlier_verdict,
  Q::test_a_finding_of_a_required_reviewer_routes_and_counts,
  Q::test_the_queue_runs_the_listed_reviewers_and_every_reader_knows_them
- AC5: Q::test_a_restart_adopts_the_open_declared_reviewer_run
- AC6: Q::test_the_queue_runs_the_listed_reviewers_and_every_reader_knows_them,
  S::test_names_from_state_and_events_include_any_recorded_name,
  `test_campaign_timeline.py::test_the_builder_starts_from_the_recorded_reviewers`,
  `test_campaign_timeline.py::test_builtin_reviewers_match_the_persona_registry`,
  Q::test_the_views_list_the_review_set_and_group_a_declared_reviewer
- AC7: S::test_when_selects_with_paths_and_labels_as_and,
  S::test_failing_changed_files_selects_the_paths_reviewer_and_notes_it,
  S::test_a_set_without_a_required_reviewer_gets_the_conformance_reviewer,
  S::test_a_set_is_kept_in_its_loop_and_rebuilt_in_the_next,
  S::test_ensure_writes_nothing_for_a_campaign_moved_since_it_was_read,
  Q::test_when_reads_the_branch_and_the_spec_tags
- AC8: S::test_an_advisory_reviewer_never_causes_a_fix,
  S::test_an_advisory_brief_stays_out_of_the_fix_brief,
  S::test_an_advisory_security_finding_blocks,
  S::test_advisory_findings_do_not_count_for_divergence_but_security_ones_do,
  Q::test_an_advisory_reviewer_neither_loops_nor_parks,
  Q::test_a_held_fan_out_drops_an_advisory_reviewer,
  S::test_a_major_shared_with_an_advisory_reviewer_is_still_adversarial_only,
  S::test_an_advisory_security_major_shared_with_a_lesser_required_finding_blocks,
  Q::test_a_pending_triage_runs_after_the_drop,
  Q::test_a_pending_collation_runs_after_the_drop,
  Q::test_a_restart_adopts_the_open_declared_reviewer_run,
  Q::test_advisory_findings_are_not_major_or_must_fix_in_the_score_history,
  `test_advisory_waiver.py::test_waiving_does_not_count_an_advisory_reviewers_major`
  (major and must_fix),
  `test_advisory_waiver.py::test_classify_still_refuses_a_must_fix_that_is_not_advisory_only`,
  Q::test_an_advisory_unmet_ac_does_not_reach_the_collator,
  Q::test_escalations_leave_out_advisory_unmet_acs_even_once_broken,
  S::test_a_required_must_fix_raises_an_advisory_security_major,
  S::test_divergence_takes_the_advisory_set_in_force_at_each_finding,
  S::test_an_added_conformance_reviewer_is_still_read_in_a_later_loop (also AC7)
- AC9: Q::test_a_broken_declaration_parks_and_resumes,
  Q::test_a_load_failure_keeps_the_sibling_verdicts,
  Q::test_a_load_failure_of_the_only_reviewer_parks_config_invalid,
  Q::test_a_profile_gone_at_harvest_keeps_the_verdicts,
  Q::test_escalation_findings_include_a_declared_reviewer_even_once_broken
- AC10: Q::test_a_campaign_without_declared_reviewers_records_no_set,
  Q::test_the_cost_reserves_line_names_the_builtins_and_declared_reviewers
- AC11: D::test_check_no_longer_says_declared_reviewers_are_not_run

### As shipped (2026-12-29)

As designed, with these details:

- `review.set` is a new ledger event type in `agentic/schemas.py`, and `review_set` is one of the
  keys a step's apply writes back, so a dropped name survives it.
- A finding reported by both a required and an advisory reviewer takes the required reporter's
  severity (a security one keeps the higher severity), so an advisory severity cannot cause a fix.
- A reviewer with no earlier verdict is also exempt from the delta rules on its findings, not only
  from the delta prompt. This applies only to campaigns with a review set.
- When the profile no longer resolves at harvest, or when the conductor's escalation reads the
  review findings, the recorded review set stands in for the profile.
- `timeline.py` may import only the standard library, so it does not use `review_set.names`: it
  keeps its own copy of the builtin reviewer names (a test compares it with the persona registry)
  and adds the campaign's `reviewer_names` and the names of its `review.set` events.
- `history.py`, `escalations.py` and the merge preview now pass the project root. The slot-count
  lookups (`slots_for` and the config check) still do not; they read no reviewers.
- The `major` and `must_fix` counts of `review_outcome` and `last_review` leave out findings that
  only advisory reviewers reported, security blocks excepted. The findings stay listed.
  `waive-advisory` neither refuses for such a finding nor waives it: it stays advisory.
- An advisory reviewer's unmet ACs reach neither the collator nor an escalation. `review_set`
  also stores the set's advisory names, so this holds when the declaration no longer resolves.
  Divergence reads the advisory names of the `review.set` event in force at each finding.
- Escalations and the dashboard's code review still read a conformance reviewer that was added to
  the set, after the loop counter has moved on.
- `queue cost-policy explain` reserves the merged budget of a declared reviewer, and its
  `reserves` line names the implementer, the two builtin reviewers it named before and the
  profile's declared reviewers. Each campaign row carries `declared_reviewers`.

The work added a module with its own job and a new stored record, so the picture is:

```nw-picture
part: Queue
pictures:
  - type: design change
    title: Project reviewers get a recorded review set in each loop
    inside: Queue
    parts:
      - {name: Queue steps, mark: changed, says: "Run the reviewers the set names", file: src/nightwright/agentic/queue.py}
      - {name: Review set, mark: new, says: "Picks them, if the profile lists a project reviewer", file: src/nightwright/agentic/review_set.py}
      - {name: Queue item record, mark: changed, says: "Keeps the set and the reviewer names seen"}
    links:
      - [Queue steps, Review set, asks each loop]
      - [Review set, Queue item record, writes the set]
```

## Rollout / migration

No data move. Campaigns and ledgers without `review_set` read as builtin-only. A project that
already lists a declared reviewer (inert since SPEC-0908) starts running it at its next review
after the runner loads this code.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass; the queue's gates pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

_None._
