---
id: SPEC-0620
title: "Dashboard colour tokens: one meaning per hue, contrast check and recolouring of existing marks"
status: done
owner: user
created: 2026-12-22
updated: 2026-12-22
kind: feature
source_idea: IDEA-1545
depends_on: [SPEC-0618]
tags: [dashboard]
parent: none
---

## Context

The dashboard (`src/nightwright/agentic/dashboard/static/app.css`) has three status colours,
`--green`, `--amber` and `--red`, used for unrelated things. Amber marks a conductor-owned park,
a cost near its cap, a warning banner, a confirmation box and a warning story line;
reconnecting and stalled streams use a hard-coded `#9a6700`. Red marks a human-owned park, a
runner that is down and a request error. A waiting campaign has no colour at all, and the health
dot differs between levels by colour only.

SPEC-0610 requires that no `style` attribute, `<style>` element or `innerHTML` is used, and
that every mark differs by shape as well as colour.

IDEA-1545 is delivered as three specs. This is the first: the tokens, the contrast check and the
recolouring of the marks that already exist.

## Goals / Non-goals

**Goals**
- One named token per meaning, in light and dark.
- AA contrast for every declared token pair, checked by a script.
- No mark recoloured here relies on colour alone: it has words, a shape or a glyph.
- A small legend on the page.

**Non-goals**
- No layout redesign, no new view, no theme switch (the OS setting still picks light or dark).
- No change to the CLI or TUI colours.
- No change to any JavaScript or Python under `src/`, to park classification, health
  derivation or the snapshot schema.
- **Follow-up spec B: failure, timeout and waiting marks** (depends on this spec). A
  `meaningOf(reason)` for parks: `gate_timeout` is timeout; `cost_cap`, `loop_exhausted`,
  `round_budget`, `spec_review_exhausted`, `diverging`, `diverging_rework`, `open_failed`,
  `spec_write_failed`, `gh_failed`, `gates_failed`, `gate_oom`, `regenerate_failed`,
  `apply_error` and `config_invalid` are failure; the rest are waiting. `mean-*` classes and
  `■` / `◷` glyphs on graph nodes, frames, card badges, run rows and story lines, an additive
  `mark: "timeout"` key in `timeline.py`, owner stroke widths, and the failure and timeout
  legend entries. It must state the stroke colour, width and dash of every class on
  `.flow-box` and `.flow-frame` (a parked failure and a parked timeout must differ, although
  `.is-parked` dashes both today) and the position of each glyph in the full node, group frame
  and compact card.
- **Follow-up spec C: repetition, time, queue-wait and cost encodings** (depends on this spec).
  `↻` with `is-repeat` at 2 visits or loops and `is-repeat-high` at 3+ or at the loop limit;
  time steps `is-t1`..`is-t4` by share of work time (below 10%, 25%, 50%, and above); an
  additive `queue_s` key in `flow.overlay` shown as a hatched "queue wait" line; a purple cost
  gauge with "NN% of cap" text; and their legend entries. Its glyph positions must agree with
  spec B's.

## Decision

Replace `--green`, `--amber` and `--red` with meaning tokens. Each hue has one meaning:

| Meaning | Token | Hue |
|---|---|---|
| OK, current, ready, primary action | `--c-ok` | green |
| Waiting | `--c-wait` | amber |
| Failure | `--c-fail` | red |
| Repetition (used by spec C) | `--c-repeat` | orange |
| Cost (used by spec C) | `--c-cost` | purple |
| Time (used by spec C) | `--c-time-1`..`4` | blue ramp |
| Queue wait (used by spec C) | `--c-queue` | grey |

Choices made here, where the idea left room:

- **Repetition versus waiting.** The idea asks for "amber" repetition and also says amber is
  only for waiting. Repetition therefore gets an orange token.
- **Parks.** Until spec B tells failed parks apart, every park stroke is waiting amber. Who it
  waits for stays shown by the existing `!` / `C` marker and badge text, not by hue.
- **Generic notices** (banner, confirmation box, automatic-answer note, warning message,
  reconnecting and stalled stream, warning story line) are not waiting, so they become neutral
  with a `⚠` or a double rule.
- **Health dot.** Its amber level means something is waiting for attention, so it keeps amber
  and gains a glyph.
- **Cost bar.** Until spec C makes it purple, it is green, neutral near the cap and red at the
  cap. The `$x / $y` text beside it carries the figures.

## Design

### Tokens (`static/app.css`)

Declared in `:root` and overridden in the existing dark `@media` block. `--bg`, `--card`,
`--fg`, `--muted`, `--line` and `--grey` are unchanged. `--green`, `--amber` and `--red` are
removed.

| Token | Light | Dark |
|---|---|---|
| `--c-ok` | `#137a3e` | `#3ccf79` |
| `--c-on-ok` | `#ffffff` | `#16181d` |
| `--c-wait` | `#8a6100` | `#f0b429` |
| `--c-repeat` | `#a94a00` | `#ff9248` |
| `--c-fail` | `#b3261e` | `#ff6b64` |
| `--c-on-fail` | `#ffffff` | `#16181d` |
| `--c-cost` | `#6b3fb5` | `#b99bff` |
| `--c-queue` | `#6b7280` | `#8a919c` |
| `--c-time-1` | `#e8f1fd` | `#17222f` |
| `--c-time-2` | `#cfe1fa` | `#1b2f4a` |
| `--c-time-3` | `#b0cdf6` | `#1f3d64` |
| `--c-time-4` | `#8fb8f1` | `#254b7d` |

### Recolouring

| Selector | Becomes |
|---|---|
| `.dot.green`, `.dot.amber`, `.dot.red`, `.dot.grey` | `--c-ok`, `--c-wait`, `--c-fail`, `--grey`; `::after` glyph `✓`, `!`, `■`, `?` in `--card` |
| `.is-current` box, ring and frame; `.road-node.is-ready .road-box` | stroke `--c-ok`, widths unchanged |
| `.owner-human`, `.owner-conductor` box and frame | stroke `--c-wait` |
| `.is-waiting` box and frame | stroke `--c-wait`, dotted dash unchanged |
| `button.opt`, `button.primary` | `--c-ok` border and background; `button.primary` text `--c-on-ok` instead of `#fff` |
| `progress`, `progress.warn`, `progress.crit` | accent `--c-ok`, `--fg`, `--c-fail` |
| `.live.is-live`, `.live.is-offline` | `--c-ok`, `--c-fail` |
| `.live.is-reconnecting`, `.live.is-stalled` | `--fg`, `::before` `⚠` |
| `.banner`, `.confirm` | border `--fg`; `⚠` by `::before` on `.banner` and `.confirm .summary` |
| `.esc .auto`, `.msg.warn` | `--fg`, `::before` `⚠` |
| `.msg.err`, `.msg.ok` | `--c-fail`, `--c-ok` |
| `.tone-ok`, `.tone-bad` (rule and `.tl-kid`) | `--c-ok`, `--c-fail`; the line text already says the outcome |
| `.tone-warn` | left rule `--fg`, `border-left-style: double` |

### Legend (`static/index.html`)

One static `<details id="legend" class="card">` outside `#main`, `#drill`, `#road` and `#agg`,
so it is present on every view, with a `<summary>` "Legend". It has two entries, each a swatch
(classes only), a glyph and words: `✓` "OK, current or ready" and `…` "waiting". Specs B and C
add their own entries.

### Contrast script (`tools/dashboard_contrast.py`)

Standard library only. It takes an optional stylesheet path (default the shipped `app.css`),
parses both `:root` blocks, computes WCAG 2.1 ratios and prints one line per pair and scheme.
It exits 1, naming the pair, if a pair is below its threshold or a token is missing, else 0.
Pairs:

- 4.5:1: `--fg`, `--muted`, `--c-ok`, `--c-wait`, `--c-repeat`, `--c-fail`, `--c-cost` each on
  `--bg` and on `--card`; `--c-on-ok` on `--c-ok`; `--c-on-fail` on `--c-fail`; `--fg` on each
  `--c-time-N`.
- 3:1 (non-text): `--c-queue` and `--grey` on `--card`.

## Alternatives considered

- **Keep one amber for waiting, warnings and near-cap cost** — the hue would not tell a reader
  what is happening.
- **Declare each token only in the spec that first uses it** — the three specs could then pick
  values that clash; declaring them together lets one check cover them all.
- **Keep white text on the primary button** — about 2:1 on the dark green, below AA.

## Acceptance criteria

- [x] `app.css` declares every token of the token table with those values in both schemes, and
  contains no `--green`, `--amber`, `--red`, `#1a7f37`, `#9a6700` or `#fff` used as a text
  colour.
- [x] `python3 tools/dashboard_contrast.py` exits 0 on the shipped stylesheet, and exits 1
  naming the pair when a token is changed to fail its threshold or is removed.
- [x] Every selector of the recolouring table uses the token, glyph and line style stated
  there.
- [x] `--c-wait` is referenced only by the amber health dot, the parked-owner and waiting
  strokes and the legend's waiting swatch; no generic notice uses `--c-wait` or `--c-fail`.
- [x] Each of the four health-dot levels has its own glyph.
- [x] The legend is visible on the home, drilldown, roadmap and aggregate views, with a
  swatch, glyph and words for "OK, current or ready" and for "waiting".
- [x] No `style` attribute, `<style>` element or `innerHTML` is added.
- [x] In a browser, in light and in dark, the recoloured marks are readable and
  distinguishable.

## Test plan

- **Automated tests:** new `tests/test_dashboard_tokens.py`, with the one module marker
  `pytestmark = pytest.mark.fast`:
  - token names and values in both schemes; removed names and literals absent;
  - the contrast script exits 0 on the shipped CSS, and 1 on temporary copies with a failing
    token and with a missing one;
  - one case per row of the recolouring table, reading the parsed CSS rules;
  - the selectors that reference `--c-wait` and `--c-fail`, against the limits above;
  - the four dot glyphs are present and distinct;
  - `index.html` has the legend with its two entries, outside the four view containers, and no
    `style` attribute or `<style>` element.
- **Manual verification:** run `python3 tools/dashboard_contrast.py`. Run the dashboard server
  (`nw dashboard serve`) from the worktree on a data directory with a parked, a waiting and an
  active campaign. In a browser at desktop and 390 px widths, with the colour scheme emulated
  as light and then dark, check the home, drilldown, roadmap and aggregate views and the
  legend, then repeat the home view in greyscale emulation. Record the result under
  "As shipped".
- **Regression guard:** affected tests
  (`python3 tools/affected_tests.py --run uv run pytest -q`), including
  `tests/test_dashboard_assets.py` and `tests/test_dashboard_page_logic.py`;
  `python3 tools/test_tiers.py --check` exits 0; `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-22)

- `tests/test_dashboard_tokens.py` (new), `tests/test_dashboard_assets.py` and
  `tests/test_dashboard_page_logic.py` pass.
- `python3 tools/affected_tests.py --exclude-marks integration,tui,remote,perf --run uv run
  pytest -q -n 4`: 1907 passed, 3 skipped. The heavy tiers and the full suite were left to gating.
- `python3 tools/dashboard_contrast.py` exits 0; `python3 tools/test_tiers.py --check` and
  `python3 tools/spec_lint.py` exit 0.
- Manual: the dashboard server from the worktree on seeded fixture data (parked, waiting and
  active campaigns; the roadmap on its own seeded data), headless Chromium, 1280 px and 390 px,
  colour scheme emulated light and dark. Home, drilldown, roadmap and aggregate views each
  showed the legend, had no sideways page overflow and logged no page error; the home view was
  repeated in greyscale emulation. States the fixtures do not produce (all four dot levels,
  reconnecting and stalled, banner, confirmation box, messages, story tones) were injected into
  the page under the shipped stylesheet and were readable and distinguishable in both schemes.

## Rollout / migration

Static assets and one script; no data migration. A running dashboard picks the change up on
restart, and an open page on reload.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual light and dark checks performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

### As shipped (2026-12-22)

- `button.opt` takes the `--c-ok` border only and keeps its card background; `button.primary`
  takes the border, the background and `--c-on-ok` text.
- The `.tone-warn` double rule also shows on a warning child line (`.tl-kid`), which had no rule
  before, so `.tl-kid.tone-warn` has a small left padding.
- The legend sits at the bottom of the page, after the four view containers.
- The roadmap colour check in `tests/test_dashboard_assets.py` now accepts hyphens and digits in a
  variable name, for the `--c-*` tokens.
- There is no `nw dashboard serve` command; the manual check ran `server.make_server` from the
  worktree.
- Manual check result: passed in light and dark at both widths. In greyscale the marks stayed apart by
  shape or words (thick current outline and bold label, dashed parked box with `!` / `C`, dotted
  waiting box, dot glyph).
