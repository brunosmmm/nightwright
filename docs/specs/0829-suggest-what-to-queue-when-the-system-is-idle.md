---
id: SPEC-0829
title: "Suggest what to queue when the system is idle"
short_title: "Suggest work when idle"
status: proposed
owner: user
created: 2026-12-28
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
- Listing review leftovers one by one.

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
- with no open question for the human on the idea (`explore.open_question_counts`);
- in a suggested-for project.

`followups.follow_up_kind` decides the automatic ones. `post-merge check` is left out. `review
follow-up` is never a candidate alone (§6). A failed post-merge check and a repeated-failure bug are
ordinary bug candidates.

### 6. Clean-up groups

Within one project, the eligible review follow-up ideas are grouped by the paths in the
`(files: …)` part of their checklist lines. Files named by two or more of them are taken largest
group first; an idea is in at most one group and a group holds at most 10 ideas. The group
`cleanup:<project>:<path>` is one candidate, titled "Clean-up: N review leftovers on PATH". Its
check answers for each member. It is offered only when at least two members are still wanted or
partly built; already built members are listed inside it and are not part of the work.

### 7. The check

One `RunRequest` per candidate, persona `backlog-checker` (prompt in the module):

- `cwd` is a detached checkout of the project's base tip under
  `<data_dir>/suggest_runs/checkout/<project>`, refreshed when the base moves. A person's checkout
  is never used.
- `read_only=True`, tools `Read`, `Grep` and `Glob` only, `--strict-mcp-config`,
  `permission_mode="dontAsk"`, `timeout_s=600`, `max_budget_usd=call_usd`, `add_dirs=()`.
- The prompt holds the candidate's title, summary and body, marked as data and not instructions, and
  the newest commit subjects on the base with their short ids (at most 500 lines and 30,000
  characters).

The answer:

```json
{"verdict": "still_wanted|already_built|partly_built|unclear",
 "evidence": "…", "built_by": ["SPEC-0123", "1a2b3c4"], "files": ["src/a.py"],
 "size": "xs|s|m|l", "items": [{"id": "IDEA-1", "verdict": "…", "built_by": []}]}
```

`items` is for clean-up groups. `already_built` counts only when at least one `built_by` entry is a
spec that exists or a commit on the base; otherwise it is stored as `unclear`. An answer with empty
evidence is invalid. The agent is told to answer `unclear` when in doubt, and `already_built` only
when it saw the behavior in the code, not only in a spec that was never built. A project with no
resolvable repository is not checked and is named in the problems.

**Cache.** A check is stored with a key of the candidate's title, summary and body, and the git blob
id (or "absent") on the base of every path named in that text or in the answer's `files`. It is
fresh while the text key and all these ids are unchanged; only then is it used. A failed, timed out
or invalid check stores no verdict, and that candidate is not tried again the same day.

### 8. Running it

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

### 9. Ranking and limits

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
most three per project, are shown: work (still wanted), work (partly built), clean-up, and close
(already built). `unclear`, unchecked and stale candidates are not listed; their counts are.

### 10. Command

- `nw queue suggest [--project P] [--json]` makes no model call and writes nothing, to the queue or
  elsewhere. It prints whether the system is idle (and since when, or why not), then each entry:
  key, project, title, reasons, verdict, evidence and the command a person runs next: `nw queue add
  ID` for work; `nw idea close IDEA-N --as drop --reason "already built: REF"` for close (an already
  built spec with no source idea says to close the spec by hand). It lists cached entries also while
  busy, so the last idle period's result stays readable. JSON is `nw.queue.suggest.v1`: `idle`
  (`idle`, `since`, `why`), `suggestions`, `counts` (`unchecked`, `unclear`, `hidden`) and
  `problems`.
- `nw queue suggest hide KEY` hides an entry for 14 days ("Not now"); `--never` hides it until its
  text changes; `unhide KEY` removes either.
- `nw queue suggest cleanup KEY` files one `chore` idea for a clean-up group, with `:EPIC: none` and
  the wanted members' summaries, closes those members as folded into it, closes the already built
  members with their reference, and prints `nw queue add IDEA-N`. It queues nothing.

`hide`, `unhide` and `cleanup` are refused inside an agent run (`NW_PERSONA_RUN`). The store records
who hid an entry and when.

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
      - {name: Launcher}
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

## Alternatives considered

- **Show candidates unchecked, marked so** — most old ideas would be offered, built ones included.
- **Check the whole backlog at once** — hundreds of calls for entries nobody sees.
- **Call the model from `nw queue suggest`** — a read command that spends money while the system is
  busy.
- **A weighted score** — the idea asks for reasons a person can read.
- **Give the checker a shell to read git history** — more reach than a read-only check needs; the
  commit subjects are in the prompt.

## Acceptance criteria

- [ ] `nw queue suggest` leaves the queue, the ideas, the specs and the store unchanged and calls no
      model; its text and `nw.queue.suggest.v1` JSON show the idle state, at most five entries with
      reasons, verdict, evidence and next command, the counts and the problems.
- [ ] Idle needs 10 minutes of: a free campaign slot, no admissible `QUEUED` campaign, no `WAITING`
      campaign and no pause; any of these, or an unwatched gap over 5 minutes, restarts the clock.
- [ ] Candidates are exactly those of §5: post-merge checks, items with a past or live campaign,
      unmet dependencies or an open question, and review follow-ups alone are absent; `nw queue
      unqueued` output is unchanged.
- [ ] Review follow-ups naming the same file form one clean-up entry by §6, and already built
      members are not part of its work.
- [ ] No unchecked, stale or `unclear` candidate is listed; `already_built` without an existing spec
      or commit on the base is treated as `unclear`; already built candidates appear only as close.
- [ ] A check runs with only `Read`, `Grep` and `Glob`, no MCP server, in a detached checkout of the
      base, with the per-call budget and timeout.
- [ ] A verdict is reused until the candidate's text or a named or cited file changes on the base.
- [ ] No check starts while not idle or past `daily_usd`; a call of unknown cost counts as
      `call_usd`; `daily_usd: 0` makes none; a failed check is not retried that day; the tick does
      not wait for a check and survives its errors.
- [ ] Order follows the five facts of §9 and then age, with at most five entries and three per
      project; only projects with queue work in the last 30 days or switched `on` appear.
- [ ] `hide` removes an entry for 14 days, `hide --never` until its text changes, `unhide` restores
      it; `hide`, `unhide` and `cleanup` are refused inside an agent run.
- [ ] `cleanup` files one idea, closes the members as described and queues nothing.
- [ ] On the labeled sample the real model marks no already built item as still wanted or partly
      built, matches at least 10 of the 12 labels and stays within `call_usd` on each.

## Test plan

- **Fixture:** `tests/fixtures/queue_suggest/`: a small invented repository (code, specs, commit
  subjects) and 12 invented ideas labeled with the expected verdict, three for each of the four.
  Nothing is copied from private idea text of any project.
- **Automated tests:**
  - `tests/test_queue_suggest.py` (new, `pytestmark = pytest.mark.fast`): settings; the idle clock
    with given times and each busy cause; candidate filters; clean-up grouping; every ranking fact,
    the tie-break, both limits and the project rule; answer validation; cache staleness for a
    changed text, a changed file and a newly present file; spend limit, unknown cost, new day; hide,
    never and unhide; the built argv and request.
  - `tests/test_queue_suggest_integration.py` (new, `pytestmark = pytest.mark.integration`): a
    temporary data dir and git repo with a fake runner. The tick checks only when idle, one at a
    time and without blocking; a failed check; the command's text and JSON with no write and no
    call; a person's checkout is untouched; `cleanup` and the refusal inside an agent run.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification (real model, temporary data and config dirs):**
  `uv run python tests/fixtures/queue_suggest/run_sample.py` builds the fixture repository and
  checks all 12 items through `suggest_check` with the `claude` runner. Expected: the bar of the last
  acceptance criterion. If it is missed, adjust the checker prompt or model and run again. Record
  model, verdicts and costs under `### Test record`.
- **Regression guard:** `tests/test_order_scout.py`, `tests/test_order_scout_integration.py` and the
  existing tests of `unqueued_view` pass unchanged.

## Rollout / migration

No migration. Checking starts with the first runner running the new code, at most `daily_usd` per
day, and only after 10 idle minutes. `agentic.suggest.daily_usd: 0` turns it off.

## Split remainders

- IDEA-2021 — Home page: suggested next work when the queue is idle — the dashboard list from `nw.queue.suggest.v1`, with a person's clicks for queue, close this idea, clean-up, Not now and Never (needs: this)

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass; the live sample run performed and recorded.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` regenerated.

## Open questions

None.
