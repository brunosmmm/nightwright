---
id: SPEC-0735
title: "Add to queue preview for a roadmap spec row in under half a second"
short_title: "Fast Add to queue preview for spec rows"
status: done
owner: user
kind: feature
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1777
parent: none
depends_on: [SPEC-0724]
---

## Context

[SPEC-0724](./0724-add-to-queue-preview-on-the-roadmap-open-in-under.md) made the roadmap's Add to
queue preview fast for an idea. The preview for a **spec** row
(`POST /api/roadmap/<SPEC-NNNN>/plan`, `agentic/dashboard/roadmap_actions.py`,
[SPEC-0637](./0637-roadmap-page-step-3-add-to-queue-and-ask-the.md)) is still slow:

- `_check` finds one row by building the whole roadmap (`_row` calls `roadmap_view.build`). The
  build also asks `action_blocker` about every row, which runs `queue.plan_add` for each row that
  passes the cheaper checks.
- `queue.plan_add` then runs twice more for the chosen row, in `action_blocker` and in `_plan`.

Measured on the real corpus on 2026-12-27 while writing this spec: one
`roadmap_view.build(with_map=False)` takes 0.93 to 1.15 s (about 1.8 s when SPEC-0724 was
written), and one `plan_add` takes 0.03 to 0.06 s. A campaign scan with terminal states parsed
afresh takes 0.23 to 0.38 s, and reading every spec takes 0.17 to 0.21 s.

## Goals / Non-goals

**Goals**
- On the roadmap, a spec row's Add to queue preview shows within 0.5 s of the click.
- The preview and Confirm allow and refuse exactly what they do today, in the same words.

**Non-goals**
- A faster `close` preview or Confirm. Closing an epic needs its children and remainders, so
  `close` keeps the full build.
- A faster `roadmap_view.build`, or a change to what the roadmap page shows.
- Changes to admission rules, to what the queue writes, to the answer's shape, to the header's
  slot count (SPEC-0724) or to `static/app.js`.

## Decision

For form `add`, the preview and Confirm read the one row they ask about, without building the
roadmap. The one-row reader shares its row code with the build, so the two cannot drift apart.
`queue.plan_add` runs once per request, and the preview reuses unchanged reads as the idea
preview does. Confirm reads everything afresh.

## Design

### One row (`roadmap_view.py`)

`add_row(cfg, spec_id) -> dict | None` returns the row of one listed spec, or `None` when the
build would not list it (finished, gone, `SPEC-0000`). Like `build`, it raises `ValueError`
without an internal specs directory. It fills the fields the add check reads: `id`,
`spec_status`, `project`, `note`, `state`, `campaign`, `kind`, `title`, `ticked_not_closed` and
`needs`. The other fields keep their `_row` defaults.

It shares these pieces with `_read_specs`, `_collect` and `_build`, factored out of them:

- **Reading one spec:** the per-file rule of `_read_specs` (closed fields, else full front
  matter, else `_salvage`). `add_row` reads through a mapping that loads a spec only when asked
  for it: the file `NNNN-*.md` (never `*.contract.md`) for that id, at most once per call.
- **Listed or not:** the status rule at the top of `_collect`.
- **The row and its campaign:** which campaigns belong to the spec, which one is live
  (`Q._pick_campaign`), and what `state`, `campaign` and `note` become. A campaign with no
  `spec_id` belongs to the spec when its idea is the spec's `source_idea` and no other listed spec
  claims that idea. Only when such a campaign exists does `add_row` read every spec, to count the
  claims.
- **`needs`:** `_unmet`, only when the row has no live campaign (a live campaign is refused
  before `needs` is read).

`add_row` does not call `Q.backlog_view`, and it does not compute `cycle`, `parts`, `frees`,
`parent` or `section`. None changes an add answer: a row is in a cycle only when it has unmet
dependencies, and `needs` is checked first; an epic is refused by its kind.

### The check (`roadmap_view.py`)

`action_blocker` splits in two. `row_blocker(row, kind)` is every check before the
`Q.plan_add` call, in today's order. `action_blocker(cfg, row, kind)` returns `row_blocker`'s
answer and, for `add` when that is `None`, tries `Q.plan_add` as today. The build keeps calling
`action_blocker`.

### The routes (`roadmap_actions.py`)

- `_check(cfg, spec_id, form)` returns `(row, add plan or None)`. For `add` it uses `add_row` and
  `row_blocker`, then calls `Q.plan_add` once. Any exception or `SystemExit` from it is a 409 with
  `str(e) or type(e).__name__`, as `action_blocker` words it now. A `None` row is still
  `<SPEC> is finished or gone`. For `close` it works as now.
- `_plan` takes that add plan and does not call `plan_add` itself.
- `plan` with form `add` runs `_check`, the slot count and `_plan` inside
  `store.one_listing(hold_terminal=True)` and `Q.read_once(reuse_parsed=True)`, so one campaign
  scan serves the row, `plan_add` and the slots.
- `apply` uses the same `_check` outside any hold, so it reads afresh. The plan token binds the
  same values as now.

### Budget

`roadmap_actions.plan` with form `add` takes at most 0.35 s (median of five warm calls in one
process, on the real corpus). The rest of the 0.5 s is for the request and the paint. Warm means
the process has served one earlier preview. If the steps above do not meet the budget, profile
and remove the next cost on the preview path. Anything kept between requests is allowed only if
it is reused while the files it was built from are unchanged, and `apply` never uses it.

## Alternatives considered

- **Answer from the dashboard's cached roadmap document.** Fast, but the preview could offer or
  word an action from stale facts.
- **Build the roadmap once inside a hold.** The build still reads every spec and runs `plan_add`
  for many rows, so it cannot reliably fit the budget.
- **A build that skips the other rows' actions.** It removes the repeated `plan_add` but still
  reads and places every row.
- **Keep the full build for Confirm.** Preview and Confirm would then find the row in two ways and
  could disagree.

## Acceptance criteria

- [x] One `plan` or `apply` of form `add` does not call `roadmap_view.build` or
      `Q.backlog_view`, and calls `Q.plan_add` once in `_check` and `_plan` together.
- [x] With no unclaimed idea campaign for the spec, `add_row` reads only the row's spec and the
      specs delivery of its dependencies needs; it does not call `_read_specs`.
- [x] One `plan` of form `add` scans the campaigns directory at most once.
- [x] For every listed spec of the equivalence fixture (see Test plan), the add answer from
      `add_row` (`row_blocker`, then `plan_add`) equals `action_blocker(cfg, built row, "add")`,
      and `needs` is equal whenever the row has no live campaign. `add_row` returns `None` for a
      done spec, a rejected spec, `SPEC-0000` and an unknown id.
- [x] `apply` still reads afresh: a spec changed after the preview is refused with
      `status: changed`, and a campaign added for the spec after the preview refuses the Confirm
      and creates no second campaign.
- [x] The `close` plan and apply answers and refusals are unchanged.
- [x] `roadmap_actions.plan` with form `add` on the real corpus has a warm median of at most
      0.35 s over five calls. The before and after numbers are recorded in this spec.
- [x] (post-merge) On the running dashboard, the roadmap's Add to queue preview for a spec row
      shows within 0.5 s of the click. Check: after one earlier preview, time the `…/plan` request
      and paint in the browser's network and performance panels, three times.

## Test plan

- **Automated tests** (existing modules, all already tier `fast`; no second marker):
  - `tests/test_roadmap_view.py`: the equivalence test. One fixture with a spec that can start,
    one not accepted, an epic, an unmet dependency, a met dependency on a done spec, a dependency
    on a superseded spec, a dependency cycle, a live campaign, a `MERGED` campaign, an idea
    campaign with one claiming spec and one with two, unreadable front matter, a fully ticked spec
    and a spec with no review. Compare `add_row` with the built row for each, plus the `None`
    cases. Also that `add_row` does not call `_read_specs` or `backlog_view` without an idea
    campaign.
  - `tests/test_dashboard_roadmap_actions.py`: count `build`, `backlog_view`, `plan_add` and
    campaign directory scans during one `plan`; `build` is not called by `apply` for `add`;
    `apply` refuses after the spec changed and after a campaign was added; a `plan_add` error is a
    409 with its text. The existing `close` cases stay as they are.
  - `tests/test_queue_add_links.py`: its `RA._check(cfg, sid, "add")` refusal case still passes.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** with the normal config, in one `uv run python` process:
  - Call `roadmap_actions.plan(cfg, <SPEC>, {"form": "add"}, …)` six times for a spec row that
    offers Add to queue, with token minting stubbed, and time the last five. `plan` writes
    nothing. Record the median here, before and after the change.
  - For every listed spec of the real corpus, compare the add answer from `add_row` with
    `action_blocker` on the built row. No difference is expected; record the count compared.
- **Regression guard:** the existing roadmap-view, roadmap-action, roadmap-map, queue-add-link and
  page logic tests pass unchanged.

### Test record (2026-12-27)

- `uv run pytest -q` on `tests/test_roadmap_view.py`, `test_dashboard_roadmap_actions.py`,
  `test_queue_add_links.py`, `test_roadmap_map.py`, `test_dashboard_roadmap.py` and
  `test_dashboard_assets.py`: 236 passed. `tests/test_dashboard_page_logic.py`: 21 passed.
- `python3 tools/test_tiers.py --check`: exit 0. The affected tests were left to gating.
- Timing, one process per run, `roadmap_actions.plan` form `add` for `SPEC-0411` (the one spec row
  offering Add to queue), token minting stubbed, six calls, median of the last five. Corpus: this
  worktree's `docs/specs` with the normal data dir (552 campaigns); `specs_dir` and `nw_checkout`
  were set to the worktree so that the base and changed code read the same files.
  - Before (`HEAD` sources), two runs: **1.111 s** and **1.233 s**.
  - After, the same two runs: **0.075 s** and **0.084 s** (first, cold call 0.24 to 0.37 s).
- Equivalence on the same corpus: the add answer from `add_row` (and `needs` without a live
  campaign) against `action_blocker` on the built row, 28 listed specs compared, 0 differences.
- Not run here: the post-merge browser check.
- After review: the equivalence fixture also has an idea claimed by one listed spec and one done
  spec, and the one-row tests cover a `*.contract.md` file and a missing specs directory.
  `tests/test_roadmap_view.py`: 68 passed; the new claim case fails when the `_listed` filter in
  `add_row` is removed.

## Rollout / migration

No data migration. Restart the dashboard to load the server change.

## Split remainders

None.

## Post-merge checks

- AC8 — passed 2026-12-27 — IDEA-1777-20261227-f890 — after one earlier preview, time the `…/plan` request and paint in the browser's network and performance panels, three times. — evidence: live dashboard at 9e1c6b0, SPEC-0411, click to painted preview: 58, 70 and 65 ms after a first one of 221 ms

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass (`uv run pytest`); manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
