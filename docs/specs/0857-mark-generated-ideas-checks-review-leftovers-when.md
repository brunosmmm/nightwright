---
id: SPEC-0857
title: "Generated ideas are marked with where they came from when they are created"
short_title: "Mark generated ideas"
status: proposed
owner: user
kind: feature
created: 2026-12-28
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
result, and a review group is filed a second time. `nw ideas` and the ideas page list checks and
failed checks among the person's own ideas; only review leftovers are behind a checkbox, and only on
the page. A closed idea in state `RESEARCHED` (IDEA-1941, IDEA-1978) is counted as Open on the page,
because `ideas_board.classify` does not know that state.

## Goals / Non-goals

**Goals**
- Every idea says, in one field that only nw code sets, where it came from: post-merge check, failed
  check, review leftover, or none.
- What nw decides about a generated idea follows that field, not its title.
- The person's Open lists and count hold their own ideas; each generated class is one switch away.
- A `RESEARCHED` idea is not counted as open.

**Non-goals**
- A fifth class. The human named four values. Repeated-failure bugs
  (`src/nightwright/agentic/repeats.py`), split remainders and the clean-up idea a person files from
  suggested leftovers are `none`; the repeated-failure bug is still recognized by its title.
- Having the queue handle generated ideas by itself in new ways (IDEA-2025, IDEA-2027).
- Changing titles. The markers stay in the headings for people to read.
- The roadmap's idea filters, `nw hub` and the TUI ideas tab: they list what they list today (the
  roadmap's `Review follow-ups` filter reads the field).
- A command or page control that sets or edits the field.

## Decision

An idea gets the org property `:ORIGIN:`, written by the nw code that creates it. It holds the class
and the key of what caused the idea. No `:ORIGIN:` means `none`. Every reader that decides from a
title marker today reads this property instead. Existing ideas get it once from their markers.
`nw ideas`, `nw next` and the ideas page leave generated ideas out unless asked for, per class.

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
| `postmerge-check <campaign> ACn` | `postmerge-check` | the deferral capture in `auto_decisions.py` |
| `check-failed <campaign> ACn` | `check-failed` | the failed-check filing in `auto_decisions.py` |
| `review-leftover <token>` | `review-leftover` | both group filings in `followups.py` |
| absent | `none` | everything else |

`<token>` is what follows the marker's colon: the campaign id of a group, or the 12-hex finding key
of a single. The module formats and parses the value, and derives it from a heading (used only by
the backfill and the two fallbacks below). An unknown or malformed value reads as `none`.

`org_write.add_idea` gets an `origin=` argument, passed to `add_task` as an extra property. No CLI
command, web action or agent prompt passes it. Editing a heading does not touch the property.

### Readers

Each of these tests the property, and no longer the heading, to say what an idea is and which
campaign, criterion or finding it belongs to:

- `auto_decisions.py`: the lookup of an already filed check idea and of an already filed failed
  check bug; the lookup of the check idea whose epic the bug takes; the guard of
  `_close_check_idea` (the id must carry `postmerge-check <campaign> ACn`).
- `followups.py`: `find_marker`, `open_group_keys`, `_open_group`, `group_legacy`, and the check of
  a campaign's own group. `is_follow_up` and `follow_up_kind` take the property. `follow_up_kind`
  keeps its four return strings; the `repeated-failure bug` one still comes from the heading.
- `remainders.py`, `roadmap_view.py`, `roadmap_map.py`: their `is_follow_up` filters and the
  `follow_up` flag of the roadmap document.
- `queue.follow_up_of` (SPEC-0818). The idea snapshot a campaign stores gains `origin` (the value or
  null) wherever it stores `heading`. A snapshot with that key is authoritative. A snapshot stored
  before this change has no such key, and the markers of its stored heading decide; the ideas file
  is not parsed for it (SPEC-0454).
- `suggest.py` (`nw queue suggest`): uses the property of the idea; only when no idea entry exists
  does the campaign's stored title decide.
- `dashboard/ideas_build.py`: `_postmerge_check` takes campaign and criterion from the property.

The finding key, spec id and count that code parses out of a group or single heading stay parsed
from the heading: they are content, not the class.

The post-merge check runner (`postcheck.py`), `nw queue unqueued` and `nw next` do not match on a
title today. The runner needs no change: it finds its idea by the id in the deferral record.
`unqueued_view` rows of kind `idea` gain `origin`, and the text output names a generated class on
its row; no row is hidden. `nw next` changes as below.

### One-time backfill

`idea_origin.backfill(cfg)` walks every idea in the ideas file, the rotated ideas files and the
ideas archive. An idea without `:ORIGIN:` whose heading carries a marker (the two bracket markers at
the end, the four prefixes at the start) gets the value. It writes under the org write lock, adds
only that property (`:UPDATED:` is not changed), and addresses the entry by heading position, so a
duplicated id stops nothing. It then writes `<data_dir>/idea-origin-backfill.done`; with that file
present it does nothing.

It runs when the queue runner starts, before the first dispatch, and by hand as
`nw ideas backfill-origin`, which prints how many ideas it marked, or that it already ran. A failure
is journaled, leaves no done file, is tried again at the next start and does not stop the runner.

### `nw ideas` and `nw next`

Three flags on both: `--checks`, `--failed-checks`, `--leftovers`. Without its flag a class is left
out of the table, `--tree` and `--json`, and out of any count shown. `--all` includes all three, and
so does `nw ideas --query`. When the text output left some out, one last line says how many per
class and names the flag. JSON idea rows gain `"origin"`: `postmerge-check`, `check-failed`,
`review-leftover` or `none`. `nw ideas export` is unchanged.

### Ideas page

- The `nw.ideas` rows built in `ideas_build.py` gain `origin`, with the same four strings.
- `static/ideas.js` takes the class from `origin`, not from the title. The title rewrite of a group
  heading stays as it is.
- The one checkbox becomes up to three, in the same place: `Include N post-merge checks`,
  `Include N failed checks`, `Include N review follow-ups`. Each shows when the open tab has such
  ideas, starts unticked and works on its own.
- The Open tab's number counts the ideas of class `none` plus the ticked classes. The other tabs'
  numbers are unchanged.
- `ideas_board.classify`: an idea in state `RESEARCHED` goes to `built` when its spec is `done`,
  else to `dropped`, where `identity.py` already counts it in epic roll-ups. Its pill reads
  `Researched`, not `Dropped`.

## Alternatives considered

- **A tag** — tags are free text that anyone changes; the human asked for a field.
- **The class alone, with campaign and criterion still read from the title** — a hand edit would
  still stop the check idea from closing.
- **Fall back to the title whenever the property is absent** — a title edit would keep changing what
  an idea is.
- **A new `Closed` tab for `RESEARCHED`** — it would change the page's approved layout for a state
  that is already counted as dropped.

## Acceptance criteria

- [ ] A newly filed post-merge check idea, failed-check bug and review leftover group each carry the
      `:ORIGIN:` value of the table; an idea captured with `nw idea add` carries none, even when its
      text holds a marker.
- [ ] With the title of a check idea replaced by hand, a passed result still closes it, and no second
      check idea or failed-check bug is filed for the same record.
- [ ] With the title of a review group replaced by hand, further findings of its campaign go to the
      same idea, and it is still classified as a review follow-up.
- [ ] An idea with a marker in its title and no `:ORIGIN:` is treated as `none` by the SPEC-0818 wait
      rule, `nw queue suggest`, the roadmap filters and the ideas page.
- [ ] A campaign snapshot stored without the `origin` key is classified by its stored heading.
- [ ] The backfill gives marked ideas in the ideas file, a rotated file and the archive their value,
      leaves `:UPDATED:` and all other ideas unchanged, and a second run writes nothing.
- [ ] A runner start runs the backfill once; a failing backfill does not stop the runner and is
      tried again at the next start.
- [ ] `nw ideas` and `nw next` leave out each generated class unless its flag or `--all` is given,
      in text and JSON; the text output says how many are left out; `nw ideas --query` finds them.
- [ ] `nw queue unqueued` reports the `origin` of idea rows.
- [ ] On the ideas page each generated class has its own checkbox, unticked at first, and the Open
      number leaves out the unticked classes.
- [ ] A `RESEARCHED` idea without a done spec is counted under Dropped with the pill `Researched`,
      one with a done spec under Built, and neither under Open.
- [ ] (post-merge) The live ideas are marked. Check: `<data_dir>/idea-origin-backfill.done` exists
      and every idea in `nw ideas --all --json` whose title carries one of the markers has an
      `origin` other than `none`, unless its title was edited after the backfill.

## Test plan

- **Automated tests**
  - New `tests/test_idea_origin.py` with `pytestmark = pytest.mark.fast`: format and parse of the
    values including the legacy `wt` prefixes and malformed input; `add_idea` with and without
    `origin`; the backfill over ideas, rotated and archive files (values, `:UPDATED:` unchanged,
    second run, failure leaves no done file); the runner start calling it; the three flags, `--all`,
    `--query`, the hidden-count line and JSON of `nw ideas` and `nw next`.
    `python3 tools/test_tiers.py --check` exits 0.
  - `tests/test_postmerge_checks.py`: property on both filed ideas; close and dedupe with replaced
    titles.
  - `tests/test_ideas_group_followups.py`: group reuse with a replaced title; `group_legacy` by
    property.
  - `tests/test_followup_waits.py`: classification by property, title ignored, old snapshot.
  - `tests/test_queue_suggest.py`, `tests/test_roadmap_map.py`, `tests/test_roadmap_view.py`: title
    marker without property is an ordinary idea, property without marker is a follow-up.
  - `tests/test_agentic_queue_visibility.py`: `origin` on unqueued idea rows.
  - `tests/test_tui_ideas_board.py`: `classify` for `RESEARCHED` with and without a done spec.
  - `tests/test_dashboard_ideas_integration.py`: `origin` in the served rows.
  - `tests/js/ideas.test.js` (run by `tests/test_dashboard_page_logic.py`): three checkboxes, Open
    number, `Researched` pill.
  - Existing fixtures that mark a generated idea only by its title get the property.
- **Manual verification:** none before merge.
- **Regression guard:** the named files above and the project's gates pass.

## Rollout / migration

The merge restarts the runner, and its start runs the backfill. A host without a runner runs
`nw ideas backfill-origin` once.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; the named tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
