---
id: SPEC-0618
title: "Dashboard: sticky header stays on top, and the health line counts parked campaigns"
status: done
owner: user
created: 2026-12-22
updated: 2026-12-22
kind: feature
source_idea: IDEA-1543
tags: [dashboard]
parent: none
---

## Context

Two dashboard defects were seen in the browser.

**Header show-through.** Scrolled flow-card mini graphs are visible through the sticky header.
`.top` (`src/nightwright/agentic/dashboard/static/app.css:42`) already has an opaque
`background: var(--bg)` and a `1px solid var(--line)` bottom border, but no `z-index`. The
dimmed mini graphs (`.flow-graph.is-dim`, `.flow-card.is-delivered .flow-graph`) have
`opacity < 1`. CSS paints such elements in the same layer as positioned elements, in document
order, so these later elements paint over the header. This cause is read from the stylesheet and
CSS painting rules; it has not yet been reproduced in a browser.

**Health line says "all good" with a parked campaign.** Seen with IDEA-1160-20261110-5c16
parked on `loop_exhausted`. `assess` (`static/app.js:135`) counts only `inbox.escalations` and
`inbox.parks`, and `inbox.parks` is built only from the human-owned `needs_you` rows. A park
owned by the conductor is listed in the snapshot's `conductor_handling` array, which `assess`
never reads (only its error form, through `errorSections`).

## Goals / Non-goals

**Goals**
- The sticky header hides everything scrolled beneath it, in light and dark.
- The health line says "all good" only when no campaign is parked or waiting on a human.

**Non-goals**
- No change to the snapshot schema, the queue's park classification or the inbox contents.
- No change to the CLI or TUI views.
- No new red condition, and no restyling of the header or flow cards.

## Decision

Give `.top` a `z-index` so it paints above the page content, keeping its existing opaque
background and hairline bottom border. Derive health from the campaign rows as well as the
inbox: any human-owned or conductor-owned park, or any open escalation, makes the line amber
with a count, never "all good".

## Design

### Header

`static/app.css`: the `.top` rule becomes

```css
.top { position: sticky; top: 0; z-index: 10; background: var(--bg); border-bottom: 1px solid var(--line); }
```

`--bg` and `--line` are already defined as opaque hex colors for both color schemes. No other
rule in `app.css` sets `z-index`, so any positive value is enough.

### Health derivation

`assess(snap, conn)` in `static/app.js` stays the single health-derivation function;
`healthLevel` and the header's reason text both come from it. Only the amber block changes:

- `need` is `needCount(snap)` (escalations plus inbox parks). If that is 0 and `snap.needs_you`
  is a non-empty array, `need` is its length. A positive `need` adds `"<need> need you"`, as
  today.
- `parked` is the length of `snap.conductor_handling` when it is an array, else 0. A positive
  `parked` adds `"<parked> parked"` right after the "need you" part.
- Every other condition, the order of the other parts, the red conditions and the grey
  connection states are unchanged. Red still returns before the amber parts are built.

How the idea's states map onto the snapshot:

| Campaign situation | Where it appears | Health |
|---|---|---|
| Parked, human-owned, or open escalation | `inbox` / `needs_you` | amber, "N need you" |
| Parked, conductor-owned (including `loop_exhausted` and failed runs that parked) | `conductor_handling` | amber, "N parked" |
| Park requested, not yet applied (SPEC-0222) | `conductor_handling` | amber, "N parked" |
| `WAITING` (ready to resume, waiting for capacity) | `waiting` | not an attention state |

The counts come from the row arrays, not from `totals`. An error object in either array is
already reported by `errorSections` as amber.

A parked campaign is amber, not red: red is kept for a runner or conductor that is down.

## Alternatives considered

- **Only change the header background** — it is already opaque; the defect is stacking order.
- **Remove the `opacity` on dimmed graphs** — loses the delivered/dim styling, and the next
  translucent element would show through again.
- **Add conductor parks to `inbox.parks`** — changes the meaning of the inbox ("needs you") to
  fix a header summary.
- **Red for any park** — makes a routine conductor park look like an outage.

## Acceptance criteria

- [x] The `.top` rule declares `position: sticky`, a positive `z-index`,
      `background: var(--bg)` and `border-bottom: 1px solid var(--line)`.
- [x] In a browser, in light and dark, a dimmed or delivered flow card scrolled under the header
      is not visible through it, and the header's bottom hairline is visible.
- [x] With a healthy runner and conductor and one `conductor_handling` row, `healthLevel` is
      `amber` and the reason is `1 parked`.
- [x] With one `needs_you` row and an empty inbox, the result is `amber`, `1 need you`; with the
      same campaign also in `inbox.parks`, it is still `1 need you`, not 2.
- [x] With both a human-owned and a conductor-owned park, the reason is
      `1 need you, 1 parked`.
- [x] With empty `needs_you`, `conductor_handling` and inbox, and nothing else wrong, the result
      is `green`, `all good`, even when `waiting` has rows or `totals.conductor_handling` is
      non-zero.
- [x] With the runner or conductor down and a parked campaign, the level stays `red`.

## Test plan

- **Automated tests:**
  - `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`): a new test for
    the health derivation. It asserts the level through `APP.healthLevel` and the reason text
    through the rendered `#reason` element, for: one conductor-owned park (not "all good"); one
    `needs_you` row with and without the matching inbox park; both kinds together; nothing
    parked, with `waiting` rows and a non-zero `totals.conductor_handling` ("all good"); and
    runner down plus a park (red).
  - `tests/test_dashboard_page_logic.py`: a new CSS test using `declared(".top")` that asserts
    the four declarations in the first acceptance criterion, with `z-index` greater than 0.
  - Both extend existing modules, so no new speed-tier marker is added.
    `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:**
  1. From the worktree, run `uv run nw serve --dashboard --bind 127.0.0.1:8791`. If a live
     dashboard already holds 8791, use a free port such as 8792 and leave the live service
     running; it does not serve this branch's files.
  2. Open the page, narrow the window until flow cards stack, and scroll a delivered or dimmed
     card under the header. The graph must be hidden by the header.
  3. Switch the OS or browser color scheme (light, then dark) and repeat step 2.
  4. With a campaign parked, the health line reads "N parked" or "N need you" with an amber dot.
     If none is parked at the time, note that and rely on the automated test.
- **Regression guard:** `python3 tools/affected_tests.py --run uv run pytest -q`; the existing
  `healthLevel across the four levels` test passes unchanged.

### Test record (2026-12-22)

- `uv run pytest -q tests/test_dashboard_page_logic.py tests/test_dashboard_assets.py
  tests/test_dashboard_page.py`: 33 passed, 1 skipped.
- `python3 tools/affected_tests.py --run uv run pytest -q -n 4`: 2555 passed, 3 skipped. It
  includes the unchanged `healthLevel across the four levels` test. The full suite was left to
  gating.
- `python3 tools/test_tiers.py --check`: exit 0.
- Manual, scripted over the DevTools protocol in headless Chromium at 390x640, against
  `uv run nw serve --dashboard --bind 127.0.0.1:8792` from this worktree with live data:
  - A delivered card's graph (opacity 0.6) was scrolled under the header, in emulated light and
    dark. All 741 probed points hit the header, the screenshots show no graph through it, and the
    bottom hairline is visible.
  - With `z-index` set back to `auto` in the page, all 741 points hit the graph and the dark
    screenshot shows it over the header text. This reproduces the defect and its cause.
  - The health line read `1 parked` with an amber dot.

## Rollout / migration

Static files only; no data moves. A running dashboard picks up the change when it serves the
merged code (restart the dashboard service if it keeps the old assets).

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
