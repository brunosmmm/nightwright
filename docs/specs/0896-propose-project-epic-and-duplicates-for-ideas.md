---
id: SPEC-0896
title: "Propose project, epic and duplicates for ideas that lack them"
short_title: "Propose project, epic and duplicates"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
kind: feature
parent: SPEC-0651
source_idea: IDEA-2243
depends_on: [SPEC-0885]
---

## Context

[SPEC-0885](./0885-keep-the-open-ideas-sorted-and-clean-by-themselves.md) keeps open ideas clean:
`agentic/idea_care.py` marks, flags and checks them, records what `nw` did on the idea, and lists
what it asks about (`nw idea care`). Two gaps remain:

- An idea with no project ([SPEC-0849](./0849-an-idea-without-a-project-is-not-nw-s-own-work.md),
  `spec_scope.idea_project` returns nothing) has no base to check against, so care never looks at
  it.
- Nothing says that an idea lacks an epic or repeats another one, except the flag for two equal
  titles.

This spec adds proposals for both. A person decides each one.

## Goals / Non-goals

**Goals**
- An open idea that lacks a project or an epic, or repeats another open idea, gets a proposal.
- Ideas with no project are included.
- A person accepts or rejects a proposal with one command. An accepted change is recorded on the
  idea with who decided and who carried it out.

**Non-goals**
- Applying a proposal without a person, also when `auto_close` is true.
- Changing a project or epic that is already set, and proposing an epic for an idea that has
  `:EPIC: none` or a spec.
- Editing an epic's Breakdown or a spec's `parent:`.
- Comparing an idea with closed ideas. Whether it is already built is SPEC-0885's check.
- An undo command for an accepted project or epic: `nw idea project` and `nw idea epic` change them.
- A second daily money limit: the spend record and `daily_usd` are those of `agentic.suggest`.

## Decision

`nw` **sorts** each open idea once per text: it asks which project (if the idea has none), which
epic (if it has a project and none) and which open idea it duplicates. Equal titles and an epic's
Breakdown answer this without a model. Everything else is one small read-only agent run per idea,
in SPEC-0885's agent pass, under the same thread and money limit. A proposal changes nothing but the
record of the check. `nw idea care` lists the proposals; `accept` applies one and `reject` stops
`nw` from proposing it again. An idea that gets a project this way is from then on treated like any
other idea of that project.

```nw-picture
part: Queue
pictures:
  - type: order of events
    title: nw only proposes a project, epic or duplicate; a person decides
    actors: [Work suggestions, Idea care, You, Ideas and specs]
    steps:
      - {from: Work suggestions, to: Idea care, says: "when idle, asks for an idea to sort", mark: new}
      - {at: Work suggestions, says: runs a read-only agent on it, mark: new}
      - {from: Work suggestions, to: Idea care, says: hands over what the agent named, mark: new}
      - {from: Idea care, to: Ideas and specs, says: writes that the idea was checked, mark: new}
      - {from: You, to: Idea care, says: accept or reject the proposal, mark: new}
      - {from: Idea care, to: Ideas and specs, says: "if accepted: makes the change, says who", mark: new}
      - {from: Idea care, to: Ideas and specs, says: "if rejected: records it for good", mark: new}
```

## Design

### 1. Module, store and settings

`src/nightwright/agentic/idea_sort.py` holds the choice of ideas to sort, the rule proposals, the
prompt, the answer check, and accept and reject. `agentic/cli_idea_care.py` registers the two
commands. `idea_care.py` calls the module from its rule pass, `next_candidate` and `view`.

The store of SPEC-0885 (`idea_care.json`) gets `proposals` (idea id to kind to `{value, why, by,
text}`), `sorted` (idea id to the key of §2, or the date its run failed) and a `sorts` count in `day` beside `checks`; both
counts reset with the date and counting one keeps the other. A store without these keys loads with
them empty.

`agentic.idea_care.daily_sorts` (default `10`) is the most sort runs a day; `0` stops the runs and
keeps the rule proposals. `enabled: false` stops all of it. An invalid value is treated as in
SPEC-0885. `accept`, `reject` and the listing of stored proposals work with any setting.

### 2. Which ideas

An idea is sorted when it is open, has no live campaign, is not of class `postmerge-check` or
`check-failed`, shares its `:ID:` with no other open idea, and either has no project or has one that
SPEC-0829 §2 suggests for. Its **key** is a hash of title, summary and project. It is due when
`sorted` holds another key or none, so an accepted project makes it due again, this time for an
epic.

A field is **lacking** when:

- project: the idea has no project (SPEC-0849);
- epic: it has a project, no `:EPIC:` property, no `:SPEC:` and no spec with it as `source_idea`;
- duplicate: it has no `:FOLDED_INTO:`. Every sorted idea is asked about duplicates.

### 3. Proposals without a model

`idea_sort` adds one step to the rule pass of SPEC-0885 §4. The step runs on every rule pass that
is due (a base moved or the ideas files changed), after the per-project passes, and makes:

- **Equal titles:** `idea_sort` compares the titles of all open ideas itself, as `_flags` normalises
  them, leaving out those of class `postmerge-check` or `check-failed` and those that share their
  `:ID:`. Two ideas are a pair when they have the same project or at least one has none. This does
  not depend on a repository or on the stored `duplicate` flag, so ideas with no project and pairs
  flagged earlier get a `duplicate` proposal too. A group of equal titles is paired with one idea
  only, the one that stays: the oldest of those that cannot carry a proposal, else the oldest.
- **Breakdown:** an idea that lacks an epic and that exactly one open epic's Breakdown names gets an
  `epic` proposal for it, unless the rule of §4 for internal epics leaves that epic out.

A duplicate proposal stands on the idea that accepting would close: of the two, the one with neither
a spec nor a live campaign; if neither has one, the newer by `:CREATED:`; if both have one, there is
no proposal. An idea has a spec when it has a `:SPEC:` or a spec names it as `source_idea`. An idea
that `idea_care.is_kept` keeps is treated like one with a spec: no duplicate proposal stands on it
(the other idea of the pair takes it if it can, else there is none).

### 4. The sort run

`suggest.check_next` asks `idea_care.next_candidate` as today. Its order becomes: marked ideas, then
ideas due for sorting (no project first, then lacking an epic, then the rest; oldest created first
within each), then the other care candidates. `daily_checks` limits only care checks and
`daily_sorts` only sort runs. A sort candidate needs no base.

The run is the request of SPEC-0829 (`suggest_check.request`): read-only, its working folder an
empty run folder, model and `call_usd` of `agentic.suggest`, the runner of the idea's project, or of
the internal project when it has none. Its cost goes into the same spend record. The prompt gives,
as data and not instructions:

- the idea's title, summary and body, cut as for a SPEC-0829 check;
- with no project: every registered project that has a repository, each with the titles of its open
  epics and of its 5 newest open ideas;
- when an epic is lacking: the id and title of each epic of the idea's project and of the internal
  project whose status is not `done`, `superseded` or `rejected`. An epic of the internal project is
  left out when the idea's project is another one and has a spec with the same id, since a bare
  `:EPIC:` would resolve to that one;
- up to 100 other open ideas (id and title) of the same project, or of all projects when the idea
  has none, those sharing the most title words of four letters or more first, then the newest.

The answer is `{project, epic, duplicate_of, why}`; the first three are a name, an id or null. `nw`
keeps a value only when the field was asked and the value was in the list shown. A duplicate target
is placed by the rule of §3, which may put the proposal on the target idea. A failed or invalid
answer writes nothing, counts toward `daily_sorts`, and the idea is not retried that day.

### 5. Record

The idea is read again under the org write lock; if its title, summary or project changed during the
run, nothing is written and it stays due. Otherwise `sorted` takes the key and `idea_care.record`
appends one entry with the action `checked on <date>, sorting; not changed`, `By:` the run and
model, and a reason that names the proposals with `why`, or says nothing is proposed. A rule
proposal gets one entry when first made (`By: rule <equal-titles or epic-breakdown>`). Neither sets
`:NW_CARE:` or `:NW_CHECKED:`, bumps `:UPDATED:` or changes the state.

A proposal is dropped when its idea is closed or its title or summary changes, when the field is no
longer lacking, or when its value is no longer valid: the project is not registered; the epic is not
open, is left out by the rule of §4 for internal epics, or another epic's Breakdown names the idea;
or the duplicate target is not open. A duplicate proposal is also dropped when the idea it stands on
has got a `:SPEC:`, a spec with it as `source_idea` or a live campaign, or becomes kept. A newer
proposal of the same kind replaces the older one.

### 6. List, accept, reject

`nw idea care` also lists each proposal: idea, kind, value with its title, `why`, who proposed it
and the two commands. `--json` gets the key `proposals`; `--project` filters by the idea's project,
and without it ideas with no project are listed too.

- `nw idea care accept IDEA-N project|epic|duplicate [--decided-by NAME]`
- `nw idea care reject IDEA-N project|epic|duplicate [--decided-by NAME]`

Who decided and who carried it out come from `idea_care.who`. An agent session without
`--decided-by` is refused: an agent carries out only what a person decided. Both commands check the
proposal again (§5) and, when it no longer stands, say why and write nothing. `accept … duplicate`
makes this check, the spec, live campaign and kept tests included, under the org write lock that it
holds for the close.

Accept does this and removes the proposal:

| Kind | Change | Action in the record |
|---|---|---|
| `project` | `org_write.set_idea_project` | `project set to <name>` |
| `epic` | `org_write.set_idea_epic` | `epic set to <SPEC-n>` |
| `duplicate` | `idea_care.close` with outcome `drop` and `folded_into` the target | `closed as duplicate of <IDEA-n>` |

The entry starts `nw, at a person's word:`, has `By:` the rule or run that proposed, and ends with
the `Decided by:` and `Carried out by:` lines (`record` and `close` take these two lines as a
trailer). `:NW_CARE:` is set, and for a duplicate `:NW_CLOSED:`, so `nw idea care` lists the close
and `nw idea care undo` reverses it. `undo` of such a close also removes `:FOLDED_INTO:` and records
the pair as rejected.

Reject adds `<kind>=<value>` to the idea's `:NW_REJECTED:` property, removes the proposal and
appends an entry `rejected: <kind> <value>` with the same two lines. A rejected value is never
proposed again for that idea; a rejected duplicate pair is not proposed in either direction.

### Map changes

- `Idea care`: Keeps open ideas checked and sorted, and records what nw did; owns also
  `src/nightwright/agentic/idea_sort.py`.
- Stored data: `Idea care note` also holds the proposals (fields: marks and flags, offers and
  proposals, last base seen).

### As shipped (2026-12-29)

Built as designed. Points the Design leaves open or words differently:

- The run itself is `suggest.sort_one`, beside SPEC-0829's `check`; `idea_sort` gives it the
  candidate, the prompt and the answer check. The request has a system prompt of its own, since the
  backlog checker's speaks of a repository and the run has an empty folder.
- The "body" given to the model is that of a SPEC-0829 check: the accepted spec written from the
  idea, else empty.
- The prompt's epic list holds only epics a proposal could stand for, so an epic is also left out
  when another epic's Breakdown names the idea.
- A stored epic proposal keeps the project of the epic it was shown for, so that a later spec of the
  same number drops it.
- A duplicate the model names that lands on the target idea adds an entry to both ideas.
- Equal titles in different projects are not pairs: those that do not pair with the idea that stays
  are paired among themselves.
- `idea_care.view` takes `proposals=False` for `undo` and shell completion, which do not need them.
- The older care tests run with `daily_sorts: 0`, since sort runs now come before unmarked care
  checks.
- After the rebase onto SPEC-0888 and SPEC-0894: `idea care accept` and `reject` are listed as
  guarded commands of the conductor's role, and the Ideas page reads `idea_care.view` with
  `proposals=False`.
- After the rebase onto SPEC-0895: "a spec names it as `source_idea`" (Design §2 and §3) holds only
  when that spec was written from this very idea (`specs.source_of`), not merely from its number.

## Alternatives considered

- **Ask these questions inside the code check of SPEC-0829** — ideas with no project have no base,
  and ideas with a fresh cached check would wait until their code changes.
- **One run for many ideas** — cheaper per idea, but one bad answer costs the batch and the record
  no longer names one run per idea.
- **Apply a project or epic when the model is sure** — the idea asks that a person accepts or
  rejects.
- **Count sort runs in `daily_checks`** — the first backlog of sorting would stop the care checks.

## Acceptance criteria

- [x] An open idea with no project is sorted and can get a `project` and a `duplicate` proposal; one
      with a project and no epic can get an `epic` proposal; an idea with `:EPIC: none` or a spec
      gets none for its epic.
- [x] Two open ideas with equal titles, also two with no project and a pair flagged earlier, and an
      idea that one open epic's Breakdown names, get their proposals without a model run; the
      duplicate proposal stands on the idea §3 names and never on a kept one.
- [x] Every epic that is proposed is the one that its bare id resolves to once written to `:EPIC:`.
- [x] Sort runs come after marked ideas and before other care checks, share the spend record and
      `daily_usd` of `agentic.suggest`, stop at `daily_sorts` without using `daily_checks`, and are
      not repeated for the same title, summary and project.
- [x] A value that was not in the list shown, a failed run and an idea changed during the run make
      no proposal.
- [x] Making a proposal leaves project, epic, state, title, summary and `:UPDATED:` as they were and
      adds one Log entry that names the run and model or the rule.
- [x] `nw idea care` lists each proposal with its accept and reject commands, also for ideas with no
      project, in text and in JSON.
- [x] `accept` sets the project or epic, or closes the duplicate with `:FOLDED_INTO:`, and the Log
      entry says who decided and who carried it out; an agent session without `--decided-by` and a
      proposal that no longer stands change nothing, including a duplicate whose idea has since got a
      spec or a live campaign, or is kept.
- [x] A rejected proposal is recorded on the idea and is not proposed again, also when the store is
      lost.
- [x] `undo` of an accepted duplicate reopens the idea, removes `:FOLDED_INTO:` and the pair is not
      proposed again.
- [x] An idea that got its project by `accept`, in a project SPEC-0829 suggests for, is eligible for
      a care check and due for an epic.
- [x] `daily_sorts: 0` stops sort runs and keeps rule proposals; `enabled: false` stops both.

## Test plan

- **Automated tests:** new `tests/test_idea_sort.py` with `pytestmark = pytest.mark.fast`, on a
  temporary ideas file, data dir and git repository, with the fake runner:
  - which ideas are due and which fields are asked, with and without a project;
  - rule proposals, also for two ideas with no project and for a pair already flagged, and the
    placing of a duplicate (spec, live campaign, kept idea, age, both with a spec, a group of three
    that stays as it is on a second pass);
  - an internal epic whose id the idea's project also uses, left out of the list and of the
    Breakdown proposal;
  - `accept` of a duplicate proposal whose idea has since got a spec, a live campaign or `:NW_KEEP:`,
    which writes nothing;
  - candidate order, the two daily counts, the spend limit, no second run for the same key, a new
    run after an accepted project;
  - unlisted values, a failed run, an idea changed during the run;
  - record form and untouched fields; listing in text and JSON;
  - accept of each kind, reject, refusal of an agent session and of a stale proposal, `:NW_REJECTED:`
    after the store is removed, `undo` of a duplicate, the settings, an older store file.
- **Existing tests:** `tests/test_idea_care.py`, `tests/test_queue_suggest.py`,
  `tests/test_queue_suggest_integration.py`, `tests/test_system_map.py`,
  `tests/test_completion.py` and `tests/test_rich_output_guard.py` pass, updated where the order of
  candidates, the list or the map changed.
- **Manual verification:** none; the fake runner covers the agent answer.
- **Regression guard:** `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit
  0, and the project's gates pass.

### Test record (2026-12-29)

`uv run pytest -q -n 4` on `tests/test_idea_sort.py`, `test_idea_care.py`, `test_queue_suggest.py`,
`test_queue_suggest_integration.py`, `test_system_map.py`, `test_completion.py` and
`test_rich_output_guard.py`: 414 passed; two cases added after that run, then
`tests/test_idea_sort.py`: 43 passed. `python3 tools/test_tiers.py --check` and
`python3 tools/spec_lint.py` exit 0. The affected tests were left to gating.

Tests by acceptance criterion:

- AC1: `tests/test_idea_sort.py::test_due_ideas_and_asked_fields`, `tests/test_idea_sort.py::test_run_proposes_records_and_is_not_repeated`
- AC2: `tests/test_idea_sort.py::test_equal_titles_without_project_and_already_flagged`, `tests/test_idea_sort.py::test_group_of_three_keeps_one_target`,
  `tests/test_idea_sort.py::test_the_duplicate_stands_on_the_idea_that_can_be_closed`, `tests/test_idea_sort.py::test_breakdown_proposal`
- AC3: `tests/test_idea_sort.py::test_internal_epic_shadowed_by_the_projects_spec_is_left_out`, `tests/test_idea_sort.py::test_a_stale_epic_proposal`
- AC4: `tests/test_idea_sort.py::test_order_limits_and_settings`, `tests/test_idea_sort.py::test_run_proposes_records_and_is_not_repeated`,
  `tests/test_idea_sort.py::test_a_usage_limit_is_not_counted_or_stored`
- AC5: `tests/test_idea_sort.py::test_unlisted_values_make_no_proposal`,
  `tests/test_idea_sort.py::test_a_failed_run_proposes_nothing_and_is_not_retried_that_day`,
  `tests/test_idea_sort.py::test_an_idea_changed_during_the_run_stays_due`
- AC6: `tests/test_idea_sort.py::test_run_proposes_records_and_is_not_repeated`,
  `tests/test_idea_sort.py::test_equal_titles_without_project_and_already_flagged`
- AC7: `tests/test_idea_sort.py::test_listing_in_text_and_json`
- AC8: `tests/test_idea_sort.py::test_accept_project_then_due_for_an_epic_and_a_care_check`, `tests/test_idea_sort.py::test_accept_epic`,
  `tests/test_idea_sort.py::test_accept_duplicate_and_undo`, `tests/test_idea_sort.py::test_refusals_change_nothing`,
  `tests/test_idea_sort.py::test_a_stale_duplicate_changes_nothing`, `tests/test_idea_sort.py::test_a_stale_project_proposal`
- AC9: `tests/test_idea_sort.py::test_a_rejected_value_is_not_proposed_again`,
  `tests/test_idea_sort.py::test_a_rejected_project_is_not_proposed_by_a_later_run`
- AC10: `tests/test_idea_sort.py::test_accept_duplicate_and_undo`,
  `tests/test_idea_sort.py::test_an_undone_duplicate_is_not_proposed_the_other_way_round`
- AC11: `tests/test_idea_sort.py::test_accept_project_then_due_for_an_epic_and_a_care_check`
- AC12: `tests/test_idea_sort.py::test_daily_sorts_zero_keeps_rules_and_disabled_stops_both`

Edges beyond the criteria, all in `tests/test_idea_sort.py`:
`::test_the_other_ideas_are_capped_nearest_title_then_newest`,
`::test_projects_offered_have_a_repository_and_show_their_newest_ideas`,
`::test_no_sort_run_without_a_usable_runner`,
`::test_a_newer_proposal_is_not_dropped_with_the_one_it_replaced`,
`::test_other_refusals_and_a_newer_proposal`, `::test_a_malformed_store_key_is_refused`,
`::test_a_store_from_before_loads_with_no_proposals`, `::test_check_ideas_are_never_duplicates`,
`::test_a_duplicate_may_be_placed_on_the_target`.

After the `pytest-affected` gate failed on the link-field source guard (`idea_sort` now reads
`:EPIC:` through `spec_links.raw_value`) and the edge tests above were added:
`uv run pytest -q -n 4 tests/test_idea_sort.py tests/test_identity.py`, 86 passed.

After review, `tests/test_idea_sort.py::test_the_request_of_a_sort_run` (the request of Design §4) and the tests
added above for AC9 and AC10: `uv run pytest -q -n 4 tests/test_idea_sort.py`, 52 passed. Four of
them were each seen to fail with the behavior broken on purpose: the reverse direction of a rejected
pair, the rejection check, the sort run's system prompt and its empty folder.

## Rollout / migration

No data moves. The first rule pass makes the proposals that need no model. The agent pass then sorts
the open ideas, ideas with no project first, at most `daily_sorts` a day.

## Split remainders

- IDEA-2257 — Accept or reject proposals on the Ideas page — each proposed project, epic and duplicate shown on its idea and among the ideas nw asks about, with accept and reject actions (project: Meta-Tools) (needs: this; IDEA-2242)

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
