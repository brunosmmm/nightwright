---
id: SPEC-0669
title: "Detect bad queue ordering in active projects and suggest a better order, or reorder automatically if enabled"
short_title: "Suggest a better queue order"
status: proposed
owner: user
created: 2026-12-25
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling]
depends_on: [SPEC-0664, SPEC-0665, SPEC-0423]
source_idea: IDEA-1631
---

## Context

On 2026-12-25 four run page campaigns were chained one after another with `--after`, although only
some of the waits were needed. Running them as two parallel pairs (IDEA-1627 with IDEA-1628, then
IDEA-1629 with IDEA-1606) halves the number of stages. Nobody noticed until the human complained.
The same day part 3 started although two thirds of part 2, which it needed, had been cut from the
spec.

What exists today:

- `after` prerequisites ([SPEC-0423](./0423-idea-campaign-ordering-with-after-and-epic.md)) and
  priorities, edited by `nw queue after` and `nw queue prioritize` (`plan_after`/`apply_after` and
  `plan_prioritize`/`apply_prioritize` in `agentic/queue.py`). An `after` entry is `{ref, kind}`;
  neither it nor a priority says who set it or why.
- `agentic/waits.py` ([SPEC-0664](./0664-see-where-campaign-time-goes-working-against.md)) gives
  working time per campaign and the reason a campaign waits.
- `specmeta.open_remainders`
  ([SPEC-0665](./0665-split-scope-silently-disappears-when-the-queue-s.md)) says which scope of a
  spec is still not built.
- Nothing judges whether the order is good. The scheduling epic
  [SPEC-0651](./0651-nw-scheduling.md) plans that work, and its rules apply here.

## Goals / Non-goals

**Goals**
- For every project with live or queued campaigns, find: a wait that is not needed, a wait that is
  missing, a prerequisite that merged with only part of its scope, and a priority that does not fit.
- Say what to change, why, and the time saved or the conflict avoided, on the dashboard (home and
  roadmap) and in the CLI, with apply and dismiss.
- A per-project setting with a global default: `off`, `suggest` (default) or `auto`.
- Record who set each `after` entry and priority, and why.

**Non-goals**
- Stopping, parking or re-ordering work that is no longer `QUEUED`.
- Changing a spec's `depends_on`, or editing any spec or remainder line.
- Filing or queueing remainder ideas (IDEA-961 part 3; the human decides what gets built).
- Ordering across projects. Each project is judged alone; the slot count is shared.
- Landing-time forecasts (the forecast part of SPEC-0651).
- Stalls that no order fixes (IDEA-1630).

## Decision

A pure module `agentic/ordering.py` turns facts about a project's queue into suggestions. Waits and
priorities are judged from the files each campaign touches and from a needs verdict. Files come from
the branch diff or the spec; for work with neither, one cheap read-only model pass (`order_scout`),
cached by input, estimates them. The check runs when the queue's facts change, not on a timer.
Suggestions are applied through the existing `after` and priority functions. The default mode is
`suggest`; `auto` applies only changes that no person locked, logs each and can undo it.

## Design

### 1. Settings

Only the **user** config is read, so no repository commit, and no campaign, can turn on `auto`:

```yaml
agentic:
  ordering:
    mode: suggest            # off | suggest | auto
    projects: {Meta-Tools: auto}
```

`nw queue order mode [off|suggest|auto|default] [--project P] [--yes]` shows or sets it (dry run
without `--yes`; `default` removes a project's entry). An unknown value counts as `off` and is
reported by `nw queue order`. `off` means no check, no scout run and no suggestions for the project.

### 2. Who set an order

- Each `after` entry gains `by`, `at`, `why` (optional) and `for_human` (bool). `state.priority_set`
  holds the same four keys for the priority.
- `nw queue add`, `nw queue merge`, `nw queue after` and `nw queue prioritize` take `--why TEXT` and
  `--for-human`. `--by` keeps its current default.
- Entries the queue writes itself (split children, SPEC-0294) have `by: queue`.
- `after_entries` passes the new keys through; `plan_after` matches entries by `ref`, so untouched
  entries keep their provenance.

An entry or priority is **locked** when `by` is `human`, when `for_human` is true, or when it has no
`by` (written before this spec). A priority with no `priority_set` and the default value was never
set and is not locked; a non-default value without it is locked. Locked values are suggested, never
changed automatically. The `nw-conduct` and `nw-steward` skill texts say to pass `--for-human`
when relaying a human's ordering request.

### 3. Facts

`ordering.load_facts(cfg, project)` collects the project's non-terminal campaigns (state, priority,
`after`, spec `depends_on`, idea and spec ids, branch), the slot count, and:

- **Footprint** per campaign, `{files, source}`, first source that yields a file:
  1. `diff`: files changed in its worktree against its base;
  2. `spec`: repo paths that exist and are named in its spec;
  3. `scout`: the estimate of section 4;
  4. else `unknown`.
- **Hub files**, ignored in overlaps: `docs/LEDGER.md`, `docs/specs/**`, and any file changed by at
  least 25% of the project's last 40 merged campaigns (only when there are at least 10).
- **Needs:** `B needs A` is true when `depends_on` says so, else the scout's verdict
  (`yes`, `no` or unknown).
- **Duration estimate:** the median `work_s` (`waits.totals`) of the project's last 20 merged
  campaigns, else 45 minutes. The remaining estimate of a running campaign is that minus its
  `work_s` so far, at least 5 minutes.
- **Open remainders** of each prerequisite spec, from `specmeta.open_remainders`.

### 4. The scout

`agentic/order_scout.py` runs the persona `order_scout` on the `marshal` tier: read-only, one call
per project, no campaign. Input: for each open campaign its idea or spec title, summary and body
(bounded per campaign), the repo's tracked file list, and the open remainder lines of
prerequisites. Output (schema-validated JSON): per campaign `files` (paths that exist, or new paths
under an existing directory), and per ordered pair of campaigns, and per (campaign, remainder),
`needs: yes|no|unsure` with a one-line reason. `unsure`, a missing pair and invalid output all
count as unknown.

It runs only when some open campaign lacks a `diff` or `spec` footprint, or a pair lacks a needs
verdict. Results are cached in `<data_dir>/agentic/ordering_scout.json` under a hash of the inputs.
It runs off the tick thread, at most one per project at a time, and a failure is journaled
(`order_scout_failed`) and not retried for the same hash for one hour. Each run's cost is journaled.

### 5. Suggestions

`ordering.detect(facts) -> list[Suggestion]` is pure and deterministic. A suggestion is
`{id, project, kind, edits, reason, evidence, saves_s, avoids, applicable, locked, fingerprint}`.
An edit is `{campaign, after_from, after_to}` or `{campaign, priority_from, priority_to}`. Only
`QUEUED` campaigns are edited.

Saved time is the difference in makespan between the current and the proposed order, from
`ordering.simulate`: a list schedule with the slot count, admission order `admission_key`, the
`after` and `depends_on` edges, and the duration estimates.

| kind | when | proposed change |
|---|---|---|
| `drop_wait` | a `QUEUED` B waits `after` an unmerged A, both footprints are known, they share no non-hub file, and `B needs A` is `no` | remove the entry, and add each of A's own prerequisites that B still needs or overlaps. All such edits of one connected chain form **one** suggestion. Offered only if it saves at least 10 minutes |
| `add_wait` | two open campaigns with no path between them share a non-hub file, or one needs the other | the `QUEUED` one waits `after` the other (needs direction first; else the later in admission order waits) |
| `incomplete_prereq` | a `QUEUED` B has a prerequisite with an open remainder that B needs (`yes`) | if the remainder names an idea or spec, B waits `after` it; if it is unfiled, no edit: the text says to file and queue it |
| `priority` | (a) a prerequisite has a worse priority than a dependent whose priority 1 or 2 a person set; or (b) ready items outnumber free slots and a chain's head is behind unrelated work whose chain is at least 45 minutes and two times shorter, and the change saves at least 10 minutes | (a) give the prerequisite the dependent's priority; (b) give the head one better than the item ahead, at best 1 |

A missing wait between two campaigns that are both already running is reported with
`applicable: false` and no edit, as is a running campaign that needs something not yet built.
`avoids` names the shared files or the missing scope. An unknown footprint or needs verdict never
removes a wait.

**Safety rules**, applied in `detect` and again at apply time:

- The graph of `after` and `depends_on` after the edits must have no cycle (`_cycles`); otherwise
  the suggestion is dropped.
- `fingerprint` hashes the kind, the edits, the footprints, needs verdicts and open remainder lines
  involved. It holds no times, durations or ages. A dismissed or undone `(id, fingerprint)` is not
  offered again.
- After an edit was applied, its reverse (restoring a removed wait, swapping a pair, or restoring a
  priority) is not proposed while the footprints, needs verdicts and remainders are unchanged.

`id` is `ORD-` plus 8 hex characters of project, kind and edits.

### 6. When it runs

The tick builds a cheap signature of each project's queue (campaign ids, states, `after`,
priorities, spec hashes and base HEAD) and recomputes when it changes or a scout result arrives.
That covers queue add, spec accepted and merge. The result is written atomically to
`<data_dir>/agentic/ordering.json`. A failure is journaled as `ordering_failed` and never raises
into the tick.

### 7. Apply, dismiss, undo

```
nw queue order [--project P] [--all] [--stats] [--json]
nw queue order apply ID [--yes]
nw queue order dismiss ID [--why TEXT] [--yes]
nw queue order undo ID [--yes]
```

- `apply` recomputes, refuses if the id is gone or its fingerprint changed, takes the item locks,
  requires every edited campaign to still be `QUEUED`, and writes through `apply_after` and
  `apply_prioritize` with `why` set to the reason. It is all or nothing. A person may apply a
  suggestion that changes a locked value.
- The written entries are `by` the actor; an automatic change is `by: ordering`, unlocked.
- `undo` restores the `from` values with their old provenance, only while each edited campaign is
  `QUEUED` and still holds the applied value. It also dismisses the fingerprint.
- **Automatic mode:** after a recompute the tick applies each `applicable`, unlocked suggestion, one
  at a time, recomputing in between. A suggestion with any locked edit stays a suggestion.
- **Decision log:** `decisions.KINDS` gains `reorder`. An automatic change, and an apply or undo by a
  non-human actor, records `decisions.record(kind="reorder", rule="ordering.<kind>", …)` per edited
  campaign, `by="queue"` for automatic ones.
- Every suggestion, apply, dismiss and undo is appended to `<data_dir>/agentic/ordering.jsonl`.
  `--stats` prints, per kind, how many were offered, applied, dismissed and undone: the evidence for
  turning `auto` on.
- `--all` also lists dismissed and applied ones. `--json` is schema `nw.queue.order.v1`.

### 8. Dashboard

- The `nw.dashboard.v1` snapshot and the roadmap document gain `ordering`:
  `{suggestions: [...], automatic: [...]}`, where `automatic` lists automatic changes of the last
  24 hours. No existing key changes. No time-dependent value is added.
- Home (`home.js`) and roadmap (`lanes.js`) show a compact block when either list is non-empty:
  the change, reason, time saved or conflict avoided, **Apply** and **Dismiss**; automatic changes
  show **Undo**.
- The buttons use `POST /api/order/<id>/plan` then `/apply`, with `action` one of `apply`,
  `dismiss`, `undo`, and the same origin, CSRF, plan token and audit checks as the roadmap actions
  of SPEC-0637.

## Alternatives considered

- **Judge overlap only from specs** — plain ideas name no files, so the 2026-12-25 chain would yield
  nothing until the specs were written, by which time it had already cost the day.
- **Let the model propose the new order** — not repeatable and hard to check; the model only states
  files and needs, and code decides.
- **Run on a timer** — recomputes unchanged facts and reacts late.
- **Setting in the project's committed config** — a campaign could switch on automatic reordering.
- **Lock every order an agent set** — most chains are written by agents, so `auto` would do little.

## Acceptance criteria

- [ ] Mode resolves project over global over `suggest`, is read only from the user config, and
      `off` yields no check, scout run or suggestion.
- [ ] `after` entries and priorities record `by`, `at`, `why` and `for_human` from every command of
      section 2; editing `after` keeps the other entries' provenance; the lock rule holds.
- [ ] Footprints follow the source order of section 3, and hub files never count as overlap.
- [ ] The scout runs only for missing facts, is cached by input, never blocks the tick, and invalid
      or `unsure` output removes no wait.
- [ ] The 2026-12-25 fixture (four chained run page campaigns) yields one suggestion that runs them
      as IDEA-1627 with IDEA-1628, then IDEA-1629 with IDEA-1606, with a positive `saves_s`.
- [ ] A needed wait, and a wait between campaigns with an unknown footprint, are never proposed for
      removal.
- [ ] `add_wait` is offered for a shared non-hub file or a need; two running campaigns give a notice
      with no edit.
- [ ] A merged prerequisite with a needed open remainder is reported; a tracked remainder yields an
      `after` edit, an unfiled one the file-and-queue text.
- [ ] Both `priority` rules fire as in the table and not below their thresholds.
- [ ] No applied or suggested change creates a cycle, and an applied change is not reversed on
      unchanged facts.
- [ ] No campaign that is not `QUEUED` is edited, and none is stopped or parked.
- [ ] A dismissed or undone suggestion returns only when its fingerprint changes.
- [ ] `apply` refuses a stale suggestion and is all or nothing; `undo` restores values and provenance.
- [ ] In `auto`, unlocked suggestions are applied, logged as `reorder` decisions, shown on the
      dashboard and undoable; locked ones only suggested. In `suggest`, nothing moves.
- [ ] The CLI and both dashboard pages show the change, reason and effect with apply and dismiss;
      a dashboard write without a valid CSRF value or plan token is refused.
- [ ] `--stats` counts offered, applied, dismissed and undone per kind.

## Test plan

- **Automated tests:**
  - `tests/test_ordering.py` (new, `pytestmark = pytest.mark.fast`): each detector and threshold,
    footprint sources and hub files, `simulate`, cycle and no-reversal rules, fingerprints, and the
    2026-12-25 fixture with a recorded scout answer.
  - `tests/test_ordering_queue.py` (new, `pytestmark = pytest.mark.fast`): settings, provenance on
    the four queue commands, CLI apply/dismiss/undo/stats, stale and non-`QUEUED` refusals, the tick
    recompute on a changed signature, `auto` against `suggest`, decision records, and the scout with
    a fake executor (cache, failure back-off, invalid output).
  - `tests/test_dashboard_roadmap.py` (extend): the `ordering` key, the two POST routes and their
    refusals, and the blocks in the home and roadmap scripts.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:**
  - Run `nw queue order --json` on the live queue once with the real scout model; check the call
    succeeds, the output validates and the named files exist. Record the result here.
  - On a test dashboard, apply, dismiss and undo one suggestion from the home and roadmap pages.
- **Regression guard:** existing `after`, priority, decision log and dashboard tests pass unchanged;
  campaigns whose `after` entries lack the new keys behave as before.

## Rollout / migration

No data migration: old `after` entries and non-default priorities count as locked. Ships with mode
`suggest`. Recommend `auto` only after a week of suggestions, judged from `--stats` (SPEC-0651).
The runner picks up the change by its usual code restart.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected tests pass at the queue's gates; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` regenerated.

## Open questions

None.
