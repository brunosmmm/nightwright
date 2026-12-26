---
id: SPEC-0540
title: Conductor waives advisory-only review parks
status: done
owner: user
created: 2026-11-10
updated: 2026-12-22
kind: feature
source_idea: IDEA-1160
tags: [agentic, conductor, review]
depends_on: [SPEC-0203, SPEC-0214, SPEC-0422, SPEC-0468]
parent: none
---

## Context

A conformance review that is still `fix` after `loop_max` implement loops parks
`loop_exhausted`. The detail from `decide_reviews` is
`"<used>/<loop_max> implement loops used; the conformance review still asks for fixes: …"`.
A campaign that enters `SPEC_REVIEW` again with the text its one review already answered
`revise` or `split` parks `spec_review_exhausted` with detail
`the revision did not change the spec` ([SPEC-0214](./0214-spec-review-loop-inside-the-campaign-with-in-loop.md),
[SPEC-0230](./0230-single-round-spec-review-headless-admission-of-an.md)).

`skills/nw-conduct/SKILL.md` tells the conductor to mail `steward:<P>` or to escalate
`parked.loop_exhausted`, and to escalate `parked.spec_review_exhausted` when it recurs.
That spec-review park is rare. A writer run that leaves the spec untouched does not reach
it: `validate_spec_change` reports `no change made to <path>` and the campaign parks
`spec_write_failed`, which this spec does not cover. It takes a resume with
`--to SPEC_REVIEW`, or a revision that restores the reviewed text.

That routing runs even when every surviving finding is `minor` or `nit` (a score-only
miss under [SPEC-0203](./0203-review-triage-score-and-routing.md)). Those findings are
advisory. Asking a steward or the human to waive them stalls the queue on a judgment the
conductor is supposed to make.

Two cases stay with the human. A blocking `major` or `must_fix` (including a synthetic
major for an unmet acceptance criterion) is unresolved. A `cost_cap` park is already the
human's: [SPEC-0422](./0422-cost-cap-policy-auto-raise-when-converging-escalate.md) files
a `kind: cost` escalation and the conductor does not raise the cap itself.

The queue keeps parking. [SPEC-0468](./0468-stop-queue-thrash.md) still auto-resumes one
`loop_exhausted` when the must-fix set shrinks, and still demotes an adversarial `major`
to advisory when conformance passed with no must-fix and no unmet acceptance criterion.
This spec starts at the park that remains.

## Goals / Non-goals

**Goals**

- The conductor waives a conformance `loop_exhausted` park and an unchanged-revision
  `spec_review_exhausted` park (the spec reached `SPEC_REVIEW` again with the reviewed
  text) whose review has no blocking `major` or `must_fix`, writes
  that waiver into the spec as a `### As shipped` subsection, and closes the park.
- Closing a conformance park resumes the campaign to `CLOSING`. Closing an unchanged
  spec-review park accepts the spec and moves the campaign to `IMPLEMENTING`.
- Those waivers do not mail a steward and do not open an escalation.
- Unresolved `major` or `must_fix` findings on those parks, and a spec-review verdict of
  `split`, go to the human with `nw queue escalate --from conductor` and no steward hop.
  A `cost_cap` park already has the queue's human escalation (`kind: cost`); the conductor
  keeps it, does not call `nw queue escalate` for it, and does not mail a steward.
- The waiver is one command, `nw queue waive-advisory`, so the skill is not the only
  place the rule lives.

**Non-goals**

- Changing when the queue parks. `decide_reviews` still returns `loop_exhausted`. An
  unchanged spec revision still parks `spec_review_exhausted` and does not start a second
  spec review.
- A writer that changes nothing (`spec_write_failed`): the conductor's existing row handles it.
- Gate `loop_exhausted` (`still failing gates`), `triage_escalated`, `implementer_blocked`,
  reviewer-failed or dirty-worktree `spec_review_exhausted`, and `review_escalated`.
- A new park reason, a new escalation topic, or a change to `human_overrides`
  ([SPEC-0235](./0235-escalation-answers-decide-waive-attest-conductor-applies.md)).
- Marking the spec `done`, attesting acceptance criteria, or raising a cost cap.
- Auto-applying the waiver inside the queue tick. The conductor runs the command when the
  park event arrives.

## Decision

The conductor waives an advisory-only review park by running `nw queue waive-advisory`.
The command writes a `### As shipped` waiver into the campaign spec, commits it on the
campaign branch, and closes the park: `CLOSING` for a conformance `loop_exhausted`,
`IMPLEMENTING` after accepting the spec for an unchanged `spec_review_exhausted`. It does
not mail a steward and does not create an escalation.

A park with a blocking `major` or `must_fix`, and a spec review whose verdict is `split`,
is refused by that command. The conductor then runs
`nw queue escalate --from conductor` with `--topic scope`, and after that command returns records
`nw queue decision` with `--by conductor`. It does not mail the steward. A `cost_cap`
park is refused by the same command. That park already has the queue's human escalation
(`kind: cost`); the conductor keeps that escalation, does not call `nw queue escalate`
for it, does not mail a steward, and does not open a second escalation. Every other
refusal leaves the existing skill row in force.

## Design

### What counts as advisory-only

`queue.classify_advisory_park(state, profile, spec_review=None)` is pure. It returns
`{"kind": "waive", "target", "waived", "left_advisory"}` or
`{"kind": "refuse", "message", "findings"}`. `waived` and `left_advisory` and `findings`
are lists of `{"id", "severity", "title"}` in review order. `findings` is empty unless
`message` is `unresolved major or must_fix findings`.

Eligible parks:

- `park.reason == "loop_exhausted"` and `park.detail` begins with
  `<used>/<max> implement loops used; the conformance review still asks for fixes: `. Recompute `triage_reviews` from
  `last_review.verdicts`, the stored waived ids, and `human_overrides_of(state)`, with
  `profile`. This is a waive when the outcome is `fix` and no `blocking` finding has
  severity `major` or `must_fix`. `target` is `CLOSING`. `waived` is the `minor` and `nit`
  findings in `blocking` and `advisory`. A demoted adversarial `major` (severity `major`,
  only reporter `adversarial_reviewer`, sitting in `advisory`) is `left_advisory` and does
  not refuse the waive.
- `park.reason == "spec_review_exhausted"` and `park.detail` is
  `the revision did not change the spec`, and `spec_review` is the stored review dict.
  This is a waive when `verdict` is `revise` and no finding has severity `major` or
  `must_fix`. A finding whose severity is missing or not one of `must_fix`, `major`,
  `minor`, `nit` counts as `minor`, the same rule as `triage_reviews`. Ids are
  `spec_reviewer#<index>` in findings-list order. `target` is `IMPLEMENTING`.
  `left_advisory` is empty.

Refusals, with these exact `message` strings:

- `unresolved major or must_fix findings` when the park is one of the two eligible shapes
  and a blocking conformance finding, or any spec-review finding, is `major` or `must_fix`.
  Synthetic unmet-AC majors count. `findings` lists each of them.
- `spec review verdict is split` when the unchanged-revision review's verdict is `split`.
- `not an advisory-only review park` for every other state, including a gate
  `loop_exhausted`, a `cost_cap` park, a `spec_review_exhausted` whose detail is not the
  unchanged-revision sentence, a missing spec review, and a conformance park with no
  stored verdicts.

### Command

`nw queue waive-advisory CAMPAIGN` is registered on the queue CLI next to `resume`.

- `--by` defaults to `conductor`.
- Without `--yes` the command prints the classification and writes nothing. Exit 0 when
  `kind` is `waive`. Exit 1 when `kind` is `refuse`, printing `message`.
- With `--yes` it re-reads the campaign under the campaign lock. On `--yes`, under the
  campaign lock, before classifying: if the campaign is not `PARKED` and its ledger
  already contains a note whose text is
  `conductor waived advisory-only review (0 major, 0 must_fix)`, print `already applied`
  and exit 0. Do not classify, edit the spec, or commit. If the campaign is not `PARKED`
  and that note is absent, exit 1 with `not an advisory-only review park`. Only a
  `PARKED` campaign is classified and applied. The spec review passed into the classifier
  is `spec_review.load_review` for `state["spec"]["id"]` and `state["spec_review"]["sha"]`
  when the park detail is the unchanged-revision sentence, else `None`. A load miss
  classifies as `not an advisory-only review park`.

On a waive apply (a `PARKED` campaign whose classification `kind` is `waive`):

1. If the worktree has any path dirty or untracked other than the spec about to be
   edited, raise `worktree is dirty` and do not write. A clean tree, or a tree whose only
   change is the waiver sentence already saved in the spec file, continues.
2. Append a new `### As shipped` subsection to the spec in the worktree. Place it
   immediately before `## Clock Log` when that heading exists, otherwise at the end of
   the file. Do not edit an existing `### As shipped` or `### Test record` subsection.
   Skip the edit when the file already contains the line
   `Waived by the conductor: advisory-only review (0 major, 0 must_fix findings).`
   The subsection is:

```markdown
### As shipped

- Waived by the conductor: advisory-only review (0 major, 0 must_fix findings).
- <id> <severity> <title>
```

   One bullet per `waived` entry, then one bullet per `left_advisory` entry of the form
   `left advisory (follow-up): <id> <severity> <title>`. When `--by` is not `conductor`,
   the first bullet starts `Waived by <by>:` with the same remainder.

3. Conformance (`target` `CLOSING`): commit only the spec path with message
   `nw(<id>): waive advisory-only review findings`, appending the project's
   `agents.commit_trailer` the same way `_commit_accept` does. Skip the commit when the
   worktree is clean because the sentence was already there. Do not replace
   `spec_at_open.md`. Append each waived finding onto `last_review.waived` with `reason`
   `advisory-only: waived by the conductor`, preserving the triage fields `id`, `personas`,
   `severity`, `title`, `detail`, `files`, `ac`, `category`. Leave demoted majors in
   `last_review.advisory`. Set `last_review.verdict` to `pass` and leave `last_review.score`
   at the pre-waiver number. Append a ledger `review_outcome` with outcome `pass`, score
   the pre-waiver `last_review.score`, `pass_score` from the profile, major the count of
   majors left advisory, must_fix `0`, and loop the campaign's current loop count, the same fields
   `_route_reviews` writes. Do not raise the cap in this command. Clear the park and
   resume to `CLOSING` through `apply_resume` (`by` from the flag, decision kind
   `resume`, rule `parked.loop_exhausted`, why
   `conductor waived advisory-only review (0 major, 0 must_fix)`). A full slot lands the
   campaign in `WAITING` with `waiting.resume_to` `CLOSING`. Append a ledger `note`, author
   `queue`, text `conductor waived advisory-only review (0 major, 0 must_fix)`.
4. Spec review (`target` `IMPLEMENTING`): do not call `_accept_spec` while the campaign is
   `PARKED`. That function sees a non-`SPEC_REVIEW` state and returns without accepting.
   If the worktree is clean, the waiver line is already in the committed spec, and status
   is already `accepted`, skip `_commit_accept` and continue with the `spec_at_open`
   snapshot, `spec_accepted`, and the transition. Otherwise, after the subsection edit,
   call `_commit_accept` so one commit sets `status: accepted` and includes the waiver
   text. A failure after `_commit_accept` returns keeps that commit: the spec file stays
   at the new HEAD and the campaign stays `PARKED` until a later `--yes` takes this skip
   and finishes the snapshot and the transition. Round is `state["spec_review"]["round"]`
   or `1`. Then, still under the lock, replace `spec_at_open.md` from the committed spec
   bytes (the same snapshot helper `_accept_spec` uses), append `spec_accepted` with
   `spec_id` and that round, clear `pending_brief` and `park`, and transition `PARKED` to
   `IMPLEMENTING` with reason `spec_accepted`. Append the same ledger note and a decision
   record kind `resume`, rule `parked.spec_review_exhausted`, why the same sentence. No
   `spec_reviewer` run is submitted. A full slot waits with `waiting.resume_to`
   `IMPLEMENTING`.

A failed commit or a failed `_commit_accept` rolls the spec file back to `HEAD` and leaves
the campaign `PARKED`. A failure after `_commit_accept` returns is not that rollback: the
commit stays. The command does not call the mailbox and does not write an escalation
record.

### Conductor skill

In `skills/nw-conduct/SKILL.md`:

- At the start of the action cell of the row whose rule ids are `parked.loop_exhausted`,
  `parked.triage_escalated`, `parked.implementer_blocked`: for `loop_exhausted`, run
  `nw queue waive-advisory <id>` and then
  `nw queue waive-advisory <id> --by conductor --yes`. When the command applies, stop:
  do not `nw mailbox send` and do not `nw queue escalate`. When it exits 1 with
  `unresolved major or must_fix findings`, escalate with
  `nw queue escalate <id> --question "Unresolved major findings remain after review" --option "waive the unresolved majors" --option "rework the spec" --recommend 2 --topic scope --fact "<id> <severity> <title>" --from conductor --yes`.
  After the escalate command returns, record
  `nw queue decision <id> "Unresolved major findings remain after review" --kind escalate --rule parked.loop_exhausted --by conductor`.
  Do not mail the steward. When it exits 1 with `not an advisory-only review park`,
  continue with the rest of the row (the existing `run_failed` lookup, the steward mail,
  and the DoD-only steward mail). The row still contains `--type run_failed`.
- At the start of the `parked.spec_review_exhausted` action cell: run the same two
  commands. When the command applies, the campaign goes to `IMPLEMENTING` and the
  conductor does not `nw mailbox send` and does not `nw queue escalate`. When it exits 1
  with `unresolved major or must_fix findings` or `spec review verdict is split`, escalate
  with
  `nw queue escalate <id> --question "Unresolved major findings remain after review" --option "waive the unresolved majors" --option "rework the spec" --recommend 2 --topic scope --fact "<id> <severity> <title>" --from conductor --yes`.
  After the escalate command returns, record
  `nw queue decision <id> "Unresolved major findings remain after review" --kind escalate --rule parked.spec_review_exhausted --by conductor`.
  Do not mail the steward. When it exits 1 with `not an advisory-only review park` or
  `worktree is dirty`, continue with the rest of that row.
- On the `parked.cost_cap` action cell, add: a `cost_cap` park already has the queue's
  human escalation (`kind: cost`). Do not run `nw queue waive-advisory`, do not mail a
  steward, and do not open a second escalation. The conductor keeps that queue escalation
  and does not call `nw queue escalate` for a `cost_cap` park.
- In the **Human-decision route** convention, add: An advisory-only review park is waived
  with `nw queue waive-advisory`. Unresolved major or must_fix findings on a
  `loop_exhausted` or unchanged `spec_review_exhausted` park go to the human with
  `nw queue escalate --from conductor` and no steward mail. A `cost_cap` park already has
  the queue's human escalation (`kind: cost`); do not run `nw queue waive-advisory`, do
  not mail a steward, and do not open a second escalation. The conductor keeps that queue
  escalation and does not call `nw queue escalate` for a `cost_cap` park.

No new decision-table rule id. `parked.loop_exhausted` and `parked.spec_review_exhausted`
stay the rules the command records.

### As shipped

Where the code goes further than the Design above, or differs from it:

- **Idempotency is per waiver.** The subsection is skipped only when one unfenced
  `### As shipped` section already holds a waiver sentence and every finding bullet of this waiver,
  whoever wrote it: a retry with another `--by` keeps the first author's waiver. The sentence alone
  does not count, so a conformance waive after a spec-review waive appends and commits its own
  subsection. The same check drives the accept-commit retry and the dirty-tree comparison.
- **Dirty tree:** the dry run reports `worktree is dirty` as `--yes` does. A spec-review waive
  tolerates untracked files, as the queue's own accept does. A conformance waive refuses them: the
  close commits every untracked file, so one would merge unreviewed. Dirty also covers a staged version that differs from the file, skip-worktree or
  otherwise hidden edits, both sides of a rename, a symlinked or non-regular spec, and a failing
  `git status`. All report `worktree is dirty`.
- **Spec write** is atomic (temporary file, then `os.replace`), keeps the file mode and every
  existing byte, uses the line ending most of the file uses for the new lines, and fails as `spec write failed: <error>`. Finding titles are flattened to one line.
- **Concurrency:** one `--yes` at a time per campaign (`store.waive_lock`), so a duplicate run
  waits and then prints `already applied`. A process killed after the verdict is stored and before
  the resume leaves the campaign `PARKED` with `last_review.verdict` `pass`; a later `--yes`
  classifies that state (stored waived reason) as a waive and finishes it.
- A conformance waive also refreshes `last_review.advisory`, `findings` and `must_fix`.
- **Triage as the queue does it.** The classifier applies the stored collation (SPEC-0555), so a
  finding scoped out does not refuse a waive. A finding demoted by the delta rule (SPEC-0554) never
  scored: it is `left_advisory`, not `waived`. A security major (SPEC-0597) always refuses.
- **Raised campaigns.** When the one deep review before close (SPEC-0553) is still due, `target`
  is `REVIEWING`, not `CLOSING`: `deep_close` becomes `pending`, the waived and advisory findings
  go to `review_carry`, and every reviewer runs again. A later advisory park closes. If the review is pending but the profile
  no longer has the adversarial reviewer, `target` is `CLOSING`, as for the queue's own close.
- `--json` emits one `nw.queue.waive_advisory.v1` document on stdout, including for a refusal and
  for `already applied`. A dry run on a waived campaign also prints `already applied`.
- `--by` completes from the mailbox addresses (SPEC-0582).
- **Skill rows:** both rows fall through on `not an advisory-only review park` or
  `worktree is dirty` only while the campaign is still `PARKED`, retry `--yes` once on any other
  failure, and stop when the campaign has moved on.
- **Only the park that was classified.** Just before the decision is recorded, and again under the
  item lock just before the campaign leaves `PARKED`, the park must be the classified one (reason,
  detail, `since`, and the ledger seq of its `park` event) with no open escalation. Otherwise the
  command fails with `the park changed while the command ran` and the campaign stays as it is. The
  waiver commit stays on the branch. A decision already recorded cannot be removed (the log is
  append-only): a ledger note says it was not applied. A retry on an eligible park finds the
  waiver and adds no second one. The rollback restores `last_review` only when it is still the one
  this run stored.
- **An open escalation** refuses the waive up front.
- **Reviewed commit:** a conformance waive needs `HEAD` to be the commit the review saw, or this
  waiver's own commit on it. With the review packet (`lean.packet`, SPEC-0554) that is
  `review_heads[<loop>]`. Without it, it is `last_gate.head`: a green gate goes straight to the
  review and the queue commits nothing in between. The deep review (SPEC-0553) is the exception: it
  runs on the waiver commit with no gate before it, so the waive stores that commit as
  `last_gate.waived_head`, which the next gate replaces. A gate record without a head falls back to
  `repo.head`; with neither, the waive is refused. A commit made by hand before a resume straight
  to `REVIEWING` is refused too: without the packet nothing shows that the review saw it.
- **A park request made during the review** (`nw queue park`, by anyone) stays on the park as
  `park.park_request` when the step parks for its own reason, and refuses the waive. A resume clears
  it with the park. The skill rows leave such a campaign parked.
- **A human's note** still in `pending_brief.human_notes`, or a `revise` review without findings,
  refuses a spec-review waive.
- **Failure after the commit:** the `--json` document has `written` (this run committed or recorded
  a decision), `waiver_commit` and `state`; the text error names the commit.
- **Demoted findings:** any demoted major is `left_advisory`; a demoted `must_fix` refuses.
- **Reviewed spec:** a spec-review waive needs `HEAD` to hold the spec whose sha256 is
  `spec_review.sha` (raw worktree bytes; a CRLF form of an LF blob matches), or this waiver's own
  accept commit of it. Otherwise it refuses with `not an advisory-only review park: the spec at
  HEAD differs from the reviewed spec`.
- A bad `--by` (including `human`) or an unknown campaign id is refused, dry run and `--yes`
  alike, before any lock creates a directory.
- Git failures are reported as errors carrying git's output; with `--json` every `ValueError` or
  git failure is one `refuse` document with a non-zero exit.
- A `## Clock Log` line or waiver inside a code fence is ignored. A fence closes on its own character
  at its own length or longer; one that never closes is not treated as a fence. An untouched CRLF checkout of an LF spec
  is not dirty. A spec-review waive drops a pending decision request as a resume does.
- The skill rows pass `--fact` in single quotes, not the double quotes of the Design text.
- A `split` verdict escalates with its own question,
  `The spec review recommends splitting this spec`, and the options `split the spec` and
  `keep one spec and rework it`: it has no unresolved majors to ask about.

## Alternatives considered

- **Auto-waive inside `_route_reviews` and never park.** The conductor would not see the
  park, and the waiver would not be a conductor decision. The idea assigns the waiver to
  the conductor.
- **Resume to `REVIEWING` with conductor-shaped `human_overrides`.** That spends another
  review round and writes no `### As shipped` record before close.
- **Keep mailing the steward to waive nits.** That is the bug IDEA-1160 names.

## Acceptance criteria

- [x] `classify_advisory_park` on a conformance `loop_exhausted` whose recomputed triage is
      `fix` with only `minor` and `nit` blocking findings returns `kind` `waive`, `target`
      `CLOSING`, and those findings in `waived`.
- [x] The same classifier returns `kind` `refuse` and message
      `unresolved major or must_fix findings` when a blocking finding is `major` or
      `must_fix`, including a synthetic unmet-AC major, and `findings` lists each one.
- [x] A demoted adversarial `major` plus only `minor`/`nit` blocking findings is `kind`
      `waive`, and that major is in `left_advisory` and not in `waived`.
- [x] A gate `loop_exhausted` (detail contains `still failing gates`), a `cost_cap` park,
      and a `spec_review_exhausted` whose detail is not
      `the revision did not change the spec` each return message
      `not an advisory-only review park`.
- [x] An unchanged-revision `spec_review_exhausted` whose review verdict is `revise` and
      whose findings are only `minor` or `nit` returns `kind` `waive`, `target`
      `IMPLEMENTING`, and ids `spec_reviewer#0` upward. A `major` or `must_fix` finding
      on that review returns `unresolved major or must_fix findings`. Verdict `split`
      returns `spec review verdict is split`.
- [x] `nw queue waive-advisory <id>` with no `--yes` prints the plan and leaves the spec
      file, `HEAD`, and campaign state unchanged. Exit 0 when the plan is a waive, exit 1
      when it is a refuse.
- [x] `nw queue waive-advisory <id> --by conductor --yes` on an advisory conformance park
      commits the spec with a new `### As shipped` subsection whose first bullet is
      `Waived by the conductor: advisory-only review (0 major, 0 must_fix findings).`
      and one bullet per waived finding. The campaign leaves `PARKED` for `CLOSING`, or
      for `WAITING` with `waiting.resume_to` `CLOSING`. `last_review.verdict` is `pass`
      and `last_review.score` stays at the pre-waiver number. The ledger gains a
      `review_outcome` with outcome `pass`, score that pre-waiver `last_review.score`,
      `pass_score` from the profile, major the count of majors left advisory (as
      `_route_reviews` counts them), must_fix `0`, and loop the campaign's
      current loop count. The command does not raise the cap. Each waived finding is on
      `last_review.waived` with reason `advisory-only: waived by the conductor`, the
      ledger has the note `conductor waived advisory-only review (0 major, 0 must_fix)`,
      and the decision record is kind `resume` rule `parked.loop_exhausted`. No
      escalation record is written.
- [x] The same command on an advisory unchanged spec-review park commits `status: accepted`
      together with that `### As shipped` subsection, appends `spec_accepted`, replaces
      `spec_at_open.md`, and leaves `PARKED` for `IMPLEMENTING` or for `WAITING` with
      `waiting.resume_to` `IMPLEMENTING`. It does not submit a `spec_reviewer` run.
- [x] `--yes` on a dirty worktree (any path other than the spec being edited) exits 1 with
      `worktree is dirty`, does not change the spec bytes, and leaves the campaign
      `PARKED`.
- [x] A second `--yes` after a successful waive runs the already-applied check before
      classification. The campaign is not `PARKED` and its ledger already contains a note
      whose text is `conductor waived advisory-only review (0 major, 0 must_fix)`, so the
      command prints `already applied` and exits 0. It does not classify, edit the spec,
      or commit, and it does not add a second copy of the waiver sentence.
- [x] `--yes` when the campaign is not `PARKED` and that note is absent exits 1 with
      `not an advisory-only review park` before classification. It does not classify,
      edit the spec, or commit.
- [x] A failed commit leaves the campaign `PARKED` and the spec file matching `HEAD`.
- [x] A `--yes` retried after `_commit_accept` has committed and the transition has not,
      while the campaign is still `PARKED`, skips `_commit_accept` because the worktree
      is clean, the waiver line is already in the committed spec, and status is already
      `accepted`. It continues with the `spec_at_open` snapshot, `spec_accepted`, and the
      transition, and reaches `IMPLEMENTING` or `WAITING` with `waiting.resume_to`
      `IMPLEMENTING`, with a single waiver subsection.
- [x] A failure after `_commit_accept` returns keeps that commit: the spec file stays at
      the new `HEAD` and the campaign stays `PARKED` until a later `--yes` takes the skip
      and finishes the snapshot and the transition.
- [x] The `parked.loop_exhausted` skill row contains `nw queue waive-advisory`, tells the
      conductor not to `nw mailbox send` and not to `nw queue escalate` when the command
      applies, and on `unresolved major or must_fix findings` runs
      `nw queue escalate --from conductor` with `--topic scope` and no steward mail. After that command
      returns it records
      `nw queue decision <id> "Unresolved major findings remain after review" --kind escalate --rule parked.loop_exhausted --by conductor`.
      The row still contains `--type run_failed`.
- [x] The `parked.spec_review_exhausted` skill row contains `nw queue waive-advisory` and
      `IMPLEMENTING`, and on `spec review verdict is split` or unresolved majors runs
      `nw queue escalate` with `--from conductor` and `--topic scope` and no steward mail.
      After that command returns it records `nw queue decision` with the same question text,
      `--kind escalate --rule parked.spec_review_exhausted --by conductor`. The question is
      `Unresolved major findings remain after review`, or for a split
      `The spec review recommends splitting this spec`.
- [x] The `parked.cost_cap` skill row says not to run `nw queue waive-advisory`. The
      Human-decision route says an advisory-only review park is waived with
      `nw queue waive-advisory`, unresolved major or must_fix findings on a
      `loop_exhausted` or unchanged `spec_review_exhausted` park go to the human with
      `nw queue escalate --from conductor` and no steward mail, and a `cost_cap` park
      already has the queue's human escalation (`kind: cost`). The route says the
      conductor keeps that queue escalation, does not open another, and does not call
      `nw queue escalate` for a `cost_cap` park.
- [x] A waive is refused when the park holds a park request, when a human's note is waiting for the
      spec writer, when a `revise` has no findings, and when `HEAD` is not the reviewed commit
      (with or without the review packet) or no reviewed commit is recorded.
- [x] The queue still parks a spent conformance loop as `loop_exhausted`, and an unchanged
      spec revision still parks `spec_review_exhausted` with detail
      `the revision did not change the spec` and starts no second review.

## Test plan

- **Automated tests:** new module `tests/test_advisory_waiver.py` with exactly one
  module-level speed-tier marker, `pytestmark = pytest.mark.fast`. It does not import
  `tui_harness`, `tui_budget`, `remote_loopback`, `remote_support`, or
  `remote_workers_golden`, and it does not call `run_test`. The module builds a temporary
  git repo and a parked campaign and asserts each acceptance criterion of
  `classify_advisory_park` and of `nw queue waive-advisory` (dry run, conformance apply
  including the `review_outcome` with outcome `pass`, its major count, must_fix `0` and an
  unchanged `last_review.score`, spec-review apply, dirty worktree, second `--yes`
  already-applied before classify, not `PARKED` without the waiver note, retry after the
  accept commit landed and the transition did not, failed commit, failure after
  `_commit_accept` returns, no escalation, no `spec_reviewer` submit, cap not raised).
  `tests/test_skills.py` already has its one marker; extend it with assertions for the
  three skill rows and the Human-decision route named above, including `--from conductor`
  on each `nw queue escalate` line, `--by conductor` on each `nw queue decision` line,
  and that the `cost_cap` route does not call `nw queue escalate`, and do not add a
  second marker. `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none. The command and the skill text are covered by those
  tests.
- **Regression guard:** `tests/test_agentic_reviewers.py::test_apply_reviews_loop_exhausted_still_notes_the_score`
  still parks `loop_exhausted`.
  `tests/test_agentic_spec_review_loop.py::test_an_unchanged_revision_parks_and_runs_no_second_review`
  still parks with detail `the revision did not change the spec`.
  `tests/test_skills.py::test_conduct_skill_park_rows_look_up_run_failed` and
  `tests/test_skills.py::test_conduct_skill_rule_ids` still pass. Run
  `python3 tools/affected_tests.py --run uv run pytest -q tests/test_advisory_waiver.py tests/test_skills.py tests/test_agentic_reviewers.py tests/test_agentic_spec_review_loop.py`.

### Test record (2026-12-22)

- `uv run pytest -q -n 3 tests/test_advisory_waiver.py tests/test_skills.py`: 144 passed.
- Affected store, queue, close, reviewer and spec-review modules picked by
  `tools/affected_tests.py`: 1152 passed.
- The two regression guard tests named in the Test plan: 2 passed.
- `python3 tools/test_tiers.py --check`: exit 0.
- After the SPEC-0269 bare-join guard fix in `tests/test_advisory_waiver.py`: the gate's affected
  selection (without `-x`) 4239 passed, 6 skipped; `tests/test_test_waits.py`,
  `tests/test_advisory_waiver.py` and `tests/test_skills.py` 149 passed; tier check exit 0.
- The lines above are for the campaign branch, before it was rebased. On the rebased branch with the
  safety-check fixes (2026-12-22), run by file: waiver, skills and completion 242 passed; queue 192;
  reviewers, spec-review loop, collator, tiers and security 262; decisions, escalations and guards
  159; store, waits, tiers, dashboard, lean queue and lint 115; gitops, park decision and autopark
  101. `spec_lint` and the tier check exit 0.
- After the second independent review (commit `2fb7eda4`), run by file: waiver, skills and
  completion 276 passed; queue 192; reviewers, spec-review loop, collator, tiers and security 266;
  decisions, escalations and guards 159; store, waits, tiers, dashboard, lean queue and lint 115;
  gitops, park decision and autopark 101. Ten mutations of the reviewed-commit, fence, deep-review
  and resume checks each failed a test.
- Close gate on `2fb7eda4` (`nw gate run --tier close`, GATEJOB-5023): spec-lint, docs-tests and
  pytest green.
- One run of `test_e2e_interrupted_pass_keeps_state_and_respawns_only_the_missing` failed and 20
  repeats passed. The race is in the test, not this spec: a delay after the first reviewer finishes
  fails it on the code before these fixes too.
- Full suite left to campaign gating.

## Rollout / migration

Ship the command and the skill text together. Campaigns already parked stay parked until
the conductor's next wake runs `nw queue waive-advisory`. No ledger rewrite and no change
to stored reviews. A conductor session that has not re-read `nw-conduct` still has the old
routing until `code_changed` re-invokes the skill.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass. No manual steps.
- [x] No regressions: the affected tests pass at the close gate on the rebased branch.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated (`python3 tools/spec_lint.py --write-ledger`).

## Open questions

- None.
