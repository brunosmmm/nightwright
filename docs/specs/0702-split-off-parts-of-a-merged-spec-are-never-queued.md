---
id: SPEC-0702
title: "Split-off parts of a merged spec are filed and queued"
short_title: "Queue split-off parts on merge"
status: accepted
source_idea: IDEA-1699
owner: user
created: 2026-12-26
updated: 2026-12-26
kind: feature
tags: [process, specs, queue]
depends_on: [SPEC-0665, SPEC-0423]
---

## Context

[SPEC-0665](./0665-split-scope-silently-disappears-when-the-queue-s.md) gave left-over scope a
machine-read form, `## Split remainders`, and made open lines visible to the linter, the epic and
the Roadmap. Nothing acts on them. SPEC-0681 merged on 2026-12-26 with the whole visible roadmap
page in three unfiled lines. The backlog was empty and only a manual check found it.

The queue already queues the parts of a split campaign when it merges (`_queue_split_children`,
`agentic/queue.py`), and can hold a campaign on prerequisites (`after`, SPEC-0423).

SPEC-0665 listed "queueing remainder ideas automatically" as a non-goal. IDEA-1699 is the human's
decision to do it for campaigns the queue merges. SPEC-0665's grammar, accounting and gates stand.
This spec also delivers its tracked remainder "File declared remainders as tracked ideas", except
for the `nw spec file-remainders` command.

## Goals / Non-goals

**Goals**
- Every unfiled remainder of a merged spec becomes an idea, is named on its line, and is queued
  behind what it needs.
- A part that needs nothing from the parent starts while the parent is still being built.
- The person is told what was queued and what could not be.

**Non-goals**
- Making writers declare remainders, or checking that they did (the other tracked part of
  SPEC-0665). This spec only tells the writer about the `needs` note.
- A `nw spec file-remainders` command, and backfilling specs merged earlier.
- Specs committed outside a queue campaign, and outbound specs (`PROJ-NNNN`).
- Queueing lines that already name an idea or a spec, or are `dropped:` or `deferred:`.

## Decision

1. A remainder says what it needs with a `(needs: …)` note in its SCOPE. Without one it needs
   this spec.
2. When implementation starts, the parts that need nothing from the parent are filed as ideas and
   queued.
3. The close step files the rest and writes each idea id on its line, in the commit that merges.
4. When the campaign is `MERGED`, the rest are queued, each after what it needs, with the parent's
   priority.
5. The person gets one notification per step that queued something or failed.

## Design

### 1. The notes in SCOPE

`specmeta.remainder_notes(entry)` returns `{project, needs, problem}`:

- `(project: Name)` is the existing note. Without it the part belongs to the campaign's project.
- `(needs: REF; REF)`: a REF is `this` (this spec), `IDEA-NNN`, `SPEC-NNNN`, or the title of
  another unfiled or idea line of the same section, matched ignoring case and spacing. `none`
  means no prerequisite and stands alone. Parentheses inside the note are balanced.
- No note means `this`.

A part is **independent** when neither it nor any sibling it needs, directly or through others,
needs `this`. A note that names nothing known, mixes `none` with a REF, or is part of a sibling
cycle is a problem. That part is filed but not queued, and is reported. Its dependents are filed
and not queued either.

`agentic/personas/spec_writer.md` gains a short rule describing the note. The linter does not
change.

### 2. Which campaigns

A new module `agentic/remainders.py` acts on campaigns with an internal governing spec that have
unfiled lines. Campaigns of `kind: split` are skipped, since each part they queue carries its own
lines. Spec-less and fix campaigns have no spec of their own and do nothing.

### 3. Filing

`file(cfg, state, entries)` creates one idea per unfiled line, in state `IDEA`:

- heading = TITLE; Summary = SCOPE plus `Split from SPEC-NNNN (campaign <id>).`;
- project from the note, else the campaign's;
- epic = the spec's `parent` (the spec itself when it is an epic), only when the project is the
  campaign's;
- `:REMAINDER: SPEC-NNNN <normalized title>`;
- `:AFTER:` = the ids of its sibling and external needs, so that a hand requeue keeps the order
  (one exception in Design 4).

Siblings are filed before the parts that need them. Before adding, `file` looks for an idea, open
or closed, with the same `:REMAINDER:` title under this spec or a spec it `supersedes`, and reuses
it. Lookup and writes run under `org_write_lock`, so retries add nothing. A line of kind `idea`
whose idea carries the matching `:REMAINDER:` is a part this campaign's own stamp produced; it is
still handled by sections 4 and 6.

The record lives in its own file, `<campaign dir>/remainders.json`
(`{parts: {normalized title: {idea_id, campaign, stamped, skipped, error}}, early_done,
merge_pending, read_error}`). It is written atomically, and each read-modify-write holds a
per-campaign remainders lock, since the close's worktree phase runs off the main thread. It is
never stored in `state.json`, because a step in flight writes back its own copy of the state.

### 4. Queueing

A part is queued with `plan_add_idea` / `apply_add_idea`, `by="queue"`:

- the parent's `priority` and `priority_set` (SPEC-0669; `plan_add_idea` gains `priority_from` as
  `plan_add_batch` has), `lean_request` and `cohort`;
- `after`: the parent **campaign id** when the line needs `this`, the sibling's idea id for each
  sibling need, and each external id as written, except as below.

Sibling and external needs work across projects:

- `after_met` and `resolve_after` look up an idea's campaign in all projects. That campaign's
  spec, or without a campaign the idea's `:SPEC:`, is resolved in its own project.
- A `SPEC-NNNN` need names a spec of the parent's project. For a part in another project it is
  queued as that spec's newest campaign id that is not `ABANDONED`. With no such campaign, a
  `done` spec needs no wait and any other status is a failure. `:AFTER:` omits this need, since a
  hand requeue would resolve it in the wrong project.

An idea that already has a `:SPEC:`, is closed, or has had any campaign, `ABANDONED` included, is
not queued again. It is recorded as `skipped`, with the existing campaign if any, and is never
retried.

### 5. Before the merge

A tick step `settle_remainders` (next to `settle_followups`) takes each campaign in
`IMPLEMENTING` whose record has no `early_done`, under its item lock. It reads the accepted spec
text (the spec-at-open copy that `spec_guard` uses, else the worktree spec), files and queues the
independent parts, and sets `early_done` in `remainders.json`. No spec file is edited here. A
campaign that leaves `IMPLEMENTING` before a tick sees it is covered by the close.

If the parent is later abandoned, the independent parts stay queued, since they need nothing from
it. No other part is queued.

### 6. Close and merge

`prepare_close` (`agentic/close.py`) gains a step after the post-merge step and before `spec_dod`.
It files every unfiled line of the worktree spec and rewrites `- TITLE — SCOPE` to
`- IDEA-NNN — TITLE — SCOPE`, keeping the notes. The close commit carries the edit. The step never
blocks the close: a filing or write error leaves the line unfiled and records it.

A close that is redone sees its own stamps. The step writes each `stamped` id to
`remainders.json` on disk **before** it edits the spec file, so an interrupted, discarded or
crashed close still passes `spec_guard`. `spec_guard` passes the recorded `stamped` ids to
`spec_drift`, which treats exactly `IDEA-NNN — ` plus the recorded title as equal to the unfiled
line. Any other remainder edit is still drift.

`_queue_remainders(cfg, state, events)` runs where `_queue_split_children` runs, on both paths to
`MERGED` (queue merge and PR sweep). It first sets `merge_pending`. It and the `MERGED` retry
read the spec at `close.merged_sha` (`git show <sha>:<rel>`), fetching the base first if that
commit is absent locally. Only parts with a line there that is unfiled, or is an idea line
carrying this spec's `:REMAINDER:`, are filed or queued, and needs and project are read from that
text. A line a human dropped or deferred in the PR is therefore not queued, and its recorded part
is marked `skipped`. It files any line still unfiled, queues every part not yet queued, siblings
first, and clears `merge_pending`. If the blob cannot be read, one `major` finding is recorded
(`read_error`), `merge_pending` stays set and the tick retries. A `HANDED_OFF` campaign queues no
dependent part until its PR merges.

### Retries

`settle_remainders` also retries the parts that have no campaign and are neither `skipped` nor
held by a note problem: the independent parts while the parent is live, and every part once it is
`MERGED`. It also retries a `MERGED` campaign that still has `merge_pending`. One campaign's
error does not stop the others. A retry records an event and notifies only when it queues
something or a part's error differs from the recorded one.

### 7. Telling the person

Each step that queued something or failed (a retry only under the rule above) appends a
`remainders_queued` ledger event
(`{when: start|merge|retry, queued: [{idea_id, campaign, after}], failed: [{title, idea_id,
error}]}`) and sends one notification through `escalations.notify`, which gains an `urgency` argument
(default `critical`, here `normal`) and follows `agentic.escalations.notify`. The text names the
spec, the queued ideas with what each waits for, and the failures. A part that could not be filed
or queued is also one `major` `bookkeeping` finding, once per part. When a merged part's line was
not stamped, the text asks the person to write the id on the line. `nw campaign show` lists the
parts from `remainders.json`.

## Alternatives considered

- **File and queue everything when the spec is accepted** — simpler, but an abandoned parent
  leaves ideas and blocked campaigns for work that may never apply.
- **Commit the ids to the base branch after the merge** — impossible in PR mode and a second write
  to the base branch.
- **Read needs from the prose of SCOPE** — "needs the page" and "before or after the page" cannot
  be told apart reliably by code.
- **Default to "needs nothing"** — a forgotten note would start work against code that does not
  exist yet. Waiting is the safe error.
- **Leave the priority to the person** — an empty backlog over unbuilt scope is the reported bug.

## Acceptance criteria

- [ ] `remainder_notes` returns project and needs for `this`, `none`, ids, sibling titles (one
      containing parentheses) and no note, and a problem for an unknown name, `none` mixed with a
      REF and a sibling cycle.
- [ ] Replaying SPEC-0681's three lines as unfiled (page: no note; lane layout: `needs: none`;
      ideas group: `needs: <page title>`) yields three idea campaigns: lane layout is queued when
      implementation starts, before the merge, with no `after`; after the merge the page is ready
      and the ideas group is waiting on the page.
- [ ] Each idea has the heading, Summary, project, epic, `:REMAINDER:` and `:AFTER:` of Design 3;
      a `(project: Name)` line lands in that project without the epic.
- [ ] Each campaign carries the parent's priority, priority provenance, lean request and cohort,
      and the `after` of Design 4.
- [ ] The merged spec names each filed idea on its line, and `tools/spec_lint.py` accepts it.
- [ ] A redone close passes `spec_guard` with its own stamps, including a close whose result was
      discarded after the spec was edited; a different id, an edited scope or a `dropped:` rewrite
      is still reported as drift.
- [ ] The record in `remainders.json` survives a step result dispatched before the start step and
      applied after it.
- [ ] A part in project B that needs a sibling in project A becomes ready when the sibling is
      `MERGED`. A part in another project that needs a parent-project `SPEC-NNNN` waits on that
      spec's campaign, needs no wait when the spec is `done`, and is a failure otherwise.
- [ ] Running start, close, merge and tick steps twice adds no second idea or campaign, and a part
      whose campaign was abandoned is not queued again.
- [ ] A `HANDED_OFF` campaign queues dependent parts only once its PR is swept as merged; an
      abandoned parent queues none of them.
- [ ] The merge step reads the spec at `close.merged_sha`: a line the PR changed to `dropped:` is
      not queued. An unreadable blob yields one `major` finding and the tick retries.
- [ ] A filing or queueing failure does not block the merge, yields one `major` finding and is
      named in the notification. The tick retries an independent part while the parent is live and
      any part once it is `MERGED`; a `skipped` part is never retried.
- [ ] Ten ticks over a part that always fails send no further notification and record no further
      event; a changed error or a later success does.
- [ ] Each step that queued or failed records one `remainders_queued` event and sends one
      `normal` notification (a retry only when it queues or the error changes); `notify: none` sends none. `nw campaign show` lists the parts.
- [ ] Split, spec-less and outbound campaigns, and specs with `None.` or only tracked, `dropped:`
      or `deferred:` lines, file and queue nothing.
- [ ] `spec_writer.md` describes the `needs` note.

## Test plan

- **Automated tests:** `tests/test_agentic_remainders.py` (new,
  `pytestmark = pytest.mark.fast`), with a temporary repo, ideas file and queue store and a fake
  notifier:
  - the note table of Design 1;
  - the SPEC-0681 replay: a fixture spec with `parent` and the three lines, driven through the
    start step, close and merge, asserting the three campaigns, their `after`, readiness from
    `backlog_readiness`, the stamped lines and lint;
  - idea fields and inherited campaign fields, reuse through `supersedes`;
  - cross-project sibling and `SPEC-NNNN` needs, through to readiness;
  - idempotence, abandoned part, abandoned parent;
  - the PR sweep path, including a PR that changed one line to `dropped:` and an unreadable blob;
  - apply a step result dispatched before the start step; the remainders record survives;
  - redone close (also with the close result discarded after the edit) and the three drift cases;
  - filing and queueing failures, `skipped` parts, ten ticks over a part that always fails, event,
    notification and `campaign show`;
  - the skipped campaign kinds and line kinds, and the writer prompt text.
- `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** none before merge; the replay test is the end-to-end proof.
- **Regression guard:** the existing tests of `spec_drift`, close, split-children queueing,
  escalation notification and `tests/test_spec_remainders.py` pass unchanged.

## Rollout / migration

One change, no data migration. Campaigns already in `IMPLEMENTING` when the runner restarts on
this code have their independent parts queued at the next tick, and their lines are filed at
close. Campaigns already merged are not revisited.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected tests pass at the queue's gates.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` regenerated.

## Open questions

None.
