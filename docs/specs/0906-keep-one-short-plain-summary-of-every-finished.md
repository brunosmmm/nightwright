---
id: SPEC-0906
title: Write and read a short plain summary of merged items on request
short_title: "Summaries of merged items, on request"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2268
parent: none
kind: feature
---

## Context

After a night of queue work the number of merged items is too large to follow. IDEA-2261 (approved
by the human, ESC-0151) answers this in two steps: one short summary per finished item, then a
story for a time window written from those summaries. This spec is the first part of the first
step: writing and reading the summaries when asked. Writing them by itself as items merge is under
*Split remainders*. Today nothing stores a plain-language account of what a merged item changed.

A test on 317 + 70 items showed that Haiku writes such summaries well, with four traps: items
without a spec have too little text; without how a stop ended, a finished item reads as still open;
a batch can return ids that differ from the ones given; and picking "the first matching file" can
read the wrong spec.

## Goals / Non-goals

**Goals**
- One summary per merged item, written once and kept: what was wrong or missing, what is different
  now, whether the owner would notice, and trouble on the way.
- Past items on request. Cost recorded.
- Readable per project with a command and `--json`.

**Non-goals**
- The story, the story page, the main-page line and their counts (IDEA-2261).
- Any judgement of the work: the summary only retells what nw already has.
- Commits that never went through the queue: they are not items.
- Sources outside nw's records, the project's spec and ideas, and the item's own commits.

## Decision

A new module, `item_summaries`, inside the queue. An **item** is a campaign in state `MERGED`, of
any kind (spec, idea, merge request, red-base fix). `nw queue summaries write` sends merged items
that have no summary to Haiku in small batches. The answer is checked by code and stored once in
the item's own folder. No call starts during a usage limit, and spending stays under a daily limit.
`nw queue summaries` reads the summaries.

## Design

```nw-picture
part: Queue
pictures:
  - type: design change
    title: On request, a small model sums up merged items, and nw keeps them
    inside: system
    parts:
      - {name: Item summaries, mark: new, says: "Writes, checks and keeps each summary", file: item_summaries.py}
      - {name: Command line and terminal app, mark: changed, says: Shows them and writes them when asked, file: cli_summaries.py}
      - {name: Ideas and specs}
      - {name: Your repositories}
      - {name: Launcher}
    links:
      - [Command line and terminal app, Item summaries, reads and asks]
      - [Item summaries, Ideas and specs, reads]
      - [Item summaries, Your repositories, reads the change]
      - [Item summaries, Launcher, asks Haiku]
```

### Which items

Items are the campaigns with state `MERGED` (`store.list_campaigns(include_terminal=True)`). A
handed-off item counts once it reaches `MERGED`. The merge time is `close.merged_at`, else the time
of the ledger's last transition to `MERGED`. The project is the campaign's `project`.

When `close.merged_sha` does not resolve in `repo.root` (a pull request merge not fetched yet), the
item is skipped: nothing is stored, no attempt is counted, it stays missing and is tried again by a
later `write` (nw does not fetch for it).

### What the model is given

Per item, each part clipped to a fixed length (at most 2000 characters each):

- **id:** the campaign id.
- **title:** the idea's title; without an idea, the spec title; without either, the subject of the
  first commit of the item's range (below).
- **spec** (when the item has one): the Context, Decision and As shipped sections of the file at the
  item's recorded `spec.rel_path`, as committed at `close.merged_sha` in `repo.root`. The file is
  never found by number or pattern. No Context or Decision text counts as no spec.
- **change** (when there is no spec, or the file cannot be read): the commit messages and the
  `git diff --stat` summary of the item's range.
  Range: for a local merge, `close.target_sha..close.merged_sha`; for a pull request merge
  (`close.mode` `pr` or `draft-pr`), the range `orders._pr_before` gives (merge commit, squash or
  rebase merge), with the item's branch as `orders._merged_paths` takes it. `repo.base_sha_at_open`
  and `repo.head` are not used. Without `target_sha`, `merged_sha` alone.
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
- A refused or missing item counts one attempt. After the first refusal or missing answer the
  record is `pending` with `attempts` 1 and the reason in `problem`; it is asked again by a later
  call of `write`, and `nw queue summaries` lists it under `missing`. After 2 attempts it is
  `failed` and is not asked again. `write --retry` sets a `failed` record back to `pending` with
  `attempts` 0.
- A call that fails as a whole (error, timeout, usage limit) stores nothing and counts no attempt.

Each item's record is `summary.json` in its campaign folder, written atomically:
`schema` (`nw.item_summary.v1`), `status` (`pending` | `ok` | `failed`), `campaign`, `project`,
`kind`, `idea`, `spec`, `merged_at`, `title`, `before`, `now`, `noticeable`, `trouble`, `model`,
`run`, `cost_usd` (the call's cost divided by the items sent), `attempts`, `problem`, `written_at`.
A record with status `ok` is never rewritten.

### Limits and cost

- One call at a time (a lock from `metered`).
- No call starts while `persona_gate.backoff_until` or `persona_gate.usage_until` is set, or while
  `usage_limits.read_periods` shows an unended limit on the Claude backend that covers Haiku. The
  call's result is passed to `usage_limits.note_run`.
- Settings under `agentic.item_summaries`: `model` (`haiku`), `daily_usd` (1.00), `call_usd`
  (0.10). An unknown key or bad value is reported as a problem, as for the scout. Spending uses
  `metered.reserve` / `metered.settle`; an unknown cost counts as `call_usd`.
- Every call is journaled as `item_summaries` with project, item ids, written and refused counts,
  cost, status and error.

### Commands

- `nw queue summaries [--project P] [--since DAYS] [--json]`: newest first, grouped by project,
  default 7 days; lists items with no summary yet and failed ones. It never calls a model. JSON:
  `{schema: "nw.item_summaries.v1", items: [record…], missing: [campaign…], failed: [record…]}`.
- `nw queue summaries write [--project P] [--since DAYS] [--retry] [--json]`: items merged in the
  last `DAYS` days (default 7). It calls until nothing in the window is left to send (skipped items
  aside), the daily limit is reached, a usage limit holds or a call fails; it reports calls, items
  written and skipped, cost and why it stopped.

A new `agentic/cli_summaries.py` attaches both to the queue command group, like `cli_ordering.py`.

### Map changes

- `Item summaries`: Keeps a short plain summary of merged items (new part, in `Queue`; owns
  `src/nightwright/agentic/item_summaries.py`; uses `Ideas and specs: reads`,
  `Your repositories: reads the change`, `Launcher: starts a call`).
  `Command line and terminal app` uses it.
- `_records.yaml`: add the record `Item summary` (where: `in the item's folder`; fields:
  `before and now`, `whether you would notice`, `trouble on the way`, `model and cost`), the link
  `[Queue item, Item summary, has one]`, and its place in `rows`.

## Alternatives considered

- **Write during the merge step** — would delay the merge and lose the batch; rejected.
- **A queue step holding an agent slot** — a few cents of work must not displace a campaign.
- **One store file per project** — the item's folder already holds its records, and one file per
  item needs no merging of writes.

## Acceptance criteria

- [x] `write` stores `summary.json` with the fields above for each merged item without one in the
  window (default 7 days, `--since` for older), filtered by `--project`; an `ok` record is never
  sent or rewritten again, also with `--retry`.
- [x] A spec item sends Context, Decision and As shipped of the file at its recorded path (also when
  another file has the same number); an item without a spec sends the commit messages and diff
  summary of the range above, and no other item's commits.
- [x] Every stop sent carries how it ended and that the item merged; an item without stops has
  `trouble` equal to `""`.
- [x] A returned id that differs in any way from the given one stores no summary under it.
- [x] Texts over their word limit or holding a code-like token are not stored. The first refusal or
  missing answer gives `pending`, the second `failed`, and only `write --retry` asks a `failed`
  item again.
- [x] A failed or timed-out call stores nothing and counts no attempt; an item whose `merged_sha`
  does not resolve stores nothing, counts no attempt and is sent by a later `write` once it does.
- [x] No call starts during a rate-limit backoff, a usage pause or an open usage limit covering
  Haiku, or when `daily_usd` would be passed. Each call made is journaled with its cost and each
  stored record carries its share.
- [x] `nw queue summaries` and `--json` show the records, missing and failed items, filtered by
  `--project` and `--since`, without calling a model.
- [x] The system map and `_records.yaml` hold the changes above and `python3 tools/system_map.py`
  exits 0.
- [ ] (post-merge) Real Haiku calls produce summaries for merged items that read as plain English
  and match their items. Check: run `nw queue summaries --project Meta-Tools --json` and compare
  three `ok` records with their specs or commits; with no `ok` record yet there is no data.

## Test plan

- **Automated tests:** new `tests/test_item_summaries.py`, one module marker
  `pytestmark = pytest.mark.fast`, with the fake runner, a temporary data dir and a temporary git
  repository. It covers each pre-merge criterion: record contents, write-once, window and project
  filters; recorded spec path beside a same-numbered file; ranges for a fast-forward merge after a
  rebase onto another item's commits (that item's messages are not sent), pull request
  merge-commit, squash and rebase merges, and a record without `target_sha`; an unresolved
  `merged_sha` and its later retry; stops with their endings and no-stop `trouble`; changed,
  duplicate and missing ids; each refusal rule, `pending`, `failed` and `--retry`; the three usage
  holds and the daily limit; journal and cost shares; failed and timed-out calls; bad settings;
  both commands and their JSON.
- **Tiers and map:** `python3 tools/test_tiers.py --check` and `python3 tools/system_map.py` exit 0.
- **Manual verification:** none before merge; the real-model check is the post-merge criterion.
- **Regression guard:** the project's gates pass.

### Test record (2026-12-29)

`tests/test_item_summaries.py` and `tests/test_system_map.py` pass. On a worker (`nw gate test`),
passed: `tests/test_dashboard_layout.py -k "repositorys_map or stored_data"`.
`python3 tools/test_tiers.py --check` and `python3 tools/system_map.py` exit 0. The affected tests
were left to gating.

One real Haiku call through the module, with made-up item text and a temporary data folder, stored
an `ok` record in plain English (cost $0.0012). It used no real merged item, so the post-merge
criterion stays open.

- AC1: tests/test_item_summaries.py::test_write_stores_every_field_and_never_asks_an_ok_item_again,
  ::test_window_project_and_state_choose_the_items,
  ::test_without_merged_at_the_ledger_transition_dates_the_merge,
  ::test_write_command_passes_retry_project_and_since_on
- AC2: tests/test_item_summaries.py::test_a_spec_item_sends_the_sections_of_the_recorded_file_as_merged,
  ::test_a_spec_without_context_or_decision_sends_the_change,
  ::test_a_fast_forward_after_a_rebase_sends_no_other_items_commits,
  ::test_pull_request_ranges_hold_only_the_items_own_commits (`pr` and `draft-pr`),
  ::test_a_local_record_without_target_sends_the_merged_commit_alone
- AC3: tests/test_item_summaries.py::test_every_stop_is_sent_with_how_it_ended_and_that_the_item_merged,
  ::test_no_stop_means_empty_trouble_whatever_the_answer_says,
  ::test_many_long_stops_are_cut_by_whole_stops, ::test_one_long_stop_has_its_detail_and_note_cut
- AC4: tests/test_item_summaries.py::test_an_id_that_differs_in_any_way_stores_no_summary, ::test_a_duplicate_id_is_discarded
- AC5: tests/test_item_summaries.py::test_word_limits, ::test_code_like_tokens_are_refused,
  ::test_refused_texts_are_not_stored_then_failed_and_only_retry_asks_again,
  ::test_write_command_passes_retry_project_and_since_on
- AC6: tests/test_item_summaries.py::test_a_failed_call_stores_nothing_and_counts_no_attempt,
  ::test_an_unfetched_merge_commit_is_skipped_and_sent_once_it_resolves
- AC7: tests/test_item_summaries.py::test_no_call_starts_while_a_limit_holds, ::test_the_daily_limit_stops_the_calls,
  ::test_a_limit_that_appears_during_a_call_stops_the_next_one,
  ::test_at_most_ten_items_a_call_per_project_each_once_a_write (journal and cost shares)
- AC8: tests/test_item_summaries.py::test_list_shows_records_missing_and_failed_without_a_call
- AC9: tests/test_system_map.py::test_own_map_loads_and_holds_the_named_parts,
  ::test_the_repositorys_own_list_of_records; `python3 tools/system_map.py`

### As shipped

Built to the Design, with these choices where it left room:

- The spend per local day is in `<data_dir>/item_summaries.json`, written under
  `item_summaries.lock`. `item_summaries_call.lock` is held for a whole `write`. Run folders are
  under `<data_dir>/item_summaries_runs/`.
- One `write` sends each item at most once, so a refused item stays `pending` until a later
  `write` asks it again.
- The 2000-character limit applies to each spec section, to the commit messages and to the diff
  summary separately. Each stop's detail and note are cut to 300 characters; when the stops still
  pass 2000, the oldest are left out whole.
- An item with no recorded merged commit, or nothing readable, is `failed` with 0 attempts.
- `write --json` has schema `nw.item_summaries.write.v1`. The list JSON gets a `problems` key only
  when the settings are invalid.
- `_records.yaml` has no `Item summary` record, link or place of its own, unlike Map changes. The
  list holds at most 24 records (SPEC-0808) and SPEC-0901's `Dry project note`, merged first, took
  the last place. What a summary stores, and the day's spend, are three fields of `Queue item`.
- `Item summaries` also has a place in the map's `Agent runs` view, where it shows because it uses
  `Launcher`; without one an arrow there crossed a box.
- `summaries write` is a guarded command of the conductor role, like `queue order scout`: a session
  that lost the role is refused it. Reading stays open
  (tests/test_conductor_role.py::test_the_old_holder_is_refused_a_summary_write).

## Rollout / migration

No migration. Nothing is written until `nw queue summaries write` is run; its default window
catches up the last 7 days in batches under the daily limit.

## Split remainders

- IDEA-2302 — Summarize newly merged items automatically — the long-running runner's tick (`on_tick`) starts the call in a daemon thread that never delays the tick and takes no agent slot, at most one call a minute, for items merged in the last 7 days; a 15-minute wait after a failed call; an `agentic.item_summaries.auto` setting; the same usage holds, daily limit and cost record; the map link `Queue` uses `Item summaries` (needs: this)

## Post-merge checks

- AC10 — pending — IDEA-2268-20261229-ef59 — run `nw queue summaries --project Meta-Tools --json` and compare three `ok` records with their specs or commits; with no `ok` record yet there is no data.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
