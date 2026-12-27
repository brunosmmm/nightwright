---
id: SPEC-0741
title: "Queue order suggestions from known facts, in the CLI"
short_title: "Queue order suggestions"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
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
each wait and priority, and left the suggestions to later work. Today nothing tells the human that a
queued campaign needs a file another branch adds, that two campaigns change the same files, or that
a campaign needs a split part that is not built.

What exists: `after` and `depends_on` readiness (`queue.backlog_readiness`), the slot order
(`queue.slot_order`), the lock rule `provenance.edit_locked`, and the split remainder parser
`specmeta.parse_remainders`.

This spec is the first of three parts of IDEA-1790: the facts, the two wait rules and a read-only
list. The other two are under Split remainders.

## Goals / Non-goals

**Goals**
- Suggest added waits from facts nw already has, with no model call.
- Let a person list the suggestions from the CLI.
- Never suggest a dependency cycle or a wait a person removed.

**Non-goals**
- Priority rules and the time estimate (Split remainders).
- Apply, dismiss, stats, the stored record, the tick recompute and events (Split remainders).
- A model estimate of files and needs, the hub-file analysis of that estimate, and removing
  unneeded waits, including the 2026-12-25 replay (IDEA-1791).
- The dashboard (IDEA-1792).
- Mode `auto` and undo (IDEA-1793).
- Changing what counts as a met wait, or holding a campaign for an unbuilt split part (IDEA-1801).

## Decision

A pure module `agentic/ordering.py` turns a set of facts into suggestions and notices, and
`nw queue order list` computes and shows them. Nothing is written. A suggestion is always about a
`QUEUED` campaign. An unfiled remainder that a dependent needs only warns; it never blocks.

## Design

### 1. Setting

`agentic.ordering.mode` is `suggest` (default) or `off`. `agentic.project_ordering.<Project>.mode`
overrides it per project, as `project_auto_decisions` does. Only the user config is read, never
`.nw/project.yaml`. Any other value reads as `off`, and `list` names the problem. The mode that
applies is that of the target campaign's project. With `off`, no suggestion or notice is made for it.

### 2. Facts (`agentic/ordering_facts.py`)

One entry per campaign that is not `MERGED` or `ABANDONED`, plus the merged prerequisites of those:

- state, project, priority, `created_at`, idea and spec ids, `after`, `after_removed`;
- prerequisite edges: every `after` entry, and every id in the spec's `depends_on`, met or not,
  resolved by campaign, spec or idea id among the campaigns of the project, merged ones included;
- `diff`: `gitops.changed_files(root, base, head=branch, renames=False)`, empty with no branch,
  and `added`, the diff files that do not exist on the base;
- `named`: repo-relative paths written in the spec text that exist on the base or are in another
  campaign's `added`;
- `text`: the spec body, else the idea's title and summary;
- `remainders`: the unfiled and idea lines of its `## Split remainders`. For an unmerged campaign
  the lines are read from the spec in its worktree, for a merged one from the base spec. In both
  cases a line with no reference takes the `idea_id` that the campaign's `remainders.json` holds for
  the same title. Each line also says whether it is built: an idea line is built when `after_met`
  reports its idea as met; an unfiled line never is.

`diff`, `added` and `named` all drop `docs/specs/`, `docs/LEDGER.md`, the paths in the project's
`regenerate` list, and hub files. The **footprint** is the filtered `diff` plus `named`. A **hub
file** is one in the `diff` or `named` of more than three live campaigns of the project.

### 3. Rules (`agentic/ordering.py`)

The module does no I/O. Each result has `id`, `rule`, `target`, `other`, `edit`, `reason` and
`never_automatic`. A **notice** has `edit: null`.

**`add_wait`** ("B waits after A"; B is `QUEUED`, A is in the same project with no prerequisite path
between them in either direction):

- *needs a file*: B's `named` has a path in A's `added`. This is a needed wait.
- *shared file*: the footprints of A and B intersect, and A is past `QUEUED` or, if `QUEUED` too, is
  ahead of B in slot order. When A is `PARKED` this is a notice only.

A needed wait on a `PARKED` A is a suggestion marked `never_automatic: true`, which IDEA-1793 must
honour. When both kinds hold for a pair, only the needed wait is made.

**`incomplete_prereq`** (`QUEUED` D waits on P, met or not, and P has a remainder R that is not
built). R is skipped when it is D's own idea or spec. No suggestion or notice is made for R when D
already waits for R, directly or indirectly, through `after` or `depends_on`.

- D's `text` names R's idea id or its whole title (ignoring case and spacing) and R has an idea:
  suggest D waits after that idea. When the idea has no campaign, the reason says that the wait
  blocks until the idea is queued.
- D names R and R is unfiled: a notice that a needed part is not filed. It warns only.
- D does not name R: one notice per (D, P) listing the titles of such remainders.

**Limits**
- No suggestion whose added wait would make a cycle in the graph of `after` and `depends_on` edges,
  counting the suggestions already kept in this computation, taken in order: needed waits first,
  then slot order of the target.
- No added wait that `provenance.edit_locked(..., "add_wait")` refuses: a person removed it.

**Id.** The first 12 hex digits of a SHA-256 over rule, project, target, other and the deciding
facts: the sorted shared or needed files, or the remainder titles and references.

### 4. CLI (`agentic/cli_ordering.py`, under `nw queue`)

`nw queue order list [--project P] [--json]` computes now and writes nothing; `nw queue order` alone
is the same. It shows id, rule, campaigns and reason, and notices apart. Under each suggestion it
prints the `nw queue after <target> --add <ref>` command that makes the wait. `order` is added to the
`queue` command list in `cli.py`.

## Alternatives considered

- **A model pass first** — costs money on every change; the known facts already find real cases.
- **Block a campaign on a needed unfiled remainder** — a text match is too weak to hold work, and
  holding belongs to IDEA-1801.

## Acceptance criteria

- [x] The default mode is `suggest` and the project override works; `.nw/project.yaml` and invalid
      values turn nothing on; `off` produces no result.
- [x] `ordering.py` does no file, git, config or clock access.
- [x] A queued spec naming a file that another branch adds yields a needed `add_wait`, marked
      `never_automatic` when that campaign is `PARKED`.
- [x] A shared file yields an `add_wait`, unless the other campaign is `PARKED`, which yields a
      notice.
- [x] Spec, ledger, generated and hub files yield no result under either file rule.
- [x] `incomplete_prereq` reads an unmerged prerequisite's remainders from its worktree spec; a named
      part with an idea is suggested, also when only `remainders.json` holds the idea id, and the
      reason says it blocks until queued when it has no campaign.
- [x] A named unfiled part only warns, and readiness is unchanged.
- [x] A part gets no result about itself, and a suggestion is gone once its wait exists.
- [x] No result makes a cycle or re-adds a wait a person removed, and ids are stable on unchanged
      facts and new when the deciding facts change.
- [x] `nw queue order list` shows the results, filters by project, has `--json`, and writes nothing.

## Test plan

- **Automated tests:**
  - `tests/test_order_suggestions.py` (new, `pytestmark = pytest.mark.fast`): the rules on
    hand-built facts. Cases: both wait kinds, with A parked for each; hub at three and four
    campaigns; B names A's new spec file, no result; a diff of only spec, ledger, generated and hub
    files; named, unnamed and unfiled remainders; a remainder that is D's own idea; D already waiting
    for R directly and through `depends_on`; cycle through `depends_on`, and two suggestions that
    would close a cycle together; removed wait; id stability and change; a scan that `ordering.py`
    imports no I/O.
  - `tests/test_order_suggestions_integration.py` (new, `pytestmark = pytest.mark.integration`): a
    temporary data dir and git repo. Facts from real branches and a worktree spec; an unfiled
    worktree line whose part is already filed in `remainders.json`; a merged prerequisite; the
    setting layers; `list` and `list --json`, gone after `nw queue after`, with no file written.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** run `uv run nw queue order list` and `--json` against the live queue
  (read only) and check each result's reason against the named files and campaigns.
- **Regression guard:** the existing `after` and queue CLI tests pass unchanged, apart from command
  lists that must now name `order`.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_order_suggestions.py`: 37 passed.
- `uv run pytest -q tests/test_order_suggestions_integration.py`: 6 passed.
- Regression guard, `uv run pytest -q tests/test_order_provenance.py tests/test_idea_ordering.py
  tests/test_orders.py tests/test_completion.py`: 170 passed, none changed.
- `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0.
- The affected tests and the full tiers were left to gating.
- Manual: `uv run nw queue order list` and `--json` from this worktree on the live queue (about
  2 s), one suggestion and two notices. `BOARDWRIGHT-0015` waits after `BOARDWRIGHT-0010`: both
  queued, both name `tests/web.test.ts` (`README.md` and `tests/layout.test.ts` are hub files).
  Notice: the parked `BOARDWRIGHT-0008` branch changes the same file. Notice: `IDEA-1791` waits on
  this campaign and names neither of its two unfiled remainders.

After the first gate run the SPEC-0185 output guard failed: `list` now prints through
`nightwright.console`, and the `--json` emitter is on the guard's allowlist.
`uv run pytest -q tests/test_rich_output_guard.py tests/test_order_suggestions.py
tests/test_order_suggestions_integration.py`: 46 passed.

After review, idea ids of spec campaigns, Non-goals subheadings and a non-mapping
`project_ordering` were fixed, with integration cases from real campaigns (idea-id waits,
`depends_on`, removed waits, `regenerate`, filed and met parts, a spec-less idea campaign) and a
unit case for a cycle through another project. `uv run pytest -q tests/test_order_suggestions.py
tests/test_order_suggestions_integration.py tests/test_rich_output_guard.py`: 67 passed. The live
queue listed the same three results.

### As shipped (2026-12-27)

The Design holds, with these additions, most from the open findings of the spec review:

- `incomplete_prereq` matches `text` without its Non-goals (a section, subsection or
  `**Non-goals**` block) and Split remainders. `named` still reads the whole spec body.
- `add_wait` adds A's idea id, else its spec id, else its campaign id, skipping an id that is also
  one of B's own. That reference is `other` in the suggestion id.
- The file exclusions and the hub count are in `ordering.py`; the facts carry raw `diff`, `added`,
  `named` and, per project, the `regenerate` paths. They also carry the queue's `admission_key` as
  the slot order.
- A `merge`, `fixforward` or `revert` campaign is never a target: admission ignores its `after`.
- An idea or campaign id with no campaign in its project is resolved in the other projects, as
  `after_met` does (SPEC-0702), so a cycle through another project is seen. A spec id is not.
- A bare YAML `mode: off` parses as false and reads as `off` without a problem.
- A spec campaign has no idea id of its own, so it also answers to every idea of its project whose
  `:SPEC:` names its spec, as `after_met` reads it: for the graph, a removed wait and a part's
  campaign. An idea's own campaign answers before it. The added reference stays the spec id.
- A setting layer that is not a mapping (`agentic.ordering` or `project_ordering`) reads as `off`
  with a problem.
- The Non-goals and Split remainders are skipped with their subheadings.

## Rollout / migration

No migration and no new stored data. The default `suggest` only reports, and only when `list` is
run. `agentic.ordering.mode: off` disables it.

## Split remainders

- IDEA-1809 — Queue order priority rules and time estimate — Priority rules in `agentic/ordering.py` for `QUEUED` campaigns, where a chain is a campaign and all that wait for it: (a) a prerequisite inherits a person's priority 1 or 2 (`provenance.priority_locked`) from a direct or indirect dependent; (b) ready items outnumber free slots, the chain headed by B totals at least 45 minutes, the unrelated item ahead in slot order heads a chain of at most half that, and moving B ahead saves at least 10 minutes, never passing a `for_human` chain; (c) a ready `for_human` campaign, or a chain with one, is behind unrelated work without it. Each threshold has an at and below test. A suggestion for a value a person set is marked `locked`. The job construction is extracted from `forecast.build`, and `forecast.simulate` gives a list schedule time estimate on every suggestion, none when a needed duration is unknown. (needs: this)
- IDEA-1810 — Apply, dismiss, stats and tick events for queue order suggestions — `<data_dir>/ordering.json`, written under a lock, with statuses open, applied, dismissed and expired; dismissals are fingerprinted by result id, so changed facts bring a result back. `nw queue order apply` (dry run without `--yes`, recomputes first, edits only `QUEUED` campaigns, records provenance through `queue.apply_after` and, once priority suggestions exist, `queue.apply_prioritize`), `dismiss` and `stats`. The tick recomputes on queue changes, after merges and split part queueing and before granting slots, appends one `order_suggested` event per new result without waking the conductor, holds nothing back, and an error in ordering never stops it. (needs: this)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual step performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated.

## Open questions

None.
