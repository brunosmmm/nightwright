---
id: SPEC-0829
title: "Suggest what to queue when the system is idle"
short_title: "Suggest work when idle"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2020
parent: SPEC-0651
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling, backlog]
depends_on: [SPEC-0356, SPEC-0757]
---

## Context

In long sessions many ideas are filed and then lost from sight. On 2026-12-28 there were 874 open
ideas: 431 review leftovers, 30 post-merge checks and 413 real ideas. 388 of the 413 were over 30
days old, and several of the old ones looked already built. So the main risk of any suggestion is
offering work that is done.

`nw queue unqueued` ([SPEC-0356](./0356-queue-visibility-cli-lists-graph-unqueued.md)) lists what
could be queued, but it leaves out ideas in state `IDEA`, ranks nothing and does not ask whether
the work still exists. The order scout ([SPEC-0757](./0757-order-scout-and-removal-of-unneeded-waits.md),
`agentic/ordering_scout.py`) already runs a cached read-only model pass under a daily limit.

## Goals / Non-goals

**Goals**
- When the system is idle, nw holds a short list of backlog work worth queuing, with the facts that
  ranked each entry.
- No idea is offered as work before it was compared with the current code and specs.
- Spending is bounded per day and happens only while idle.

**Non-goals**
- Queuing anything without a person. No setting turns that on.
- Running post-merge checks (IDEA-2017).
- Reordering what is already queued ([SPEC-0741](./0741-queue-order-suggestions-from-known-facts-in-the.md),
  [SPEC-0809](./0809-automatic-reordering-with-undo.md)).
- Review leftovers: this spec never lists them. Offering them as a clean-up is a split remainder.

## Decision

A new read-only command, `nw queue suggest`, lists at most five suggestions from the unqueued
backlog, ranked by plain facts. The long-running runner, after the system has been idle for 10
minutes, has a read-only agent compare one candidate at a time with the code and specs on the base,
under a daily limit (default 2 USD). Only candidates judged still wanted or partly built are offered
as work; already built ones are offered for closing. A person queues, closes or hides; nw does none
of these by itself.

## Design

### 1. Modules

- `agentic/suggest.py`: idle clock, candidates, ranking, limits, hides, the store and the tick hook.
- `agentic/suggest_check.py`: the check call and its answer.
- `agentic/cli_suggest.py`: the `nw queue suggest` group, registered on the queue group as
  `cli_ordering.py` is.
- `agentic/runner.py`: `RunRequest` gets a field `tools` (default empty). When set, `build_argv`
  adds `--tools Read,Grep,Glob --strict-mcp-config` (the names it holds). The check sets it, with
  `read_only=True`. Other requests build the same argv as before. `allowed_tools` only grants
  permission and `no_tools` removes every tool, so neither can limit the tool set.

The lock, spend reservation and cost replacement of `ordering_scout.py` (`_flock`, `_reserve`,
`_record`) are moved into helpers that take the file names, and both modules use them. The scout's
behavior does not change.

### 2. Settings

`agentic.suggest`, read from the user config only:

| Key | Default | Meaning |
|---|---|---|
| `model` | `sonnet` | model of a check |
| `daily_usd` | `2.0` | most spent per local day; `0` turns checking off |
| `call_usd` | `0.5` | budget of one check |
| `projects` | `{}` | project name to `on` or `off` |

A project is suggested for when a campaign of it (terminal ones included) has an `updated_at` within
the last 30 days, or when `projects` says `on`. `off` always excludes it. `--project P` filters the
result and does not override this rule; the command says why a named project is excluded. Checks use
the runner `claude` (or the test fake). An invalid value or another runner turns checking off and is
reported.

### 3. Store

`<data_dir>/queue_suggestions.json` (`nw.queue.suggest_store.v1`), written atomically under
`queue_suggestions.lock`: `checks`, `hidden`, `spend`, and `idle` (`since`, `seen_at`). A file that
cannot be parsed is never overwritten; checking stops and the command names it. This is not the
order record of `ordering_store.py`, only the same pattern.

### 4. Idle

The system is **busy** when any of these holds: no campaign slot is free (`queue.slot_counts`); a
`QUEUED` campaign could be admitted now (prerequisites met, no hold); a campaign is `WAITING` for a
slot; or the queue is paused. Otherwise it is free. The runner tick keeps `idle.since`: set at the
first free tick, cleared on a busy one, and restarted when `seen_at` is more than 5 minutes old (no
runner watched). The system is **idle** when it is free and `since` is at least 10 minutes old.

### 5. Candidates

`queue.unqueued_view` gets a parameter for the idea states it lists; `nw queue unqueued` keeps its
output. A candidate is:

- an idea in state `IDEA` or `INCUBATE`, or an accepted spec (its source idea is folded into its
  row);
- with no campaign, live or past (rows with a `previous_campaign` are left out);
- with no unmet `depends_on`;
- not blocked by a `needs:` note (below);
- not an accepted spec whose source idea is closed (`DONE`, `DROPPED` or `RESEARCHED`);
- with no open question for the human on the idea (`explore.open_question_counts`);
- in a suggested-for project.

An idea is also left out when its own summary, or a split remainder line that names it, holds
`(needs: …)` naming an idea or spec that is not done. A `needs:` note that names no id (such as
`this`) means the spec that holds the line; for a summary that is the spec of its
`Split from SPEC-NNNN`. The title of another line of the section means that line's idea or spec,
and is unmet while the line names none. `(needs: none)` blocks nothing. A spec is done when its
status is `done`; an idea when it is `DONE` or every spec with it as `source_idea` (at least one) is
`done`.

`followups.follow_up_kind` decides the automatic ones. `post-merge check` and `review follow-up` are
left out. A failed post-merge check and a repeated-failure bug are ordinary bug candidates.

### 6. The check

One `RunRequest` per candidate, persona `backlog-checker` (prompt in the module):

- `cwd` is a detached checkout of the project's base tip under
  `<data_dir>/suggest_runs/checkout/<project>`, refreshed when the base moves. A person's checkout
  is never used.
- `read_only=True`, `tools=("Read", "Grep", "Glob")` (§1: no other built-in tool and no MCP
  server), `permission_mode="dontAsk"`, `timeout_s=600`, `max_budget_usd=call_usd`, `add_dirs=()`.
- The prompt holds the candidate's title, summary and body, marked as data and not instructions, and
  the newest commit subjects on the base with their short ids (at most 500 lines and 30,000
  characters).

The answer:

```json
{"verdict": "still_wanted|already_built|partly_built|unclear",
 "evidence": "…", "built_by": ["SPEC-0123", "1a2b3c4"], "files": ["src/a.py"],
 "size": "xs|s|m|l"}
```

`already_built` counts only when at least one `built_by` entry is a commit on the base, or a spec
other than the candidate whose status on the base is `done`; otherwise it is stored as `unclear`. An
answer with empty evidence is invalid. The agent is told to answer `unclear` when in doubt, and
`already_built` only when it saw the behavior in the code, not only in a spec that was never built.
A project with no resolvable repository is not checked and is named in the problems.

**Cache.** A check is stored with a key of the candidate's title, summary and body, and the git blob
id (or "absent") on the base of every path named in that text or in the answer's `files`. It is
fresh while the text key and all these ids are unchanged; only then is it used. A failed, timed out
or invalid check stores no verdict, and that candidate is not tried again the same day.

### 7. Running it

`suggest.on_tick` is called from `queue.tick` beside `ordering_store.on_tick`, only in the
long-running runner. It updates the idle clock and, when idle and `daily_usd` allows another
`call_usd`, starts one daemon thread that gathers the candidates and makes one check. A call lock
allows one at a time, and a thread is started at most once a minute. The check holds no campaign
slot, a restart does not wait for it, and no new check starts once the system is busy. Errors are
journaled (`suggest_failed`) and never stop the tick. Each check is journaled (`suggest_check`) with
candidate, verdict and cost.

The thread checks the first unchecked candidate in rank order that could still enter the shown list.
When the list already holds five entries that all rank above every unchecked candidate, or no such
candidate can fit under the per-project limit, nothing is spent.

### 8. Ranking and limits

Candidates are compared by these facts in order; there is no score:

1. **Bug:** a repeating failure or failed post-merge check, then any other idea of kind `bug`, then
   the rest.
2. **Unblocks:** the number of open items that wait for it (unfinished specs naming it in
   `depends_on`, live campaigns with it in `after`, remainder lines that need it); more first.
3. **Finishes an epic:** it is the only unfinished child, idea or remainder of an open epic.
4. **Priority set by a person:** the idea's org priority, `A`, `B`, `C`, none.
5. **Size:** the spec's `size:`, else the check's estimate (shown as an estimate), else `m`; smaller
   first.

Ties go to the older item. The facts that apply are the entry's `reasons`. At most five entries, at
most three per project, are shown: work (still wanted), work (partly built) and close (already
built). `unclear`, unchecked and stale candidates are not listed; their counts are.

### 9. Command

- `nw queue suggest [--project P] [--json]` makes no model call and writes nothing, to the queue or
  elsewhere. It prints whether the system is idle (and since when, or why not), then each entry:
  key, project, title, reasons, verdict, evidence and the command a person runs next: `nw queue add
  ID` for work; `nw idea close IDEA-N --as drop --reason "already built: REF"` for close. For an
  accepted spec the close entry also says to set the spec's status by hand (`done`, `superseded` or
  `rejected`), since closing the idea does not change it; with no source idea that is all it says.
  It lists cached entries also while busy, so the last idle period's result stays readable. JSON is
  `nw.queue.suggest.v1`: `idle` (`idle`, `since`, `why`), `suggestions`, `counts` (`unchecked`,
  `unclear`, `hidden`) and `problems`.
- `nw queue suggest hide KEY` hides an entry for 14 days ("Not now"); `--never` hides it until its
  text changes; `unhide KEY` removes either.

`hide` and `unhide` are refused inside an agent run (`NW_PERSONA_RUN`). The store records who hid an
entry and when.

```nw-picture
part: Queue
pictures:
  - type: design change
    title: An idle queue now has backlog work checked, for a person to queue
    inside: Queue
    parts:
      - {name: Runner tick, mark: changed, says: Keeps the idle clock, file: queue.py}
      - {name: Work suggestions, mark: new, says: Ranks and checks unqueued work, file: suggest.py}
      - {name: Command line and terminal app, mark: changed, says: A person lists and hides, file: cli_suggest.py}
      - {name: Ideas and specs}
      - {name: Launcher, mark: changed, says: Limits a run to named file tools, file: runner.py}
    links:
      - [Runner tick, Work suggestions, calls]
      - [Command line and terminal app, Work suggestions, asks]
      - [Work suggestions, Ideas and specs, reads]
      - [Work suggestions, Launcher, starts a check]
```

### Map changes

- `Work suggestions`: Offers checked backlog work to a person when the queue is idle. New part,
  `in: Queue`, `owns: src/nightwright/agentic/suggest*.py`, uses `Ideas and specs` (reads) and
  `Launcher` (starts a check). `cli_suggest.py` is already covered by the command line's
  `agentic/cli*.py`.
- `_records.yaml`: new record `Work suggestion` (where: data folder; fields: verdict and evidence,
  hidden until and by whom, spend today), with the link `[Idea, Work suggestion, may be offered
  as]` and a place in the first row.

### As shipped (2026-12-28)

Built to the Design; the picture above holds. Where the Design left a point open:

- "The queue is paused" means the account usage pause or temp-disk pressure; there is no other
  queue-wide pause.
- The shared lock and spend helpers are in `agentic/metered.py`, used by the order scout too.
- A `needs:` note on the source idea of an accepted spec also leaves that spec out. An unclosed
  note is unmet. A note that names no id, in a summary with no `Split from`, blocks nothing.
- The command also names projects that cannot be checked (no repository, another runner).
- A tick that fails journals `suggest_failed` once until the error changes, not every tick.
- A check checkout whose git registration is gone is made again.
- `tests/test_system_map.py` lists the new part and record the Map changes add, and
  `tests/test_dashboard_layout.py` draws 10 stored-data boxes instead of 9 for that record.
- `hide` and `unhide` complete their KEY in the shell (listed and hidden keys), reading only.
- `nw queue suggest --json` writes its JSON with `click.echo`, as machine output, so
  `tests/test_rich_output_guard.py` lists it in `ALLOWED`.

## Alternatives considered

- **Show candidates unchecked, marked so** — most old ideas would be offered, built ones included.
- **Check the whole backlog at once** — hundreds of calls for entries nobody sees.
- **Call the model from `nw queue suggest`** — a read command that spends money while the system is
  busy.
- **A weighted score** — the idea asks for reasons a person can read.
- **Give the checker a shell to read git history** — more reach than a read-only check needs; the
  commit subjects are in the prompt.

## Acceptance criteria

- [x] `nw queue suggest` leaves the queue, the ideas, the specs and the store unchanged and calls no
      model; its text and `nw.queue.suggest.v1` JSON show the idle state, at most five entries with
      reasons, verdict, evidence and next command, the counts and the problems.
- [x] Idle needs 10 minutes of: a free campaign slot, no admissible `QUEUED` campaign, no `WAITING`
      campaign and no pause; any of these, or an unwatched gap over 5 minutes, restarts the clock.
- [x] Candidates are exactly those of §5: post-merge checks, review follow-ups, items with a past or
      live campaign, an unmet dependency or `needs:` note or an open question, and accepted specs of
      a closed source idea are absent; `nw queue unqueued` output is unchanged.
- [x] No unchecked, stale or `unclear` candidate is listed; `already_built` with no commit on the
      base and no `done` spec other than the candidate is treated as `unclear`; already built
      candidates appear only as close.
- [x] A check's argv carries `--tools Read,Grep,Glob` and `--strict-mcp-config`, it runs in a
      detached checkout of the base with the per-call budget and timeout, and the argv of other
      requests is unchanged.
- [x] A verdict is reused until the candidate's text or a named or cited file changes on the base.
- [x] No check starts while not idle or past `daily_usd`; a call of unknown cost counts as
      `call_usd`; `daily_usd: 0` makes none; a failed check is not retried that day; the tick does
      not wait for a check and survives its errors.
- [x] Order follows the five facts of §8 and then age, with at most five entries and three per
      project; only projects with queue work in the last 30 days or switched `on` appear.
- [x] `hide` removes an entry for 14 days, `hide --never` until its text changes, `unhide` restores
      it; `hide` and `unhide` are refused inside an agent run.
- [x] On the labeled sample the real model marks no already built item as still wanted or partly
      built, matches at least 10 of the 12 labels and stays within `call_usd` on each.

## Test plan

- **Fixture:** `tests/fixtures/queue_suggest/`: a small invented repository (code, specs, commit
  subjects) and 12 invented ideas labeled with the expected verdict, three for each of the four.
  Nothing is copied from private idea text of any project.
- **Automated tests:**
  - `tests/test_queue_suggest.py` (new, `pytestmark = pytest.mark.fast`): settings; the idle clock
    with given times and each busy cause; candidate filters, including an idea with an unmet
    `needs:` note and a spec whose source idea is closed; every ranking fact,
    the tie-break, both limits and the project rule; answer validation, including that citing a
    draft, an accepted or the candidate's own spec gives `unclear`; cache staleness for a
    changed text, a changed file and a newly present file; spend limit, unknown cost, new day; hide,
    never and unhide; the request and its argv (`--tools Read,Grep,Glob`, `--strict-mcp-config`),
    and an argv without `tools` as before.
  - `tests/test_queue_suggest_integration.py` (new, `pytestmark = pytest.mark.integration`): a
    temporary data dir and git repo with a fake runner. The tick checks only when idle, one at a
    time and without blocking; a failed check; the command's text and JSON with no write and no
    call; a person's checkout is untouched; running the printed close command removes the entry from
    the next list; the refusal inside an agent run.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification (real model, temporary data and config dirs):**
  `uv run python tests/fixtures/queue_suggest/run_sample.py` builds the fixture repository and
  checks all 12 items through `suggest_check` with the `claude` runner. Expected: the bar of the last
  acceptance criterion, and a run's init event that lists no MCP server and no tool besides `Read`,
  `Grep`, `Glob` and the structured answer. If it is missed, adjust the checker prompt or model and run again. Record
  model, verdicts and costs under `### Test record`.
- **Regression guard:** `tests/test_order_scout.py`, `tests/test_order_scout_integration.py`,
  `tests/test_agentic_runner.py` and the existing tests of `unqueued_view` pass unchanged.

### Test record (2026-12-28)

`uv run pytest -q` on `tests/test_queue_suggest.py`, `tests/test_queue_suggest_integration.py`,
`tests/test_order_scout.py`, `tests/test_order_scout_integration.py`,
`tests/test_agentic_runner.py`, `tests/test_agentic_queue_visibility.py`,
`tests/test_system_map.py` and `tests/test_test_waits.py` passed; `python3 tools/test_tiers.py
--check` and `python3 tools/system_map.py` exit 0. The affected tests were left to gating.

After the first gate run, `tests/test_completion.py`, the two suggestion test files and
`tests/test_system_map.py` passed here (288), and `tests/test_dashboard_layout.py` with
`tests/test_dashboard_page_logic.py` passed on a worker (GATEJOB-5347). The gate's
`test_page_logic_under_node` failure did not come back, here or there. The key completers are covered
by `tests/test_queue_suggest_integration.py::test_key_completion_reads_only`.
After the second gate run, all test files marked `tree_guard`, `tests/test_rich_output_guard.py`
among them, passed (920).

- AC1: `tests/test_queue_suggest_integration.py::test_checks_only_when_idle_and_lists_without_writing`,
  `::test_cached_entries_are_listed_while_busy`
- AC2: `tests/test_queue_suggest.py::test_idle_clock`, `::test_busy_causes`
- AC3: `tests/test_queue_suggest.py::test_candidate_filters`,
  `::test_need_that_names_another_line_is_unmet_until_done`
- AC4: `tests/test_queue_suggest.py::test_already_built_needs_proof`,
  `::test_limits_and_next_to_check`,
  `tests/test_queue_suggest_integration.py::test_stale_entry_leaves_the_list`,
  `::test_close_entry_and_its_command`
- AC5: `tests/test_queue_suggest.py::test_request_and_argv`,
  `::test_check_checkout_follows_the_base_and_is_made_again`, the first test of AC1, and
  `tests/test_queue_suggest_integration.py::test_tick_launches_the_check_in_the_checkout_with_the_settings`
- AC6: `tests/test_queue_suggest.py::test_cache_staleness`
- AC7: `tests/test_queue_suggest_integration.py::test_no_check_past_the_daily_limit_or_with_a_bad_setting`,
  `::test_failed_check_is_not_retried_that_day`,
  `::test_one_check_at_a_time_without_blocking_and_not_while_busy`,
  `::test_tick_survives_errors_and_queue_tick_calls_it`,
  `tests/test_queue_suggest.py::test_spend_limit`
- AC8: `tests/test_queue_suggest.py::test_rank_order`, `::test_ranking_facts_from_the_repository`,
  `::test_unblocks_counts_dependants_waits_and_remainder_lines`, `::test_open_epic_members`,
  `::test_limits_and_next_to_check`, `::test_suggested_projects`
- AC9: `tests/test_queue_suggest.py::test_hide_never_and_unhide`,
  `tests/test_queue_suggest_integration.py::test_hide_commands_and_refusal_inside_an_agent_run`
- AC10: `uv run python tests/fixtures/queue_suggest/run_sample.py`, model `sonnet`
  (claude-sonnet-5-6): 12 of 12 labels matched, no already built item marked wanted, total $0.26,
  highest call $0.028. Every run's init event listed `Glob`, `Grep`, `Read`, `StructuredOutput` and
  no MCP server. A first run matched 11 of 12: the sample repository had no packaging file, so the
  model rightly found no `todo` command; the file was added and all 12 ran again.
  Verdicts per item: IDEA-1 to 3 `already_built`, 4 to 6 `still_wanted`, 7 to 9 `partly_built`,
  10 to 12 `unclear`.

## Rollout / migration

No migration. Checking starts with the first runner running the new code, at most `daily_usd` per
day, and only after 10 idle minutes. `agentic.suggest.daily_usd: 0` turns it off.

## Split remainders

- IDEA-2021 — Home page: suggested next work when the queue is idle — the dashboard list from `nw.queue.suggest.v1`, with a person's clicks for queue, close this idea, Not now and Never (needs: this)
- IDEA-2049 — Offer review leftovers on the same files as one clean-up — group the eligible review follow-up
  ideas of one project by the paths in the `(files: …)` part of their checklist lines (largest group
  first, one group per idea, at most 10), check each group as one candidate with a verdict per member
  (the `already_built` rule of this spec; a member missing from the answer is `unclear`), list one
  clean-up entry when at least two members are still wanted or partly built, and add
  `nw queue suggest cleanup KEY`, refused inside an agent run: `cli_suggest.py` files one `chore`
  idea with `:EPIC: none` and the wanted members' summaries, closes them as folded into it, closes
  the already built ones with their reference and queues nothing. Its picture adds the arrow from
  the command line to `Ideas and specs` (files clean-up). (needs: this)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; the live sample run performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated.

## Open questions

None.
