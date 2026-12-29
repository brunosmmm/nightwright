---
id: SPEC-0864
title: "Listings keep generated ideas apart, and RESEARCHED ideas are not Open"
short_title: "Generated ideas kept apart in lists"
status: done
owner: user
kind: feature
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2148
parent: SPEC-0651
depends_on: [SPEC-0857]
tags: [agentic, ideas, dashboard]
---

## Context

nw files ideas on its own: post-merge check ideas, failed-check bugs and review leftovers.
[SPEC-0857](./0857-mark-generated-ideas-checks-review-leftovers-when.md) gave each of them an `:ORIGIN:`
property with its class (`postmerge-check`, `check-failed`, `review-leftover`; no value is `none`)
and left the listings to this spec.

Today the listings mix them with everything else:

- `nw ideas` and `nw next` print them like any other idea (`report.ideas`, `report.next_ideas`).
- JSON idea rows, `nw queue unqueued` idea rows and the ideas page's rows do not say the class.
- The ideas page (`agentic/dashboard/static/ideas.js`) finds review follow-up groups by a title
  pattern, hides only those, and counts them in the Open number.
- `ideas_board.classify` does not know the state `RESEARCHED`, so such an idea can sit under Open.

## Goals / Non-goals

**Goals**
- `nw ideas`, `nw next` and the ideas page show the ideas a person filed, unless generated classes
  are asked for.
- Every JSON idea row named in *Design* says where the idea came from.
- A `RESEARCHED` idea is never listed as open on the ideas page or the TUI ideas tab.

**Non-goals**
- The roadmap's idea filters, `nw hub` and the TUI ideas tab keep listing generated ideas.
- `nw ideas export`, `nw digest` and `nw queue unqueued` list the same ideas as before.
- A new class, or a way to set or edit `:ORIGIN:` (SPEC-0857).
- Having the queue handle or clean generated ideas by itself (IDEA-2027).

## Decision

`nw ideas`, `nw next` and the ideas page leave each generated class out until it is asked for: a
flag per class or `--all` on the command line, a checkbox per class on the page. The class comes
from `:ORIGIN:`, never from the title. A `RESEARCHED` idea is bucketed as Built or Dropped.

## Design

```nw-picture
part: Command line and terminal app
picture: none
```

### The class of an idea

`idea_origin.class_of(<:ORIGIN: property>)`. An idea without the property, or with a value that
does not parse, is `none` and is always listed. The listings only read; they do not run the
backfill.

| Class | Flag | Words in the left-out line | Page box |
|---|---|---|---|
| `postmerge-check` | `--checks` | post-merge checks | Include N post-merge checks |
| `check-failed` | `--failed-checks` | failed checks | Include N failed checks |
| `review-leftover` | `--leftovers` | review leftovers | Include N review follow-ups |

### `nw ideas` and `nw next`

Both commands (`cli.py`) get the three flags. The filtering is done in `report.ideas` and
`report.next_ideas`, on the collected rows. `collect_idea_tasks` and `collect_next_tasks` stay as
they are, because the hub, the digest, the export, the TUI and the board use them.

- A generated class is removed from the result unless its flag or `--all` is given. The other
  filters (`--state`, `--kind`, `--project` and the rest) apply as before.
- It applies to the table, `--tree` and `--json`. The `N shown` header and the tree's project and
  node counts are made from what is left.
- `--tree` keeps its context rule: a removed idea that is the ancestor of a listed one is still
  drawn dim as context, as any ancestor outside the filter is.
- `--query` (and `nw idea search`) searches all classes, with or without the flags, and prints no
  left-out line.
- When at least one idea was removed, the last line of the output says how many, naming only the
  classes with a number above zero, for example:
  `left out: post-merge checks 1 (--checks) · review leftovers 2 (--leftovers); --all lists them too`.
  The number is of ideas removed from the result, after the other filters. It is printed also
  under `no matching ideas` and `no ideas need a next step`.
- With `--json`, stdout stays the one JSON document with its schema, and the left-out line goes to
  stderr.

### `origin` in JSON rows

- `report.idea_row`: `origin` is the stored `:ORIGIN:` value, omitted when the property is empty,
  like the row's other optional keys. This covers `nw ideas --json`, the search rows,
  `nw next --json` and the hub's idea rows.
- `queue.unqueued_view`: rows of kind `idea` get `origin`, the value or null. Spec rows do not.
- `dashboard/ideas_build._row` (the ideas page's list rows and details): `origin`, the value or
  `"none"`.

### The ideas page (`static/ideas.js`)

- An item's class is the first word of `row.origin` when it is one of the three; else it has none
  (also for a saved build without the key). The title pattern no longer decides it. It is still
  used to reword the title of a review group, only for an item of class `review-leftover`.
- The one "review follow-ups" checkbox becomes one checkbox per class, in the same place. All are
  unticked when the page is opened. A box shows when the selected tab, under the chosen project and
  search, has ideas of that class, and N is their number.
- In every tab the list hides a class until its box is ticked. The state pills and their numbers
  are made from the listed rows.
- The Open tab's number and each project's `N open` count the ideas of class `none` plus the ticked
  classes. The numbers of the other tabs count all classes, as they do today.
- Opening a generated idea by its address ticks the box of its class.

### `RESEARCHED` ideas

`ideas_board.classify`, after its `DROPPED` and `SHIPPED` rules: a `RESEARCHED` idea is `BUILT` when
its linked spec (after the supersede chain) is `done`, else `DROPPED`. On the page, a dropped row
whose state is `RESEARCHED` has the pill `Researched` instead of `Dropped`. The TUI ideas tab uses
the same function, so such ideas leave its Open bucket too.

## Alternatives considered

- **Filter inside `collect_idea_tasks`** — the hub, the TUI, the digest and the export would lose
  the generated ideas, which they keep.
- **The left-out count as a key of the JSON document** — changes the `nw.ideas.v1` and `nw.next.v1`
  documents for a note meant for the reader.
- **Keep the title pattern as a fallback on the page** — a title edit would again change what an
  idea is.

## Acceptance criteria

- [x] Without flags, `nw ideas` and `nw next` list no idea of the three generated classes, in the
      table, `--tree` and `--json`, and the `N shown` and tree counts do not include them.
- [x] `--checks`, `--failed-checks` and `--leftovers` each bring back their own class only; `--all`
      brings back all three, on both commands.
- [x] When ideas were left out, the last line says how many per class (on stderr with `--json`,
      whose stdout stays valid JSON); when none were, there is no such line.
- [x] An idea with a generated-idea marker in its title and no `:ORIGIN:` is listed by default.
- [x] `nw ideas --query` and `nw idea search` find ideas of every class.
- [x] `nw hub --json` still lists generated ideas.
- [x] `nw ideas --json` and `nw next --json` rows have `origin` for an idea that has the property;
      `nw queue unqueued --json` idea rows and the ideas page's list rows have it for every idea
      row (null and `"none"` when there is no value).
- [x] On the ideas page each generated class is hidden in every tab until its box is ticked, the
      box shows only when the selected tab has ideas of that class, and the class follows `origin`
      whatever the title says.
- [x] The Open tab's number and each project's `N open` count class `none` plus the ticked classes;
      the numbers of the other tabs do not change when a box is ticked or unticked.
- [x] Opening a generated idea by its address ticks its class's box and shows the idea in the list.
- [x] A `RESEARCHED` idea is in Built when its spec is `done`, else in Dropped with the pill
      `Researched`, and is in the Open bucket of neither the page nor the TUI ideas tab.

## Test plan

- **Automated tests**
  - New `tests/test_ideas_listing_classes.py` with `pytestmark = pytest.mark.fast`: `nw ideas` and
    `nw next` over ideas of all four classes (table, `--tree`, `--json`, counts, each flag,
    `--all`, the left-out line and its stream, none when nothing is left out, the empty result);
    a title marker without `:ORIGIN:`; `--query`; `nw hub --json`; `origin` in the JSON rows of
    `ideas`, `next` and `queue unqueued`. `python3 tools/test_tiers.py --check` exits 0.
  - `tests/test_dashboard_ideas_integration.py`: the built list rows carry `origin`.
  - `tests/js/ideas.test.js`, run by `tests/test_dashboard_page_logic.py`: class from `origin`, the
    three boxes, hiding in each tab, the Open and project numbers, the other tabs' numbers, opening
    by address, the `Researched` pill. Its follow-up cases get `origin` on their rows.
  - `tests/test_tui_ideas_board.py`: `classify` for `RESEARCHED` with a `done` spec, another spec
    and no spec; the board's Open bucket does not hold them.
- **Manual verification:** none before merge.
- **Regression guard:** `tests/test_ideas.py`, `tests/test_workflow.py` and
  `tests/test_agentic_queue_visibility.py` pass, and the project's gates pass.

### Test record (2026-12-28)

Run on this computer:

- `uv run pytest -q -n 4` on `tests/test_ideas_listing_classes.py`, `tests/test_dashboard_page_logic.py`,
  `tests/test_tui_ideas_board.py`, `tests/test_dashboard_ideas_integration.py`, `tests/test_ideas.py`,
  `tests/test_workflow.py` and `tests/test_agentic_queue_visibility.py`: 284 passed.
- `node --test tests/js/ideas.test.js tests/js/ideas_reader.test.js`: 84 passed.
- `python3 tools/test_tiers.py --check`: exit 0.
- After the gate rejected a raw stderr write (the left-out line with `--json` now prints through
  `render.err_console`): `uv run pytest -q -n 4 tests/test_rich_output_guard.py
  tests/test_ideas_listing_classes.py`: 32 passed.

On a worker box: `tests/test_dashboard_layout.py` passed (GATEJOB-5458). The affected tests and
the suites are left to gating.

Changed expectations, each by this spec: `test_classify` had `RESEARCHED` without a spec in Open;
the page's Open tab number no longer counts a hidden review group; a list row has the key `origin`.

In the list below, `L` is `tests/test_ideas_listing_classes.py` and `J` is `tests/js/ideas.test.js`.

- AC1: `L::test_the_table_and_tree_leave_generated_classes_out_and_say_so`,
  `L::test_json_leaves_them_out_and_says_so_on_stderr`
- AC2: `L::test_each_flag_brings_back_its_own_class_only`,
  `L::test_all_and_the_three_flags_leave_nothing_out`
- AC3: the two AC1 tests, `L::test_the_count_is_taken_after_the_other_filters`,
  `L::test_an_empty_result_still_says_what_was_left_out`, `L::test_nothing_left_out_means_no_line`
- AC4: `L::test_the_table_and_tree_leave_generated_classes_out_and_say_so` (`zz-marked`)
- AC5: `L::test_query_and_search_find_every_class`
- AC6: `L::test_the_hub_still_lists_generated_ideas`
- AC7: `L::test_json_rows_have_the_stored_origin_when_there_is_one`,
  `L::test_unqueued_idea_rows_always_have_origin`,
  `tests/test_dashboard_ideas_integration.py::test_list_rows_say_where_an_idea_came_from`
- AC8: `J` "the class is the first word of origin, whatever the title says" and "each class is
  hidden in every tab until asked for; only the Open number follows"
- AC9: `J` "each class is hidden in every tab until asked for; only the Open number follows" and
  "a box for each class, unticked at first; the projects row and the tabs follow them"
- AC10: `J` "a generated idea opened by its address ticks its class's box and is listed"
- AC11: `tests/test_tui_ideas_board.py::test_researched_ideas_are_never_in_the_open_bucket`,
  `::test_classify`, `J` "the pill table, row by row"

## Rollout / migration

No data moves. The `:ORIGIN:` values come from SPEC-0857's backfill. The merge restarts the runner
and the dashboard is rebuilt with the new rows.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
