---
id: SPEC-0971
title: Top line says only 'update pending' instead of 'stale code'
short_title: "Top line says 'update pending'"
status: done
owner: user
kind: feature
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2323
parent: none
---

## Context

After each `nw` merge the top line of the dashboard turns amber with `stale code` (or
`runner restarting, no new work yet`) until the runner restarts, though nothing is wrong. The
words come from `troubleModel` in `static/home.js` and `assess` in `static/app.js`, and are shown
only with `develops_nw` (SPEC-0861); everyone else reads "nw is updating; new work starts shortly".

The server already holds what the restart waits for: the lease's `draining` carries `blockers`
(`{campaign, kind}`, a close also with `until`) and `until`, the latest expected end. An expected
end that is not after now is what `queue.py` `_expected_end` already calls overdue.

IDEA-2323 replaces IDEA-2217, whose attempt (SPEC-0904, never merged) put the explanation into the
phone's header and grew to 571 lines.

## Goals / Non-goals

**Goals**
- With `develops_nw`, a pending restart onto new code reads `update pending` in the top line, grey
  unless it is late.
- What the restart waits for and when it is expected is one line in the runner details of the main
  page.

**Non-goals**
- No change to `app.css`, to the header's layout or height, or to any other page.
- No change without `develops_nw`, to `nw` command output, or to the runner's restart behavior.
- No change to the runner card's table rows (`Code`, `Takes new work`).

## Decision

With `develops_nw`, both top lines say `update pending` wherever they said `stale code` or the
code-change restart words. It colors the dot grey, and amber only when the server marks the restart
late. The server writes one sentence about the restart, and the runner card shows it as sent.

## Design

**Server** (`agentic/dashboard/snapshot.py`, the `runner` section). Add `update`: `null` unless the
lease is draining with reason `code_changed` or `runner_code.stale` is true, else
`{"late": bool, "line": str}`.

- `late` is true only when the drain has a non-null `until` that is not after the build's `now`
  (the rule of `_expected_end`). A drain without an expected end is never late, and neither is
  stale code with no drain.
- The rows waited for are the drain's `blockers`, else its `waiting_on`.
- A campaign row is named `<kind words> of IDEA-n / SPEC-n` with
  `worknames.work_name(worknames.message_names(cfg, campaign=...))` and the kind words of
  `restart_wait_text`. A merge or repair campaign keeps its present name. A `sentinel` or
  `cadence` row is named by its kind words and the `campaign` value it carries. At most two rows
  are named, then `and N more`.
- `line` is one of:
  - `Update pending: waits for the close of IDEA-12 / SPEC-34; expected 14:05.`
  - `Update pending: waits for the close of IDEA-12 / SPEC-34; late, was expected 14:05.`
  - `Update pending: waits for the implement of IDEA-5 / no spec yet; time unknown.`
  - `Update pending: waits for nothing in flight; time unknown.` (draining, no rows)
  - `Update pending: the restart has not begun; time unknown.` (stale, not draining for new code)
- The time is `until` as server-local `HH:MM`. It is given only when every row waited for has an
  `until`, or when the restart is late; otherwise the line says `time unknown`.

**Browser** (`static/home.js`, `static/app.js`). One helper in `home.js`, used by both top lines,
says whether an update is pending: `develops_nw`, a readable runner, and either
`draining.reason === "code_changed"` or `runner_code.stale`.

- When pending, neither `stale code` nor `runner restarting, no new work yet` is said; the words
  are `update pending`, once, with no explanation, item name or time.
- `runner.update.late` true: the words count as a warning (amber). Otherwise they are appended
  without raising the level, and when they are all there is to say the dot is grey (`g` / `grey`).
  Red and other amber causes keep their color.
- The words are not added to `WORDS`, so `app.js` gives the line no extra wrapping class.
- A drain for any other reason keeps `runner stopping, no new work`. Without `develops_nw` nothing
  changes. The browser compares no times and formats none for this.

**Runner card** (`home.js`, the `runner` details). With `develops_nw` and `runner.update` set, its
`line` is shown as one note. It takes the place of the sentence "The runner is restarting on new nw
code and takes no new work until then. Nothing to do.". The note for a stopping runner stays.

```nw-picture
part: Dashboard
picture: none
```

## Alternatives considered

- **Explain the wait in the header** — SPEC-0904's way; it changed the phone header's layout.
- **Decide lateness in the browser** — needs date code there, which the idea rules out.
- **Read "overdue" out of the queued rows' `restart_wait` text** — parses prose, and there is no
  such text when nothing is queued.

## Acceptance criteria

- [x] With `develops_nw` and only a code-change drain or stale code, not late, both `troubleModel`
      and `assess` give exactly `update pending` with a grey dot.
- [x] With `develops_nw`, neither top line ever contains `stale code` or
      `runner restarting, no new work yet`.
- [x] With `runner.update.late` true both give an amber dot (red if a red cause exists) and the
      words `update pending`, with no time or item name.
- [x] With another amber or red cause present, the line keeps that cause's color and words and
      also says `update pending` once.
- [x] Without `develops_nw`, the top lines and the runner card are as before; a stop drain still
      reads `runner stopping, no new work`.
- [x] The snapshot's `runner.update` is `null` with no code-change drain and no stale code, and
      otherwise has `late` and `line` as in the Design, naming items as `IDEA-n / SPEC-n`.
- [x] `late` is true only for a drain whose `until` is not after the build time.
- [x] With `develops_nw` the runner card shows `runner.update.line` as one note and no longer shows
      the "restarting on new nw code" sentence.
- [x] `app.css` is unchanged and the header layout tests pass.

## Test plan

- **Automated tests:** new `tests/test_update_pending_top_line.py`, with
  `pytestmark = pytest.mark.fast`.
  - Server: the runner section for no update, a close with a future `until`, one with a past
    `until`, a non-close row (`time unknown`), no rows, stale code without a drain, a sentinel row
    and more than two rows.
  - Browser (node, loading `home.js` and `app.js` as `tests/test_temp_space_notice.py` does):
    `troubleModel` and `assess` over pending, late, mixed with "need you", stop drain, and without
    `develops_nw`; the runner card shows the line.
- **Changed test:** in `tests/test_dashboard_layout.py`, the long-reason assertion of
  `test_the_wide_header_is_one_row_of_44_px` expects `update pending` instead of `stale code`.
- **Changed tests:** `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`;
  its `snap()` has `develops_nw: true`). Assertions under `develops_nw` that expect the old words,
  amber for stale code or a code-change drain that is not late, two-line wrapping for the restart
  words, or the "restarting on new nw code" card sentence expect the new behavior:
  - `healthLevel across the four levels` (stale `runner_code` is grey);
  - `SPEC-0861: stale code, Code and herdr watch show to nw's developers only`;
  - `SPEC-0861: a drain onto new nw code...` (its developer case);
  - `SPEC-0875 strip and headers` (the `code_changed` case);
  - `SPEC-0875 runner card` (the sentence is gone; with `runner.update` set its `line` shows).
- **Regression guard:** `uv run pytest -q tests/test_update_pending_top_line.py
  tests/test_dashboard_page_logic.py tests/test_dashboard_layout.py
  tests/test_temp_space_notice.py tests/test_dashboard_home_data.py
  tests/test_dashboard_snapshot.py` passes, and `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none.

### Test record (2026-12-29)

- `uv run pytest -q tests/test_update_pending_top_line.py tests/test_dashboard_page_logic.py
  tests/test_temp_space_notice.py tests/test_dashboard_home_data.py
  tests/test_dashboard_snapshot.py`: 126 passed; after one more server case, the new file again:
  19 passed.
- `nw gate test --cmd 'uv run pytest -q tests/test_dashboard_layout.py'`: GATEJOB-5707 passed.
- `python3 tools/test_tiers.py --check`: exit 0. The affected tests were left to gating.

Tests per criterion (`new` is `tests/test_update_pending_top_line.py`):

- AC1: `new::test_a_pending_update_alone_is_grey_and_amber_only_when_late`
- AC2: `new::test_another_cause_keeps_its_color_and_words_and_the_update_is_said_once`;
  `tests/js/page_logic.test.js::SPEC-0875 strip and headers`
- AC3: `new::test_a_pending_update_alone_is_grey_and_amber_only_when_late` (amber), the late drain
  with the runner down in `new::test_another_cause_keeps_…` (red)
- AC4: `new::test_another_cause_keeps_its_color_and_words_and_the_update_is_said_once`
- AC5: `new::test_without_develops_nw_and_for_a_stop_drain_the_lines_are_as_before`;
  `new::test_the_runner_card_shows_the_servers_line_in_place_of_the_restart_sentence`
- AC6: `new::test_no_update_without_a_code_change_drain_or_stale_code`,
  `new::test_stale_code_with_no_drain_for_new_code_has_not_begun_and_is_not_late`,
  `new::test_a_close_is_expected_late_or_unknown`,
  `new::test_a_row_without_an_end_makes_the_time_unknown_unless_late`,
  `new::test_at_most_two_rows_are_named_and_kinds_use_the_restart_words`,
  `new::test_a_sentinel_or_cadence_row_is_named_by_what_it_carries`,
  `new::test_the_rows_are_the_blockers_else_what_the_drain_waits_on`
- AC7: `new::test_a_close_is_expected_late_or_unknown`
- AC8: `new::test_the_runner_card_shows_the_servers_line_in_place_of_the_restart_sentence`
- AC9: `tests/test_dashboard_layout.py::test_the_wide_header_is_one_row_of_44_px`; `app.css` is not
  in the diff

### As shipped

- `WORDS.restarting` and `drainWords` are removed from `home.js`: nothing says those words now.
- The kind words are `queue.RESTART_KIND_WORDS`, shared with `restart_wait_text`.
- Item numbers are written as `work_name` gives them, so an idea reads `IDEA-012`.
- `update pending` stands where `stale code` stood, and `assess` also says it in its red line.
- A row reads `the <kind words> of <item>`, and two named rows are joined by `, `.
- Without `runner.update` (an older server) the runner card is as before.

## Clock Log

## Rollout / migration

None. `runner.update` is an added key; a page without it still shows the grey `update pending`.
`late` is decided when the server builds the document, so it shows from the next rebuild after the
expected end.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
