# Reviews, triage and follow-ups

Green gates show that the build works, not that the change does what the spec says. Reviews judge the change against the spec, the verdicts are triaged by a deterministic score, and what a change merges with is filed as follow-up ideas. For the review and triage flow in the lean loop, see [Lean mode](lean.md).

## Reviews

Green gates say the build works, not that the change does what the spec says. After every
green gate run the campaign enters **REVIEWING** and a fresh, read-only
`conformance_reviewer` (`--restricted`; Opus in `balanced` and `thorough`, Sonnet in
`frugal`; about $1.50) gets the spec as it is on the branch, the diff against the base
(at most 1500 lines), the test files touched under `tests/`, and the gate summary. For every
acceptance criterion it decides `met` with concrete evidence, flags criteria "met" only by a
trivially passing test as `major` and scope creep as `minor`, and never edits anything. Its
verdict is `{verdict: pass|fix, score, findings, ac_assessment, fix_brief}`:

- the verdicts are triaged by a deterministic score: `pass` ⇒ CLOSING;
- `fix` ⇒ `loops += 1` and back to IMPLEMENTING with the `fix_brief` and the blocking
  findings as the next implementer's brief (`loop_max` reached ⇒ `loop_exhausted`);
- a malformed verdict is retried once per loop, then the campaign parks as `review_escalated`.

Each finding is a `finding` ledger event (`persona: conformance_reviewer`); the score is in
the `run.end` verdict and in `last_review` of the campaign state. The cost cap applies before
the spawn like for any persona. A close that bounces back to triage and ends in a new
implementer run is reviewed again.

### Test reviewer

The second reviewer asks the question the conformance reviewer is not tasked with: **would the
tests catch a regression?** The read-only `test_reviewer` (`--restricted`; Opus in `balanced` and
`thorough`, Sonnet in `frugal` where it is opt-in via `reviewers`; about $1.00) gets the same
context plus `tests_touched`, computed by code from git rather than by the model: per test file
the `changed` test names (`Class::name` for methods) and the `removed` ones. It never runs the
suite or edits anything. For every acceptance criterion it names the test that would fail if the
criterion broke — none is `must_fix`, one that would still pass with the behavior removed is
`major` — then flags untested edge and failure cases (`major` when behavior-bearing, `minor`
when cosmetic). A removed test or a visibly weakened assertion without a reason in the spec is
`must_fix`. Its verdict is `{verdict, score, findings, coverage_assessment, fix_brief}`;
findings are `finding` events with `persona: test_reviewer` and `ac`, and `coverage_assessment`
is kept in the run record and in `last_review.verdicts`. At defaults it adds $1.00 to every
review pass; to get the old cost set `reviewers: [conformance_reviewer]` in the profile.

### Shipped reviewers

- `conformance_reviewer`: judges the change against the spec's acceptance criteria.
- `adversarial_reviewer`: attacks the code itself, by reading only. It assumes the
  change is wrong, asks per hunk what input, ordering, timing or environment breaks it, and
  checks shell strings built from input, `shell=True`, unvalidated paths, secrets in logs,
  unlocked read-modify-write, swallowed exceptions, non-atomic writes and unguarded
  destructive git or file operations. It gets the spec (for intent), the diff, the sorted list
  of changed files (first 300, then `… N more`), the gate summary and earlier verdicts. Each
  finding carries a closed `category` — `bug`, `logic`, `security`, `injection`,
  `path_traversal`, `subprocess`, `secrets`, `concurrency`, `error_handling`, `data_loss`,
  `resource_leak` or `other` — plus a concrete `trigger` (a finding without one is at most
  `minor`, by prompt rule). `must_fix` is an exploitable flaw, data loss or a certain crash on
  the main path; `major` a plausible defect on a realistic path. Its verdict is
  `{verdict, score, findings, fix_brief}` with `score` = confidence the change is safe to
  merge; a missing or unknown `category` makes the verdict malformed (one retry, then
  `review_escalated`). Its `finding` events carry `category` with the trigger folded into
  `detail`, and the implementer's brief shows `- MUST FIX [category]: title (files) — detail`.
  Budget: Opus/high $1.50 in `balanced`, $2.50 in `thorough`; `frugal` has settings (Sonnet,
  $0.60) for opting in through `reviewers`.

### Several reviewers

A profile's `reviewers` key lists the reviewer personas of REVIEWING (`balanced` and `thorough`
list `conformance_reviewer`, `test_reviewer` and `adversarial_reviewer`, `frugal` only the
conformance reviewer; a user delta replaces the list wholesale; an absent or empty key
means the conformance reviewer). Each name must be a read-only reviewer persona with settings in
the profile. REVIEWING runs all of them **in parallel** — each a fresh run with its own budget,
run directory (`runs/NNN-<persona>/`) and ledger events, none of which sees the runs of the
current review pass — and waits for every verdict before deciding. The cost cap is checked
before any spawn against the **sum** of the pending reviewers' budgets (`cost_cap` park, no
partial fan-out).

A reviewer missing a valid verdict (malformed, timed out, crashed) is retried once, alone —
valid siblings are kept and never re-run — and nothing is routed until every verdict is in; a
reviewer still missing after its retry parks the campaign as `review_escalated`, naming it.
Entering REVIEWING always starts a fresh review (verdicts are cleared).

### Triage: score and routing

Once every verdict is in, a pure function (`triage_reviews`, no LLM) decides. Findings get ids
`<persona>#<index>`; identical findings (same files and normalized title) from several
reviewers are de-duplicated and counted once. Then, in order:

1. any `must_fix` ⇒ `fix`;
2. a reviewer's `fix` verdict blocks when it is backed by a `major` finding of its own, or when
   it has no findings at all (a synthetic `major`, `<persona>#fix`); a `fix` over only
   `minor` / `nit` findings does not block by itself;
3. every `ac_assessment` entry with `met: false` is a hard stop (a synthetic `major`
   `<persona>#ac<i>` unless the reviewer's own `major` / `must_fix` finding covers that AC);
4. otherwise `score = max(0, 100 − Σ weight)` over the findings (default weights `must_fix` 100,
   `major` 15, `minor` 4, `nit` 1) must reach the profile's `pass_score`.

A `pass` verdict carrying a real `major` is respected: it costs 15 points and is `advisory`, and
the queue writes a `pass over major: <id> <title>` note. Every triage writes a
`review score <n>/<pass_score> <verdict>` note.

`pass` ⇒ CLOSING; `fix` ⇒ IMPLEMENTING with one merged brief (`source: review`; `personas`;
each blocking reviewer's `fix_brief` prefixed `[persona]`; when only the score failed, the line
`Review score <n> is below the pass score <m>; …`; one bullet per blocking finding, and the
`must_fix` entries carry `id`, `severity` and `personas`). With one reviewer the brief is the
reviewer's own, as before.

Profile keys (the `review:` block, validated by `resolve_profile`; any other key is rejected):

```yaml
agentic:
  profiles:
    balanced:
      review:
        pass_score: 80          # int 0..100; thorough 90, frugal 70
        weights: {must_fix: 100, major: 15, minor: 4, nit: 1}   # a partial delta merges
        triager: true           # bool; true in balanced / thorough, false in frugal
        followups: true         # file non-blocking findings as ideas at close
        followups_nits: false   # also file `nit` findings
```

`last_review` in the campaign state is
`{loop, entry_run, run, runs, verdicts, verdict, score, findings, must_fix, waived, advisory}`:
`verdicts` holds one entry per reviewer (`verdict`, `score`, `fix_brief`, the full `findings`,
`ac_assessment` for the conformance reviewer, `coverage_assessment` for the test reviewer, `run`,
`loop`), `runs` the run id per reviewer,
`run` the last reviewer's run. Written once every verdict is in: `verdict` (the triage outcome,
`pass|fix`), `score` (the weighted triage score; each reviewer's own score stays in
`verdicts[*].score`), `findings` / `must_fix` (counts of the surviving findings), `waived`
(the findings the review triager waived, each with its `reason`; empty otherwise) and `advisory` (the non-blocking findings of the current
review: `{id, personas, severity, title, detail, files, ac, category}`).
`counters.review_retries_by_persona` appears only after the first retry. `nw campaign show`
prints a `review:` line (score, verdict, advisory count and how many are `major`) and
`nw queue list --json` rows carry `review_score`.

### Review triager

One case in the score is a judgment call: a `fix` caused **only** by the score (no `must_fix`, no
surviving `fix` verdict, no synthetic `major`) because several `minor` / `nit` findings add up
below `pass_score`. When waiving *every* waivable finding could lift the score to `pass_score`
(the pure `needs_triager`), the campaign stays in REVIEWING and runs the small read-only
`review_triager` persona (`--restricted`; Sonnet/medium, $0.50 in `balanced` and `thorough`;
Haiku, $0.25 in `frugal`, where `review.triager` is off by default). It gets the spec and a
`triage_input` JSON (score, pass score, the reviewers' verdicts and the waivable findings by id)
and answers `{waive: [{id, reason}], note}`: it may waive findings that are subjective, out of
scope or not defects, and nothing else. Code validates the answer — only surviving `minor` /
`nit` ids with a non-empty reason count; others are ignored with a `triager ignored <id>: <why>`
note — records each accepted waiver as a `waived <id>: <reason>` note and in
`last_review.waived`, and re-runs `triage_reviews` with them; the deterministic result decides
(`pass` ⇒ CLOSING, still `fix` ⇒ IMPLEMENTING). It never touches `must_fix`, `major` or synthetic
findings and never flips a verdict by itself.

`last_review.triage` tracks it: absent (not evaluated), `pending` (the triager step runs next;
transition reason `review_triage`), `done` (after the run, valid or not — a malformed, failed or
timed-out triager only adds a note and the deterministic outcome stands; it is never retried and
never causes `review_escalated`) or `skipped` (the cost cap could not fit its budget; a
`triager skipped: cost cap` note). It runs at most once per review; `triage`, `triager_run` and
`waived` clear on every entry into REVIEWING. The score note is written once, after the final
`triage_reviews` run. Set `review.triager: false` to opt out.

### Follow-up ideas

What a change merges with is not forgotten. At the start of the close step a deterministic filer
(`nightwright.agentic.followups`) lists the `major`/`minor` findings (`nit` too with
`review.followups_nits`) that were advisory or waived in **one grouped idea per campaign**
(`kind: improvement`, the campaign's project, the spec's `parent` epic when it has one);
`review.followups: false` files nothing. It never blocks a merge: a failure is a `note` event and
the findings are reported `unfiled`.

- **The grouped idea.** Its heading carries the marker `nwfug:<campaign id>` and the count
  (`nwfug:<cid> [SPEC-NNNN] review follow-ups (<n> findings)`); its Summary is a checklist with one
  line per finding (`- [ ] nwfu:<key12> <severity> persona/slot: title - detail (files: …)`),
  ordered by severity, `advisory` before `waived`, then title. Ticked (`- [X]`) lines still count.
- **Key.** `key = sha1(spec id | normalized title | sorted files)`; the first 12 hex characters
  are the `nwfu:<key12>` token of the checklist line. The key ignores persona and severity, so a
  finding whose severity or reporters change keeps its key; a reworded title or other cited files
  is a new finding (accepted: a spurious follow-up is cheaper than a lost one).
- **Where it came from.** nw writes `:ORIGIN: review-leftover <token>` on a grouped idea (SPEC-0857)
  and finds and classifies it by that property; the title markers are for people to read. Post-merge
  check ideas and failed-check bugs carry `postmerge-check <campaign> ACn` and
  `check-failed <campaign> ACn` the same way. Ideas filed earlier get the property once, when the
  queue runner starts (by hand: `nw ideas backfill-origin`).
- **Listed once.** A finding already listed in another **open** grouped idea (including a
  `legacy-` group) gets no new line; its `followup` event points at that group. The key includes
  the spec id, so only the same spec's findings match. A closed group does not suppress filing.
- **Cap.** `review.followups_max` (integer >= 0, default 10, `0` = no cap) bounds the lines per
  campaign. The findings past the cap are reported as `capped` (no `followup` event, so a re-run
  with a raised cap can still list them) and an overflow line
  `- +K more findings not listed (nw campaign show <cid>)` ends the Summary.
- **Carry-over.** On every `fix` outcome `_merge_carry` merges the review's advisory and waived
  findings into `state.review_carry` (de-duplicated by key) and drops every key that is blocking
  in that review, so advisory findings of earlier loops are still filed at the close step.
- **Idempotent and crash-safe.** A key with a `followup` ledger event is skipped (and still
  reported). Otherwise the open group is looked up by its `:ORIGIN:` in the ideas file and
  **adopted**: the filer writes add_idea, Summary, title, then the events, and a
  re-run appends only the missing lines and recounts the title, so a crash anywhere leaves no
  second idea and no second line.
- **Ledger and reports.** Each listed finding is a `followup` event
  (`persona, severity, title, key, idea_id, origin`), whose `idea_id` is the group. `state.close.followups`
  holds `{filed, unfiled, waived, capped, idea_id}`; `nw campaign show` prints
  `follow-ups IDEA-NNN (<n> listed, <k> capped)`, the follow-up lines (`IDEA-NNN severity
  title`), the `[capped]`, unfiled and waived findings. The close row of `nw.queue.tick.v1`
  carries a `followups` key (`filed`, `unfiled` and `capped` counts, `idea_id`, the distinct
  `ids`, plus the `items`, `unfiled_items` and `waived` lists).
- **Migration.** `nw ideas group-followups [--yes] [--json]` folds the open single `nwfu:` ideas
  that the old filer used to file into one `nwfug:legacy-<SPEC-NNNN>` idea per spec and closes each
  single as `DROPPED` with `FOLDED_INTO` the group. Without `--yes` it only prints the plan
  (`nw.ideas.group_followups.v1`, `written: false`); a re-run is a no-op.
