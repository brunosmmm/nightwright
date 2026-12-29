---
id: SPEC-0870
title: "Home page: suggested next work when the queue is idle"
short_title: "Suggested next on the home page"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2021
parent: SPEC-0651
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, queue, dashboard]
depends_on: [SPEC-0717, SPEC-0799, SPEC-0829, SPEC-0840, SPEC-0846, SPEC-0848, SPEC-0849, SPEC-0855, SPEC-0861, SPEC-0862]
---

## Context

[SPEC-0829](./0829-suggest-what-to-queue-when-the-system-is-idle.md) lists at most five checked
backlog items (`nw queue suggest`, `agentic/suggest.py`, `view()`), but only the command line shows
them. The human mostly answers on a phone, from the dashboard. When nothing is queued, the home
page's Queued panel only says "Nothing is queued."

The head of that panel already has the trigger "N suggestions" for queue order suggestions
([SPEC-0799](./0799-show-queue-order-suggestions-on-the-dashboard.md)).

## Goals / Non-goals

**Goals**
- An empty Queued panel offers the suggested work, and a person can act on each entry there, on a
  phone too.
- With work queued, the suggestions stay one tap away.
- Work suggestions and order suggestions cannot be confused.

**Non-goals**
- Adding, closing or filing anything without a click.
- Changing how candidates are chosen, ranked or checked, or when the runner checks them.
- Any other change of layout.

## Decision

The dashboard serves the `nw queue suggest` list as a snapshot section. While the queue has no rows,
the Queued panel shows it under "Suggested next", in the style of queued rows, with the actions each
entry allows. While the queue has rows, only a link `N work suggestions` stands in the panel head
and opens the same rows. The order trigger is renamed to `N order suggestions`. Every write is a
person's click.

## Design

### 1. Entry fields (`agentic/suggest.py`)

`view()` gets `shown: Callable[[str], bool] | None`; candidates of a project it rejects are dropped
before ranking and the limits. Each entry of `nw.queue.suggest.v1` also carries (added keys only):
`kind` (`idea`, `spec` or `cleanup`), `idea_id`, `spec_id`, `size`, `size_source` (`spec`,
`estimate` or null), `created` (date or null) and `built_by` (list, empty unless close).

The filing that `nw queue suggest cleanup KEY` does in `cli_suggest.py` moves into a function in the
suggestion modules that the command and the dashboard both call. The command behaves as before.

### 2. Snapshot (`agentic/dashboard/work_suggestions.py`, `snapshot.py`)

`view()` reads specs, ideas and git, so a snapshot build never waits for it. `work_suggestions.py`
holds its last result and recomputes it on one background thread when the size or mtime of the
suggestion store, the event projection, an ideas file or the user config changed, or the result is
5 minutes old; at most once in 30 seconds. A new result moves a counter that
`snapshot.watermark()` includes.

A successful write (hide, never, unhide, close, clean-up, or an add by either route of §4) removes
the entry's key from the held result at once and moves the counter, so no later snapshot shows the
handled entry. It then starts a recompute that the 30-second limit does not delay, and the result of
a computation started before the write is discarded. After Undo the row returns with that recompute.

A top-level section `work`, listed in `TOP_KEYS`, which fails alone:
`{"suggestions": [entry + "identity"]}`. `identity` is the record queued rows carry. It passes
`rules.project_shown` as `shown`, so nw's own work is left out unless `develops_nw` is set
([SPEC-0861](./0861-hide-nw-s-own-work-and-code-notices-unless-the.md)). Before the first result
the list is empty. The section has no clock-dependent value.

### 3. Home page (`static/home.js`, `app.js`, `app.css`)

**Empty queue.** The panel body shows the label "Suggested next" and up to five rows. The head stays
"Queued 0". With no entry it says "Nothing is queued." as now, plus "work suggestions unavailable"
when the section is an error. The dock is no taller than it would be for five queued rows; rows
that do not fit stand behind the panel's `N more` trigger.

**Row.** In the queued row's style: rank number, project marker, `IDEA-n / SPEC-n` (whichever the
entry has; a clean-up row has neither), title; a second line with why now and size; then the action
buttons.

- **Why now:** the entry's `reasons` without the size one, joined with " · ". A partly built entry
  starts with "partly built". With nothing to say: "still wanted, filed DATE" (without the date when
  null). A close entry says "Already built by REF": the first spec in `built_by`, else its first
  commit. A clean-up entry adds its verdict counts.
- **Size:** `size m`, with "(estimate)" for an estimate; nothing when `size_source` is null.

| Entry | Buttons |
|---|---|
| work, `idea` or `spec` | Add to queue, Not now, Never |
| close, with `idea_id` | Close idea, Not now, Never |
| close, no `idea_id` | Not now, Never; the row also shows the entry's `note` |
| `cleanup` | File clean-up, Not now, Never |

A close entry of a spec shows the `note` (set the spec's status by hand) in its panel.

**Evidence.** Hover, or a tap on the row outside its buttons, opens the page's pinned panel with the
title, verdict, evidence, `built_by`, the note and, for a clean-up, its members.

**Queued work.** With at least one queued row and one entry, the head has the trigger
`1 work suggestion` or `N work suggestions` directly after the order trigger's place. Its panel,
titled "Work suggestions", holds the same rows with the same buttons. The order trigger and its
panel title read `1 order suggestion` / `N order suggestions`; "N changed by nw" is unchanged.

**Phone.** Rows take the full width, the buttons wrap below the text and are at least 44px high, and
nothing scrolls sideways.

### 4. Actions

- **Add to queue** opens the row's panel and starts the preview of the existing add dialog there: for
  an `idea` entry the control of `app.js` `ideaQueueControl`
  ([SPEC-0717](./0717-roadmap-page-add-to-queue-on-idea-blocks-and.md),
  `/api/ideas/<IDEA-n>/plan|apply`); for a `spec` entry (internal SPEC-NNNN or outbound PROJ-NNNN)
  the same control posting `{"form": "add"}` to `/api/suggest/<key>/plan|apply`, which calls
  `queue.plan_add(cfg, spec_id)` on plan and the add apply that the roadmap's add uses
  (`queue.apply_add`, by human, same conductor mail) on apply. The roadmap route is not used: it
  takes only internal specs. A refusal shows its reason. Nothing is queued before Confirm.
- The others go to `POST /api/suggest/<key>/(plan|apply)`
  (`agentic/dashboard/work_suggestion_actions.py`, routed in `server.py` through `_post_answer`, so
  CSRF, origin, audit and `no-store` are those of the other writes). The body is `{"form": …}`, plus
  `plan_token` on apply; other fields or forms are a 400. The token binds the key, the form, the
  caller and, for `add`, `close` and `cleanup`, what the plan showed.

| Form | Apply does | Confirm step |
|---|---|---|
| `not_now` | `suggest.hide(cfg, key, by="human")` | no, one click posts both |
| `never` | the same with `never=True` | no |
| `unhide` | `suggest.unhide(cfg, key)` | no |
| `add` (`spec` entries only) | `queue.apply_add` | yes |
| `close` | `explore.close_idea(cfg, idea_id, "drop", reason="already built: REF")` | yes |
| `cleanup` | the filing function of §1; queues nothing | yes |

`close` and `cleanup` are checked again at plan and apply: the key must still be a close entry, or a
clean-up entry, with a fresh check. Otherwise, or when the hide, close, add or clean-up raises
`ValueError` or `SystemExit`, the reply is a 409 with the reason and nothing is written, except that
a clean-up can fail after its idea was filed; the reply's `error` then names the new idea and the
command that drops it, as the filing function words it. A successful write updates the held result
(§2) and expires the snapshot cache.

A successful `cleanup` replies with `idea_id`, `closed` and `left` (members that could not be
closed). The page shows "Filed IDEA-n" below the list and, for each member in `left`, its id, the
error and the command, until the page is reloaded.

On success the row leaves the page at once. While an action runs its row's buttons are disabled; a
failure shows the reply's `error` on the row. After Not now or Never a line "Hidden: TITLE · Undo"
stands below the list until the page is reloaded or another entry is hidden.

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: The home page offers checked work when the queue is empty
    inside: system
    parts:
      - {name: Dashboard, mark: changed, says: Shows entries and takes a person's clicks, file: dashboard/}
      - {name: Work suggestions, mark: changed, says: "Gives sizes and ids, and files clean-ups", file: suggest.py}
      - {name: Queue}
      - {name: Ideas and specs}
    links:
      - [Dashboard, Work suggestions, lists and hides]
      - [Dashboard, Queue, adds on Confirm]
      - [Dashboard, Ideas and specs, closes on Confirm]
      - [Work suggestions, Ideas and specs, files clean-ups]
```

### Map changes

- `docs/specs/map/dashboard.yaml` gets `Work suggestions: reads and hides` under `uses`, and its
  `Ideas and specs` use reads `reads and closes`.
- `docs/specs/map/work-suggestions.yaml` changes `Ideas and specs: reads` to
  `Ideas and specs: reads and files`.

## Alternatives considered

- **Call `view()` inside the snapshot build** — every rebuild would wait for spec, idea and git reads.
- **Show the command to type** — no use on a phone.
- **Confirm Not now and Never** — two taps for a harmless act; Undo covers a wrong tap.
- **Keep "N suggestions" for order suggestions** — two near-equal links in one head.

## Acceptance criteria

- [x] Each `nw.queue.suggest.v1` entry carries the fields of §1; `shown` drops a project before the
      limits; `nw queue suggest cleanup` behaves as before.
- [x] The snapshot section `work` lists the entries with identity, leaves out nw's own project
      unless `develops_nw` is set, never waits for `view()` and fails alone.
- [x] With an empty queue the Queued panel shows "Suggested next" with at most five rows, each with
      marker, ids, title, why now, size and the buttons of the table in §3; with no entry it says
      "Nothing is queued.".
- [x] A built entry says "Already built by REF" and offers Close idea, not Add to queue.
- [x] Hover or tap shows the check's evidence.
- [x] With queued rows no suggested row is in the panel; the head has `N work suggestions`, which
      opens the rows, and the order trigger reads `N order suggestions`.
- [x] Add to queue shows the existing preview for an idea and for a spec entry, internal or
      outbound, and queues only on Confirm.
- [x] The snapshot built right after a successful write does not list the handled entry, also when a
      computation started before the write is still running.
- [x] A clean-up that fails after filing its idea shows an error naming that idea and the command
      that drops it; one that leaves members open shows "Filed IDEA-n" and each such member with its
      error and command.
- [x] Not now hides for 14 days, Never until the text changes, Undo restores; Close idea and File
      clean-up write only after Confirm, and File clean-up queues nothing.
- [x] The write route refuses a request without CSRF or with a wrong token, and a stale entry, with
      nothing written; its requests are audited.
- [x] At phone width the rows and buttons fit without sideways scrolling, buttons are at least 44px
      high, and at desktop width the dock is no taller than with five queued rows.
- [x] Loading the page and building the snapshot change no queue, idea, spec or suggestion store.

## Test plan

- **Automated tests:**
  - `tests/test_dashboard_work_suggestions.py` (new, `pytestmark = pytest.mark.fast`), with a
    temporary data dir and invented ideas, specs and stored checks: the section (fields, identity,
    `develops_nw`, a `view()` that blocks or raises, no writes, recompute on a changed store); each
    form of the route, Confirm tokens, CSRF, a stale entry, audit; the add of a suggested idea, of a
    suggested outbound spec entry and of an internal one with `develops_nw` set; the snapshot built
    right after each write does not list the entry, also while a `view()` started before the write
    is still running; a clean-up whose summary write fails after filing, and one that leaves a
    member open.
  - `tests/test_queue_suggest.py`, `tests/test_queue_suggest_integration.py`: the added fields,
    `shown`, and the clean-up command through the moved function.
  - `tests/test_dashboard_page_logic.py`: empty and filled queue, why-now and size texts, buttons
    per entry kind, both head triggers, pinned panel, one-click and Confirm actions, Undo, errors,
    the "Filed IDEA-n" lines and the members left open.
  - `tests/test_dashboard_layout.py`: phone and desktop widths with five long entries.
  - `tests/test_dashboard_snapshot.py`, `tests/test_dashboard_audit.py`,
    `tests/test_dashboard_suggestion_actions.py`, `tests/test_system_map.py`: the new section,
    route, trigger words and map changes.
  - `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists.
- **Manual verification:** none; the layout test covers both widths.
- **Regression guard:** the existing tests of the files above keep passing, changed only where they
  state the order trigger's words or the top-level snapshot keys.

### Test record (2026-12-28)

Run: `tests/test_dashboard_work_suggestions.py`, `tests/test_queue_suggest.py`, `tests/test_queue_suggest_integration.py`,
`tests/test_queue_suggest_cleanup.py`, `tests/test_dashboard_page_logic.py`,
`tests/test_dashboard_snapshot.py`, `tests/test_dashboard_audit.py`,
`tests/test_dashboard_suggestion_actions.py`, `tests/test_system_map.py` (all pass),
`tests/test_dashboard_layout.py` on a worker (pass), `python3 tools/test_tiers.py --check`. The
affected tests are left to gating. No manual verification.

After the first gate run, on a worker (all pass): the three failed tests, the files above, and the
other dashboard, main-state, forecast and identity test files that count loads, forbid processes or
writes, or read `app.css`.

- AC1: `tests/test_dashboard_work_suggestions.py::test_section_lists_fields_and_identity_and_writes_nothing`,
  `::test_a_project_rejected_by_shown_is_dropped_before_ranking`,
  `tests/test_queue_suggest_integration.py` (clean-up command).
- AC2: `tests/test_dashboard_work_suggestions.py::test_section_lists_fields_and_identity_and_writes_nothing`,
  `::test_own_project_is_left_out_unless_developed`,
  `::test_build_never_waits_and_the_section_fails_alone`.
- AC3: `tests/js/page_logic.test.js` "SPEC-0870 empty queue…", "…no entry says Nothing is queued…".
- AC4: `tests/js/page_logic.test.js` "SPEC-0870 empty queue…"; `tests/test_dashboard_work_suggestions.py::test_close_a_built_entry_on_confirm`.
- AC5: `tests/js/page_logic.test.js` "SPEC-0870 a tap on a row shows the check's evidence".
- AC6: `tests/js/page_logic.test.js` "SPEC-0870 queued work…".
- AC7: `tests/js/page_logic.test.js` "SPEC-0870 Add to queue…"; `tests/test_dashboard_work_suggestions.py::test_add_a_suggested_idea_by_the_idea_route`,
  `::test_add_an_internal_spec_entry`, `::test_add_an_outbound_spec_entry`.
- AC8: `tests/test_dashboard_work_suggestions.py::test_a_computation_started_before_a_write_is_discarded` and the `built()` assertion
  after each write in the hide, add, close and clean-up tests.
- AC9: `tests/test_dashboard_work_suggestions.py::test_cleanup_that_leaves_a_member_open`,
  `::test_cleanup_whose_summary_fails_after_filing`; `tests/js/page_logic.test.js` "SPEC-0870 File clean-up…".
- AC10: `tests/test_dashboard_work_suggestions.py::test_hide_and_undo`, `::test_close_a_built_entry_on_confirm`,
  `::test_cleanup_files_on_confirm_and_queues_nothing`; `tests/js/page_logic.test.js` "…Undo restores…",
  "…Close idea writes only after Confirm".
- AC11: `tests/test_dashboard_work_suggestions.py::test_refusals_write_nothing`, `::test_a_stale_check_refuses_close`,
  `::test_hide_and_undo` (audit), `::test_an_add_token_binds_the_spec_the_plan_showed`,
  `::test_a_close_token_binds_the_reference_the_plan_showed`,
  `::test_a_cleanup_token_binds_the_members_the_plan_showed`,
  `::test_a_token_binds_the_caller`.
- AC12: `tests/test_dashboard_layout.py::test_suggested_work_rows_fit`.
- AC13: `tests/test_dashboard_work_suggestions.py::test_section_lists_fields_and_identity_and_writes_nothing`.

### As shipped

- The moved filing function is `agentic/suggest_filing.py`; `cli_suggest` imports it.
- `add` and `close` are checked again through `suggest.current_entry` (a candidate with a fresh,
  listable check, not hidden).
- A clean-up row has no `identity` (it names no idea or spec); the page takes its marker from
  `project`.
- The counter moves only when the computed list differs from the held one.
  `test_watermark_on_an_empty_data_dir` states the watermark's added element; no computation
  starts while the data dir is missing.
- After the user config changes, a computation reads its `agentic` settings again.
- A wrong or expired confirm token is a 409, as on the roadmap route.
- The order trigger's words changed in the existing page-logic tests.
- The test suite stubs the background thread (`work_suggestions._start`, `tests/conftest.py`)
  everywhere but in the work-suggestions tests, because build-cost tests measure the build alone.
  No assertion changed for it.
- The page's styles for the rows stand before the ideas-page block of `app.css`, which must stay
  the file's ideas-only tail.
- The first step of [SPEC-0869](./0869-the-first-dashboard-says-not-started-yet-and.md) shows under
  "Nothing is queued.", so only while no work is suggested.
- The dashboard rereads `config.yaml` ([SPEC-0871](./0871-the-dashboard-keeps-old-settings-until-it-restarts.md)),
  so the held list records the settings it was computed with. After a reload it is withheld (the
  section is empty) and computed again without the 30-second wait. The section's own reread of the
  `agentic` settings applies only to a `cfg` that nothing reloads.

## Rollout / migration

No migration. The rows appear after the dashboard restarts with the new code.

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
