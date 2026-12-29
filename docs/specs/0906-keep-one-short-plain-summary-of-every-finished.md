---
id: SPEC-0906
title: Keep one short plain summary of every finished item
short_title: "A short summary per finished item"
status: proposed
owner: user
created: 2026-12-29
source_idea: IDEA-2268
parent: none
kind: feature
---

## Context

After a night of queue work the number of merged items is too large to follow. IDEA-2261 (approved
by the human, ESC-0151) answers this in two steps: one short summary per finished item, then a
story for a time window written from those summaries. This spec is the first step. Today nothing
stores a plain-language account of what a merged item changed.

A test on 317 + 70 items showed that Haiku writes such summaries well, with four traps: items
without a spec have too little text; without how a stop ended, a finished item reads as still open;
a batch can return ids that differ from the ones given; and picking "the first matching file" can
read the wrong spec.

## Goals / Non-goals

**Goals**
- One summary per merged item, written once and kept: what was wrong or missing, what is different
  now, whether the owner would notice, and trouble on the way.
- Past items on request. No delay to other work. Cost recorded.
- Readable per project with a command and `--json`.

**Non-goals**
- The story, the story page, the main-page line and their counts (IDEA-2261).
- Any judgement of the work: the summary only retells what nw already has.
- Commits that never went through the queue: they are not items.
- Sources outside nw's records, the project's spec and ideas, and the item's own commits.

## Decision

A new module, `item_summaries`, inside the queue. An **item** is a campaign in state `MERGED`, of
any kind (spec, idea, merge request, red-base fix). The long-running runner starts, without waiting
for it, a small Haiku call for a batch of merged items that have no summary. The answer is checked
by code and stored once in the item's own folder. It takes no agent slot, starts nothing during a
usage limit and stays under a daily spending limit. `nw queue summaries` reads the summaries and
`nw queue summaries write` catches up past items.

## Design

```nw-picture
part: Queue
pictures:
  - type: design change
    title: A small model sums up newly merged items, and nw keeps each summary
    inside: Queue
    parts:
      - {name: Queue, mark: changed, says: Starts it and does not wait}
      - {name: Item summaries, mark: new, says: "Writes, checks and keeps each summary", file: item_summaries.py}
      - {name: Command line and terminal app, mark: changed, says: Shows them and catches up past items, file: cli_summaries.py}
      - {name: Ideas and specs}
      - {name: Your repositories}
      - {name: Launcher}
    links:
      - [Queue, Item summaries, starts]
      - [Command line and terminal app, Item summaries, reads and asks]
      - [Item summaries, Ideas and specs, reads]
      - [Item summaries, Your repositories, reads the change]
      - [Item summaries, Launcher, asks Haiku]
```

### Which items

Items are the campaigns with state `MERGED` (`store.list_campaigns(include_terminal=True)`). A
handed-off item counts once it reaches `MERGED`. The merge time is `close.merged_at`, else the time
of the ledger's last transition to `MERGED`. The project is the campaign's `project`. Automatic
writing covers items merged in the last 7 days that have no summary, so first use catches up those
7 days; older items are written only on request.

### What the model is given

Per item, each part clipped to a fixed length (at most 2000 characters each):

- **id:** the campaign id.
- **title:** the idea's title; without an idea, the spec title; without either, the subject of the
  item's first commit.
- **spec** (when the item has one): the Context, Decision and As shipped sections of the file at the
  item's recorded `spec.rel_path`, as committed at `close.merged_sha` in `repo.root`. The file is
  never found by number or pattern. No Context or Decision text counts as no spec.
- **change** (when there is no spec, or the file cannot be read): the commit messages and the
  `git diff --stat` summary of the item's change. Range: `M^1..M` when `M = close.merged_sha` is a
  merge commit; else `repo.base_sha_at_open..repo.head` when both resolve; else `M` alone.
- **stops:** from the item's ledger, each `park` event with its reason and detail **and how it
  ended** (the following `resume` event or transition out of `PARKED`, with its note), followed by
  the sentence that the item then finished and merged.

An item with neither spec text nor a readable change is not sent; it is stored as `failed` with
that reason.

### The call

Built like the order scout's (`agentic/ordering_scout.py`): a read-only run with no tools, in an
empty directory, with a JSON schema for the answer, on the Claude runner (`NW_AGENTIC_RUNNER`
overrides it, as there). At most 10 items per call. The instructions say: only retell the given
text, never judge or advise; plain American English; no file names, code names or item ids; return
each id exactly as given; `before` at most 20 words, `now` at most 25 words, `noticeable` a yes/no
for whether the owner would notice the change in use, `trouble` at most 25 words on what stopped
the item and how that ended. The given texts are marked as data, not instructions.

### Checking and keeping

- An answer entry is used only when its id equals, character for character, an id of that batch and
  appears once. Others are discarded; there is no prefix or fuzzy match.
- A text is refused when it is empty (`before`, `now`; `trouble` when the item had stops), over its
  word limit, or holds a code-like token: a backtick, `_`, `()`, a path (`word/word.ext` or two or
  more `/`), a file name with a code or document extension, or a `SPEC-`, `IDEA-`, `ESC-` or
  campaign id.
- For an item with no stops nw sets `trouble` to `""` itself.
- A refused or missing item counts one attempt and is asked again in a later call. After 2 attempts
  it is `failed` and asked again only with `write --retry`. A call that fails as a whole (error,
  timeout, usage limit) counts no attempt.

Each item's record is `summary.json` in its campaign folder, written atomically:
`schema` (`nw.item_summary.v1`), `status` (`ok` | `failed`), `campaign`, `project`, `kind`,
`idea`, `spec`, `merged_at`, `title`, `before`, `now`, `noticeable`, `trouble`, `model`, `run`,
`cost_usd` (the call's cost divided by the items sent), `attempts`, `problem`, `written_at`.
A record with status `ok` is never rewritten.

### When it runs, limits and cost

- `item_summaries.on_tick` is called from the long-running runner's tick (beside `_suggest_tick` in
  `agentic/queue.py`), at most once a minute. It starts one call in a daemon thread and returns; it
  never raises into the tick. One call at a time, shared with the `write` command (a lock from
  `metered`). After a failed call the automatic path waits 15 minutes.
- No call starts while `persona_gate.backoff_until` or `persona_gate.usage_until` is set, or while
  `usage_limits.read_periods` shows an unended limit on the Claude backend that covers Haiku. The
  call's result is passed to `usage_limits.note_run`.
- Settings under `agentic.item_summaries`: `auto` (default `true`), `model` (`haiku`), `daily_usd`
  (1.00), `call_usd` (0.10). An unknown key or bad value is reported as a problem, as for the
  scout. Spending uses `metered.reserve` / `metered.settle`; an unknown cost counts as `call_usd`.
- Every call is journaled as `item_summaries` with project, item ids, written and refused counts,
  cost, status and error.

### Commands

- `nw queue summaries [--project P] [--since DAYS] [--json]`: newest first, grouped by project,
  default 7 days; lists items with no summary yet and failed ones. It never calls a model. JSON:
  `{schema: "nw.item_summaries.v1", items: [record…], missing: [campaign…], failed: [record…]}`.
- `nw queue summaries write [--project P] [--since DAYS] [--retry] [--json]`: calls until nothing in
  the window is missing, the daily limit is reached, a usage limit holds or a call fails; reports
  calls, items written, cost and why it stopped. It works with `auto: false`.

A new `agentic/cli_summaries.py` attaches both to the queue command group, like `cli_ordering.py`.

### Map changes

- `Item summaries`: Keeps a short plain summary of every merged item (new part, in `Queue`; owns
  `src/nightwright/agentic/item_summaries.py`; uses `Ideas and specs: reads`,
  `Your repositories: reads the change`, `Launcher: starts a call`). `Queue` and
  `Command line and terminal app` use it.
- `_records.yaml`: add the record `Item summary` (where: `in the item's folder`; fields:
  `before and now`, `whether you would notice`, `trouble on the way`, `model and cost`), the link
  `[Queue item, Item summary, has one]`, and its place in `rows`.

## Alternatives considered

- **Write during the merge step** — would delay the merge and lose the batch; rejected.
- **A queue step holding an agent slot** — a few cents of work must not displace a campaign.
- **One store file per project** — the item's folder already holds its records, and one file per
  item needs no merging of writes.

## Acceptance criteria

- [ ] A merged item without a summary gets `summary.json` with the fields above from the runner's
  tick; the tick returns without waiting for the call and no agent slot is taken.
- [ ] An item with status `ok` is never sent or rewritten again, by the tick or by `write`
  (with or without `--retry`).
- [ ] Items merged more than 7 days ago are not written automatically; `write --since` writes them.
- [ ] A spec item sends Context, Decision and As shipped of the file at its recorded path, also when
  another file in the folder has the same number.
- [ ] An item without a spec sends its commit messages and diff summary.
- [ ] Every stop sent carries how it ended and that the item merged.
- [ ] A returned id that is longer, shorter or otherwise different from the given one stores nothing
  for any item under it.
- [ ] Texts over their word limit or holding a code-like token are not stored; the second refusal
  gives `failed`, and only `write --retry` asks again.
- [ ] An item without stops has `trouble` equal to `""`.
- [ ] No call starts during a rate-limit backoff, a usage pause or an open usage limit covering
  Haiku, or when `daily_usd` would be passed.
- [ ] Each call is journaled with its cost and each stored record carries its share.
- [ ] A failing or timed-out call stores no summary, counts no attempt and never fails the tick.
- [ ] `nw queue summaries` and `--json` show the records, missing and failed items, filtered by
  `--project` and `--since`, without calling a model.
- [ ] The system map and `_records.yaml` hold the changes above and `python3 tools/system_map.py`
  exits 0.
- [ ] (post-merge) Real Haiku calls produce summaries for merged items that read as plain English
  and match their items. Check: run `nw queue summaries --project Meta-Tools --json` and compare
  three `ok` records with their specs or commits; with no `ok` record yet there is no data.

## Test plan

- **Automated tests:** new `tests/test_item_summaries.py`, one module marker
  `pytestmark = pytest.mark.fast`, with the fake runner, a temporary data dir and a temporary git
  repository. It covers each pre-merge criterion: record contents; tick starts and does not wait;
  write-once; the 7-day window; recorded spec path beside a same-numbered file; merge-commit,
  base-to-head and single-commit ranges; stops with their endings; changed, duplicate and missing
  ids; each refusal rule, attempts and `--retry`; no-stop `trouble`; the three usage holds and the
  daily limit; journal and cost shares; failed and timed-out calls; bad settings; both commands and
  their JSON.
- **Tiers and map:** `python3 tools/test_tiers.py --check` and `python3 tools/system_map.py` exit 0.
- **Manual verification:** none before merge; the real-model check is the post-merge criterion.
- **Regression guard:** the project's gates pass.

## Rollout / migration

No migration. After the restart that loads the code, the runner catches up the last 7 days in
batches under the daily limit. `agentic.item_summaries.auto: false` stops automatic writing.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
