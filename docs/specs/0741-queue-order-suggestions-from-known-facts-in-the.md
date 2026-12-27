---
id: SPEC-0741
title: "Queue order suggestions from known facts, in the CLI"
short_title: "Queue order suggestions"
status: proposed
owner: user
created: 2026-12-27
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling]
depends_on: [SPEC-0669, SPEC-0665, SPEC-0666, SPEC-0671, SPEC-0702]
source_idea: IDEA-1790
parent: SPEC-0651
---

## Context

The scheduling epic [SPEC-0651](./0651-nw-scheduling.md) wants bad ordering found and a better order
suggested. [SPEC-0669](./0669-detect-bad-queue-ordering-in-active-projects-and.md) records who set
each wait and priority, and left the suggestions themselves to this spec. Today nothing tells the
human that a queued campaign needs a file another branch adds, that a prerequisite of urgent work has
a low priority, or that a long chain sits behind a short unrelated item.

What exists: `after` and `depends_on` readiness (`queue.backlog_readiness`), the slot order
(`queue.slot_order`), the list schedule `forecast.simulate` and its duration samples, the lock rule
`provenance.edit_locked`, and the split remainder parser `specmeta.parse_remainders`.

## Goals / Non-goals

**Goals**
- Suggest added waits and raised priorities from facts nw already has, with no model call.
- Let a person list, apply, dismiss and count the suggestions from the CLI.
- Never create a dependency cycle, and never bring back a dismissed suggestion on unchanged facts.

**Non-goals**
- A model estimate of files and needs, the cross-campaign hub-file analysis of that estimate, and
  removing unneeded waits, including the 2026-12-25 replay (IDEA-1791).
- The dashboard (IDEA-1792).
- Mode `auto` and undo (IDEA-1793).
- Changing what counts as a met wait, or holding a campaign for an unbuilt split part (IDEA-1801).

## Decision

A pure module `agentic/ordering.py` turns a set of facts into suggestions and notices. The tick
recomputes them when queue facts change, and `nw queue order` shows and applies them. Nothing is
changed unless someone runs `apply`, and only `QUEUED` campaigns are edited. An unfiled remainder
that a dependent needs only warns; it never blocks.

## Design

### 1. Setting

`agentic.ordering.mode` is `suggest` (default) or `off`. `agentic.project_ordering.<Project>.mode`
overrides it per project, as `project_auto_decisions` does. Only the user config is read, never
`.nw/project.yaml`. Any other value reads as `off`, and `nw queue order list` names the problem.
The mode that applies is that of the edited campaign's project. With `off`, no suggestion or notice
is made for it.

### 2. Facts (`agentic/ordering_facts.py`)

One entry per campaign that is not `MERGED` or `ABANDONED`, plus the merged prerequisites of those:

- state, project, priority and its provenance, `after`, `after_removed`, readiness;
- prerequisite edges: every `after` entry, and every id in the spec's `depends_on`, resolved to
  campaigns as `forecast.blockers` does;
- `diff`: `gitops.changed_files(root, base, head=branch, renames=False)`, empty with no branch,
  and `added`, the diff files that do not exist on the base;
- `named`: repo-relative paths written in the spec text that exist on the base or are in another
  campaign's `added`;
- `text`: the spec body, else the idea's title and summary;
- `remainders`: the open lines of its `## Split remainders`. For an unmerged campaign they are read
  from the spec in its worktree; for a merged one from the base spec and its `remainders.json`;
- `for_human`: true when the state has `ordered`, or `priority_set.for_human`, or any `after` entry
  with `for_human`;
- `seconds`: the mean of the low and high durations the forecast uses, or unknown.

The **footprint** is `diff` plus `named`, without `docs/specs/`, `docs/LEDGER.md`, the paths in the
project's `regenerate` list, and hub files. A **hub file** is one in the footprint of more than three
live campaigns of the project. Git results are cached by branch head and base head.

`forecast.build` has its job construction extracted into a function that both use.

### 3. Rules (`agentic/ordering.py`)

The module does no I/O. Each result has `id`, `rule`, `target`, `other`, `edit`, `reason`,
`locked` and `estimate`. A **notice** has `edit: null`. A **chain** headed by B is B and every
campaign that waits for it, directly or indirectly.

**`add_wait`** ("B waits after A"; B is `QUEUED`, A is in the same project with no prerequisite path
between them in either direction):

- *needs a file*: B's `named` has a path in A's `added`. This is a needed wait.
- *shared file*: the footprints of A and B intersect, and A is past `QUEUED` or, if `QUEUED` too, is
  ahead of B in slot order. When A is `PARKED` this is a notice only.

A needed wait on a `PARKED` A is a suggestion marked `never_automatic: true`, which IDEA-1793 must
honour.

**`incomplete_prereq`** (`QUEUED` D waits on P, met or not, and P has an open remainder R that is not
built):

- D's `text` names R's idea id or its whole title (ignoring case and spacing) and R has an idea:
  suggest D waits after that idea. When the idea has no campaign, the reason says that the wait
  blocks until the idea is queued.
- D names R and R is unfiled: a notice that a needed part is not filed. It warns only.
- D names none of P's open remainders: one notice per (D, P) listing their titles.

**`priority`** (the target is `QUEUED`; a lower number is more urgent):

- **(a)** D has priority 1 or 2 that `provenance.priority_locked` reports as a person's, and P is a
  direct or indirect prerequisite of D with a larger number: give P the priority of D.
- **(b)** and **(c)** apply only when the ready items (ready `QUEUED` without `park_requested`, plus
  `WAITING`) outnumber the free slots. B is ready, U is ahead of B in `slot_order`, their chains
  share nothing, and the suggestion is B at priority `U - 1`. None is made when U has priority 1.
  When several U qualify, the first in slot order is used.
- **(b)** the chain of B totals at least 45 minutes, the chain of U at most half of B's total, and
  the list schedule ends B's chain at least 10 minutes earlier with the change. An unknown duration
  in either chain means no suggestion. It is not made when the change would move B ahead of any
  chain with a `for_human` campaign.
- **(c)** the chain of B has a `for_human` campaign and the chain of U has none.

When one target gets several priority suggestions, only the most urgent one is kept.

**Limits on every result**
- No suggestion whose added wait would make a cycle in the graph of `after` and `depends_on` edges.
- No added wait that `provenance.edit_locked(..., "add_wait")` refuses: a person removed it.
- A priority suggestion for a value a person set is kept, with `locked: true`, because applying it
  is an explicit act.

**Estimate.** `forecast.simulate` runs on the jobs as they are and with the edit, at both sides, and
`estimate` is `{target_minutes, all_minutes}` saved (mean of the sides; negative means later; all is
the last campaign's end). It is null when a needed end is unknown.

**Id.** The first 12 hex digits of a SHA-256 over rule, project, target, other and the deciding
facts: the sorted shared or needed files, the remainder title and reference, or the new priority.
Durations are not in it.

### 4. Record, tick and events

`<data_dir>/ordering.json`, written under a lock, keeps per id: rule, project, target, status
(`open`, `applied`, `dismissed`, `expired`), `first_seen`, and `at`, `by`, `why` of the last change.
An open result that is no longer computed becomes `expired`, and `open` again if it returns. A
dismissed id stays dismissed; changed facts give a new id.

The tick recomputes before it grants slots, and after it has handled merges and queued split parts,
when a key over the facts' inputs (states, priorities, waits, spec hashes, branch and base heads,
config) differs from the last one. Each new open suggestion or notice appends an `order_suggested`
event (`rule`, `target`, `suggestion`) to the target's ledger. It does not wake the conductor.
Suggesting holds nothing back: the campaign can still be admitted. An error in ordering is logged and
never stops the tick.

### 5. CLI (`agentic/cli_ordering.py`, under `nw queue`)

- `nw queue order [list] [--project P] [--json]`: computes now and writes nothing. Shows id, rule,
  campaigns, reason, estimate, "set by a person" for `locked`, and notices apart. Dismissed ids are
  hidden; `--all` shows them.
- `nw queue order apply ID... [--by ACTOR] [--why TEXT] [--for-human] [--yes]`: a dry run without
  `--yes`. Each id is recomputed just before it is applied; it fails when the id is no longer
  current, is a notice or dismissed, or the target is not `QUEUED` (checked again under the item
  lock). It writes through `queue.apply_after` or `queue.apply_prioritize`, so provenance is
  recorded; `why` defaults to the reason. `--by` defaults to `human`.
- `nw queue order dismiss ID... [--by ACTOR] [--why TEXT]`: works for suggestions and notices.
- `nw queue order stats [--project P] [--json]`: counts by rule and status from the record.

`order` is added to the `queue` command list in `cli.py`.

## Alternatives considered

- **A model pass first** — costs money on every change; the known facts already find real cases.
- **Suggest only, computed on each `list`** — no event when something new is found and no statistics.
- **Block a campaign on a needed unfiled remainder** — a text match is too weak to hold work, and
  holding belongs to IDEA-1801.

## Acceptance criteria

- [ ] The default mode is `suggest`; the project override works; `.nw/project.yaml` and invalid
      values turn nothing on; `off` produces no result and no event.
- [ ] `ordering.py` does no file, git, config or clock access.
- [ ] A queued spec naming a file that another branch adds yields a needed `add_wait`; a shared file
      yields one unless the other campaign is `PARKED`, which yields a notice.
- [ ] A needed wait on a parked campaign carries `never_automatic`.
- [ ] A diff of only spec, ledger, generated and hub files yields no file result.
- [ ] `incomplete_prereq` reads an unmerged prerequisite's remainders from its worktree spec; a named
      idea remainder is suggested (saying it blocks until queued when it has no campaign); a named
      unfiled one only warns and readiness is unchanged.
- [ ] Priority rule (a) fires for a person's priority 1 or 2 and not for 3 or an agent's unlocked
      value.
- [ ] Rules (b) and (c) fire only when ready items outnumber free slots; (b) fires at 45 minutes, at
      a half-length U and at 10 minutes saved, and not just past each threshold; (b) never passes a
      `for_human` chain.
- [ ] No result makes a cycle or re-adds a wait a person removed.
- [ ] Each suggestion shows the list schedule estimate, or none when a needed duration is unknown.
- [ ] A dismissed result stays hidden on unchanged facts and returns with a new id when they change.
- [ ] `apply` edits only `QUEUED` campaigns, records provenance, is a dry run without `--yes`, and
      refuses stale, dismissed and notice ids.
- [ ] `list` writes nothing; `stats` counts open, applied, dismissed and expired by rule.
- [ ] The tick recomputes after a merge and before granting slots, records each new result once, and
      an exception in ordering does not stop admission.
- [ ] With no `apply`, admission order and every campaign's `after` and priority are unchanged.

## Test plan

- **Automated tests:**
  - `tests/test_order_suggestions.py` (new, `pytestmark = pytest.mark.fast`): the rules on
    hand-built facts. Cases: priority 2 and 3 for (a); ready equal to free and free plus one; chain
    of 45 and 44 minutes; U at half and one minute over; 10 and 9 minutes saved; hub at three and
    four campaigns; parked A for both wait kinds; cycle through `depends_on`; removed wait; unknown
    duration; id stability and change; a scan that `ordering.py` imports no I/O.
  - `tests/test_order_suggestions_integration.py` (new, `pytestmark = pytest.mark.integration`): a
    temporary data dir and git repo. Facts from real branches and a worktree spec; the setting
    layers; `list`, `apply`, `dismiss`, `stats`; apply on a campaign that left `QUEUED`; the tick
    after a merge, the event written once, and a raising ordering step.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** run `uv run nw queue order list` and `--json` against the live queue
  (read only) and check each result's reason against the named files and campaigns.
- **Regression guard:** the existing forecast, `after`, prioritize and queue CLI tests pass
  unchanged, apart from command or event lists that must now name `order` and `order_suggested`.

## Rollout / migration

No migration; a missing `ordering.json` is empty. The default `suggest` only reports. The runner
picks the change up at its usual code restart. `agentic.ordering.mode: off` disables it.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual step performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` regenerated.

## Open questions

None.
