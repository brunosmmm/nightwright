---
id: SPEC-0799
title: "Show queue order suggestions on the dashboard"
short_title: "Order suggestions on the dashboard"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1792
parent: SPEC-0651
kind: feature
tags: [agentic, dashboard, scheduling]
depends_on: [SPEC-0741, SPEC-0751, SPEC-0794]
---

## Context

nw computes queue order suggestions
([SPEC-0741](./0741-queue-order-suggestions-from-known-facts-in-the.md),
[SPEC-0749](./0749-queue-order-priority-rules-and-time-estimate.md),
[SPEC-0759](./0759-removal-of-unneeded-waits-footprint-hub-files.md)). The runner keeps them in
`<data_dir>/ordering.json`, and `nw queue order apply` and `dismiss` answer them
([SPEC-0751](./0751-apply-dismiss-stats-and-tick-events-for-queue.md)). The dashboard does not show
them, so the person who directs the queue sees them only by running a command.

The human approved a mockup on 2026-12-27,
[`docs/design/time-and-order`](../design/time-and-order/README.md): the live dashboard with small
additions. The note on the idea says: "Keep the layout of the live page: only add what the mockup
adds. This idea: 'N suggestions' next to Queued, each with one button to do it and one to dismiss
it." The waiting time additions of the same mockup are built
([SPEC-0794](./0794-show-where-the-time-goes-on-the-dashboard-working.md)).

```nw-picture
part: Dashboard
picture: none
```

## Goals / Non-goals

**Goals**
- The home page says "N suggestions" next to Queued, and the panel behind it says what each one
  would change and why.
- One click takes a suggestion; one click dismisses it.
- A click is a checked, audited write that does what `nw queue order apply` or `dismiss` does for
  that id.

**Non-goals**
- Anything on the roadmap page, and an `ordering` key in the roadmap document. The idea's summary
  named both; the approved mockup adds no suggestions there, and the human's note limits this idea
  to "'N suggestions' next to Queued".
- Reordering by hand (IDEA-1868) and automatic reordering with undo (IDEA-1793).
- Showing notices (results with no edit). `nw queue order list` keeps showing them.
- "Apply all", and an undo of an applied suggestion.
- A change to how suggestions are computed, stored or estimated.

## Decision

`/api/snapshot` gets an `ordering` section, read from the order record without computing anything.
The home page draws the approved "N suggestions" trigger and panel from it. Two routes,
`POST /api/order/<result id>/plan` and `apply`, call `ordering_store` with the CSRF value, plan
token and audit of the other dashboard writes. One click posts both, so there is no confirm step.

## Design

### Snapshot (`agentic/dashboard/snapshot.py`)

A new top-level section `ordering`, listed in `TOP_KEYS`, which fails alone:

```json
{"suggestions": [{"id": "0123456789ab", "project": "…", "edit": "add_wait",
                  "reason": "…", "priority": null, "keeps": [], "saved_s": 1200,
                  "target": {"ref": "…", "campaign": "…", "identity": {}, "title": "…"},
                  "other":  {"ref": "…", "campaign": "…", "identity": {}, "title": "…"}}]}
```

- It reads `ordering_store.load(cfg)`: no lock, no facts collection, no model call, no write. An
  unreadable record makes the section an error.
- It lists entries with status `open` and kind `suggestion` whose target campaign is `QUEUED` now,
  sorted by `first_seen`, then id.
- `edit` is the edit's kind: `add_wait`, `drop_wait` or `prioritize`. `priority` is set for
  `prioritize`. `keeps` is the `add` list of a `drop_wait`, else empty. `saved_s` is
  `estimate.before_s - estimate.after_s`, or null when there is no estimate.
- `other` is the added or dropped `ref` of a wait edit, and null for `prioritize`. `identity` and
  `title` are the ones a queued row carries. A ref that names no campaign has only `ref`.
- A ref is looked up as `ordering.resolve` does it, with the suggestion's project and its target
  excluded: a campaign of the same project first; an idea or campaign id may also name another
  project's, a spec id never; the idea's own campaign before one that only builds its spec, then a
  live one before a merged one, then the newest. The section calls `resolve` on the same campaign
  entries `ordering_facts.gather` starts from (all but abandoned campaigns, with the idea ids that
  also mean them), built by one helper moved out of `gather` that both use.
- `snapshot.watermark()` includes the size and mtime of `ordering_store.record_path(cfg)`, so a
  dismissal, a refresh and a CLI answer rebuild the snapshot at the next check.

The section has no clock-dependent value, so `rev` moves only when its content does.

### Write routes (`agentic/dashboard/suggestion_actions.py`, `server.py`)

`server.py` routes `POST /api/order/<12 hex>/(plan|apply)` through `_post_answer`, so content
type, same origin, CSRF, audit (tagged `suggestion_id`), `no-store` and the snapshot cache expiry
after an apply are those of the other writes. The body is `{"form": "apply" | "dismiss"}`, plus
`plan_token` on the apply route. Any other field or form is a 400.

The token is `answers.mint_token` over the result id and the form, for the caller's identity. The
result id is a fingerprint of the deciding facts, so changed facts give another id.

| Form | `plan` (writes no campaign) | `apply`, after the token check |
|---|---|---|
| `apply` | `ordering_store.apply(cfg, [id], write=False)`; the item must be `would apply` | `ordering_store.apply(cfg, [id], write=True, by="human")`; the item must be `applied` |
| `dismiss` | the record's entry must be `open` | `ordering_store.dismiss(cfg, [id], by="human")`; the item must be `dismissed` or `already dismissed` |

- `plan` answers `{summary, effects, plan_token}`. `apply` answers `{summary}`, plus `campaign`
  for the form `apply`.
- A `refused` or `skipped` item, or an unreadable record, is a 409 with the item's reason as
  `error` and `status: "not_applied"`. When a `plan` of the form `apply` is refused, the route also
  calls `ordering_store.refresh(cfg, wait=False)`, so that a result that is gone leaves the page.
  That writes only the record and its events.
- A refused request on these routes also expires the snapshot cache, as an applied one does, so
  the page's next fetch shows the record as it is now.
- A click names the id, so it applies a `locked` or `never_automatic` suggestion, as a named id
  does in the CLI. The wait or priority is recorded as set by `human`, so nw does not change it by
  itself.
- After an applied suggestion the conductor gets an `info` mail that says what was changed and that
  there is nothing to do, as for a roadmap add. A failed mail is returned as `mail_error` and does
  not undo the change. A dismissal sends none.

### Home page (`static/home.js`, `static/app.js`, `static/app.css`)

- **Queued head.** With at least one suggestion, a trigger `1 suggestion` or `N suggestions` stands
  in the Queued head, before the "more" trigger, as in the mockup. With none, the head is as it is
  now. When the section is an error it reads `suggestions unavailable`, muted.
- **Panel** (the page's hover, pinned by a click; 520px wide at most, the list scrolls): the title
  `1 suggestion` or `N suggestions`, one card per suggestion, and the page's usual panel foot. With
  the panel open and none left it shows "Suggestions" and "None left."
- **Card.** The target (identity mark and title, or the bare `ref`), then:

| Edit | Line and second name | Why line | Buttons |
|---|---|---|---|
| `add_wait` | "should wait for", `other` | when the reason has "change the same files: F": "Both change F, so side by side they would collide."; else the reason | "Let it wait", "Not this one" |
| `drop_wait` | "does not need to wait for", `other` | "They share no files, and neither needs the other." and, with `keeps`, "It then waits for <refs>." | "Stop waiting", "Not this one" |
| `prioritize` | "should get priority N" | the reason | "Set priority N", "Not this one" |

- **Saving.** With `saved_s` over 60 the card adds "It and the work waiting for it finish about
  <duration> sooner." The mockup's words were "The whole queue finishes…", but the estimate covers
  only the target and the work that waits for it. Durations are written as SPEC-0794 writes them.
- **Clicking.** "Not this one" sends the form `dismiss`, the other button the form `apply`.
  `app.js` posts `plan`, then `apply` with its token, through its existing write helper, including
  the `bad_csrf` refresh and retry. Both buttons of the card are disabled while this runs. On
  success the card leaves the panel at once and the page fetches the snapshot again. On a failure
  or a timeout the card shows the reply's `error`, the buttons work again and the page fetches the
  snapshot again. A snapshot update while the panel is open keeps a card's disabled state and
  error.

## Alternatives considered

- **Compute suggestions while building the snapshot** — reads campaigns, specs and git on every
  build; the runner already keeps the record.
- **A confirm step after the click** — the human asked for one button to do it and one to dismiss
  it.
- **Call the CLI from the server** — `ordering_store` is the same code without parsing output.

## Acceptance criteria

- [x] `/api/snapshot` has `ordering.suggestions` with the fields above for every open suggestion of
      the record whose target is queued, and leaves out notices, dismissed, applied and expired
      entries and targets that are no longer queued.
- [x] Building the section computes no ordering and writes no file; an unreadable record makes only
      this section an error; and a change to the order record alone rebuilds the snapshot at the
      next check after an expiry.
- [x] The Queued head reads `1 suggestion` or `N suggestions` before the "more" trigger, is
      unchanged with none, and reads `suggestions unavailable` when the section is an error.
- [x] The panel shows each card with the words and buttons of the table for `add_wait`,
      `drop_wait` and `prioritize`, the saving line only with `saved_s` over 60, and "None left."
      when the last card goes.
- [x] One click on a card's button posts `plan` and then `apply` with no confirm step; the card
      leaves on success, and on a refusal it shows the server's reason with working buttons.
- [x] Applying through the routes edits the campaign as `nw queue order apply <id> --yes` does,
      with `by` `human`, marks the entry `applied`, and also works for a `locked` or
      `never_automatic` suggestion.
- [x] Dismissing through the routes sets the entry to `dismissed` and edits no campaign.
- [x] A `plan` edits no campaign. An apply with no, a wrong or another person's token, or a missing
      or wrong CSRF value, or from another origin, changes nothing.
- [x] A suggestion that is no longer current is answered with 409 and its reason, edits no
      campaign, and is no longer `open` in the record after the refused `plan`.
- [x] Every apply-route and plan-route request is in the dashboard audit with its result and
      `suggestion_id`.
- [x] An applied suggestion sends the conductor one `info` mail; a dismissal sends none.
- [x] The roadmap page and document are unchanged, and the home page fits its existing sizes with
      the trigger shown.

## Test plan

- **Automated tests:**
  - New `tests/test_dashboard_suggestion_actions.py`, with the one module-level marker
    `pytestmark = pytest.mark.fast`: both routes for both forms against a temporary queue (the
    campaign edit and its provenance, a locked and a `never_automatic` suggestion, plan writes no
    campaign, token, CSRF and origin refusals, extra fields, a gone suggestion and the refresh
    after it, the cache expiry after a refusal, an unreadable record, a second apply, audit lines,
    the mail and a failed mail).
  - `tests/test_dashboard_snapshot.py`: the `ordering` section (each edit kind, the filtered
    entries, ref lookup, where the same spec id in two projects resolves to the suggestion's
    project, no computation and no write, failing alone, an unchanged `rev` on an unchanged record,
    and a rebuild after a change to the order record alone and an expiry).
  - `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`): the trigger's
    three states, the cards of the three edit kinds, the saving line, the two posts of a click,
    disabled buttons, success, refusal, timeout, the `bad_csrf` retry, and a snapshot update with
    the panel open.
  - `tests/test_dashboard_layout.py`: the existing home page sizes with suggestions in the Queued
    head, and the open panel inside the window.
  - `tests/test_dashboard_assets.py`: the stylesheet rules hold.
- **Manual verification:** compare the words and places with `docs/design/time-and-order`
  (`build.py`, `mock.js`) and note the result under `### Test record`.
- **Regression guard:** the test files named above and `tests/test_dashboard_roadmap_actions.py`
  pass; `python3 tools/spec_lint.py` exits 0; `python3 tools/test_tiers.py --check` exits 0.

### Test record (2026-12-27)

Run in the campaign worktree. `test_dashboard_suggestion_actions.py` (23), `test_dashboard_snapshot.py`,
`test_dashboard_page_logic.py` (node tests), `test_dashboard_assets.py`,
`test_dashboard_roadmap_actions.py`, `test_dashboard_audit.py` and `test_dashboard_layout.py` (86)
passed. `test_the_sent_mark_survives_a_restart_and_gives_way_to_the_answer` failed in runs made on a
loaded machine and passed on every run after (it gives the roadmap rebuild 0.1 s).
`tools/test_tiers.py --check` exits 0. The affected tests are left to gating.

Manual: the words and places were compared with `docs/design/time-and-order` in a headless Chromium
screenshot of the open panel. They match but for the saving line (as the Design says) and the
differences under As shipped.

- AC1: `tests/test_dashboard_snapshot.py::test_ordering_lists_each_edit_kind_in_first_seen_order`,
  `::test_ordering_leaves_out_what_is_not_an_open_suggestion_of_a_queued_campaign`
- AC2: `::test_ordering_computes_nothing_and_writes_nothing`,
  `::test_an_unreadable_record_fails_only_the_ordering_section`,
  `::test_a_change_to_the_order_record_alone_rebuilds_after_an_expiry`
- AC3: `tests/js/page_logic.test.js` "SPEC-0799 the Queued head"
- AC4: same file, "SPEC-0799 the cards of the three edits" and "one click posts plan then apply"
- AC5: same file, "one click posts plan then apply" and "a refusal and a timeout"
- AC6: `tests/test_dashboard_suggestion_actions.py::test_apply_edits_the_campaign_as_the_cli_does`,
  `::test_apply_takes_a_locked_priority_suggestion_as_human`,
  `::test_apply_takes_a_never_automatic_suggestion`
- AC7: `::test_dismiss_edits_no_campaign_and_sends_no_mail`
- AC8: `::test_apply_edits_the_campaign_as_the_cli_does` (plan),
  `::test_apply_without_a_good_token_changes_nothing`,
  `::test_another_persons_or_an_expired_token_changes_nothing`, `::test_csrf_and_origin_are_required`
- AC9: `::test_a_gone_suggestion_is_refused_and_leaves_the_record_after_the_plan`,
  `::test_a_gone_suggestion_is_refused_at_the_dismiss_apply`
- AC10: `::test_every_request_is_audited_with_the_suggestion_id`
- AC11: `::test_apply_edits_the_campaign_as_the_cli_does`,
  `::test_dismiss_edits_no_campaign_and_sends_no_mail`
- AC12: `::test_the_roadmap_document_has_no_ordering`,
  `tests/test_dashboard_layout.py::test_home_fits_one_screen_and_stacks_on_a_phone`

After review (loop 1): the new helpers had taken `gather`'s `read_once` decorator; it is back on
`gather`, held by
`tests/test_dashboard_suggestion_actions.py::test_gathering_the_facts_reads_the_org_once_for_the_whole_computation`
(it fails without the decorator). That file, `test_dashboard_snapshot.py`,
`test_order_suggestions.py`, `test_order_drop_wait.py` and their `_integration` files passed.

### As shipped (2026-12-27)

Built to the Design, with these differences, most from the spec review's open findings:

- A `drop_wait` with `keeps` reads "It then also waits for <refs>, in its place.", because the
  target may keep other waits.
- A snapshot entry also has `locked`; its card reads "This replaces an order set by hand."
- The head's trigger is wrapped in a span, so that `sayMore` does not remove it.
- Both routes load the record first: an unreadable one is a 409 with its message, with no refresh.
- For the form `dismiss`, a gone suggestion passes `plan` and leaves `open` at the refused `apply`.
- A bad or expired token keeps `check_token`'s status, with its own words.
- A request the server's host and origin gate turns away before any route (a foreign `Origin`) is
  audited as for every write, without `suggestion_id`.
- An `ordering` section in error also counts in the status line's "sections in error".
- Two existing tests gained the new member: the audit line's key set (`suggestion_id`) and the empty
  watermark (the order record).

## Rollout / migration

No data moves. The section and routes appear when the dashboard runs the new code. A project with
ordering `off` has no open suggestions, so its home page is as before.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass; manual step performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
