---
id: SPEC-0770
title: "Let finished items merge while main is red only from scheduled tests they do not touch"
short_title: "Merge past a scheduled-only red"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
parent: SPEC-0651
source_idea: IDEA-1851
depends_on: [SPEC-0708]
tags: [agentic, queue, scheduling]
---

## Context

While main is red, every merge except the repair waits
([SPEC-0708](./0708-a-red-base-holds-merges-until-it-is-green.md)). The scheduled jobs `remote` and
`perf` (`cadence:` in `.nw/project.yaml`) run tests that no gate runs. On 2026-12-27 the scheduled
`remote` run alone opened episode 37, and finished items waited in closing. The human decided
(ESC-0103, choice 1) that such a red should hold only the items that touch its area.

The job's `on_paths` are too narrow for that area: the change behind episode 37 was in the runner,
outside them. The repo already has a wider answer to "which tests can this change break":
`tools/affected_tests.py`, used by the loop gate. Run on single files against episode 37's failing
test file (`tests/test_remote_workers_integration.py`), it selects that file for `runner.py`,
`queue.py`, `gates.py`, `events.py` and `store.py`, and not for `close.py`, `redmain.py`,
`sentinel.py`, `orders.py` or `journey.py`.

**The two items named in the idea would still have waited under this rule.** IDEA-1843 changed
`workers.py`, which matches the `remote` job's `on_paths`. IDEA-1842 changed `queue.py`, part of the
runner, which the failing test reaches.

## Goals / Non-goals

**Goals**
- A finished item that cannot be tied to a scheduled-only red merges without waiting for the repair.
- Every doubt holds the merge, as today.
- The merge record and the run page say that the item merged while main was red, and why.

**Non-goals**
- Any change to how the repair is opened, merged or proved green.
- Any change to how culprits are searched for or reverted.
- Running the remote tests before merge (IDEA-1852) and updating a parked branch (IDEA-1858).
- A forecast that knows which items will be let through: it keeps treating a red main as a hold.

## Decision

This amends one rule of SPEC-0708 ("an open episode holds every non-fix close"). Everything else in
SPEC-0708 stays. A non-fix close may merge during an open episode when **both** hold:

1. **Every open red comes from a scheduled job that no gate runs.**
2. **The branch touches none of those jobs' areas.** A job's area is its `on_paths`, plus every
   change for which the affected-test selection includes one of the job's currently failing test
   files.

If either cannot be decided, the close is held. The repair goes in as today.

## Design

### Which reds are eligible

A source is eligible when it is `cadence:<job>`, `<job>` is in the project's `cadence` list, and
the job's `cmd` (stripped) equals the `cmd` of no entry in `gates`. In this repo that is `remote`
and `perf`. `fast-full`, `integration` and `tui` share their command with a gate, and `sentinel` is
not a cadence job, so tui, docs and spec-lint reds hold. The rule is read from the config, so a job
that a gate later runs stops being eligible.

Today `redmain.on_red` keeps the episode's source and the first other red source (`pending_*`); a
further one is only a history line. The record gains `deferred_reds: {source: {sha, failing}}`:

- `on_red` writes it for every red of a source other than the episode's;
- `on_green` of such a source removes its entry;
- a promoted episode keeps the other entries;
- the open sources are the episode's source, `pending_source` and every key of `deferred_reds`.

All of them must be eligible. The episode's promotion rules do not change.

### Whether the branch touches the area

A new module `agentic/red_area.py` has `decide(cfg, state, project_cfg, red, *, root) -> Verdict`
with `{episode, causes, head, allowed, why, jobs}`. `causes` is a fingerprint of the open sources
and their failing ids. The changed paths are `git diff --name-only --no-renames <base>...<branch>`.
It holds (`allowed: false`) at the first of these, and `why` names it:

1. a source is not eligible;
2. the changed paths cannot be read or are empty;
3. a changed path matches an eligible source's `on_paths` (`project.path_matches`); a job without
   `on_paths` (`perf`) has no such match and relies on rule 7;
4. the diff changes `tools/affected_tests.py`, or the worktree does not have it;
5. a source has no failing ids, has `redmain.FAILING_MAX` of them (the list may be cut), or an id
   whose part before `::` is not an existing `.py` file in the worktree;
6. the selector exits non-zero, takes over 120 s, prints no readable report, or reports `full`;
7. the selection contains a failing test file of any open source.

Otherwise `allowed: true`, and `why` reads for example `red only from the scheduled remote run;
the change matches none of its paths and reaches none of its 6 failing tests`.

`decide` never raises: any exception, including one not listed in rules 1 to 7, returns
`allowed: false` with the error in `why`. Once `redmain.holding` has found an open, holding episode,
no exception from the verdict path (`decide`, reading or recording the verdict, matching it, or
building the held text) may reach the `except (OSError, ValueError): return None` in
`close.close_hold`, which means not held; it holds. An error verdict is reused like any other. One
whose `episode`, `causes` or `head` could not be read never matches.

The selector is the worktree's own, run as
`<python> tools/affected_tests.py --repo <worktree> --json --hot-threshold 1000000 --changed P …`.
The large threshold turns off hot-module narrowing (SPEC-0492), so the wider selection counts.

For the failing files, the episode's `failing` (the union over its runs), `pending_failing` and
`deferred_reds` are used.

### Setting

`agentic.red_main.allow_untouched` (bool, default `true`, validated in `redmain.settings` like its
neighbors). `false` restores SPEC-0708 exactly.

### Where the decision is made

- The selector runs only in the close step's worker thread, never on the runner's main thread.
  `close.close_hold(..., compute=True)` is used by `queue._do_prepare_close` and `prepare_close`.
  Other callers read the recorded verdict and treat a missing one as held.
- A verdict is reused while `(episode, causes, head)` match, so a held item does not rerun the
  selector each tick. It is recorded in `state.closing.red_area`.
- `prepare_close` decides again for the rebased head after its gates and puts the verdict on
  `PreparedClose`. `finish_close` (main thread) asks `redmain.holding` right before the merge, as
  today. It lets the merge through only if the verdict is `allowed` and matches the episode, causes
  and head it sees then. Otherwise the close is held and the next close step decides.
- `redmain.holding` keeps every existing exemption (fix campaigns, `--docs-only`, `fixed_since`,
  disabled hold). The held text ends with the verdict's `why`.

### Close order

`queue.close_train` orders one close per repository root, oldest first after fixes. A held old item
at the head would block the items behind it that may merge. Members whose recorded verdict is
`allowed: false` for the current episode and causes therefore sort after all other members. A
member with no verdict, or an outdated one, keeps its place. The slot take-over rule for fixes does
not change.

### What says so

- A merge through a red base adds `red_allowed: {episode, jobs, why}` to the `close` record and its
  ledger event, and `events` copies it into the `merged` queue event.
- The runner journal gets one `red_merge_allowed` line (campaign, episode, jobs, why).
- The run page's close line (`dashboard/static/runitems.js` `closeStep`) appends
  `merged while main was red (episode N): <why>`. The facts it reads must pass the field through.
  This is text in an existing line, so no layout changes.

### Known risk

More changes land before the repair. The culprit search covers more merges, and the repair may need
a rebase. Allowed merges stay in the episode's `merges` list, since one of them can add a failure.
The selection stops at the nearest tests, so a change can reach a failing test by a longer path.
The base moving makes the job due again, so it is rerun on the new tip, and failures it adds widen
the area for later closes.

## Alternatives considered

- **`on_paths` only** — misses the runner change that caused episode 37.
- **Full static import closure of the failing tests** — not measured; through the CLI hub it would
  likely take in most of the package, so most items would still wait.
- **Any test of the job's tier in the selection** — in a sample of merges a remote-tier file was in
  almost every selection, even without the failing one, so nearly everything would wait.
- **A hand-written area per job in the config** — another list to drift from the code.

## Acceptance criteria

- [x] With an open `cadence:remote` or `cadence:perf` episode, a non-fix close whose branch matches
      no `on_paths` of the open sources and selects none of their failing test files merges.
- [x] A branch that matches an `on_paths` glob, or whose selection includes a failing test file
      (a runner change outside `on_paths` included), is held.
- [x] A close is held when the episode's source, the pending source or any deferred source is
      `sentinel`, `cadence:integration`, `cadence:tui`, `cadence:fast-full`, an unknown job or a
      job whose command a gate runs; a third red source is recorded and counts.
- [x] A deferred source's green removes it, and the eligible remainder can allow a merge again.
- [x] Each undecidable case of rules 2 and 4 to 6, and any unexpected error in the decision, holds
      the close.
- [x] A verdict that no longer matches the episode, causes or head at `finish_close` holds the
      close, and `finish_close` starts no selector process.
- [x] The runner's main thread never runs the selector, and an unchanged held item runs it once.
- [x] A held older item does not stop a younger allowed item of the same repository from closing.
- [x] Fix campaigns merge as before, and `allow_untouched: false` holds every non-fix close.
- [x] An allowed merge carries `red_allowed` on the `close` and `merged` events and in the journal,
      and the run page's close line says it merged while main was red and why.

## Test plan

- **Automated tests:**
  - New `tests/test_redmain_area.py`, with `pytestmark = pytest.mark.fast`: eligibility from a
    config with shared and unshared commands; each of rules 1 to 7 and the allowed case, on a temp
    git repo with a stub `tools/affected_tests.py` that records its calls; verdict reuse; the
    setting; `deferred_reds` through `on_red`, `on_green` and promotion; `close_train` ordering with
    a held head; a selector that cannot be started, and a `decide` that raises `ValueError` or
    `OSError`, both hold the close through `close.close_hold`.
  - The same module runs the real selector once on this repo: `runner.py` as the changed path
    selects `tests/test_remote_workers_integration.py`.
  - Extend `tests/test_redmain_e2e.py`: during a `cadence:remote` episode, one item merges with
    `red_allowed` on its events and journal, an older item touching the area stays CLOSING, and a
    deferred sentinel red holds both. A new cause arriving between prepare and finish holds.
  - Extend `tests/test_dashboard_run_items.py` for the close line's text.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** in a checkout of this repo, run
  `python3 tools/affected_tests.py --json --hot-threshold 1000000 --changed
  src/nightwright/agentic/queue.py` and confirm the report lists the remote workers test file.
- **Regression guard:** the existing `tests/test_redmain*.py` pass unchanged: `sentinel` episodes hold as
  before, and a fixture repo without a selector holds by rule 4.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_redmain_area.py tests/test_redmain_e2e.py tests/test_redmain.py
  tests/test_redmain_localize.py tests/test_dashboard_run_items.py
  tests/test_waits_tick_integration.py tests/test_agentic_close_train.py`: 158 passed, 2 failed in
  the new tests (a test-side timestamp type and a missing event sync); after the fix the two
  affected modules passed (11 tests).
- `uv run pytest -q tests/test_redmain_e2e.py tests/test_redmain_area.py`: 52 passed.
- `python3 tools/test_tiers.py --check`: exit 0.
- Manual: with `--changed src/nightwright/agentic/queue.py` the real selector reports `full: false`
  and lists `tests/test_remote_workers_integration.py`. With `close.py`, this spec and
  `docs/LEDGER.md` as the changed paths it reports `full: false` and does not list that file.
- The affected tests were left to gating.

### Test record (2026-12-27, after review)

- Added tests for three safety paths: the new decision on the rebased head in `prepare_close`
  (allowed and held), a worktree HEAD off the branch tip, and `redmain.hold_info` raising during an
  open episode. Also a verdict of another episode. No production change.
- `uv run pytest -q tests/test_redmain_area.py tests/test_redmain_e2e.py`: 59 passed.
- With each of the three guards removed in turn, its new tests failed.
- `python3 tools/test_tiers.py --check`: exit 0.

### As shipped (2026-12-27)

- A verdict is also held when the worktree HEAD is not at the branch tip, since the selector would
  read another tree. That verdict has no `head`, so it is never reused.
- `_do_prepare_close` passes its verdict to `prepare_close(red_area=…)`, so an allowed item does
  not run the selector twice for one head.
- `queue.close_train` takes the held ids (`area_held`). `queue._area_held` counts a recorded
  `allowed: false` verdict only while its episode, causes and head still match.
- `runfacts.facts` passes `red_allowed` (`episode`, `why`) through. The close line's text is
  asserted in `tests/js/runitems.test.js`, which `tests/test_dashboard_run_items.py` runs.
- The e2e test stubs `red_area._select` in process, to record the calling thread. The real-selector
  test carries a function-level `integration` mark (about 20 s).
- `tests/test_waits_tick_integration.py`: its `close_hold` stand-in now accepts the new keywords.

## Rollout / migration

Lands in one step and takes effect when the runner restarts on it. An open episode without
`deferred_reds` is read with its `pending_source` only. To turn it off, set
`agentic.red_main.allow_untouched: false`. The SPEC-0651 criterion "while main is red only fixes
merge" then reads with this exception. If IDEA-1852 makes a gate run a scheduled job's command,
that job's reds hold everything again.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual step performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
