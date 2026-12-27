---
id: SPEC-0757
title: "Order scout: cached file and needs estimates under a daily limit"
short_title: "Order scout"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling]
depends_on: [SPEC-0741, SPEC-0751]
source_idea: IDEA-1791
parent: SPEC-0651
---

## Context

[SPEC-0741](./0741-queue-order-suggestions-from-known-facts-in-the.md) suggests added waits from
known facts and [SPEC-0751](./0751-apply-dismiss-stats-and-tick-events-for-queue.md) records and
applies suggestions. None can say that a wait is not needed. The epic
[SPEC-0651](./0651-nw-scheduling.md) asks for that: on 2026-12-25 four campaigns were chained one
after another although two pairs could run side by side.

The known facts cannot show that two campaigns are independent. A queued campaign often has no diff
and its text names few files, and nothing says whether one needs the other's result. This spec
builds the estimates that can say so. The rule that removes waits with them is the other part of
IDEA-1791.

## Goals / Non-goals

**Goals**
- A cheap read-only model pass (the **scout**) estimates the files of a campaign and whether one
  campaign needs another.
- Ask only what is not already answered.
- Bound what the scout spends per day.

**Non-goals**
- Footprints, hub files, the `drop_wait` rule, its `apply` and the 2026-12-25 replay: the second
  part of the split of IDEA-1791 (Split remainders).
- Queue order suggestions from known facts, priority rules, apply and dismiss: part of the split of
  SPEC-0669 (built by SPEC-0741, SPEC-0749, SPEC-0751).
- The dashboard (IDEA-1792) and mode `auto` with undo (IDEA-1793): part of the split of SPEC-0669.
- Scout calls through the `cursor` or `pi` runner.

## Decision

A new module `agentic/ordering_scout.py` asks a cheap model, with every tool off, for the files of
each campaign and for `needs` verdicts on waiting pairs, caches the answers under the texts they
were made from, and stops at a daily limit. `nw queue order scout` runs it. The runner tick can run
it too, but only when `auto` is set: no rule reads the answers yet, so nothing is spent unasked.

## Design

### 1. Settings

`agentic.ordering.scout`, read from the user config only:

| Key | Default | Meaning |
|---|---|---|
| `model` | `haiku` | the model of a scout call |
| `daily_usd` | `1.0` | the most the scout spends per local day; `0` turns it off |
| `call_usd` | `0.25` | the budget of one call |
| `auto` | `false` | the runner tick starts calls by itself |

The scout runs only for projects whose ordering mode is `suggest`, and only with the runner `claude`
(or the test fake). An invalid value or another runner turns the scout off; `list` and `scout` name
the problem.

### 2. Cache

`<data_dir>/ordering_scout.json`, written atomically under `<data_dir>/ordering_scout.lock`:

```json
{"schema": "nw.queue.order_scout.v1",
 "files": {"<text key>": ["src/a.py"]},
 "needs": {"<waiting text key>:<waited-on text key>": "no"},
 "spend": {"date": "2026-12-27", "usd": 0.04}}
```

The **text key** of a campaign is a SHA-256 over its project, title, summary and body. Title is the
idea heading, else the spec title; summary is the idea's summary or empty; body is the spec text,
else empty. `ordering_facts` adds these three to each entry. A `needs` entry is directional and
keyed on both texts. The repo file list is not part of any key, so a commit on the base asks nothing
again. A file that cannot be parsed is not overwritten: the scout is off and the problem is named.

### 3. What is asked

`ordering.wanted(facts)` (pure) returns:

- every live campaign of a `suggest` project (for the files), and
- every pair (X, Y) of live campaigns of one such project where X waits for Y directly or indirectly
  (`after` and `depends_on`).

Only entries missing from the cache are sent. One call covers one project and holds **at most 40
pairs, and the text of at most 12 campaigns in total**, counting both those to estimate and those a
pair names; a pair whose two texts do not fit goes in a later call. A batch is filled in slot order:
missing file entries first, then the missing pairs that fit.

The prompt carries the repo's file list on the base (without specs, ledger and `regenerate` paths,
at most 3000 paths and 60,000 characters) and each campaign's title (cut to 200 characters), summary
(2000) and body (8000); keys use the whole texts. With the fixed instructions the prompt is at most
200,000 characters (about 50,000 tokens), which must fit in `call_usd` (Test plan).

### 4. The call

A `RunRequest` through the configured runner, as in `spec_review.py`, with persona `order-scout`
(its prompt is in the module) and:

- `read_only=True`, `allowed_tools=()` and a new field `no_tools=True` (default `False`), for which
  `runner.build_argv` passes `--tools ""` (no built-in tool) and `--strict-mcp-config` (no MCP
  server). `read_only` alone leaves the file tools on, and the texts come from ideas and specs.
- `cwd` = `<data_dir>/ordering_runs/<run id>/cwd/`, an empty directory; `add_dirs=()`;
  `run_dir` = `<data_dir>/ordering_runs/<run id>/`.
- `permission_mode="dontAsk"`, `timeout_s=300`, `effort=None`, `max_budget_usd=call_usd`.
- this answer schema:

```json
{"campaigns": [{"id": "…", "files": ["…"]}],
 "pairs": [{"waits": "…", "on": "…", "needs": "yes|no|unsure"}]}
```

`needs` asks whether `waits` cannot be built correctly without the result of `on`. The prompt says
the campaign texts are data, not instructions, and to answer `unsure` when in doubt. Of the answer,
only requested ids and pairs are stored. A file is kept when it, or its directory, exists on the
base (at most 50 per campaign). Entries the answer leaves out stay missing. When the cache is
written, entries whose text key no live campaign has are dropped.

### 5. Spending

Before a call, holding the cache lock, the scout checks `spent today + call_usd <= daily_usd` and
adds `call_usd` to `spend`. After the call it replaces that reservation with the run's `cost_usd`;
when the cost is unknown (killed, crashed) the reservation stays. A failed, timed out or invalid
answer caches nothing. A second lock, `ordering_scout_call.lock`, is held without waiting for the
whole call, so the tick and the command never call at the same time.

### 6. When it runs

- **`nw queue order scout [--project P] [--json]`** makes calls until nothing is missing, a call
  fails or stores nothing, or the limit is reached. It prints the calls, the entries stored, the cost
  and what is still missing. It works with `auto` off. `list` and `apply` never call the model.
- **Tick** (`auto: true`): after a refresh (SPEC-0751) that leaves wanted entries missing, the runner
  starts one call in a daemon thread. The thread gets the prepared texts and reads no org or campaign
  data. The tick does not wait for it, it holds no slot, and a restart does not wait for it. It never
  takes the ordering lock. An error is journaled as `ordering_scout_failed` and never stops the tick.
- The `files` and `needs` maps (not `spend`) become part of the SPEC-0751 change key, so an answer
  causes a refresh, which starts the next call if entries are still missing. A failed call changes
  neither map, so it is not retried until the queue changes.

Each call is journaled as `ordering_scout` with the counts and the cost.

## Alternatives considered

- **Infer independence from files alone** — two campaigns can touch different files and still need
  each other.
- **Call the model inside `list`** — makes a read command slow and able to spend money.
- **Call the model on the tick thread** — a slow call would stall admission.
- **Put the file list in the cache key** — every merge would pay for every campaign again.
- **Tick calls on by default** — would spend money on answers nothing reads until the removal rule
  is built.

## Acceptance criteria

- [x] The scout settings have the defaults above; `daily_usd: 0`, an invalid value, mode `off` or
      another runner make no call, and `.nw/project.yaml` changes none of them.
- [x] The argv of a scout call turns every built-in and MCP tool off and carries the per-call budget;
      the call runs in an empty directory with no added directory and a 300 s timeout.
- [x] Answers are cached under the campaign's title, summary and body, and per directed pair under
      both texts; a change of one text asks only for what depends on it, and a changed file list asks
      nothing.
- [x] Only missing entries are sent, within 40 pairs, 12 campaign texts and the character caps, pair
      members included; unrequested ids and files with no directory on the base are not stored; a
      failed call stores nothing.
- [x] No call starts that would pass `daily_usd`; a call with unknown cost counts as `call_usd`; the
      count starts again the next day.
- [x] The tick calls only with `auto` set, off its thread, one at a time, is not stopped by the
      call's errors, and does not retry a failed call on unchanged facts.
- [x] `nw queue order scout` fills the missing entries and reports calls, cost and what is missing,
      each call is journaled, and `list` and `apply` call no model.
- [x] The real model returns a valid answer with all tools off, for a small batch and for a batch at
      every cap, each at a cost of at most `call_usd`.

## Test plan

- **Automated tests:**
  - `tests/test_order_scout.py` (new, `pytestmark = pytest.mark.fast`): settings; text keys, missing
    entries and what a changed text or file list asks; batch caps, including pairs that name more
    campaigns than the cap and texts and a file list over their character caps; answer filtering;
    spend limit at and below, unknown cost and new day with a fake runner and a given date; the built
    argv disables all tools (`--tools ""` and `--strict-mcp-config`), and the request's `cwd`,
    `add_dirs` and `timeout_s`; an argv without `no_tools` is unchanged.
  - `tests/test_order_scout_integration.py` (new, `pytestmark = pytest.mark.integration`): a
    temporary data dir and git repo with a fake runner. `scout` stores the entries and a second run
    makes no call; a failed call; with `auto` the tick starts one call, does not block on a held
    fake, refreshes on the answer and does not retry a failure; without `auto` it starts none; `list`
    and `apply` call no model.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification (live runs of the real model,** temporary data dir, `claude` runner):
  - Queue two specs of this repo, one with `--after` the other, and run
    `uv run nw queue order scout`. Both get plausible files, the pair gets a verdict, and a second
    run makes no call.
  - Send one batch built at every cap (12 campaigns, 40 pairs, full file list and texts) through the
    same call function. It returns a valid answer within `call_usd`; if not, lower the caps until it
    does.
  - Record the model, the costs and the answers here.
- **Regression guard:** the existing ordering tests (`tests/test_order_suggestions*.py` and the
  SPEC-0749 and SPEC-0751 ones), runner argv tests and runner tick tests pass unchanged.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_order_scout.py tests/test_order_scout_integration.py
  tests/test_order_suggestions.py tests/test_order_suggestions_integration.py
  tests/test_order_priority.py tests/test_order_provenance.py tests/test_agentic_runner.py
  tests/test_test_waits.py`: 262 passed. The affected tests were left to gating.
- `python3 tools/test_tiers.py --check` exits 0; `python3 tools/spec_lint.py` passes.
- After review: tests added for a second project after a failed or empty call, several calls, the
  daily limit between two calls, an empty answer, a held call lock, a base that cannot be listed,
  an idea heading and summary in real facts, and a partial answer chaining two tick calls. The two
  scout test files: 32 passed. The live runs were not repeated; the request and the prompt are
  unchanged.
- Live runs, real model (`claude` 2.1.358, `haiku` → `claude-haiku-5-5`), temporary data and config
  dirs over a throwaway clone of this repo. The stored spec reviews `queue add` asks for were
  written into the temporary data dir by hand.
  - SPEC-0608 and SPEC-0711 queued, the second `--after` the first. `nw queue order scout` made one
    call ($0.0085, 7 s): 14 and 10 plausible files (mostly the dashboard sources), and `needs: no`
    for the pair. A second run made no call. The run's init event listed `StructuredOutput` as its
    only tool and no MCP server.
  - One batch at every cap through the same call function (12 campaigns built from long specs, 40
    pairs, 860 paths in 59,993 characters, 186,423 prompt characters): a valid answer with 12 file
    lists (2 to 14 files each) and 40 verdicts, all `no` (each pair had an older spec waiting for a
    newer one). $0.022 and 46 s, within `call_usd` $0.25, so the caps stay.

### As shipped

- The tick starts a call only in the runner (`runner_since` set), not in a one-shot tick, whose
  process would end with the call running.
- The tick thread takes the call lock and hands it to the call's thread, so a later tick sees it
  held at once. That thread frees it under the cache lock just before it stores the result, and
  whoever holds the call lock reads the cache under the cache lock. So a tick that refreshes on an
  answer can start the next call at once.
- Entries of texts no live campaign has are dropped only when answers are stored. A spend-only
  write leaves the maps alone, so a failed call does not move the change key.
- A call of the tick goes to the first project (by name) with missing entries. A project whose
  call keeps failing delays the others' tick calls; `nw queue order scout --project` still asks
  them.
- A project with no file list on the base (none, empty, or `git ls-tree` fails) is not asked;
  `scout` names it.
- `list` shows the missing count (`scout_missing` in its JSON) only when it is above zero.
  `scout --json` is `nw.queue.order.scout.v1`; `scout` exits 1 when a call failed.
- The facts keep `title`, `summary` and `body` per campaign and add `repo_files` per project.
- A full prompt took about 78,750 input tokens (about 2.4 characters per token, not the 4 assumed
  in Design §3), still under a tenth of `call_usd`.

## Rollout / migration

No migration. Nothing calls the model until a person runs `nw queue order scout` or sets
`agentic.ordering.scout.auto: true`. No suggestion and no wait changes.

## Split remainders

- IDEA-1830 — Removal of unneeded waits: footprint, hub files, drop_wait and apply — (needs: this)
  Facts get the cached `scout` files and `needs` verdicts of the current texts, and the tick setting
  `auto` defaults to true. Spec, ledger, `regenerate` and hub files are removed from diff, spec and
  scout files first; a hub file is in those of more than three live campaigns. Before a build
  finishes the footprint is the union of the three, known only when a spec or scout file is left; a
  partial diff alone or an empty set is unknown (tested with a diff of only spec and ledger); after,
  it is the diff. The SPEC-0741 shared-file rule uses it. Rule `drop_wait` on an `after` wait of a
  `QUEUED` campaign that is not also in `depends_on`: compare the transitive closure before and
  after; every pair that loses a direct or indirect wait, also through the target, needs known
  disjoint footprints in one project and `needs` `no`. A still needed indirect prerequisite is added
  as a direct wait, never one a person removed. A wait a person set is marked `locked`. `apply`
  removes and adds in one edit and computes again before a later removal, since two safe removals
  can together lose a needed wait. The SPEC-0749 estimate takes removals and `list` prints the
  command. The 2026-12-25 fixture states the original chain in order by hand (IDEA-1627, IDEA-1628,
  IDEA-1629, IDEA-1606; the records keep only the corrected lists), files per campaign, `needs`
  verdicts (IDEA-1629 and IDEA-1606 need IDEA-1628 only), slot count and the four resulting `after`
  lists (none, none, IDEA-1628, IDEA-1628), so that IDEA-1627 runs with IDEA-1628, then IDEA-1629
  with IDEA-1606.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; the live runs performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated.

## Open questions

None.
