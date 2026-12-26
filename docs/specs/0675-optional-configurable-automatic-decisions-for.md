---
id: SPEC-0675
title: "Tracked post-merge acceptance criteria: optional close with the check pending and a follow-up"
short_title: "Tracked post-merge checks"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
kind: feature
source_idea: IDEA-1670
tags: [agentic, queue, close]
parent: none
---

## Context

A campaign whose only open item can be checked only after merge cannot close by itself.
SPEC-0655 (IDEA-1630) sat parked `spec_status` for more than 17 hours with 12 of 13 criteria
met: the last one needed a real merge during a real cadence job. The close step runs
`spec_dod` (`src/nightwright/agentic/close.py:120`), which needs `status: done` and every
Acceptance criteria box ticked, and `tools/spec_lint.py` rule 5 rejects a `done` spec with an
unticked box.

IDEA-1670 asks for an optional, configurable system with two parts: marked post-merge checks
that close as tracked follow-ups, and a judge that decides `spec_status` parks. This spec is
the first part. The judge is listed under *Split remainders*.

## Goals / Non-goals

**Goals**
- With nothing configured, behavior is what it is today.
- Optionally, a criterion marked as a post-merge check no longer blocks close. It becomes a
  tracked follow-up and is shown as pending, never as passed.
- Each such acceptance is recorded where the human can see it, with how to undo it.

**Non-goals**
- A park judge in `suggest` mode (second part, see *Split remainders*).
- Applying judge choices: `auto` mode, apply and undo (third part).
- Criteria without the marker: they block close as today.
- Running or attesting a post-merge check automatically.
- Outbound (`PROJ-NNNN`) specs.
- Changing how dependents, epics or the roadmap treat a `done` spec with pending checks.

## Decision

Add a default-off setting, `accept_postmerge`. With it on, the close step accepts unticked
Acceptance criteria that carry the `(post-merge)` marker: it records each one on the campaign,
writes it into the spec as `pending`, sets the spec `done`, and captures one follow-up idea at
merge. The queue never ticks a box. A person or agent records the result later with
`nw spec postmerge`.

## Design

### Setting

In `DEFAULT_CONFIG["agentic"]` (`src/nightwright/config.py`):

```yaml
agentic:
  auto_decisions: {accept_postmerge: false}
  project_auto_decisions: {}      # {Meta-Tools: {accept_postmerge: true}}, key by key
```

A new module `agentic/auto_decisions.py` has `effective(cfg, project)`, which returns the
merged settings and a list of problems; anything but a literal boolean is `false`. Only the
user config is read, because campaign agents can edit a repo's `.nw/project.yaml`. The
setting is read live, so the SPEC-0226 reload applies a change without a runner restart.

### Marker and section

In Acceptance criteria:
`- [ ] (post-merge) <criterion>. Check: <how to check it>` (`Check:` may be on an indented
continuation line). `spec_lint` rejects a bullet that starts `(post-merge)` and has no
non-empty `Check:` text. The marker is governing text, so adding it after acceptance trips the
spec-change guard.

`AC<n>` is the 1-based position of a task bullet in Acceptance criteria. A **deferral record**
in `state.deferrals` is `{key, text_sha256, how_to_check, at, idea_id: null}`; the hash covers
the whole bullet with its tick normalized.

The queue renders each record into a section placed before `## Definition of done` (else at
the end). Newlines in free text are collapsed:

```markdown
## Post-merge checks

- AC13 — pending — <campaign id> — <how to check>
```

A recorded result has the form
`- AC13 — passed <YYYY-MM-DD> — <campaign id> — <how to check> — evidence: <text>`
(or `failed`).

### Spec-change guard

`_normalize_spec` (`close.py:182`) drops only lines that exactly match one of the two forms
above, and the section heading when nothing else is in the section. All other text there stays
governing.

### Close step

Before `spec_dod`, in this order:

1. **Validate the section.** Every `- AC<n>` line must be either present unchanged in the spec
   on the base branch, or equal to the `pending` rendering of one of this campaign's records.
   Every section line on the base branch must still be present. A failure is a `spec-dod`
   failure that names the line.
2. **Recompute the records** from the live setting and spec. Records exist only if all of
   these hold: `accept_postmerge` is on; status is `in-progress` or `done`; at least one
   criterion is unticked and every unticked one has the marker; at least one is ticked; every
   Definition of done box is ticked except the one starting "Acceptance criteria"; and no
   other DoD check fails. Otherwise this campaign's records and lines are removed. A removal
   after the queue set `done` leaves `spec_dod` to fail on the unticked box.
3. **Write.** State first, then the spec: the section, and `status: done` through
   `set_spec_status`. When the worktree has `tools/spec_lint.py`, the ledger is regenerated in
   the same commit. Running the step again with no change makes no commit.

`spec_dod` then accepts an unticked criterion only if a record with the same `text_sha256`
exists, or an unchanged base-branch line lists it as `pending` or `failed`.

### Readers

`spec_lint` and `verify_spec_file` (`verify.py:89`) share one section parser.

- An unticked box passes only if it has the marker and a `pending` or `failed` line. While the
  section has such a line, the Definition of done box starting "Acceptance criteria" may stay
  unticked.
- `spec_lint` rejects a `- AC<n>` line that matches neither form or names no marked criterion,
  a `pending` or `failed` line whose box is ticked, and a `passed` line whose box is not.
- `nw spec verify` adds a `postmerge` check, status `warn`, naming pending and failed keys,
  and counts them apart from checked criteria.
- The ledger row reads `done (pending post-merge: AC13)` or `done (failed post-merge: AC13)`.

### Recording a result

`nw spec postmerge SPEC-NNNN AC<n> (--passed|--failed) --evidence "…"` works on a `pending` or
`failed` line in the current checkout, and regenerates the ledger. `--passed` ticks the box; it
also ticks the Definition of done "Acceptance criteria" box when no unticked criterion and no
`pending` or `failed` line remain. `--failed` ticks nothing. Empty evidence is refused. The
queue never calls this command. `--evidence` joins the completion free-text names
(`completion.py`).

| After | `spec_lint` and `nw spec verify` |
|---|---|
| close | pass; verify warns the keys are pending |
| `--failed` | pass; verify warns the keys are failed |
| `--passed`, others still open | pass; verify warns about the others |
| `--passed` on the last one | pass with no `postmerge` warning |

### Follow-up at merge

When a campaign with records becomes `MERGED` (the close path and the PR sweep, beside
`_reconcile_closed`), the queue captures one idea per record with `add_idea` in the campaign's
project: title `Run post-merge check AC<n> of SPEC-NNNN [postmerge <campaign> AC<n>]`, with the
criterion and `how_to_check` in its log. It does not set `:SPEC:` or claim the spec. It first
searches open and closed ideas for the bracketed marker, so a retry makes no duplicate. A
capture failure leaves the campaign `MERGED`, adds a `major` `bookkeeping` finding, and the
tick retries until `idea_id` is set.

### Visibility and prompts

- When the close step first creates records, it adds one `by: queue` decision (SPEC-0301),
  kind `other`, rule `close.postmerge`, after releasing the item lock. The text names the keys
  and the undo: before merge, set `accept_postmerge: false` and re-run close; after merge, run
  the check and record it with `nw spec postmerge`, or revert the merge.
- `nw campaign show` prints the effective setting, any config problems, each record and its
  follow-up idea id.
- `spec_writer` and `spec_reviewer`: mark only what cannot be observed before merge.
- Implementer and reviewers: when `accept_postmerge` is on (the request says so), leave a
  marked box and the DoD "Acceptance criteria" box unticked, tick everything else that is
  true, and leave the status `in-progress`; neither is a finding.
- `docs/specs/SCHEMA.md`, `docs/specs/TEMPLATE.md` and `AGENTS.md` (Definition of Done)
  describe the marker, the section and the exception.

## Alternatives considered

- **Let the conductor or steward waive** — a waiver drops the check; a follow-up keeps it.
- **Tick the box with a "deferred" note** — it reads as passed.
- **Keep the pending state only in campaign state** — lint, verify and the ledger on the base
  branch could not see it.
- **Implementer sets `done` with the box open** — the loop gate's lint would fail before the
  close step could record it.

## Acceptance criteria

- [x] With no config, a marked unticked criterion fails `spec_dod` and nothing is written; the
      project overlay merges key by key, a non-boolean is `false`, `.nw/project.yaml` is
      ignored, and a change applies without a restart.
- [x] `spec_lint` rejects a `(post-merge)` bullet without `Check:` and each inconsistent
      section line listed under *Readers*.
- [x] With the setting on, a spec meeting the conditions of step 2 closes without a park, with
      records, the section, `status: done` and no criterion box ticked; one unmarked open
      criterion parks as today; turning the setting off before merge removes records and lines.
- [x] The close gate fails on a hand-written `passed` or `pending` line and on a removed
      base-branch line.
- [x] Free text in the section trips the spec-change guard; the queue's lines do not.
- [x] `spec_lint` and `nw spec verify` give the results of the *Recording a result* table after
      close, `--failed`, a `--passed` with others open and the last `--passed`; pending and
      failed never show as passed, in the ledger either.
- [x] `nw spec postmerge` refuses empty evidence, ticks only on `--passed`, and ticks the DoD
      box only when nothing is left open.
- [x] At merge, each record gets exactly one follow-up idea; a capture failure leaves the
      campaign `MERGED` and is retried.
- [x] Each acceptance is in the decision log with its undo, and `nw campaign show` shows the
      setting, the records and the idea ids.
- [x] The writer, reviewer and implementer prompts and the three documents carry the rules.

## Test plan

- **Automated tests:**
  - New `tests/test_postmerge_checks.py` (`pytestmark = pytest.mark.fast`), with a temporary
    repo and data dir: settings merge and live reload, defaults-off parity, marker and section
    lint, the close step (conditions, idempotence, switch-off), forged and removed lines,
    guard normalization, the four states of the result table, ledger text, `nw spec postmerge`,
    follow-up creation, de-duplication and retry, decision record, `campaign show`, and that no
    queue path ticks a box.
  - Extend the existing prompt text tests for the new rules.
  - `python3 tools/test_tiers.py --check` exits 0 (when `tools/test_tiers.py` exists).
  - `python3 tools/spec_lint.py` exits 0.
- **Manual verification:** on a scratch config, data dir and repo with the fake runner, set
  `accept_postmerge: true` while the runner is up and close a campaign with one marked open
  criterion. Confirm the ledger row and follow-up idea, run `nw spec postmerge … --passed`,
  and confirm `spec_lint` exits 0. Record the result here.
- **Regression guard:** `tests/test_agentic_close.py` and
  `tests/test_agentic_config_reload.py` pass unchanged.

### Test record (2026-12-26)

- `uv run pytest -q tests/test_postmerge_checks.py tests/test_agentic_personas.py` — pass.
- `tests/test_agentic_close.py`, `tests/test_agentic_config_reload.py` (unchanged),
  `tests/test_spec_source_request.py`, `tests/test_completion.py` — pass.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` — exit 0.
- Manual scenario, run as a scripted test
  (`test_queue_closes_with_a_pending_check_after_a_live_enable`) on a scratch config, data dir
  and repo with the fake runner: `accept_postmerge` turned on while `Q.run` was up, the campaign
  merged, the ledger row read `done (pending post-merge: AC2)`, one follow-up idea was captured,
  `nw spec postmerge … --passed` succeeded and `spec_lint` exited 0. Not run by hand against a
  runner process.
- The affected tests were left to gating.
- Loop 1, after the first gate: the template comment moved below the Acceptance criteria bullets
  and `spec_dod` is now called with positional arguments (existing tests stub it with `*args`).
  `tests/test_export_schemes.py`, `tests/test_promote.py`,
  `tests/test_queue_exclusive_regate.py`, `tests/test_agentic_close.py` and
  `tests/test_postmerge_checks.py` — 174 passed; `spec_lint` exit 0.
- Loop 2: the test fixture's config now sets a sandboxed `specs_dir`.
  `tests/test_specs_dir.py` and `tests/test_postmerge_checks.py` — 37 passed; `spec_lint` and
  `test_tiers.py --check` exit 0. The rest of the affected set was left to gating.
- Loop 3, after review: `tests/test_postmerge_checks.py`, `tests/test_specs_dir.py`,
  `tests/test_agentic_close.py`, `tests/test_agentic_personas.py` and
  `tests/test_agentic_config_reload.py` — pass; `spec_lint` and `test_tiers.py --check` exit 0.
  The affected tests were left to gating.
- Loop 4, tests only: one case per guard of `mark_postmerge` (ticked, unmarked, no `Check:`,
  text naming an unmarked criterion too). `tests/test_postmerge_checks.py` and
  `tests/test_specs_dir.py` — 58 passed; `spec_lint` and `test_tiers.py --check` exit 0.
- Review loop 1: `tests/test_postmerge_checks.py` also covers several and ranged keys, both AC
  numberings, a close stopped before the spec write, capture by the merging close, the ledger in
  the record commit, `campaign show` with a bad setting, and the rule phrases in each prompt and
  document.

### As shipped (2026-12-26)

- The shared parser is `src/nightwright/postmerge.py` (standard library only). `tools/spec_lint.py`
  loads it by path; a tree without that file has no post-merge support in lint.
- Settings, the close-step logic and follow-up capture are in `agentic/auto_decisions.py`.
- A deferral record also carries `text` (the criterion), for the follow-up idea's log after the
  worktree is gone.
- `spec_dod` also fails an unticked criterion excused by a line with neither a record nor an
  unchanged base-branch line.
- The `accept_postmerge` note is appended to implementer and reviewer prompts only when the
  setting is on; the six persona templates also state the rule.
- `nw campaign show` always prints the setting; `--json` carries it as `auto_decisions`.
- A `.nw/project.yaml` with `auto_decisions` is rejected as an unknown key.
- A reviewer's unmet `ac_assessment` entry that names only unticked, marked criteria with
  `Check:` text makes no finding while the setting is on. The queue flags it `post_merge` when
  it stores the verdict; `met` stays false.
- The close gate's "base branch" lines are those at `merge-base(HEAD, base)`, under the spec's
  old name when the branch renamed it, so a result recorded on base after the fork arrives with
  the rebase instead of failing the gate.
- A decision is recorded for every newly accepted (key, text hash), before the spec is written
  and committed.
- That entry's `ac` may name several keys or a range: every one must be eligible, and an unknown
  key keeps the finding. `packet.parse_acs` also counts `*` bullets and fenced boxes, so a packet
  campaign's keys are read in its numbering; without a packet a key counts only where both
  numberings agree.
- The records a run drops stay in the state until the spec no longer carries their lines, so a
  stopped close leaves no line without a record.
- `nw spec postmerge` also refuses a key that no longer names a marked criterion.

## Rollout / migration

Ship with the setting off; no state migration. The human turns it on per project. A project
with its own spec linter must accept the listed boxes before it turns the setting on.

## Split remainders

- Park judge in suggest mode — `auto_decisions` mode (off or suggest), tier, model and budget;
  a read-only `park_judge` persona (default deep) run once per park cause; mechanical checks on
  the verdict; recorded suggestion and human-only escalations for scope and product choices;
  `park_judged` event; `campaign show`, campaign page and `nw queue auto-decisions`. Depends on
  SPEC-0675.
  Review notes to carry: "open boxes" means unticked acceptance criteria only; `defer` is
  refused when no criterion is open (a status-only park) or the latest reviews or gates have
  an open `must_fix` or `major` finding; code cannot tell whether a criterion is observable
  before merge, so the spec must say that this is the judge's assertion.
- Applying park judgements — `auto` mode, the `apply` list, the defer, implement and rework
  actions, stale check, `apply-judgement`, `undo-judgement`, decision records and the conductor
  row. Depends on the suggest-mode part.
  Review notes to carry: every choice, `defer` included, applies at most once per campaign; an
  undone judgement stops all further auto-apply on that campaign; list the states undo accepts,
  `HANDED_OFF` included; say whether unmarked criteria may be auto-deferred and how the listing
  shows the judge's reason.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
