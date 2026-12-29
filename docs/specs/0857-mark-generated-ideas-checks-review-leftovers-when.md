---
id: SPEC-0857
title: "Generated ideas get an :ORIGIN: field that nw's decisions read"
short_title: "Mark generated ideas"
status: done
owner: user
kind: feature
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2024
parent: SPEC-0651
depends_on: [SPEC-0845, SPEC-0849, SPEC-0850, SPEC-0854]
tags: [agentic, queue, ideas]
---

## Context

nw files ideas on its own: a check of one acceptance criterion after merge, a bug when such a check
fails, and review leftovers. All three are kind `idea` or `bug` with no tag. Code tells them apart by
text in the title:

- `[postmerge <campaign> ACn]` and `[checkfail <campaign> ACn]` at the end of the heading
  (`src/nightwright/agentic/auto_decisions.py`);
- `nwfu:` and `nwfug:` (older: `wtfu:`, `wtfug:`) at its start
  (`src/nightwright/agentic/followups.py`).

A hand edit of a title changes what nw thinks the idea is: a check idea is then not closed after its
result, a wait on it stays unmet, and a review group is filed a second time.

This spec is the first part of IDEA-2024: the field and the decisions that read it. How the lists
show generated ideas is in *Split remainders*.

## Goals / Non-goals

**Goals**
- Every idea says, in one field that only nw code sets, where it came from: post-merge check, failed
  check, review leftover, or none.
- What nw decides about a generated idea follows that field, not its title.

**Non-goals**
- A fifth class. The human named four values. Repeated-failure bugs
  (`src/nightwright/agentic/repeats.py`), split remainders and the clean-up idea a person files from
  suggested leftovers are `none`; the repeated-failure bug is still found and recognized by its
  title.
- Having the queue handle generated ideas by itself in new ways (IDEA-2025, IDEA-2027).
- Changing titles. The markers stay in the headings for people to read.
- A command or page control that sets or edits the field.

## Decision

An idea gets the org property `:ORIGIN:`, written by the nw code that creates it. It holds the class
and the key of what caused the idea. No `:ORIGIN:` means `none`. Every reader that decides from a
generated-idea title marker reads this property instead. The one exception is the ideas page's
review follow-up checkbox, which moves with the listings (*Split remainders*). Existing ideas get
the property once from their markers.

## Design

```nw-picture
part: Ideas and specs
picture: none
```

### Map changes

- `_records.yaml`, record `Idea`: `fields` also says `where it came from`. No part's `does` changes.

### The field (new module `src/nightwright/idea_origin.py`)

| `:ORIGIN:` value | Class | Written by |
|---|---|---|
| `postmerge-check <campaign> ACn` | `postmerge-check` | `capture_followups` in `auto_decisions.py` |
| `check-failed <campaign> ACn` | `check-failed` | `_file_check_bug` in `auto_decisions.py` |
| `review-leftover <token>` | `review-leftover` | both group filings in `followups.py` |
| absent | `none` | everything else |

`<token>` is what follows the marker's colon: the campaign id or `legacy-SPEC-NNNN` of a group, or
the 12-hex finding key of a single. The module formats and parses the value, and derives it from a
heading (used only by the backfill and the two fallbacks below). An unknown or malformed value reads
as `none`.

`org_write.add_idea` gets an `origin=` argument, passed to `add_task` as an extra property. No CLI
command, web action or agent prompt passes it. Editing a heading does not touch the property.

### Readers

Each of these tests the property, and no longer the heading, to say what an idea is and which
campaign, criterion or finding it belongs to:

- `auto_decisions.py`: the lookup of an already filed check idea and of an already filed failed
  check bug; the lookup of the check idea whose epic the bug takes; the guard of
  `_close_check_idea` (the id must carry `postmerge-check <campaign> ACn`).
- `queue._passed_checks` and `_idea_itself_met`: the idea of a passed record is met when it carries
  `postmerge-check <campaign> ACn` in `:ORIGIN:`. An archived or removed idea stays met, as now.
- `followups.py`:
  - `find_marker` keeps matching headings, because `repeats.py` finds repeated-failure bugs with it.
    The review group lookup of a campaign's own group (and the check of the group it just filed)
    uses a new lookup by `:ORIGIN:`: ideas file only, open ideas only, and, as `find_marker` does,
    an error for a match without `:ID:`.
  - `open_group_keys` reads every open idea whose origin is `review-leftover` and no longer filters
    on `[<spec>]` in the heading; a finding key already includes the spec id.
  - `_open_group` and `group_legacy` find groups and singles by the property. `group_legacy` still
    reads a single's key, spec and text from its heading and skips one whose heading does not parse.
  - `is_follow_up` and `follow_up_kind` take the property. `follow_up_kind` keeps its four return
    strings; the `repeated-failure bug` one still comes from the heading.
- `remainders.py`, `roadmap_view.py`, `roadmap_map.py`: their `is_follow_up` filters and the
  `follow_up` flag of the roadmap document.
- `queue.follow_up_of` (SPEC-0818). The idea snapshot a campaign stores (from
  `explore.idea_show_payload`) gains `origin`, the value or null; later refreshes of its heading and
  summary keep it. A snapshot with that key is authoritative. A snapshot without the key is decided
  by the markers of its stored heading; the ideas file is not parsed for it (SPEC-0454).
- `suggest.py` (`nw queue suggest`): uses the property of the idea; only when no idea entry exists
  does the campaign's stored title decide.
- `dashboard/ideas_build.py`: `_postmerge_check` takes campaign and criterion from the property.

The post-merge check runner (`postcheck.py`), `nw queue unqueued` and `nw next` do not match on a
title today and need no change here. The runner finds its idea by the id in the deferral record.

### One-time backfill

`idea_origin.backfill(cfg)` walks every idea in the ideas file, the rotated ideas files and the
ideas archive. An idea without `:ORIGIN:` whose heading carries a marker (the two bracket markers at
the end, the four prefixes at the start) gets the value. It writes under the org write lock, adds
only that property (`:UPDATED:` is not changed), and addresses the entry by heading position, so a
duplicated id stops nothing. It then writes `<data_dir>/idea-origin-backfill.done`; with that file
present it does nothing.

It runs when the queue runner starts, before the first dispatch, and by hand as
`nw ideas backfill-origin`, which prints how many ideas it marked, or that it already ran. A failure
is journaled, leaves no done file and does not stop the runner.

### No action on unmarked ideas

Every path that files, finds or closes an idea by `:ORIGIN:` (`capture_followups`,
`_file_check_bug`, `_close_check_idea`, the group filing, `group_legacy`) first calls
`idea_origin.backfill(cfg)`, before it takes the org write lock. If the backfill fails, the path
fails as a filing or close failure does there today and files and closes nothing:

- a check idea capture, a failed-check bug and a close record their error and the next tick retries
  them; no record is marked `closed`;
- the group filing reports its findings as unfiled, and the merge goes on;
- `group_legacy` ends with the error.

Taking a campaign's idea snapshot does not run the backfill. While the done file is absent the
snapshot omits the `origin` key, so the markers of its heading decide. This also keeps a command run
next to a not yet restarted runner from declaring the backfill done.

### As shipped

Built to the Design. Details it did not fix:

- `open_group_keys(cfg, *, exclude=None)` no longer takes a spec id. Its test
  (`test_open_group_keys_reads_every_open_review_leftover`) now expects the other spec's group too.
- The backfill reads each file with the idea keywords (`org_idea_keywords`, else the built-in
  list), as `find_marker` does.
- The runner journals `idea_origin_backfill` (only when it marked something) and
  `idea_origin_backfill_failed`.
- `nw idea show --json` has `origin` too, once the backfill has run, because the snapshot comes
  from the same payload.

## Alternatives considered

- **A tag** — tags are free text that anyone changes; the human asked for a field.
- **The class alone, with campaign and criterion still read from the title** — a hand edit would
  still stop the check idea from closing.
- **Fall back to the title whenever the property is absent** — a title edit would keep changing what
  an idea is.

## Acceptance criteria

- [x] A newly filed post-merge check idea, failed-check bug and review leftover group each carry the
      `:ORIGIN:` value of the table; an idea captured with `nw idea add` carries none, even when its
      text holds a marker.
- [x] With the title of a check idea replaced by hand, a passed result still closes it, a wait on
      that idea is met, and no second check idea or failed-check bug is filed for the same record.
- [x] With the title of a review group replaced by hand, further findings of its campaign go to the
      same idea, it is still classified as a review follow-up, and another campaign of the same spec
      does not file its findings again.
- [x] A repeated-failure bug, which has a heading marker and no `:ORIGIN:`, is still found and not
      filed a second time.
- [x] An idea with a generated-idea marker in its title and no `:ORIGIN:` is treated as `none` by
      the SPEC-0818 wait rule (for a snapshot that has the `origin` key), `nw queue suggest` and the
      roadmap filters.
- [x] A campaign snapshot stored without the `origin` key is classified by its stored heading.
- [x] The backfill gives marked ideas in the ideas file, a rotated file and the archive their value,
      leaves `:UPDATED:` and all other ideas unchanged, and a second run writes nothing.
- [x] A runner start runs the backfill once; a failing backfill does not stop the runner and is
      tried again.
- [x] While the done file is absent and the backfill fails, no check record is marked closed, no
      check idea, failed-check bug or review group is filed, and a new campaign snapshot has no
      `origin` key.
- [x] (post-merge) The live ideas are marked. Check: `<data_dir>/idea-origin-backfill.done` exists,
      and every heading in the ideas files that carries one of the markers has an `:ORIGIN:`
      property, unless its title was edited after the backfill.

## Test plan

- **Automated tests**
  - New `tests/test_idea_origin.py` with `pytestmark = pytest.mark.fast`: format and parse of the
    values including `legacy-SPEC-NNNN`, the legacy `wt` prefixes and malformed input; `add_idea`
    with and without `origin`; the backfill over ideas, rotated and archive files (values,
    `:UPDATED:` unchanged, second run, failure leaves no done file); the runner start calling it;
    `find_marker` still finds a heading marker on an idea without `:ORIGIN:`; with the backfill
    failing, a snapshot has no `origin` key. `python3 tools/test_tiers.py --check` exits 0.
  - `tests/test_postmerge_checks.py`: property on both filed ideas; close, wait met and dedupe with
    replaced titles; settling and filing while the done file is absent and the backfill fails.
  - `tests/test_ideas_group_followups.py`: group reuse with a replaced title; a second campaign of
    the same spec files nothing again; `group_legacy` by property; group filing and `group_legacy`
    while the backfill fails.
  - `tests/test_followup_waits.py`: classification by property, title ignored, old snapshot.
  - `tests/test_queue_suggest.py`, `tests/test_roadmap_map.py`, `tests/test_roadmap_view.py`: title
    marker without property is an ordinary idea, property without marker is a follow-up.
  - Existing fixtures that mark a generated idea only by its title get the property.
- **Manual verification:** none before merge.
- **Regression guard:** the named files above and the project's gates pass.

### Test record (2026-12-28)

`uv run pytest -q` on the files added or changed, all passing: `tests/test_idea_origin.py`,
`test_postmerge_checks.py`, `test_ideas_group_followups.py`, `test_followup_waits.py`,
`test_queue_suggest.py`, `test_queue_suggest_cleanup.py`, `test_queue_suggest_integration.py`,
`test_roadmap_map.py`, `test_roadmap_view.py`, `test_agentic_review_triage.py`,
`test_agentic_remainders.py`, `test_agentic_queue.py`, `test_idea_after.py`,
`test_split_parts.py`. `python3 tools/test_tiers.py --check` exits 0. The affected tests were left
to gating.

The first gate run found one more fixture that marked follow-ups by title only, the ideas fixture of
`tests/test_dashboard_page_logic.py`. Its follow-up ideas now have `:ORIGIN:`, and that file passes
(27 tests).

The second gate run failed the lock guard of `tests/test_org_write_race.py`, which reads only the
bare decorator name. `idea_origin.py` now writes `@org_writer`; that file and
`tests/test_idea_origin.py` pass (47 tests).

The third gate run failed `tests/test_rich_output_guard.py`: `nw ideas backfill-origin` printed with
`click.echo`. It now prints through `console.print`; that file and `tests/test_idea_origin.py` pass
(41 tests).

The expected `Idea` record in `tests/test_system_map.py` now lists the new field, as *Map changes*
requires; that file passes.

- AC1: `tests/test_postmerge_checks.py::test_followups_are_captured_once_and_retried`,
  `::test_a_failed_line_on_base_files_one_bug_and_holds_nothing`,
  `tests/test_ideas_group_followups.py::test_a_group_with_a_replaced_title_takes_its_campaigns_further_findings`,
  `tests/test_idea_origin.py::test_add_idea_writes_the_origin_only_when_it_is_given`
- AC2: `tests/test_postmerge_checks.py::test_a_check_idea_with_a_replaced_title_is_closed_and_waited_on`,
  `::test_a_failed_check_bug_with_replaced_titles_is_not_filed_twice`
- AC3: `tests/test_ideas_group_followups.py::test_a_group_with_a_replaced_title_takes_its_campaigns_further_findings`
- AC4: `tests/test_idea_origin.py::test_the_heading_lookup_of_repeated_failure_bugs_needs_no_origin`
- AC5: `tests/test_followup_waits.py::test_a_stored_snapshot_decides`, `::test_the_kinds`,
  `tests/test_queue_suggest.py::test_candidate_filters`,
  `tests/test_roadmap_map.py::test_a_review_follow_up_is_an_item_only_with_a_wait`,
  `tests/test_roadmap_view.py::test_unbuilt_ideas_keep_an_epic_from_closing`,
  `tests/test_agentic_remainders.py::test_the_writer_sees_the_ideas_filed_next_to_its_own`
- AC6: `tests/test_followup_waits.py::test_a_stored_snapshot_decides`
- AC7: `tests/test_idea_origin.py::test_the_backfill_marks_the_ideas_of_all_ideas_files_once`
- AC8: `tests/test_idea_origin.py::test_a_runner_start_runs_the_backfill_once_and_goes_on_when_it_fails`
- AC9: `tests/test_postmerge_checks.py::test_no_check_idea_is_filed_while_the_backfill_fails`,
  `::test_nothing_is_closed_or_filed_on_a_result_while_the_backfill_fails`,
  `tests/test_ideas_group_followups.py::test_no_group_is_filed_while_the_backfill_fails`,
  `tests/test_idea_origin.py::test_a_snapshot_has_no_origin_key_until_the_backfill_has_run`

## Rollout / migration

The merge restarts the runner, and its start runs the backfill. A host without a runner runs
`nw ideas backfill-origin` once.

## Split remainders

- IDEA-2148 — Listings keep generated ideas apart, and RESEARCHED ideas are not Open — `nw ideas` and `nw next`
  leave each generated class out unless its flag (`--checks`, `--failed-checks`, `--leftovers`) or
  `--all` is given, in the table, `--tree`, `--json` and counts, with a last line that says how many
  were left out; `nw ideas --query` searches all. JSON idea rows, `nw queue unqueued` idea rows and
  the ideas page's `nw.ideas` rows gain `origin`. The ideas page takes the class from `origin`, not
  the title, and has one checkbox per class where the review follow-ups one is. In every tab the
  list hides each class until its box is ticked, and each box shows when the selected tab has ideas
  of that class. The Open tab's number and each project's `N open` count the ideas of class `none`
  plus the ticked classes; the other tabs' numbers are unchanged. Opening a generated idea by its
  address ticks its class's box. A `RESEARCHED` idea goes to Built when its spec is `done`, else to
  Dropped with the pill `Researched`, never to Open (`ideas_board.classify` does not know the
  state). That bucketing is shared, so the TUI ideas tab moves such ideas out of Open too. The
  roadmap's idea filters, `nw hub` and the TUI ideas tab keep listing generated ideas. (needs: this)

## Post-merge checks

- AC10 — passed 2026-12-28 — IDEA-2024-20261228-6af7 — `<data_dir>/idea-origin-backfill.done` exists, and every heading in the ideas files that carries one of the markers has an `:ORIGIN:` property, unless its title was edited after the backfill. — evidence: /home/bruno/.local/share/nightwright/idea-origin-backfill.done exists and contains "marked 751". The ideas files are in /home/bruno/work/org/ai (org_ideas_file default; that is the only place I found them). Across the 19 ideas*.org files there, including the rotated files and ideas-archive.org, I counted 754 headings with a marker. Those are the [postmerge ...] and [checkfail ...] suffixes and the nwfu:, nwfug:, wtfu: and wtfug: prefixes. I counted 754 `:ORIGIN:` lines in the same files. The two counts match file by file, for example 254/254 in the archive and 14/14 in ideas.org. In ideas.org every marked heading is followed by an `:ORIGIN:` line with the right class: the nwfug: headings have review-leftover, and the postmerge headings have postmerge-check. The 3 extra headings over the 751 the backfill marked were filed after it ran, and they carry `:ORIGIN:` too, as the spec's code now writes it. I found no marked heading without `:ORIGIN:`.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
