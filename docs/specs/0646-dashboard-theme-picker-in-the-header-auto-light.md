---
id: SPEC-0646
title: "Dashboard: theme picker in the header (Auto, Light, Dark), remembered per browser"
short_title: "Dashboard theme picker"
status: done
owner: user
created: 2026-12-25
updated: 2026-12-25
kind: feature
source_idea: IDEA-1602
tags: [dashboard]
depends_on: [SPEC-0620]
parent: none
---

## Context

The web dashboard already ships a dark palette
([SPEC-0620](./0620-dashboard-colour-tokens-one-meaning-per-hue-time.md)), but only through
`@media (prefers-color-scheme: dark)`, so a person whose OS is set to light can never see it.
SPEC-0620 listed a theme switch as a non-goal. The human has now asked for a selectable dark
theme. This spec lifts that one non-goal and replaces SPEC-0620's two-block light/dark
declaration; its tokens, meanings, values, pairs and thresholds stay.

The dark palette was looked at on the live page on 2026-12-25 (home, roadmap and flow at
1280 px, home at 390 px) and it holds up. The same look found two flaws, fixed here:

- Roadmap blocks that are not started or are blocked have a `--line` outline that nearly
  disappears on the dark card (about 1.3:1).
- The "live" pill floats in the middle of the header, because both it and the Roadmap link have
  `margin-left: auto`.

All paths below are under `src/nightwright/agentic/dashboard/` unless they say otherwise.

## Goals / Non-goals

**Goals**
- A visible control on every view to choose Auto, Light or Dark.
- The choice is remembered per browser and applied before the first paint.
- Each colour token stays declared once.
- Fix the faint roadmap outlines and the floating "live" pill.

**Non-goals**
- No palette redesign: every token keeps its light and dark value.
- No server-side setting, no sync between devices, no new API route.
- No icon-only toggle, cycling button or keyboard shortcut.
- No change to the CSP.
- No change to the outlines of the home page's In flight rows, or to `--line`.

## Decision

The header gets one native `<select>` labelled "Theme" with the options Auto, Light and Dark, at
the right end of the "data as of" line. Auto is the default and follows the OS; Light and Dark
override it at once. The choice is kept in `localStorage`, and a small blocking script,
`static/theme.js`, sets `data-theme` on `<html>` before the stylesheet applies. The stylesheet
declares each token once with `light-dark()`, and `data-theme` only sets `color-scheme`.
The roadmap's default block outline becomes `--grey`, and the "live" pill and the Roadmap link
group at the right.

## Design

### Control (`static/index.html`, `static/app.css`)

`#updated` moves into a wrapper on the header's second line; the select is its sibling, because
`app.js` rewrites the text of `#updated`.

```html
<div class="subline">
  <div id="updated" class="muted">waiting for data</div>
  <label class="theme muted">Theme
    <select id="theme" autocomplete="off">
      <option value="auto">Auto</option>
      <option value="light">Light</option>
      <option value="dark">Dark</option>
    </select>
  </label>
</div>
```

- `.subline` is a wrapping flex row, items centred. `#updated` takes the free space
  (`flex: 1 1 0; min-width: 0`), so a long text wraps inside its own box and does not push the
  select to a third line. `.theme` sits at the right end (`margin-left: auto`).
- `#theme`: `min-height: 44px`, `font: inherit` (16 px, so phones do not zoom on focus),
  `color: var(--muted)`, `background: var(--bg)`, `border: 1px solid var(--line)`, rounded.
- `#theme:focus-visible`: `outline: 2px solid var(--fg); outline-offset: 2px`.
- The 44 px control makes the second line taller, so the header's vertical padding drops to
  `0.25rem` (`.top` only; `main` keeps `0.75rem`). With a one-line reason and no banner the
  header is at most 100 px high at 390 px and at 1280 px.

### `static/theme.js` (new)

A classic script, loaded in `<head>` **without** `defer` or `async`, after the `color-scheme`
`<meta>` and before the stylesheet link. It owns the whole feature; `app.js` is not involved.

- Key: `nw-dashboard-theme`. Stored values: `light`, `dark`. Auto removes the key. Any other
  stored value, a missing key, or a storage read that throws means Auto.
- **Apply(choice):** for `light` / `dark` set `data-theme` on `<html>`; for Auto remove it. Also
  set the content of `<meta name="color-scheme">` to `light`, `dark`, or `light dark`, so the
  canvas painted before the stylesheet arrives matches the choice.
- It applies the stored choice as soon as it runs.
- On `DOMContentLoaded` it sets `#theme`'s value to the current choice and listens for `change`:
  apply, then store. A storage write that throws is ignored, so the choice holds until reload.
- On the window's `storage` event with `key` equal to the theme key, or `null` (storage was
  cleared), it applies the new value (by the same "anything else is Auto" rule) and updates the
  select, without writing to storage.
- Every access to `localStorage`, including reading the property itself, is inside `try`.
- Auto needs no listener for OS changes: with no `data-theme`, `color-scheme: light dark` follows
  the OS while the page is open.
- If the script fails to load, no `data-theme` is set and the page behaves as Auto; the select
  then does nothing.

The file is same-origin, so the CSP is unchanged: no inline script, `style` attribute or
`<style>` element. It gets the route `"/theme.js"` in `assets.py` `ROUTES`
(`application/javascript; charset=utf-8`). The wheel already packages everything under
`src/nightwright` (`pyproject.toml`), so the package data needs no new declaration; the packaging
test's file list gains `static/theme.js`.

### CSS tokens

One bare `:root` block declares `color-scheme: light dark` and every token once, as
`--name: light-dark(<light>, <dark>);`, with today's values. The `prefers-color-scheme` block is
removed. Then:

```css
:root[data-theme="light"] { color-scheme: light; }
:root[data-theme="dark"] { color-scheme: dark; }
```

Native widgets (selects, date inputs, checkboxes, scrollbars) follow `color-scheme`, so they
follow the choice too. The file's header comment is updated.

`light-dark()` needs Chrome/Edge 123, Firefox 120 or Safari 17.5. An older browser would lose
the token colours altogether, not only the dark ones. This is accepted: a fallback would declare
every token twice.

### Contrast tool (`tools/dashboard_contrast.py`)

`schemes()` reads the one bare `:root` block (never `:root[data-theme=…]`). A value of the form
`light-dark(a, b)` gives `a` to light and `b` to dark. Any other value is the light value only,
so a token without a dark value is still reported as missing in dark. `DARK_ROOT` is removed.
`PAIRS`, the thresholds, the output lines and the exit codes do not change.

### Roadmap outlines

The default rule `#road-list button.road-block, #road-list button.road-card` changes its border
colour from `--line` to `--grey` (same 1.5 px width). `--grey` on `--card` is about 3.2:1 light
and 3.7:1 dark, and the pair is already in the tool's `PAIRS` at 3:1. No new token is needed and
`--line` is not changed. `.is-new` keeps its dashes; the `is-go`, `is-running`, `is-parked` and
`is-queued` rules still override the colour.

### Header grouping

`.navlink` loses `margin-left: auto`; `.live` keeps it, so the pill and the link sit together at
the right of the first header line.

## Alternatives considered

- **A second token block under `:root[data-theme="dark"]`** — duplicates every dark value, and
  the two copies would drift.
- **An icon toggle or a cycling button** — the current choice would not be readable as a word.
- **Setting the theme from `app.js`** — it is deferred, so the page would first paint in the OS
  theme.
- **An inline script in `<head>`** — the CSP forbids it, and the CSP stays as it is.
- **A server-side setting or cookie** — a phone and a laptop should be able to differ, and the
  server has nothing to store.
- **Brightening `--line`** — it draws every divider.

## Acceptance criteria

Control and behaviour

- [x] Every view (home, campaign drilldown, roadmap, flow) shows, at the right end of the
      "data as of" line, a native select with the visible label "Theme" and exactly the options
      Auto, Light, Dark.
- [x] The select is at least 44 px high, has muted text, a `--line` border and a visible focus
      ring when focused from the keyboard.
- [x] With the OS on light, choosing Dark gives the dark page at once, without a reload, on home,
      a campaign drilldown, roadmap and flow; with the OS on dark, choosing Light does the
      reverse.
- [x] With Auto, the page follows the OS, including a change made while the page is open.
- [x] Native selects, date inputs, checkboxes and scrollbars follow the chosen theme.

Memory and first paint

- [x] Light and Dark are stored under `nw-dashboard-theme` as `light` / `dark`; Auto removes the
      key; any other stored value behaves as Auto.
- [x] With storage that throws or is absent, the page loads as Auto and a choice still works
      until reload, with no uncaught error.
- [x] A change in one tab is applied to another open tab of the same browser, including its
      select.
- [x] A reload keeps the choice, with no flash of the other theme.
- [x] `/theme.js` is served by the dashboard with a JavaScript content type and ships in the
      wheel; it is loaded in `<head>` before the stylesheet without `defer` or `async`.
- [x] The CSP is unchanged and `index.html` has no inline script, `style` attribute or `<style>`.
- [x] If `theme.js` does not load, the page renders and follows the OS.

Stylesheet and contrast

- [x] `app.css` has no `prefers-color-scheme` block; every token is declared once with
      `light-dark()` and keeps its previous light and dark value; the two `data-theme` rules set
      only `color-scheme`.
- [x] `tools/dashboard_contrast.py` passes the shipped stylesheet with the same pairs and
      thresholds, and reports a token without a dark value as missing.

Layout and the two flaws

- [x] Not-started and blocked roadmap blocks have an outline of at least 3:1 against `--card` in
      both themes, not-started ones still dashed; `--line` is unchanged.
- [x] The "live" pill and the Roadmap link sit together at the right of the first header line.
- [x] With a one-line reason and no banner, the header is at most 100 px high.
- [x] At 390 px and 1280 px nothing scrolls the page sideways, with a long health reason in the
      header, a campaign in flight, a parked one, and the roadmap's inverted panel open.

## Test plan

**Automated tests**

- **New `tests/test_dashboard_theme.py`**, module marker `pytestmark = pytest.mark.fast`. It runs
  `node --test tests/js/theme.test.js` (new), passing the path of `static/theme.js`, written in
  the Python module so `tools/affected_tests.py` selects this test for an edit of the script. The
  JS test runs the script in a `vm` context with a fake `window`, `document` and `localStorage`,
  and asserts:
  - stored `light` / `dark` sets `data-theme` and the `meta` content as the script runs, before
    `DOMContentLoaded`;
  - no key and an unknown value (`"blue"`, `""`) give no `data-theme` and `light dark`;
  - after `DOMContentLoaded` the select shows the current choice;
  - `change` to Dark, to Light and to Auto applies at once and stores, stores, removes the key;
  - with a `localStorage` getter that throws, and with `getItem` / `setItem` / `removeItem` that
    throw, nothing is uncaught and a change still applies;
  - a `storage` event for the key (new value, removed, unknown value) and one with `key: null`
    update the attribute and the select and write nothing; an event for another key does nothing.
- **`tests/test_dashboard_assets.py`:** add `theme.js` to `FILES`, the allow table, the `ROUTES`
  set and the forbidden-token parametrisation. `test_index_html_has_no_inline_code` also asserts
  the order `color-scheme` meta, `/theme.js`, stylesheet link, and that the `theme.js` tag has no
  `defer` or `async`. `test_css_layout_rules` replaces the media-query assertion with: no
  `prefers-color-scheme`, `color-scheme: light dark` in the bare `:root`, and each `data-theme`
  rule declaring only `color-scheme`. New checks: the select's label and three options;
  `#theme` min-height, colours and focus outline; the default road block/card border is
  `1.5px solid var(--grey)` and `.is-new` is still `dashed`; `.navlink` declares no
  `margin-left` and `.live` still declares `margin-left: auto`.
- **`tests/test_dashboard_tokens.py`:** `root_blocks()` reads the one bare `:root` block and
  splits `light-dark()`, so the stated-values test still checks both values of each token in
  `TOKENS`; it also asserts `--line` is `light-dark(#d9dde3, #2b303a)` and that no custom
  property is declared twice. The failing-contrast cases are rewritten for the new form; the
  missing-dark case declares `--c-time-4: #8fb8f1;` and expects `FAIL dark --fg on --c-time-4`
  with `missing`.
- **`tests/test_dashboard_layout.py`** (headless Chromium; skips where none is installed):
  `page()` also inlines `theme.js` at its place in `<head>`. New cases set the stored value before
  the script runs and assert the computed `body` background is `rgb(15, 17, 21)` for `dark` and
  `rgb(244, 245, 247)` for `light`; and at 390 px and 1280 px, with a long health reason, that
  the select is at least 44 px high, the header at most 100 px with a short reason, the pill and
  the link are adjacent at the right, and `scrollWidth <= clientWidth`.
- **`tests/test_dashboard_packaging.py`:** the wheel contains `static/theme.js`.
- **`tests/test_dashboard_page_logic.py`:** `test_an_app_js_edit_selects_the_node_driving_tests`
  gains a `theme.js` case expecting `tests/test_dashboard_theme.py`.
- `python3 tools/test_tiers.py --check` exits 0.
- `python3 tools/dashboard_contrast.py` exits 0.

**Manual verification** (a real browser, the dashboard served from this change, with data that
has a long health reason, a campaign in flight, a parked one and a roadmap with not-started and
blocked blocks)

1. OS (or devtools emulation) on light: choose Dark; visit home, a campaign drilldown, roadmap
   and flow; all are dark, including the flow page's selects and date inputs. Reload each with
   the network throttled and watch that no light frame appears.
2. OS on dark: choose Light and repeat.
3. Choose Auto and flip the OS setting with the page open; the page follows.
4. Open two tabs, change the theme in one; the other follows.
5. Block `/theme.js`; the page renders and follows the OS.
6. At 390 px and 1280 px, in both themes: no sideways scroll, the roadmap's inverted panel open
   and readable, the outlines visible, the pill beside the Roadmap link, and the select's focus
   ring visible when tabbed to.

Record the result, with the browser and widths, under an "As shipped" heading in this spec.

**Regression guard:** the existing dashboard tests (assets, tokens, layout, page, page logic,
server assets, packaging) pass; only the assertions about the removed media query and the
two-block form change.

### Test record (2026-12-25)

- `uv run pytest -q tests/test_dashboard_{layout,theme,assets,tokens,packaging,page_logic,page,server_assets}.py`:
  99 passed, 1 skipped (the manual stub hold in `test_dashboard_page.py`). The layout tests ran in
  headless Chromium.
- `python3 tools/test_tiers.py --check` and `python3 tools/dashboard_contrast.py` exit 0.
- The rest of the affected tests were left to gating.
- Manual verification: see *As shipped*.

### As shipped (2026-12-25)

Built to the Design; no deviations.

Manual verification: Chrome for Testing 145.0.7632.6, headless, driven over the DevTools protocol,
against `dashboard/server.py` from this change on seeded data (health reason "runner down,
conductor down", campaigns in flight and parked, a roadmap with not-started and blocked blocks).
The OS setting was emulated. It was not tried in Firefox, Safari or on a physical phone.

1. OS light, Dark chosen: home, a drilldown, roadmap and flow dark at once, the flow page's select
   and date inputs too. Every screencast frame of a throttled, uncached reload of each was dark.
2. OS dark, Light chosen: the same, light.
3. Auto followed the emulated OS setting with the page open; no key was left in storage.
4. A second tab followed Dark, Light, Auto and a `localStorage.clear()`, select included.
5. With `/theme.js` blocked the page rendered and followed the OS.
6. At 390 and 1280 px in both themes: no sideways scroll, also with the roadmap's inverted panel
   open; header 98.6 px at 390 and 97 px at 1280; select 44 px; pill 8 px left of the Roadmap link;
   a 2 px focus ring on the tabbed-to select; dashed not-started outlines at 3.18:1 light and
   3.71:1 dark. No uncaught error and no CSP report.

## Rollout / migration

One change; no data moves and no configuration. A browser with no stored key behaves as before.
The server sends assets with `Cache-Control: no-cache`, so a reload after the dashboard restarts
picks up the new page. Reverting leaves an unused `localStorage` key behind, which is harmless.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed and noted.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated and `python3 tools/spec_lint.py` exits 0.

## Open questions

None.
