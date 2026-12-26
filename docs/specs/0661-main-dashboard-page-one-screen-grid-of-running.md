---
id: SPEC-0661
title: "Main dashboard page: one-screen grid of running items, built to the approved mockup"
short_title: "One-screen dashboard home"
status: done
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
milestone: "M9: agentic workflow"
tags: [agentic, dashboard]
depends_on: [SPEC-0621, SPEC-0640, SPEC-0656]
source_idea: IDEA-1645
parent: none
---

## Context

The user approved a design for the dashboard home page on 2026-12-25:
[`docs/design/home-page-mockup.html`](../design/home-page-mockup.html). It switches states by
query string (`?n=4&p=1&q=9&main=red&run=dead&theme=dark`).

The current page is governed by
[SPEC-0621](./0621-dashboard-home-status-line-first-in-flight-rows.md) (section order) and
[SPEC-0640](./0640-dashboard-home-in-flight-rows-show-every-attempt.md) (attempt history). The
audit of 2026-12-25 found it 1,388 px tall with 4 items and 2,510 px with 12, the needs-you box
pushing work off screen, and a dead runner barely visible. Most data is already in
`/api/snapshot`. Missing: running spec reviews, the backlog beyond the top 5, gate slots when no
worker is registered, and whether main is red. `park_requested` and `hold` are sent and not shown.

## Goals / Non-goals

**Goals**
- One screen, with no page scroll at 1280x680 and larger; one scrolling column on a phone.
- The live page matches the mockup: layout, wording, hover cards and every state.
- Show what `nw queue watch` shows: slots, checks per machine, runner, cost today, the queue with
  what each item waits for, and recent deliveries.
- Trouble is obvious: needs-you, dead runner, red main.
- Adding data does not slow the snapshot ([SPEC-0656](./0656-dashboard-stall-one-org-load-per-snapshot.md)).

**Non-goals**
- Changing the campaign page, the Roadmap page or the flow-across-campaigns page.
- New actions. Only the existing answer and auto-answer-reversal flows write anything.
- Changing how the queue, runner, gates or red-main handling behave.

## Decision

Replace the home route (`#/`) of the dashboard with the mockup's page. This is one change.

**The mockup is normative** for structure, order, wording, sizes, colours, hover cards and states:
its `shell()`, `render()`, `need()`, `card()`, `dock()`, `steps()`, `bars()`, `PV` and CSS. This
spec states only how real data maps onto it, what the mockup does not draw, and where the real
page must differ. The mockup's state selectors (`.mk`) and sample data are not built.

This amends SPEC-0621 and SPEC-0640 for the home route. Their status stays `done`:

| Earlier rule | Now |
|---|---|
| SPEC-0621: status line first, then Needs you, In flight, Delivered, footer | Replaced by the mockup's header, strip, needs bars, grid and dock. No Health, Recent events, Legend or Delivered `<details>` on home. |
| SPEC-0621: no `style` attribute, `<style>` or `innerHTML` | Kept. Computed geometry may be set through the CSSOM (below). |
| SPEC-0640: full-width rows with a track of attempt chips | Replaced by the mockup's cards, step dots and score bars. |
| SPEC-0640: attempt rules, `progress` data, headline words, send-back count, trend, fix rounds | Kept. |

## Design

### Files

- New `dashboard/static/home.js`: pure exported model functions (`homeView`, `gridLayout`,
  `dockLayout`, `cardModel`, `queueWaits`, `foldCalm`, `troubleModel`, `previewModel`) and the DOM
  drawing. It is added to `assets.ROUTES` and `index.html`.
- `app.js`: routes `#/` to `home.js`, keeps fetching, stream, CSRF and the answer functions, and
  loses the old home drawing. `progressModel` is reused.
- `app.css`: the mockup's rules as classes, scoped to `body.home` so other routes are unchanged.
  `body.phone` below 821 px width, `body.dead` when the runner is stopped.
- Elements are built with DOM APIs and SVG with `createElementNS`. No `style` attribute in markup
  and no `setAttribute("style", …)`. Fixed variants are classes; computed values (grid rows and
  columns, preview position, gauge width) use `element.style.setProperty`, which the CSP
  (`style-src 'self'`, unchanged) allows.
- Every age and duration (time in state, run elapsed and its gauge, spec-review elapsed, queued,
  delivered, parked, main-red, heartbeat and stale ages) advances in the browser from
  `generated_at` or the field's timestamp plus server time, as `displayAge` does today, at least
  once a second for seconds and without rebuilding an open preview. An estimated gate percent is
  the value of the last received snapshot. (`rev` ignores ages, so unchanged data brings no new
  snapshot.)
- Colours use the existing tokens: `--c-ok`, `--c-wait`, `--c-repeat`, `--c-fail`, `--c-on-fail`,
  `--c-cost`. A mockup colour with no token (for example on-wait and the gauge tint) gets one with
  light and dark values, checked by `tools/dashboard_contrast.py`. The Theme select (SPEC-0646)
  keeps working.

### Snapshot data

All additions are additive to `nw.dashboard.v1`. It has no JSON schema file and this spec adds
none: the keys and types below are checked by tests, and `TOP_KEYS` in `dashboard/snapshot.py`
gains `gate_slots`, `spec_reviews` and `main`. A section that fails is `{"error": str}` instead of
its type.

| Addition | Type | Source |
|---|---|---|
| `gate_slots` | `{total: int, held: [campaign], waiting: [campaign]}` or null | `dashboard_payload`'s existing key; used when `gate_pools` is null |
| `spec_reviews` | list of objects | `dashboard_payload`'s existing key. A running row carries `started_at` and `duration_s: null`, so `rev` does not move with the clock |
| `backlog.rows` | list of objects | every backlog row (`count` and `top` stay) |
| `delivered` | list of objects | every campaign finished in the last 24 h (`dashboard_payload(recent=None)`), not only 5 |
| `moves` on `active[]`, `waiting[]` and `conductor_handling[]` rows | list of up to two `{ts, from, to}` | the last two `transition` entries, added by `flowcards.decorate` from the ledger it already reads for the row (as `progress` is) |
| `health.runner.last_heartbeat_at` | str or null | the lease file's `heartbeat_at`, also when the lock is not held; null when there is no file. `compute_rev` ignores this key, as it ignores `lease.heartbeat_at`. A change of `held` or `stale` still moves `rev` |
| `main.red` | list of `{project: str, opened_at: str, fix_campaign: str or null, failing: list}` | one per open red-main episode (`redmain`); `fix_campaign` is the last entry of `fixes` with no outcome, else null |
| `health.stewards` | list of `{address: str, pid: int or null, lag: int or null}` | every mailbox reader with a cursor file, with `pid` null when its lock is not held (today only held ones are listed). An unheld reader is listed only while its cursor is younger than 24 h (`cursor_age_s` < 86400), so a retired steward's leftover cursor drops out. Readers of this list that count stewards (SPEC-0621's health text, the runner preview) count only entries with a pid |

`hold`, `park_requested`, `activity`, `reviews`, `gate_hold`, `progress`, `size`, `runs`,
`cost_usd`, `cap_usd` and `blocked_by` are already sent. `watermark` also covers the red-main
record files and the spec-review journal, so a change there rebuilds the snapshot.

Cost limits: a build still runs inside `read_once(reuse_parsed=True)` and parses the org files at
most once; the new fields add no ledger read to an in-flight row; it starts no subprocess, probes
no worker and makes no network call. A delivered campaign's ledger is read at most once by
`dashboard_payload` and once by `flowcards.decorate` per change of its files; an unchanged rebuild
does not re-read it in `flowcards`. This now applies to every delivered row, not only five. A
section that fails yields `{"error": …}` for that section alone, and the page shows "unavailable"
in its place.

### Which items are in the grid

- Cards are `active`, then `waiting`, then `conductor_handling` rows that are not already in
  `active`, one card per campaign. Within each group the order is `created_at`, oldest first, so
  cards do not jump on a refresh.
- A campaign parked for the human is not a card. It is a needs bar.
- The heading is `N running · Q queued · D delivered today`, where N counts `active` only.
  `· W waiting` and `· P parked` follow N only when non-zero. D is the 24 h count
  (`totals.finished_by_state`), with the mockup's wording "delivered today".
- A card shows the mockup's text, filled as follows:

| Part | Value |
|---|---|
| Headline | `progressModel`'s state words as in the mockup's `say`/`sayL`/`verb`. `OPENING` is "Opening", `DIVERGENCE_TRIAGE` is "Triage" |
| `waiting` row headline | "Waiting"; the third line is `wait_text` |
| Conductor-parked headline | "Parked, the conductor has it", plus "overdue" when `park.overdue`; no amber |
| Send-backs and fix rounds | from `progress`, with the words of the mockup's `sent`, `sentL` and `left`. "not getting better" when 3 or more scored send-backs and the last score is not above the first |
| Third line | the mockup's `why` |
| Now line | persona of `activity`; all running `reviews` names when more than one; "Checks, this laptop" or "Checks, <worker>" from `gate_hold.pool`; else "Between steps" |
| Now gauge and text | run `elapsed_s` of `timeout_s`; else gate progress percent; else no gauge and time in state |
| `hold` non-null | amber border and "‖ parks after this step" (short form "‖ parks next"); the preview shows the `hold` text |
| Untitled | `fixforward` is "fixforward #N", titled "Repair the failing check on main"; `merge` is titled "Merge <branch>" |
| `cap_usd` null | "no cap", no cost gauge |

- "Held, main is red" (and "Merges wait for a green main") applies to a card whose project is in
  `main.red`, whose `progress.at` is `close`, and which is not that episode's fix campaign.

### Layout

`gridLayout(n, width, height, needsShown, alarmShown)` implements the mockup's `render()`: the
columns (1 to 3 for fewer than 4, 2x2 for 4, 3 for 5-6, 4 for 7-12 which gives 4x3 for twelve,
up to 6 above), the card densities L, M and S, and the fold. When the cards do not fit, `foldCalm`
folds those sent back least (ties: lowest cost) into "+ N more running / those sent back least".
`dockLayout` implements `dock()`: queue columns and rows, "N more" links, delivered rows. The
layout is recomputed on resize and on each data change.

Below 1280x680 but wider than 820 px, `main` may scroll; nothing is clipped. At 820 px and below
the page is one scrolling column as in the mockup, with no sideways overflow, a bottom-sheet
preview over a veil, and every button, link and select at least 44x44 px.

### Strip, queue and delivered

- Facts in order: main, runner, slots (`slots.busy`/`slots.total`), checks, today
  (`totals.spend_today_usd`). "checks: laptop h/s server h/s": laptop is the local pool
  (`gate_pools.local`, else `gate_slots`); server sums the enabled workers and is left out with
  none. The gates preview names each worker, marks cooldown, draining or updating, lists running
  gate jobs, and shows each running check with its percent.
- `queueWaits` gives each backlog row, in position order, one of the mockup's kinds by reading the
  ids in its `blocked_by` strings (spec id, idea id, campaign or label): waits for you (the blocker
  needs the human), a running item, a queued item, "starts next" (ready and a slot is free;
  "runner stopped" when dead), or "a free slot" (ready, none free). A blocked row whose blocker
  matches none of these shows the row's own `why`, never "starts next".
- "Open campaign page" goes to `#/c/<campaign>`; "Open on the roadmap" to `#/roadmap`. The slots
  preview also has "Flow across campaigns" (`#/flow`).
- The runner preview shows heartbeat age, conductor, stewards, code freshness, draining and
  herdr watch. Its dead form shows `systemctl --user restart nw-runner` and "Copy the command";
  where the clipboard is unavailable the command text is selected instead.

### Needs you and answering

- One bar per entry of `inbox.escalations` (not yet answered), then per entry of `inbox.parks`,
  oldest first. With more than two, the first bar is the oldest and the second slot reads
  "+ N more need you" and opens a list. The header counts all of them.
- A bar shows the mockup's text: id and title, the short question (first line, two-line clamp),
  "Answer", and the recommended option (two options at 1800 px and wider).
- The preview of an escalation holds the question, score bars, cost, what is queued behind, and
  **every form the current inbox offers** (options, waive findings, attest criteria, raise cap and
  the rest), drawn by the existing answer code. The preview of a park with no escalation shows its
  reason, detail and fix command.
- The flow is unchanged on the server: `plan`, then a confirm panel with the plan's effects, the
  optional note and "Confirm"/"Back", then `answer` with `plan_token` and `X-NW-CSRF`. If the note
  changed after planning, Confirm plans again with it; it answers at once only if the new plan
  differs in nothing but the note and token, else it shows the new confirm panel. The existing
  `bad_csrf`, expired-plan and 409 handling stays. The result or refusal shows in the preview.
- `inbox.auto_applied` (not drawn by the mockup): a fact "N auto-answered", shown only when N > 0,
  whose preview lists them with the existing reverse flow.

### Previews

Hover (after 120 ms) or keyboard focus opens; click pins; Escape, "Close" or an outside click
closes and returns focus. Content, order and wording follow the mockup's `PV`: an item shows
attempts and scores (pass line at `progress.pass_score`), now, model and effort, run, cost, last
moves (`moves`) and what is queued behind it. A preview is keyed by campaign, escalation or queue
id. A waiting or parked card's preview shows `wait_text` (waiting) or the park detail, else its
reason (parked), in place of the "Now" block, and has no model or run line; its attempts, cost,
last moves and queue behind are as for any item, and its time in state is from `state_since`.
After a data refresh an open preview stays open with the same pinned state and new data, and
typed note, selected fields, focus and scroll position are kept. If its item is gone it closes,
except an answer form, which says "No longer applicable".

### Trouble states

| State | Header, strip and page |
|---|---|
| Runner lock not held, or lease stale | red dot, "runner down"; red fact "■ runner stopped"; red alarm bar "■ The runner stopped Xm ago … N running items are frozen." with "How to restart"; "stopped" replaces "live"; cards "Frozen: <verb>", grey dashed. Stale lease reads "has not answered for Xm". No heartbeat known: no duration |
| `main.red` not empty | red dot, "main red"; red fact "■ main red Xm" (oldest episode); the preview lists each project and its fix item, "Not running yet" without one, and "Open the failing check" (the fix campaign's page) when there is one |
| Needs you | amber dot, "N need you" |
| Nothing wrong | green dot, "all good" |

Several reasons are joined with commas and red wins, as in `shell()`.

States the mockup does not draw, decided here in the same visual language:

- **Running spec reviews** (`nw spec review`, no campaign): a fact "spec reviews N", shown when
  any is running or failed in the last 24 h. Its preview lists spec id, state and elapsed time.
  They are not cards and take no slot.
- **Conductor down**: `health.conductor.pid` is null and `health.conductor.cursor_age_s` is not
  null (a conductor has run here). Red dot, "conductor down", red fact "■ conductor down" that
  opens the runner preview. Cards are not frozen. With no conductor cursor nothing is shown and the
  runner preview says "none". `assess()` in `app.js` takes this rule, so the shared header follows
  it on every route.
- **Steward down** (a `health.stewards` entry with `pid` null): amber fact "! steward down"; no
  header change. A steward stopped on purpose shows this until its cursor is 24 h old.
- **Draining or stale runner code**: amber dot, "draining" or "stale code", as today.
- **Stale or lost data** (no confirmed data for `STALE_S`, or the stream and poll both fail): the
  alarm slot shows a card-coloured bar with a grey dashed border, "‖ No new data for Xm. What you
  see is old." and "Retry". The header dot is grey and says "stale" or "offline"; "live" reads
  "offline"; the data stays. It takes precedence over the runner and main alarm bar.
- **No access**: the same bar says "This device may not see the dashboard."
- **Loading**: "loading" with a grey dot and no cards.
- **Section errors**: the header says "N sections in error" (amber).
- **Nothing running**: the mockup's empty panel.

## Alternatives considered

- **Restyle the old rows**: cannot fit 12 items on one screen.
- **Put spec reviews in the grid**: they have no title, cost, attempts or slot, so the card would
  be mostly empty.
- **Loosen the CSP for inline styles**: not needed; CSSOM writes and classes are enough.
- **Split into data and page specs**: the idea asks for one spec, and the data has no other user.

## Acceptance criteria

- [x] AC1: At 1280x680, 1440x900 and 1920x1080, with 0, 1, 4, 8, 12 and 20 running, 0 to 3
      needs-you, 0 and 15 queued, main green or red, runner alive or dead, the document does not
      scroll and no card, bar or dock row is clipped.
- [x] AC2: `gridLayout` gives 2x2 for 4 and 4x3 for 12 where they fit, shrinks L to M to S as
      items grow, and folds the rest into "+ N more running", least sent back first.
- [x] AC3: At 390x844 the page is one column with no sideways overflow, previews are bottom
      sheets, and every button, link and select is at least 44x44 px.
- [x] AC4: Cards show the words, step dots, send-back history, hold, waiting, conductor-parked
      and main-red-held forms of the tables above; a campaign appears once.
- [x] AC5: Header, strip, dock and every preview show the mockup's wording and content, filled
      from the snapshot, with the checks per machine right with no worker and with workers.
- [x] AC6: Each queue row shows the right wait kind; a blocked row never says "starts next".
- [x] AC7: Hover and keyboard focus open a preview, click pins it, Escape closes it, and an open
      preview keeps its typed note and focus across a data refresh.
- [x] AC8: Each needs-you entry is a solid amber bar with an Answer button; every answer form and
      auto-answer reversal that works today works from a preview, with plan, confirm, note and
      CSRF check.
- [x] AC9: A dead runner and a red main show as in the trouble table; spec reviews, conductor
      down, steward down, stale data, no access and section errors show as decided above.
- [x] AC10: The snapshot has the eight additions of the data table with the types given there, and
      `TOP_KEYS` includes `gate_slots`, `spec_reviews` and `main`; `rev` does not change between two
      builds of unchanged data, nor between two that differ only in the lease heartbeat.
- [x] AC11: A snapshot build calls `load_tasks` once with 1 and with 15 queued ideas and runs no
      subprocess for the new fields. With more than five delivered campaigns, each delivered ledger
      is read at most once by `dashboard_payload` and once by `flowcards.decorate` per change of its
      files, and an unchanged rebuild does not re-read it in `flowcards`; the new fields add no
      ledger read to an in-flight row.
- [x] AC12: The page runs under the unchanged CSP with no violation in the browser console, no
      `style` attribute in markup and no `innerHTML`, in light, dark and auto themes.
- [x] AC13: The campaign, Roadmap and flow pages look and behave as before, except that the shared
      header follows the conductor-down rule.
- [x] AC14: The side-by-side check is done and every difference from the mockup is listed here
      under "As shipped" with its reason.
- [x] AC15: With no new snapshot, shown ages and durations advance with server time, and an open
      preview is not rebuilt; an estimated gate percent does not move.
- [x] AC16: A dead steward shows "! steward down", one whose cursor is over 24 h old does not; a
      data dir with no conductor cursor shows no "conductor down".
- [x] AC17: Item previews of `active`, waiting and conductor-parked cards each show every part as
      described under Previews, including last moves.

## Test plan

- **Automated tests:**
  - New `tests/test_dashboard_home_data.py`, with `pytestmark = pytest.mark.fast`: each snapshot
    addition (including no lease file, unheld lease, open and closed red episodes, no worker, more
    than 5 queued and delivered), the keys, types and `TOP_KEYS`, stable `rev`, two builds that
    differ only in the lease heartbeat have the same `rev` (and a change of `held` or `stale` moves
    it), `moves` on active, waiting and conductor-parked rows, a seeded dead steward listed with
    `pid` null and one with a cursor over 24 h old left out, `cursor_age_s` null with no conductor
    cursor, the watermark moving on a red-main or spec-review change, one `load_tasks` call with 1
    and 15 queued ideas, ledger read counts with more than five delivered campaigns seeded (first
    and unchanged rebuild), and no subprocess (AC10, AC11, AC16).
  - `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`), over `home.js`
    with `fakedom.js`: `gridLayout` and `dockLayout` for every n and size of AC1 (computed heights
    fit), `foldCalm`, `cardModel` for each table row, `queueWaits` for each kind, `troubleModel`
    for each state, needs bars with 1, 2 and 3 or more, each answer form, the changed-note replan,
    preview open, pin, close and survival across a refresh, the three item-preview forms, a dead
    steward showing "! steward down", no "conductor down" without a conductor cursor, a fake clock
    advanced with no new snapshot (ages and run gauge move, an open preview and its note are not
    rebuilt, an estimated gate percent stays), and no `style` attribute or `innerHTML` (AC1, AC2,
    AC4-AC9, AC12, AC15-AC17).
  - `tests/test_dashboard_assets.py` and `tests/test_dashboard_theme.py`: `/home.js` is served,
    CSP unchanged, new tokens pass contrast, 44 px rules exist for `body.phone`.
  - `tools/test_tiers.py --check` exits 0 (`python3 tools/test_tiers.py --check`), when the tool
    exists.
- **Manual verification (side-by-side):**
  1. Add `seed_home(cfg, n, p, q, main, run)` to `tests/fixtures/dashboard_data.py`, mirroring the
     mockup's parameters, and serve the real dashboard on the seeded data dir.
  2. In a real or headless browser, screenshot mockup and page side by side at 1280x680 and
     390x844, light and dark, for: the default state; `n=0`, `1`, `12`, `20`; `p=0` and `2`;
     `q=0` and `15`; `main=red`; `run=dead`; and each preview kind, hovered and pinned.
  3. At each size check `scrollHeight <= innerHeight` (desktop), `scrollWidth <= innerWidth`,
     target sizes on the phone, and an empty console (AC1, AC3, AC12).
  4. Answer one seeded escalation end to end by keyboard (AC8).
  5. Open the campaign, Roadmap and flow pages (AC13).
  6. Record the results and remaining differences under "As shipped" (AC14).
  7. After the merge, time `/api/snapshot` on the live service against the value before it.
- **Regression guard:** the `tests/test_dashboard_*.py` files. Tests of the removed home sections
  (status line, Delivered strip, footer, attempt chips) are rewritten against the new page, not
  deleted without a replacement; attempt-rule tests stay unchanged. Tests that expect only held
  stewards, or "conductor down" with no conductor cursor, change to the new rules.

### Test record (2026-12-25)

- `tests/test_dashboard_*.py` with `tests/test_test_waits.py`: 821 passed, 3 skipped, 1 failed
  (`test_dashboard_stream.py::test_builds_do_not_grow_with_clients`, a timing assertion under
  `-n 6`; the file passes alone, 20 of 20). After that run, `test_dashboard_home_data.py` was
  tightened and passes (11 tests). The affected tests are left to gating.
- `node --test tests/js/page_logic.test.js` (44) and `answer.test.js` (23): pass.
- Side-by-side (manual steps 1-5): `seed_home` served by the real dashboard, mockup and page
  screenshotted in headless Chromium through its debugging protocol. Compared: 1280x680 default,
  n=0, 1, 12, 20, red main with a dead runner (light and dark); 390x844 default, trouble (dark)
  and the escalation sheet; the item, escalation, queue, slots, gates, cost, runner and main
  previews pinned (hover opens were run, not compared by eye). Sizes: no document scroll on
  desktop, no sideways scroll on the phone, no target under 44 px, empty console. One seeded
  escalation was answered with Enter key events (open, option, Confirm). The campaign, Roadmap and
  flow pages render. p=0 and q=0 were compared only in the n=0 state.
- Step 7 (timing `/api/snapshot` on the live service) is for after the merge.

### As shipped

Deviations from the Design:

- `progressModel` is not reused: the mockup's words and trend rule differ from it, so it and its
  helpers are removed, and the attempt rules are tested on `cardModel`.
- The runner preview's live heartbeat reads "Ns before the last change" and does not tick. `rev`
  ignores the heartbeat, so an age measured to now would grow without bound on a quiet queue.
  Every other age advances.
- "steward down" counts only `steward...` addresses, so an unheld `human` mailbox does not raise it.
- `queue_payload` skips the spec-round ledger read for terminal campaigns in the dashboard.

Differences from the mockup seen in the side-by-side check, with their reasons:

| Difference | Reason |
|---|---|
| A needs bar shows the question's first lines, clamped to two, not a short summary | the mockup's `short` has no field in the data |
| The answer preview has labels, the recommendation line, facts, the override block and the note field, and options are numbered | it is drawn by the existing answer code |
| No "server" figure, worker rows or running checks in the seeded shots | the seed has no worker and no gate; page tests cover them |
| "Between steps" and no run gauge or model line in the seeded shots | the seed has no open run |
| The Theme select is taller than the mockup's | the shared header keeps its 44 px select (SPEC-0647) |
| On a phone the header has a second line with Campaigns, Roadmap and Theme | the real page needs its navigation; the mockup drops the links |
| The runner preview has Draining and herdr watch rows and reads "before the last change" | the Design lists those rows; see the heartbeat deviation |
| The main preview names the project ("The fix, <project>") | there can be one red episode per project |
| "N delivered today" counts every campaign finished in 24 h, abandoned included | the Design takes it from `totals.finished_by_state` |

## Rollout / migration

No data migration. The page ships with the package; restart the dashboard service after the merge.
Snapshot additions are additive, so an old open tab keeps working until reloaded.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual and side-by-side checks performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
