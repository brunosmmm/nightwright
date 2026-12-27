---
id: SPEC-0647
title: "Run page redesign 1/3: one-line dashboard header, and full findings, scores and checks as data"
short_title: "Run page 1/3: header and data"
status: done
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
tags: [dashboard]
source_idea: IDEA-1604
parent: none
---

## Context

The human approved a redesign of the run page (the campaign drilldown, `#/c/<cid>`) on
2026-12-25. The reference is [`docs/design/run-page-mockup.html`](../design/run-page-mockup.html).
It ships in three parts, in this order: this part, the page layout, the detail pane.

This part is the slim header and the data the new page needs. Today:

- The header (`dashboard/static/index.html`) takes two lines: the status row, then "data as of"
  with the Theme picker.
- `flow.finding_groups` cuts a finding's `detail` to 1,000 characters.
- `personas.finding_text` joins the problem, `Fix:` and `Done when:` into one text.
- Review scores, gate checks, stage visits, decisions, parks, resumes and commits reach the
  page mostly as story sentences.

The score matters. In SPEC-0643 all three reviewers passed rounds 2 and 3, and both were sent
back because the combined score was 64 and 80 is needed. Nothing on today's page says so.
Round 4 also scored 64 and was resumed by the conductor, so "last round" is not "review passed".

## Goals / Non-goals

**Goals**
- A one-line header on every view from 821 px width up.
- Full finding texts, and their parts as separate fields, on the campaign endpoint.
- Structured review rounds, gate checks, stage visits, decisions, parks, resumes and commits on
  the campaign endpoint, taken from ledger events.

**Non-goals**
- The new page layout and the detail pane (parts 2 and 3). The drilldown renders the same
  elements as today; its only visible difference is that a long finding detail is no longer
  cut at 1,000 characters.
- Changing what the ledger records, how scores are computed, or any queue behaviour.
- Removing or renaming any existing API key.

## Decision

The header becomes one 44 px row. The campaign endpoint sends finding details up to 20,000
characters with a cut flag and with `problem`, `fix` and `done_when` split in Python. A new pure
module, `agentic/runfacts.py`, derives structured facts from ledger events and the endpoint
sends them under a new `facts` key. All API changes are additive.

## Design

Paths are under `src/nightwright/agentic/`.

### 1. Header (`dashboard/static/index.html`, `app.css`, `app.js`)

- One row, `.status`: health dot, reason, then at the right the live pill, a **Campaigns** link
  (`href="#/"`), the **Roadmap** link and the Theme picker. The `.subline` row goes away.
- From 821 px width up the row does not wrap and is 44 px high, with no vertical padding on
  `.top`. A long reason is ellipsized; its full text is in the element's `title`. At 820 px and
  below the row may wrap to two lines. No width down to 360 px scrolls sideways.
- The Theme picker keeps SPEC-0646 behaviour (`#theme`, Auto / Light / Dark, remembered per
  browser, `theme.js` unchanged, visible focus outline). Its "Theme" label stays in the markup
  but is visually hidden.
- The live pill gets `tabindex="0"`. The existing `#updated` element ("data as of HH:MM:SS ·
  checked N s ago") becomes its tooltip (`role="tooltip"`, referenced by the pill's
  `aria-describedby`), shown only on hover or keyboard focus of the pill. It overlays the page
  and does not change the header height.
- Stale, reconnecting, stalled and offline stay visible as words without hover: the pill label
  says `reconnecting`, `stalled` or `offline`, and a stale page shows reason `stale` and the
  banner "No update for N s: data as of …".
- `#banner` keeps its own line below the row.
- Any sticky offset or height calculation that assumes the two-line header is adjusted.

### 2. Findings in full and in parts

- `flow.finding_groups` and `flow.overlay` take `detail_max` (default 1,000).
  `flowread.campaign_overlay` passes it through, and `dashboard/campaign.py` passes 20,000.
  `nw campaign flow`, the compact overlay and the aggregate keep the short form.
- Each finding row gains `detail_cut` (bool), `problem`, `fix` and `done_when` (string or null).
  `detail` and each part are cut at `detail_max`; `detail_cut` is true when any of them was cut.
- The parts come from the same ledger `finding` event as the group's `detail`, computed from the
  full text before any cut.
- **Original fields first.** The ledger keeps them in the `run.end` event's `verdict`
  (`findings[]` and `must_fix[]` items). The item is matched on the finding's `run_id`, `title`
  (the event's title, before the "implementer blocker" rewrite) and `files`, from a run with
  `verdict_ok`. When exactly one item matches and has a non-blank `suggested_fix` or
  `acceptance`, `fix` and `done_when` are those values. `problem` is the event `detail` with the
  suffix `personas.finding_text(item, "")` removed; if the detail does not end with it, the
  splitter below supplies `problem`.
- **Otherwise** a new `personas.split_finding_text(text)`, the inverse of `finding_text`,
  returns the three parts: `done_when` follows the last line that starts `Done when: `; `fix`
  follows the last line before it that starts `Fix: `; `problem` is what precedes them. Values
  may span several lines. A missing or blank part is null. The page does no splitting.

### 3. Facts (`runfacts.py`, `dashboard/campaign.py`)

`runfacts.facts(state, events, *, now, reviewers=())` is pure and returns
`{"schema": "nw.campaign.facts.v1", ...}` with the lists below. `dashboard/campaign.py` sets it
as `doc["facts"]`, fails alone like the other sections, and runs every free-text value through
its `clean`. Free text is cut at 20,000 characters. Nothing is read from story or note display
text. A value the ledger lacks is null. Every list is in ledger order and may be empty.

- `rounds[]`: `{n, loop, started_at, ended_at, score, pass_score, outcome, passed,
  all_reviewers_passed, failed_on_score, reviewers: [{persona, run_id, verdict, score,
  findings}]}`.
  - A round opens at the first `run.start` of a reviewer persona (`personas.REVIEWER_PERSONAS`
    or `reviewers`) while the campaign is in `REVIEWING`, as tracked from `transition` events.
    It closes at `review_outcome`, or unscored at a transition to `IMPLEMENTING`,
    `SPEC_WRITING`, `CLOSING` or a terminal state. Parking does not close it. A
    `review_outcome` with no open round makes a round with no reviewers.
  - `score`, `pass_score` and `outcome` come only from `review_outcome` (for example 64, 80,
    `fix`). `passed` is `outcome == "pass"`, or null without an outcome. Position in the list and
    a later resume never change it.
  - `reviewers[]` has one entry for every persona with a `run.start` in the round, taken from
    that persona's latest `run.start`. `verdict`, `score` and `findings` (the verdict's finding
    count) come from its `run.end` verdict and are null while it has not ended or when
    `verdict_ok` is not true.
  - `all_reviewers_passed` is true only when the round has a `review_outcome`, there is at least
    one entry and every entry's `verdict` is `pass`. A running reviewer, or one with no usable
    verdict, therefore makes it false. The `review_outcome` condition also keeps it false while
    a round is open, when a reviewer may not have started yet. `failed_on_score` is true when
    `all_reviewers_passed` is true, `passed` is false and `score < pass_score`.
  - `loop` is 1 plus the fix transitions before the round (`history.is_fix_loop`), matching the
    findings' `loops`.
- `gates[]`, one per `gate` event: `{seq, ts, gate_seq, ok, started_at, duration_s, worker,
  checks: [{name, required, result, seconds}]}`. `result` is the first that applies:
  `interrupted`, `infra` (`infra` or `infra_error` set), `timeout` (`timed_out`), `pass` (`ok`),
  `fail`. A malformed result entry is skipped.
- `visits[]`, from `history.visit_bounds` and `history.phase_visits`: `{phase, state, round,
  start, end, open, runs}`. `round` is the visit's loop plus 1. `open` is true only for the
  last visit of an unfinished campaign, whose `end` is `now`. `runs` lists the `run_id`s whose
  `run.start` falls inside the visit (details stay in `doc["runs"]` / `older_runs`).
- `decisions[]`: `{seq, ts, by, kind, text}`, from `note` events carrying a `decision` object
  and from `human_decision` events (`label`, else `text`, else `choice`).
- `parks[]`: `{seq, ts, by, reason, detail, resume_to}` from `park` events.
- `resumes[]`: `{seq, ts, by, to, note, cap_usd, loops_reset}` from `resume` events.
- `commits[]`: `{seq, ts, sha, subject}` from `commit` events; `subject` is the message's first
  line, or null.

## Alternatives considered

- **Splitting `Fix:` / `Done when:` in JavaScript** — the idea rules it out, and the page cannot
  see the original verdict fields.
- **Parsing scores out of story lines** — display text changes without notice.
- **Adding the facts to the story document** — the story is display text; a separate key keeps
  its schema unchanged.
- **Recording the parts in the `finding` event** — would not help campaigns already recorded.

## Acceptance criteria

- [x] At 821 px and 1280 px the header row is one line, 44 px high, holding in order the dot and
      reason, then at the right the live pill, Campaigns, Roadmap and the Theme picker.
- [x] At 360 px no view scrolls sideways and the header takes at most two lines.
- [x] The Campaigns link opens the home view and the Roadmap link opens `#/roadmap`.
- [x] The Theme picker behaves as in SPEC-0646.
- [x] "data as of … checked … ago" shows on hover and on keyboard focus of the live pill, and
      not otherwise.
- [x] Stale, reconnecting, stalled and offline are readable as words without hover, and a
      banner takes its own line.
- [x] The campaign endpoint sends a 5,000-character finding detail whole with
      `detail_cut: false`, and cuts a 25,000-character one to 20,000 with `detail_cut: true`.
- [x] `nw campaign flow` still cuts `detail` at 1,000 characters.
- [x] `problem`, `fix` and `done_when` come from the verdict's fields when the ledger has them,
      from the joined text otherwise, and are null when absent.
- [x] A round where every reviewer passed with combined score 64 of 80 reports `score: 64`,
      `pass_score: 80`, `outcome: "fix"`, `passed: false`, `all_reviewers_passed: true` and
      `failed_on_score: true`, including when it is the last round and the campaign was resumed.
- [x] A round with a reviewer still running, a reviewer run with `verdict_ok` false, or no
      `review_outcome` reports `all_reviewers_passed: false`; a running or unusable run is still
      listed, with null `verdict`, `score` and `findings`.
- [x] A failed gate check appears with its name, `result: "fail"` and seconds.
- [x] A campaign with no review yet has `facts.rounds == []` and the endpoint still answers.
- [x] `facts.visits` gives each visit's start, end, round and run ids; `decisions`, `parks`,
      `resumes` and `commits` carry their time and text (hash and subject for commits).
- [x] No existing key of the campaign endpoint or the overlay is removed or changes type.

## Test plan

- **Automated tests:**
  - `tests/test_run_facts.py` (new, `pytestmark = pytest.mark.fast`): hand-built ledgers for a
    round that passed reviewers but failed the score (followed by a park and a resume), a
    passing round, an unscored round, an open round with one passed and one still running
    reviewer, and a reviewer run with `verdict_ok` false (both with
    `all_reviewers_passed: false` and null fields on that entry), an open round whose only
    started reviewer passed (also false), a failed gate check plus a timed-out one, a campaign with
    no review yet, visits with their runs, decisions, parks, resumes and commits, and malformed
    events that do not raise.
  - `tests/test_flow.py`: a long finding at both limits with `detail_cut`; parts from verdict
    fields; parts from the joined text; multi-line values; a finding without `Fix:` or
    `Done when:`; `split_finding_text` round-trips `finding_text`.
  - `tests/test_dashboard_campaign.py`: the endpoint carries `facts` and the long detail; a
    campaign with no review answers with empty `rounds`; a failing `facts` section leaves the
    other sections intact.
  - `tests/test_dashboard_assets.py`: update the two SPEC-0646 header tests to the one-row
    markup; assert the link order, targets, the tooltip wiring and the pill's `tabindex`.
  - `tests/test_dashboard_layout.py`: header row height at 821 and 1280 px and no horizontal
    overflow at 360 px (uses that module's Chromium helper).
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** serve the dashboard from the worktree and, in a browser at 1280, 821
  and 360 px, in light and dark, check the header against the mockup; hover and Tab to the live
  pill; stop the server and confirm the offline or reconnecting words. Required in full if the
  layout tests skip for lack of Chromium.
- **Regression guard:** the existing flow, dashboard campaign, page-logic and theme tests pass;
  `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-25)

- `uv run pytest` on `tests/test_run_facts.py` (new), `test_flow.py`, `test_flow_node_metrics.py`,
  `test_dashboard_campaign.py`, `test_dashboard_assets.py`, `test_dashboard_layout.py` (13
  passed, none skipped), `test_dashboard_page.py`, `test_dashboard_page_logic.py`,
  `test_dashboard_theme.py`, `test_dashboard_tokens.py`, `test_dashboard_imports.py`,
  `test_dashboard_flow_drill.py`, `test_dashboard_packaging.py`, `test_dashboard_readonly.py`,
  `test_dashboard_answer_page.py`, `test_dashboard_parked.py`, `test_dashboard_live.py` and
  `test_test_waits.py`: all pass (one manual-only test skipped by design). The affected tests
  were left to gating.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0.
- Manual, against a dashboard server started from the worktree on seeded data, in headless
  Chromium driven over its debugging pipe, at 1280, 821 and 360 px in light and dark: header
  44 px (88 px at 360 px), no sideways scroll, the tooltip hidden at rest and shown on hover; Tab
  focuses the live pill and shows it; Roadmap and Campaigns open their views; with the server
  stopped the pill and reason say `offline` and the banner shows. Screenshots checked against the
  mockup.

### Test record (2026-12-25, after review)

- Added: verdict fields that the joined text cannot give back, the matching rules (two or no
  items, other files, title or run, `must_fix[]`, the title before the blocker rewrite), the
  20,000 cut and a project-declared reviewer through the endpoint, and the ellipsized reason at
  821 px. `tests/test_flow.py`, `test_dashboard_campaign.py` and `test_dashboard_layout.py`
  pass (81). With the verdict path forced off, three of the new tests fail. No product code
  changed.

### As shipped

- An unscored round closes at a transition to any state other than `REVIEWING`, `PARKED` or
  `WAITING` (the spec review asked for this; `WAITING` is kept open too, as a resume without a
  free slot passes through it on the way back to `REVIEWING`).
- A `note` decision's `text` is the note's `text` verbatim: nothing is parsed out of story or
  note text. A `human_decision` falls back `label`, `text`, `reason`, `choice`.
- A visit holds the runs with `start <= run.start < end` (the open last visit includes `end`).
- The header takes its second line at 640 px (40rem) and below, where the reason's line is 44 px
  high; from 641 px up it is one row.
- The layout tests measure 360 px inside a frame of that width, for the home and drilldown views,
  and also check the offline words and the banner's own line.

## Rollout / migration

No data migration: everything is derived from existing ledgers, and older ledgers yield null
where an event or field is missing. Restarting the dashboard service picks up the change.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated (status and date).

## Open questions

None.
