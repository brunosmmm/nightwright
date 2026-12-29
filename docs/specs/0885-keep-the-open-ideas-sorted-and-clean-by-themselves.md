---
id: SPEC-0885
title: "Keep the open ideas sorted and clean by themselves"
short_title: "Open ideas keep themselves clean"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
kind: feature
parent: SPEC-0651
source_idea: IDEA-2027
depends_on: [SPEC-0829, SPEC-0849, SPEC-0852, SPEC-0854, SPEC-0862, SPEC-0870]
---

## Context

The human asked on 2026-12-28 for proactive sorting and cleaning of open ideas. A hand check of 87
old Meta-Tools ideas found 30 already built and 6 outdated.

What exists today:

- [SPEC-0829](./0829-suggest-what-to-queue-when-the-system-is-idle.md): while the system is idle, a
  read-only agent compares one unqueued candidate at a time with the base
  (`agentic/suggest.py`, `agentic/suggest_check.py`). It stores a verdict with evidence, cached by
  the candidate's text and the blob ids of the named paths, under `agentic.suggest.daily_usd`. It
  checks only what could enter its list of five, and writes nothing on the idea.
- `nw` already changes some ideas by itself: a passed post-merge check closes its idea
  (`agentic/auto_decisions.py`), grouping review follow-ups closes the merged ones
  (`agentic/followups.py`, run by a person), and the spec sync (`specs.py`), the queue
  (`agentic/queue.py`) and the outbound pull (`export.py`) advance and link ideas. The idea does not
  say in one form that `nw` did it, by what rule and against which code.

The human's decisions, recorded on the idea:

- 2026-12-28 08:25: every automatic change adds a dated log entry and a field saying that `nw` did
  it and not a person, which rule or which agent run and model, the reason, the evidence and the
  code version. Undo adds its own entry and nothing in the log is rewritten. A check that changed
  nothing is recorded too. A close by an agent at a person's word says who decided and who carried
  it out.
- 2026-12-28 08:27 (ESC-0112, option 1): `nw` closes an idea by itself when the proof is clear
  (names the spec and the code), lists what was closed, with Undo, and asks about the rest.
  "Already built" without clear proof, "outdated", "partly built" and "unclear" are never closed by
  itself.

## Goals / Non-goals

**Goals**
- Open ideas that are already settled leave the open list without anyone searching for them.
- Every idea says what `nw` did to it, why, on what evidence and against which code.
- A person can list what `nw` closed, undo it, and see what `nw` asks about.

**Non-goals**
- Deleting an idea, or changing the title, summary or tags of one. This holds for every idea, and
  so for every idea a person wrote.
- Queueing, promoting or reordering anything.
- Checking ideas that have no project: there is no base to check them against
  ([SPEC-0849](./0849-an-idea-without-a-project-is-not-nw-s-own-work.md)).
- A second daily money limit: the check, its cache and its budget are those of SPEC-0829.
- Setting the status of a spec.

## Decision

A new module keeps the ideas clean in two passes. A **rule pass** without an agent runs whenever a
project's base moves: it marks open ideas for a new check, closes generated ideas whose tracked work
is settled, and flags exact duplicates and ideas whose spec is done. An **agent pass** reuses the
idle check of SPEC-0829: marked ideas first, then the longest unchecked ones, at most 20 a day,
inside the same daily budget. `nw` closes an idea on an agent's verdict only when the answer names a
done spec and code lines that `nw` itself finds on the base. Everything else is listed for a person.
Every automatic change is written on the idea in one form, and a close can be undone.

```nw-picture
part: Queue
pictures:
  - type: design change
    title: Open ideas are now rechecked, and closed only on clear proof
    inside: Queue
    parts:
      - {name: Runner tick, mark: changed, says: Starts the rule pass when a base moved, file: queue.py}
      - {name: Idea care, mark: new, says: "Marks, flags, closes and records", file: idea_care.py}
      - {name: Work suggestions, mark: changed, says: Also checks ideas for care when idle, file: suggest.py}
      - {name: Ideas and specs, mark: changed, says: Holds what nw did on each idea}
      - {name: Questions, mark: changed, says: Records its post-merge closes there}
      - {name: Launcher, says: Runs the read-only check}
    links:
      - [Runner tick, Idea care, "starts pass, records"]
      - [Questions, Idea care, records]
      - [Ideas and specs, Idea care, records]
      - [Runner tick, Work suggestions, idle tick]
      - [Work suggestions, Idea care, asks and reports]
      - [Work suggestions, Launcher, starts a check]
      - [Idea care, Ideas and specs, marks and closes]
```

## Design

### 1. Module and state

`src/nightwright/agentic/idea_care.py` holds the rule pass, the choice of the next idea to check,
the close decision, the record writer, the kept test (§3), undo and the list. `agentic/cli_idea_care.py` registers
`nw idea care`.

Its state is `<data_dir>/idea_care.json` (`nw.idea_care.v1`), written atomically under
`idea_care.lock`: `bases` (project to last seen base sha), `marks` (idea id to time and causes),
`flags` (idea id to kind and reference), `offers` (idea id to verdict, evidence and text key) and
`day` (date and number of care checks). A file that cannot be parsed is never overwritten; both
passes stop and `nw idea care` names it.

### 2. Settings

`agentic.idea_care`, read from the user config only. An invalid value turns both passes off and is
reported.

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | both passes |
| `auto_close` | `true` | `false`: every close by rule or verdict becomes an offer |
| `daily_checks` | `20` | most agent checks a day made for care; `0` turns the agent pass off |

Model, `call_usd` and `daily_usd` are those of `agentic.suggest`. `daily_usd: 0` therefore turns the
agent pass off too. `auto_close` governs only the closes that this spec adds (§4, §6).

### 3. The record on the idea

One function, `idea_care.record`, writes every automatic change and every check. It appends one Log
entry:

```
*** [2026-12-30 Wed 10:00]
nw, not a person: closed as already built.
By: agent run <run id>, model sonnet        (or: rule <rule name>)
Reason: <one paragraph>
Evidence: SPEC-0829; 1a2b3c4; src/nightwright/x.py:12
Checked against: <project> <short sha>
```

The first line names the action: `closed …`, `marked for a new check`, `flagged …`,
`linked to SPEC-n`, `state set to X`, or `checked on <date>, <class>; not changed`, where `<class>`
is written `still wanted`, `already built`, `partly built`, `outdated` or `unclear`. A value that
does not exist for an action is written `none`.

It also sets fields:

- `:NW_CARE:` — `nw | <action> | <date> | <rule or agent run and model> | <project sha> | <evidence>`,
  the last change. A check that changed nothing does not overwrite it.
- `:NW_CLOSED:` — `<date> | <rule or agent run and model> | <project sha> | <previous state> |
  <evidence>`, the last close by `nw`. Only a close by `nw` writes it and only `undo` removes it.
- `:NW_CHECKED:` — `<date> <class> <project sha>`, set by every check.

These entries do not move an idea from `IDEA` to `INCUBATE`. A mark, a flag and a check do not bump
`:UPDATED:`. `explore.append_log` gets parameters for both, and `explore.close_idea` gets a `note`
that replaces its default Log line, so a close writes one entry. Existing log entries are never
rewritten.

The existing writers record through the same function, keeping what they decide today:

| Writer | Rule name |
|---|---|
| post-merge close (`auto_decisions._close_idea`) | `postmerge-passed` |
| spec sync, each link or state change (`specs.py`) | `spec-status` |
| queue idea links and state changes (`queue.py`: merge reconcile and `_link_idea`), and its `:HANDED_OFF:` marks | `spec-status` |
| outbound pull after a merge (`export.pull_status`, called by `queue._pull_outbound`) | `spec-status` |
| the queue's own abandon of a fix campaign, restoring its idea (`queue._unlink_idea` with `by="queue"`) | `campaign-abandoned` |
| grouping of review follow-ups (`followups.py`, run by a person) | `followups-grouped`; the entry says `Decided by: <a person>` and `Carried out by: nw` |

The entry of the last row starts `nw, at a person's word:` in place of `nw, not a person:`. A state
change by one of these writers to a closed state is a `closed` action and writes `:NW_CLOSED:`. A
removal or abandon that a person runs is not a writer of this table.

**Kept ideas.** An idea is **kept** when it has `:NW_KEEP:`, or is open and carries `:NW_CLOSED:`
(it was reopened by another route). No writer of the table, and neither §4 nor §6, closes a kept
idea; their other writes still happen. Before any write to an open idea that carries `:NW_CLOSED:`,
`record` sets `:NW_KEEP: yes`. `explore.reopen_idea`, and `explore.set_idea_state` to an active
state, set it too on such an idea, so a later close by a person is not shown as `nw`'s.

A close by `nw` sets `CLOSE_REASON` to text that starts `Closed by nw on <date>:`, which every view
that shows the reason displays.

**A close at a person's word.** `nw idea close` gets `--decided-by NAME`. With the option, or when
`cli_campaign.note_actor` names an agent (an agent session such as `CLAUDECODE=1`, or a mailbox
address), the close entry says `Decided by: <NAME or not recorded>` and
`Carried out by: <that agent, or a person>`. A close by a person without the option is unchanged. A
campaign agent run (`NW_PERSONA_RUN=1`) still cannot write the ideas file (SPEC-0272).

### 4. Rule pass

`idea_care.on_tick` is called from `queue.tick` beside `suggest.on_tick`, only in the long-running
runner. For each project whose base tip differs from `bases[project]` it runs once, without a model,
and then stores the sha. It never stops the tick; an error is journaled (`idea_care_failed`) and the
sha is not stored. The base is resolved as in SPEC-0829, and no person's checkout is read.

**Marks.** A spec is newly done when its status is `done` at the new sha and not at the stored one.
When there is at least one, an open idea of the project is marked when its title or summary, or a
Log entry not written by `nw`, holds one of:

- the id of a newly done spec;
- that spec's `source_idea` id;
- the repo path of a file outside `docs/` changed between the two shas, or its file name when only
  one tracked file has that name.

Ids and paths match as whole tokens. A marked idea gets one record. A later cause while the mark
stands is added to the store only. Ideas of class `postmerge-check` or `check-failed` are not marked. The first run of a project stores the sha and marks nothing.

**Generated ideas** (`:ORIGIN:`, [SPEC-0857](./0857-mark-generated-ideas-checks-review-leftovers-when.md)),
closed when what they track is settled, read on the base:

| Class | Settled when | Rule name |
|---|---|---|
| `postmerge-check`, `check-failed` | the `## Post-merge checks` line of that campaign and `AC<n>` is `passed` | `postmerge-settled` |
| `review-leftover` | it has at least one checklist item, every item is ticked and no `+N more findings not listed` line stands | `leftovers-settled` |

A `postmerge-check` idea that `settle_postmerge` handles is left to it. An idea of another class is
not closed by a rule.

**Flags**, never a close:

- `duplicate`: two or more open ideas of one project whose titles are equal after lowercasing and
  collapsing spaces. Each names the others.
- `spec-done`: an open idea whose `:SPEC:` spec is `done`, or whose specs by `source_idea` (at least
  one) are all `done`.

A flag is recorded once per idea, kind and reference. A newly flagged `spec-done` idea is also
marked, except on a project's first run. A flag whose condition ends is removed from the store.

### 5. Agent pass

The check is the one of SPEC-0829 §6, run by the same thread, lock, idle clock and spend record.
`suggest` keeps its choice first: it checks what could enter its list. When it has nothing to check,
it asks `idea_care.next_candidate`, which returns none once `daily_checks` care checks were made
today. Order:

1. marked ideas, oldest mark first;
2. open ideas with no stored check, oldest created first;
3. open ideas whose stored check is no longer fresh, oldest check first.

An idea whose check failed today is skipped, as in SPEC-0829. A failed care check counts toward
`daily_checks`.

An idea is eligible when it is in an active state, has a project that SPEC-0829 §2 suggests for, has
no live campaign and is not of class `postmerge-check` or `check-failed`. A stored check older than
the idea's mark is not fresh. The candidate has the same key, title, summary and body as in
SPEC-0829, so both uses share one cache entry; for an idea with an accepted spec it is that spec's
candidate, and such an idea is never closed by itself.

A review follow-up has no candidate of its own in SPEC-0829; care checks it alone, keyed by its
idea id. A clean-up group check ([SPEC-0840](./0840-offer-review-leftovers-on-the-same-files-as-one.md))
also counts as a stored check for each member: it clears the member's mark and writes its record,
and it never closes one. A member with any verdict but `still_wanted` (so also `already_built` and
`partly_built`) becomes an offer. In the order above the member counts as checked at that time, fresh
while the group's entry is.

The on-tick guard of `suggest.on_tick` also starts
the thread when only care has work.

The answer schema gets the verdict `outdated` (the idea no longer applies: what it asks about was
removed or replaced) and two keys: `all_parts` (boolean: every part the idea asks for is present)
and `code` (a list of `{path, line, text}`). The two keys may be absent; absent means no clear
proof. `nw queue suggest` does not list an `outdated` idea as work; it counts it with `unclear`.

Every stored check of an idea, whichever use asked for it, is passed to `idea_care`: it clears the
mark, writes the record (§3) on the idea (for an accepted-spec candidate, on its source idea, and it
never closes one) and applies §6. A failed or invalid check keeps the mark and writes nothing. The
idea is read again under the org write lock first; if its title or summary changed during the check,
nothing is written and the mark stays.

### 6. Close or ask

An idea is closed by itself only when all of these hold. The close uses
`explore.close_idea(..., "drop")`, as the close suggestion of SPEC-0829 does.

1. The verdict is `already_built` and `all_parts` is true.
2. The proof (`suggest_check.proofs`) holds at least one spec that is `done` on the base.
3. `code` has at least one entry, and every entry holds: `path` is a tracked file on the base
   outside `docs/`, and `text`, at least 10 characters after trimming, is contained in line `line`
   of that file.
4. The idea has no live campaign and no open question for the human.
5. No open split remainder line names the idea.
6. The idea is not kept (§3).
7. `auto_close` is true.

The rule closes of §4 need only 4, 6 and 7. In every other case the idea stays open. A verdict
`already_built`, `partly_built`, `outdated` or `unclear`, and a rule close stopped by 4 or 7 (with the
rule name in place of the verdict), becomes an entry in `offers`; `still_wanted` removes one. A kept
idea gets no offer. An offer is dropped when the idea is closed or its text changes.

### 7. Command

- `nw idea care [--project P] [--json]` lists, without a model call or a write: ideas `nw` closed
  (date, rule or run, evidence and the undo command), ideas it asks about (class, evidence, and the
  commands `nw idea close …` and `nw idea care keep …`), flags, the number of marked ideas, care
  checks made today and problems. JSON is `nw.idea_care.list.v1`. The closed list is the ideas in a
  closed state that carry `:NW_CLOSED:` and no `:NW_KEEP:`, so it also holds closes by the writers
  of §3 and survives a lost store.
- `nw idea care undo IDEA-N [--decided-by NAME]` works on an idea of the closed list. It reopens
  the idea to the previous state in `:NW_CLOSED:`, removes that field, clears `CLOSE_REASON`, sets
  `:NW_KEEP: yes` and appends a new entry `Undone: reopened` with who decided
  and who carried it out. Earlier entries stay.
- `nw idea care keep IDEA-N [--decided-by NAME]` sets `:NW_KEEP: yes`, removes the offer and appends
  an entry.

An idea that `nw` closed and that is open again by any other route (`nw idea reopen`, the TUI, a
hand edit) is kept (§3): `nw` does not close it again, whatever was written on it since.

No shown text calls a machine by a device type or "local"
([SPEC-0862](./0862-machines-are-shown-by-name-never-as-laptop-or.md)).

### Map changes

- `Idea care`: new part, "Keeps open ideas checked, and records what nw did to them"; in `Queue`;
  owns `src/nightwright/agentic/idea_care.py` and `src/nightwright/agentic/cli_idea_care.py`; uses
  `Ideas and specs` (marks and closes).
- `Work suggestions`: uses `Idea care` (asks and reports); `does` unchanged.
- `Queue`: uses `Idea care` (starts pass, records).
- `Questions`: uses `Idea care` (records).
- `Ideas and specs`: uses `Idea care` (records).
- Stored data: new record `Idea care note` (where: data folder; holds: marks, flags, offers, last
  base seen), linked `Idea care note` — `Idea` (about). `Idea` also holds "what nw did to it".

## Alternatives considered

- **A separate agent run and budget for care** — two checks of the same idea against the same code;
  the human's idea asks for one check, cache and budget.
- **A hook in the close step to mark ideas** — misses specs that reach the base by a pull request or
  by hand. Comparing base tips sees all of them.
- **Close on the verdict and a commit id alone** — the human asked for the spec and the code.
- **A second agent to confirm a close** — doubles the cost; `nw` checking the quoted lines itself,
  plus Undo, covers the risk.
- **Keep the record only in a data-dir store** — the human asked for it in the idea.

## Acceptance criteria

- [x] When a base move makes a spec `done`, open ideas that name the spec, its source idea or a
      changed file are marked and get one record; other ideas, and all ideas on a project's first
      run, are not.
- [x] A `postmerge-check` or `check-failed` idea whose line is `passed` and a `review-leftover` idea
      with every item ticked are closed by rule; a pending or failed line, an unticked item and an
      overflow line leave the idea open.
- [x] Open ideas of one project with equal titles, and open ideas whose spec is done, are flagged
      and not closed; a project's first run marks none of them.
- [x] Care checks use the store, cache and `daily_usd` of `agentic.suggest`, run only while idle and
      after `suggest` has nothing to check, take marked ideas first and then the oldest unchecked,
      and stop at `daily_checks`. A fresh cached check is not repeated unless the idea was marked
      after it. An idea whose check failed today is not retried that day.
- [x] A review follow-up is checked alone by care; a clean-up group check writes each member's
      record, clears its mark and closes none.
- [x] A verdict closes an idea only when all seven conditions of §6 hold; breaking any one of them
      leaves it open and, unless the verdict is `still_wanted` or the idea is kept, listed as an offer. A quoted line that
      is not on the base never closes.
- [x] Every mark, flag, close, link, state change and check by `nw`, including those of every
      writer in the §3 table, adds a Log entry in the form of §3 and sets the fields, and a check that
      changed nothing reads `checked on <date>, <class>; not changed`.
- [x] No automatic action changes an idea's title, summary or tags, removes an idea or rewrites an
      earlier Log entry; a mark, flag or check leaves state and `:UPDATED:` as they were.
- [x] `nw idea care` lists what `nw` closed with the undo command, what it asks about and the flags.
- [x] `undo` restores the earlier state and adds its own entry; an idea that was undone, kept or
      reopened is not closed by `nw` again, also after a later mark, flag, link or state record.
- [x] A close with `--decided-by`, or by an agent session, records who decided and who carried it
      out.
- [x] `auto_close: false` turns the closes of §4 and §6 into offers; `enabled: false` stops both
      passes; an unreadable store is not overwritten.

## Test plan

- **Automated tests:** new `tests/test_idea_care.py` with `pytestmark = pytest.mark.fast`, on a
  temporary ideas file, data dir and git repository, with the fake runner:
  - marks from a newly done spec by id, source idea, path and unique file name; no mark on a first
    run or for `docs/` paths;
  - each rule close and each case that stays open; duplicate and spec-done flags;
  - candidate order, `daily_checks`, the shared spend limit, cache reuse and recheck after a mark,
    `suggest` first; a failed check is not retried the same day and the next idea is taken;
  - a single review follow-up checked alone; a group check writing each member's record, clearing
    marks, offering and closing none;
  - one case per condition of §6, including a wrong quoted line; an answer without `all_parts`;
  - record form and fields for mark, flag, close and unchanged check; title, summary, earlier log,
    state and `:UPDATED:` preserved; text changed during a check;
  - `nw idea care` output, `undo`, `keep`, `--decided-by`, a close by an agent session, settings;
  - an `nw`-closed idea is reopened with `nw idea reopen`, a mark is recorded, and `nw` still does
    not close it, by rule, verdict or spec sync;
  - the records of the post-merge close, follow-up grouping and spec sync writers, the records of
    the merge reconcile and spec-link writers in `queue.py`, of the outbound pull and of the queue's
    own abandon.
- **Existing tests:** `tests/test_queue_suggest.py`, `tests/test_queue_suggest_integration.py`,
  `tests/test_queue_suggest_cleanup.py`, `tests/test_dashboard_work_suggestions.py`,
  `tests/test_ideas_group_followups.py`, `tests/test_reconcile.py`, `tests/test_postmerge_checks.py`,
  `tests/test_postmerge_run_e2e.py`, `tests/test_idea_origin.py` and `tests/test_explore.py` pass,
  updated where a Log line or the answer schema changed.
- **Manual verification:** none; the fake runner covers the agent answer.
- **Regression guard:** `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit
  0, and the project's gates pass.

### Test record (2026-12-29)

`uv run pytest -q` on `tests/test_idea_care.py` and the existing test files named above: all pass.
`python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0. The affected tests
and the other tiers were left to gating. `tests/test_completion.py` passes: the new command's
parameters complete in the shell. All names below are in `tests/test_idea_care.py`.

- AC1: `test_marks_from_a_newly_done_spec`, `test_two_open_ideas_with_one_id_do_not_stop_the_pass`,
  `test_an_id_a_closed_idea_carries_too_is_marked_and_offered_not_closed`,
  `test_one_ideas_failure_costs_no_other_and_is_tried_again`
- AC2: `test_generated_ideas_closed_by_rule`, `test_no_line_leaves_a_check_idea_and_the_tick_is_throttled`,
  `test_only_a_settled_idea_is_read_again`
- AC3: `test_duplicate_and_spec_done_flags`, `test_a_check_idea_is_flagged_spec_done_but_never_marked`
- AC4: `test_candidate_order_limit_and_freshness`, `test_suggest_runs_care_when_it_has_nothing`,
  `test_suggest_goes_first_and_the_spend_limit_holds`, `test_proof_bounds_open_escalation_and_busy`,
  `test_each_idea_linked_to_a_spec_it_did_not_source_is_checked_once`,
  `test_a_mark_added_during_a_check_stays`
- AC5: `test_group_entry_counts_for_its_members`,
  `test_each_idea_linked_to_a_spec_it_did_not_source_is_checked_once`,
  `test_accepted_spec_candidate_and_group_check_never_close`
- AC6: `test_clear_proof_closes`, `test_each_condition_holds_the_close`, `test_offers_are_dropped`,
  `test_proof_bounds_open_escalation_and_busy`
- AC7: `test_unchanged_check_and_text_changed_during_a_check`,
  `test_postmerge_close_records_and_leaves_kept`,
  `test_followup_grouping_records_at_a_persons_word`, `test_spec_sync_records_and_leaves_kept`,
  `test_queue_link_merge_reconcile_and_handoff_record`, `test_outbound_pull_records`,
  `test_only_the_queues_own_abandon_records`, `test_one_of_two_ideas_with_the_same_id_is_recorded`,
  `test_spec_sync_link_is_recorded`
- AC8: `test_marks_from_a_newly_done_spec`, `test_clear_proof_closes`, `test_list_undo_keep`,
  `test_unchanged_check_and_text_changed_during_a_check`
- AC9: `test_list_undo_keep`, `test_the_command_is_registered`,
  `test_undo_completes_closed_ideas_and_keep_open_ones`,
  `test_the_command_prints_brackets_and_long_lines_as_written`
- AC10: `test_list_undo_keep`, `test_reopened_by_another_route_is_never_closed_again`,
  `test_other_reopen_routes_keep_the_idea`
- AC11: `test_close_records_who_decided`
- AC12: `test_rule_close_held_back` (also the campaign or question found through the `:SPEC:`), `test_each_condition_holds_the_close`,
  `test_settings_store_and_tick`, `test_disabled_care_writes_nothing_from_a_check`

### As shipped (2026-12-29)

Built to Design, with these choices and differences:

- The closes of generated ideas and the flags also run when the ideas files changed since the last
  pass, so ticking a leftover's last item needs no new commit. The store keeps that signature as
  `ideas`. The runner makes the pass at most once a minute.
- `suggest.on_tick` is unchanged: it starts the thread without looking for work, and `check_next`
  asks care when it has nothing of its own.
- For closes and the kept rule, `EXPORTED` counts as not yet closed: it waits for its target
  repository. Undo of such a close puts the idea back to `EXPORTED`.
- `postmerge-settled` closes as `RESEARCHED` (like `postmerge-passed`), `leftovers-settled` as
  `DROPPED`.
- A `deferred: IDEA-N` split remainder line names an idea too (§6.5).
- §5 gives an idea with an accepted spec that spec's candidate. That holds for the idea the spec
  was written from (`source_idea`). An idea that only links to it with `:SPEC:` is checked as
  SPEC-0829 lists it, keyed by its own id, so its result, record and cache entry are its own. It is
  still never closed by itself, and nor is any idea with an accepted spec, however it was checked.
- A mark counts until a check made after its newest cause. A cause added while a check runs keeps
  the mark, and a check newer than the mark is not repeated while it is fresh.
- A partly ticked item (`- [-]`) keeps a review follow-up open. An idea of class `postmerge-check`
  or `check-failed` is flagged `spec-done` but not marked.
- Marks, flags, offers and checks are kept by id, so both passes leave alone two open ideas that
  carry the same `:ID:`. An open idea whose `:ID:` a closed idea also carries is marked, flagged
  and checked; a close goes by id, so it is offered instead.
- A failure on one idea is journaled and the others still get their part of the pass. The base sha
  is still not stored (§4), so the pass is tried again.
- In the shell, `care undo` completes the ideas on nw's closed list and `care keep` the open
  ideas; `--decided-by` is free text.
- `nw idea care` prints through Rich. `care_group` is on the raw-output list of
  `tests/test_rich_output_guard.py` (SPEC-0185) for its `--json` line only.
- `tests/test_system_map.py` lists the new `Idea care` part, the `Idea care note` record, its link
  and the `Idea` record's new field, as the Map changes add them.
- `explore.append_log` also takes the entry itself (`task`), for ideas that share an `:ID:`;
  `explore.close_idea` also takes `trailer`, the two lines of a close at a person's word.
- Existing tests changed: the close reason now starts `Closed by nw on <date>:`
  (`test_postmerge_checks.py`, `test_ideas_group_followups.py`), and the write-order test in
  `test_reconcile.py` records only the `:SPEC:` property, since the record sets fields of its own.

## Rollout / migration

No data moves. The first tick of each project stores its base sha and marks nothing; the rules for
generated ideas and flags run over all open ideas in that same pass, and the agent pass then works
through the unchecked ideas, oldest first. `auto_close: false` is the way to read offers before
anything is closed.

## Split remainders

- IDEA-2242 — Ideas page shows what nw did — a note at the top of an idea ("Closed by nw on <date>: already built by SPEC-n", or the last check), these events in "What changed lately", a closed-list filter for what nw closed, Undo, and the ideas nw asks about with close and keep actions (project: Meta-Tools) (needs: this)
- IDEA-2243 — Propose project, epic and duplicates for ideas that lack them — the check proposes a missing project, epic or duplicate-of, a person accepts or rejects it, and the accepted change is recorded on the idea with who decided and who carried it out; includes ideas with no project, which are not checked here (project: Meta-Tools) (needs: this)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
