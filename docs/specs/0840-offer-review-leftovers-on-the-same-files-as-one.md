---
id: SPEC-0840
title: "Offer review leftovers on the same files as one clean-up"
short_title: "Clean up review leftovers together"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2049
parent: SPEC-0651
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, scheduling, backlog]
depends_on: [SPEC-0829]
---

## Context

The review files its leftover findings as ideas. On 2026-12-28, 431 of 874 open ideas were such
review leftovers. `nw queue suggest` ([SPEC-0829](./0829-suggest-what-to-queue-when-the-system-is-idle.md))
never lists them: one finding is rarely worth a campaign, and nobody reads hundreds of them. Several
touch the same files, so one clean-up could settle them together.

A grouped follow-up idea (`nwfug:`, `agentic/followups.py`) holds one checklist line per finding:
`- [ ] nwfu:<key> <severity> persona/slot: title — detail (files: a, b, +2 more)`.

## Goals / Non-goals

**Goals**
- Review leftovers that touch the same files are offered as one piece of work.
- No finding is offered or filed before it was compared with the current code.
- A person turns an offer into one idea with one command, and the folded and built ones are closed.

**Non-goals**
- Queuing anything. The clean-up idea is filed and nothing is queued.
- A dashboard list or button for suggestions (IDEA-2021).
- Grouping by anything but the listed paths, or across projects.
- Legacy single follow-up ideas with no checklist line: they have no line to read. `nw` already has a
  migration that groups them.
- Sorting or closing ideas without a person (IDEA-2027).

## Decision

`nw queue suggest` groups the eligible review follow-up ideas of each project by the paths named in
their checklist lines. The idle check of SPEC-0829 checks one group as one candidate and answers per
member. A group with at least two members that are still wanted or partly built is listed as one
clean-up entry. A person runs `nw queue suggest cleanup KEY`, which files one `chore` idea holding
the wanted members, closes them as folded into it, closes the already built ones and queues nothing.

## Design

### 1. Members and groups

`agentic/suggest_cleanup.py` (new) holds the grouping, the group check's prompt, answer schema and
judging. `suggest.candidates` adds its group candidates to the others.

A **member** is an open idea whose `followups.follow_up_kind` is `review follow-up`, that has no
`:SPEC:`, that passes every other filter of SPEC-0829 §5 (state, project, no campaign live or past,
no unmet `depends_on` or `needs:` note, no open question) and that has at least one path. Its paths
come from the last `(files: …)` part of each **unticked** checklist line of its summary; the part ends
the line or is followed only by ` (was IDEA-NNN)`, as on lines moved by the follow-up migration
(`followups.group_legacy`). Split the part at commas, drop `+N more`, take each entry's first word
(the line writer turns `:42` into ` 42`) and drop a leading `./`. A follow-up idea is still never a
candidate on its own.

Groups are formed per project: take the path named by the most members not yet grouped (ties: the
path that sorts first); its oldest members, at most 10, form a group; the path is then used up.
Repeat while an unused path has at least two ungrouped members. So an idea is in at most one group,
larger groups come first, and members past the tenth stay free for another path or for later.

A group candidate has:

- `key`: `cleanup-` and the first 10 hex digits of the SHA-256 of project and path, so it stays the
  same while members come and go;
- `title`: `Clean up review leftovers in <path> (<n> ideas)`;
- `members`: id, heading and summary of each, and the ids of the specs named in brackets in its
  heading (`[SPEC-NNNN]` or an outbound `[PROJ-NNNN]`);
- ranking facts for SPEC-0829 §8: no bug; `unblocks` and `epic` computed over all member ids; the
  highest member priority; no spec size; the oldest member's creation date.

Its text key covers the title and every member's id, heading and summary, so a new member or a
changed line makes the check stale. Its cached paths are the members' paths and the answer's `files`.

### 2. The check

One `RunRequest` per group with the persona, tools, checkout, budget, timeout, daily limit and cache
of SPEC-0829 §6. The prompt holds each member (summary cut as a candidate's summary is), marked as
data, and the commit subjects. The answer is:

```json
{"members": [{"id": "IDEA-1", "verdict": "still_wanted|already_built|partly_built|unclear",
              "evidence": "…", "built_by": ["1a2b3c4"], "files": ["src/a.py"]}],
 "size": "xs|s|m|l"}
```

A member's verdict covers all its unticked checklist lines: `already_built` only when every one of
them is built, `partly_built` when some are. The group prompt says this, and that the commits of the
work that raised a finding do not show it was fixed. A member whose summary was cut in the prompt, or
that has a `+N more findings not listed` line, is never `already_built`: such an answer is stored as
`unclear`.

Judging follows the `already_built` rule of SPEC-0829 for each member: it needs a commit on the base
or a spec whose status on the base is `done`. A spec named in the member's heading raised the finding
and is no proof. A member missing from the answer, listed twice, or with an invalid entry (empty
evidence included) is `unclear`; unknown ids are ignored. An answer without a `members` list or a
valid `size` is a failed check.

The stored group verdict is `still_wanted` or `partly_built` when at least two members are one of
those two (`still_wanted` only when all of these are), else `too_few`. A `too_few` group is not
listed; `counts.too_few` counts them.

### 3. Listing

A clean-up entry is ranked with the other suggestions, within the limits of five and three per
project. Leftovers are newer than most of the backlog, so age alone would keep them out: the
best-ranked listable clean-up that is not hidden always has one of the five places, replacing the
lowest-ranked entry (of its project when that project already holds three). The list stays in rank
order.

For checking, `next_to_check` first works as before. When it finds nothing and no clean-up is
listable, it returns the first unchecked clean-up in rank order that is not hidden and did not fail
today.

The entry has `action: "cleanup"`, `path`, `members` (id, verdict, evidence, `built_by`), an
`evidence` line with the number of members of each verdict, and the command
`nw queue suggest cleanup KEY`. The text output prints one line per member. The JSON stays
`nw.queue.suggest.v1` with these added fields. `hide` and `unhide` take a clean-up key as any other.

### 4. `nw queue suggest cleanup KEY`

In `agentic/cli_suggest.py`, with shell completion of the listed clean-up keys. It is refused inside
an agent run (`NW_PERSONA_RUN`), and the refusal text covers hiding and cleaning up. It makes no
model call. Under its own file lock it gathers the candidates again and requires a group of that key
with a fresh check and a listable verdict (hidden or past the limits is allowed). Otherwise it
changes nothing and says why. Then, in this order:

1. File one idea in the group's project with `org_write.add_idea`: `kind="chore"`, `:EPIC: none`,
   title as the candidate's with the number of wanted members.
2. Set its summary: for each still wanted or partly built member its id, heading, verdict, evidence
   and unticked checklist lines (the whole summary of the member, without ticked lines).
3. Close each of those members with `explore.close_idea` as `drop`, `folded_into` the new idea.
4. Close each `already_built` member as `drop` with the reason `already built: REF`.

`unclear` members stay open. Nothing is queued. If step 1 or 2 fails, no member is closed. A close
that fails does not stop the others; the command then exits with an error and prints the
`nw idea close` command for each one left. It prints the new idea id and what it closed.

```nw-picture
part: Queue
pictures:
  - type: design change
    title: A person can file checked review leftovers as one clean-up idea
    inside: Queue
    parts:
      - {name: Work suggestions, mark: changed, says: Groups and checks leftovers on the same files, file: suggest_cleanup.py}
      - {name: Command line and terminal app, mark: changed, says: A person files the clean-up, file: cli_suggest.py}
      - {name: Ideas and specs}
    links:
      - [Command line and terminal app, Work suggestions, asks]
      - [Command line and terminal app, Ideas and specs, files clean-up]
      - [Work suggestions, Ideas and specs, reads]
```

### As shipped

Built to the Design. Details it did not fix:

- The filing steps are `cli_suggest.file_cleanup`; finding the checked group is
  `suggest.cleanup_group`.
- The group prompt also says that `already_built` needs a `built_by` entry naming what added the
  settling code. Without that sentence the live sample left both built members `unclear`.
- The answer schema leaves the fields of a member entry untyped, so one invalid entry is read as
  `unclear` and does not fail the whole check.
- `counts.too_few` is always present in the JSON. The text line reads
  `N clean-ups with too few left`.
- A member with no valid entry is stored with the evidence `missing from the answer`,
  `listed twice in the answer` or `invalid entry in the answer`.
- A path part must close its parenthesis at the end of the line, so a path such as
  `app/(auth)/page.tsx` is read whole.

## Alternatives considered

- **One check per leftover** — hundreds of calls, and single findings are still not worth a campaign.
- **Rank clean-ups by age like everything else** — older ideas fill the five places, so a clean-up
  would seldom be checked or shown.
- **A separate list for clean-ups** — the idea asks for one candidate and one entry per group.
- **Group by shared folder** — findings in one folder often have nothing to do with each other.

## Acceptance criteria

- [x] Eligible follow-up ideas of one project are grouped by the paths of their unticked checklist
      lines, largest first, each idea in at most one group, at most 10 per group; no group has fewer
      than two members, and no follow-up idea is listed on its own.
- [x] A group is checked by one call with a verdict per member; a missing or invalid member is
      `unclear`, `already_built` without a commit on the base or a `done` spec other than the
      finding's own is `unclear`, and `already_built` for a member whose findings were not all in the
      prompt is `unclear`.
- [x] One clean-up entry is listed only when at least two members are still wanted or partly built
      and the check is fresh; a changed member, a new member or a changed named file makes it stale.
- [x] A listable clean-up has one of the five places within the three per project, and one is checked
      even when five other entries rank above it; the daily limit of SPEC-0829 still bounds spending.
- [x] `nw queue suggest cleanup KEY` files one `chore` idea with `:EPIC: none` and the wanted
      members' summaries, closes those as folded into it, closes already built ones with their
      reference, leaves `unclear` ones open and queues nothing.
- [x] The command changes nothing inside an agent run, for an unknown key, for a stale or `too_few`
      group and when the new idea cannot be written; a failed close is reported with the command
      that finishes it.
- [x] On the labeled sample group the real model marks no already built member as still wanted or
      partly built, matches at least 5 of the 6 labels and stays within `call_usd`.

## Test plan

- **Automated tests:**
  - `tests/test_queue_suggest_cleanup.py` (new, `pytestmark = pytest.mark.fast`): path reading
    (`+N more`, a line number, ticked lines, a migrated line ending in `(was IDEA-NNN)`); grouping order, ties, the cap of 10, one group per
    idea, projects kept apart; the eligibility filters; key stability and staleness for a new member,
    a changed line and a changed file; the group prompt's all-lines and commit rules; judging
    (missing, duplicate, unknown and invalid members, proof rule including the finding's own spec,
    also with an outbound `[PROJ-NNNN]` heading, `already_built` for a member with a cut summary and
    for one with a `+N more findings not listed` line, group verdict and `too_few`, invalid answer);
    the reserved place, the per-project limit and `next_to_check`.
  - `tests/test_queue_suggest_integration.py` (extended; keeps its marker): with a temporary data dir,
    ideas file, git repo and fake runner, a group is checked in one call and listed; the command's
    effect on the ideas file with an empty queue afterwards; each refusal leaves the file unchanged;
    a failed close; key completion; a hidden clean-up.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification (real model, temporary data and config dirs):**
  `uv run python tests/fixtures/queue_suggest/run_cleanup_sample.py` (new) builds the fixture
  repository of SPEC-0829 and checks one group of 6 invented leftovers on one file, two labeled each
  `still_wanted`, `already_built` and `partly_built`, through the `claude` runner. Expected: the bar of
  the last acceptance criterion. If it is missed, adjust the group prompt and run again. Record model,
  verdicts and cost under `### Test record`.
- **Regression guard:** `tests/test_queue_suggest.py`, `tests/test_completion.py`,
  `tests/test_rich_output_guard.py` and `tests/test_system_map.py` pass.

### Test record (2026-12-28)

- `uv run pytest -q tests/test_queue_suggest_integration.py tests/test_queue_suggest.py
  tests/test_queue_suggest_cleanup.py tests/test_completion.py tests/test_rich_output_guard.py
  tests/test_system_map.py tests/test_test_waits.py`: 354 passed.
  `tests/test_dashboard_suggestion_actions.py` passed in an earlier run of the same set.
  `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0. The affected
  tests were left to gating.
- One existing assertion changed: the `counts` of
  `test_checks_only_when_idle_and_lists_without_writing` now include `too_few: 0`.
- Live sample (`run_cleanup_sample.py`, `claude` runner, model `sonnet`). First run: 4 of 6, the
  two `already_built` members `unclear` for lack of a `built_by`; no member wrongly wanted; $0.055.
  After the prompt change: 6 of 6, group `partly_built`, size `s`, $0.036, tools Read, Grep, Glob
  and StructuredOutput, no MCP server.
- Criteria, in `tests/test_queue_suggest_cleanup.py` (unit) and
  `tests/test_queue_suggest_integration.py` (int):
  - AC1: unit::`test_finding_paths`, `test_grouping_order_ties_and_one_group_per_idea`,
    `test_grouping_caps_at_ten_oldest_and_keeps_projects_apart`, `test_members_pass_the_filters`,
    `test_member_with_a_campaign_is_left_out`, `test_follow_up_behind_an_accepted_spec_is_no_member`
  - AC2: int::`test_group_is_checked_in_one_call_and_listed`; unit::`test_judging_members`,
    `test_already_built_needs_a_proof_that_is_not_the_findings_own_spec`,
    `test_outbound_heading_spec_is_no_proof`, `test_already_built_needs_all_findings_in_the_prompt`
  - AC3: unit::`test_group_verdict`, `test_key_stays_and_checks_go_stale`;
    int::`test_too_few_group_is_counted_not_listed_and_refused`,
    `test_cleanup_refusals_change_nothing`
  - AC4: unit::`test_clean_up_takes_the_last_of_the_five_places`,
    `test_clean_up_replaces_the_lowest_of_its_full_project`,
    `test_next_to_check_reaches_a_clean_up_past_five_entries`,
    `test_daily_limit_bounds_a_group_check`
  - AC5: int::`test_cleanup_files_one_chore_and_closes_members`
  - AC6: int::`test_cleanup_refusals_change_nothing`,
    `test_too_few_group_is_counted_not_listed_and_refused`,
    `test_cleanup_without_a_repository_or_a_readable_store_is_refused`,
    `test_summary_that_cannot_be_written_closes_nothing`,
    `test_failed_close_is_reported_with_the_command_that_finishes_it`
  - AC7: the live sample above.

## Rollout / migration

No migration. Groups are checked by the first runner running the new code, under the existing
`agentic.suggest` settings.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; the live sample run performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated.

## Open questions

None.
