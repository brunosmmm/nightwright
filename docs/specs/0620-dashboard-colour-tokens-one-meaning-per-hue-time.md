---
id: SPEC-0620
title: "Dashboard colour tokens: one meaning per hue, with icons and a legend"
status: proposed
owner: user
created: 2026-12-22
kind: feature
source_idea: IDEA-1545
depends_on: [SPEC-0618]
tags: [dashboard]
---

## Context

The dashboard (`src/nightwright/agentic/dashboard/static/app.css`) has three status colours,
`--green`, `--amber` and `--red`, used for unrelated things. Amber marks a waiting campaign, a
conductor-owned park, a cost near its cap, a warning banner, a confirmation box and a
reconnecting stream. Red marks a human-owned park, a runner that is down and a request error.
Time, queue wait, cost, repetition and timeouts have no colour of their own, so a reader cannot
tell from a mark what it means. Some marks (the health dot, the cost bar) differ by colour only.

The flow graphs are drawn by `static/flow.js` (`renderFlow`, `markOf`, `figures`) and styled
only by classes in `app.css`. SPEC-0610 requires that no `style` attribute, `<style>` element or
`innerHTML` is used, and that every mark differs by shape as well as colour.

## Goals / Non-goals

**Goals**
- One named token per meaning, in light and dark, used by every mark with that meaning.
- AA contrast for every declared token pair, checked by a script.
- Every meaning also carried by an icon, a shape or a word, never by colour alone.
- A small legend on the page.

**Non-goals**
- No layout redesign, no new view, no theme switch (the OS setting still picks light or dark).
- No change to the CLI or TUI colours.
- No change to park classification, health derivation (`assess`) or the snapshot schema.
- No time or queue-wait figures on home cards or in the aggregate view beyond what they show
  today (the aggregate view gets only the time ramp).

## Decision

Replace `--green`, `--amber` and `--red` with meaning tokens and give each meaning one look:

| Meaning | Colour | Form and icon |
|---|---|---|
| Time (share of work time) | blue ramp, 4 steps | node fill; the time figure stays written |
| Queue wait | grey | hatched swatch and the words "queue wait" |
| Cost (share of the run cap) | purple | gauge bar and "NN% of cap" |
| Repetition, 2 visits | orange | `↻` |
| Repetition, 3+ visits or at the loop limit | red | `↻`, outline only |
| Failure or exhausted | solid red | `■` |
| Timeout | dashed red | `◷` |
| Waiting | amber | `…`, `!`, `C` markers and words |
| OK, current, ready, primary action | green | `✓` where it is a status |

Choices made here, where the idea left room:

- **Repetition versus waiting.** The idea asks for "amber" at 2 visits and also says amber is
  only for waiting. Repetition therefore uses an orange token, distinct from the waiting amber.
- **Red.** Red means "bad". Failure is solid, timeout is dashed, and high repetition is a thin
  outline with `↻`, so form tells them apart.
- **Parks.** A park is *waiting* unless its reason says something failed or ran out. Who it
  waits for is shown by the existing `!` / `C` marker and stroke width, not by hue.
- **Generic notices** (banner, confirmation box, `.msg.warn`, reconnecting and stalled stream,
  warning story lines) are not waiting, so they become neutral with a `⚠` or a double rule.
- **Health dot.** Its amber level means something is waiting for attention, so it keeps amber
  and gains a glyph.
- **Run cap** is the campaign's `cap_usd`, the cap the existing cost bar already uses.

## Design

### Tokens (`static/app.css`)

Declared in `:root` and overridden in the existing dark `@media` block. `--bg`, `--card`,
`--fg`, `--muted`, `--line` and `--grey` are unchanged. `--green`, `--amber` and `--red` are
removed and no rule refers to them.

| Token | Light | Dark |
|---|---|---|
| `--c-ok` | `#137a3e` | `#3ccf79` |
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

High repetition and timeout use `--c-fail`; they have no token of their own.

### Meaning of a park (`static/flow.js`)

One function, `meaningOf(reason)`, exported beside `renderFlow`, returns:

- `"timeout"` for `gate_timeout`;
- `"fail"` for `cost_cap`, `loop_exhausted`, `round_budget`, `spec_review_exhausted`,
  `diverging`, `diverging_rework`, `open_failed`, `spec_write_failed`, `gh_failed`,
  `gates_failed`, `gate_oom`, `regenerate_failed`, `apply_error`, `config_invalid`;
- `"wait"` for every other reason, including an unknown or missing one.

`markOf` adds `mean-wait`, `mean-fail` or `mean-timeout` to a parked node or group frame (from
`badge.reason`), and `mean-wait` to a waiting one. The existing classes and markers
(`is-parked`, `owner-human`, `owner-conductor`, `!`, `C`, `…`, `×`) stay. A `mean-fail` or
`mean-timeout` mark also gets a second SVG text, class `flow-glyph`, with `■` or `◷`, in the
corner opposite the marker. Abandoned stays neutral.

### Repetition

- In the full view of one campaign, a non-terminal node with `visits == 2` gets `is-repeat`,
  with `visits >= 3` gets `is-repeat-high`, and both get a `↻` SVG text (class `flow-glyph`).
  The aggregate overlay sums visits over campaigns (its rows carry `campaigns`), so it gets
  neither.
- The loop text (`.flow-loop`, cards and drilldown) gets `is-repeat` at 2 loops, and
  `is-repeat-high` at 3 or more, or when `loops >= loop_max` (a recorded limit). `↻` is added
  by a CSS `::before`. A count below 2 and below the limit gets neither.
- A position mark (current, parked, waiting) wins the box stroke over repetition: repetition
  rules come first in the stylesheet. The `↻` glyph stays.

### Time ramp

In the full view (drilldown and aggregate), work time is the sum of `time_s` over the
non-terminal nodes drawn; queue wait is no node, so it is excluded. A node with `time_s > 0`
gets `is-t1` (share below 10%), `is-t2` (10% to below 25%), `is-t3` (25% to below 50%) or
`is-t4` (50% and above), which sets the box fill to `--c-time-N`. Its `aria-label` and an SVG
`<title>` say "NN% of work time". A node without time keeps the card fill.

### Queue wait

`flow.overlay` (`agentic/flow.py`) gains one additive key, `queue_s`: the rounded seconds of
the campaign's `QUEUED`, `OPENING` and `WAITING` visits (`history.PHASES["queue"]` and
`["waiting"]`), or `null` when there is no such visit. The drilldown flow card shows
`queue wait <duration>` with a hatched swatch (`.swatch-queue`, a
`repeating-linear-gradient` of `--c-queue`) when `queue_s > 0`, and nothing otherwise.

### Cost gauge (`static/app.js`, `costNode`)

The `progress` bar's `accent-color` is `--c-cost` at every ratio. When there is a cap, a
separate `p.cost-note` reads `NN% of cap`; from 80% `⚠ NN% of cap, near cap`; from 100%
`■ NN% of cap, cap reached` with class `mean-fail`. The existing `$x / $y` line is unchanged.

### Timeouts and failures outside the graph

- Card badges (`.flow-badge`) get the `mean-*` class of the parked or waiting campaign. The
  badge text is unchanged; the glyph is a CSS `::before`. `mean-fail` is solid `--c-fail` with
  `--c-on-fail` text; `mean-timeout` is a dashed `--c-fail` border; `mean-wait` is `--c-wait`.
- Drilldown run rows get `mean-timeout` for status `timeout` and `mean-fail` for `error` or
  `interrupted`.
- Story lines: `agentic/timeline.py` adds the additive key `mark: "timeout"` to a run line
  whose `run.end` has `timed_out`, and to a gate line (and its child) whose result has
  `timed_out`. `tone` values are unchanged, so the CLI renders as before. The page adds class
  `mean-timeout`: dashed red rule and `◷`. Other `tone-bad` lines are solid red with `■`.

### Other recolouring

`.dot` gets a glyph per level by `::after` (`✓`, `!`, `■`, `?`) in `--card` colour.
`.owner-human` and `.owner-conductor` strokes follow the `mean-*` colour; human keeps a
3-unit stroke and conductor 2. `.msg.err` and `.live.is-offline` use `--c-fail`; `.msg.ok`,
`.live.is-live`, `.tone-ok`, current, ready and primary marks use `--c-ok`. The hard-coded
`#1a7f37` and `#9a6700` are removed.

### Legend (`static/index.html`)

One static `<details id="legend" class="card">` outside `#main`, `#drill`, `#road` and `#agg`,
so it is present on every view, with a `<summary>` "Legend" (at least 44 px high) and one
entry per row of the Decision table: a swatch (class only, no `style` attribute), the icon and
the words.

### Contrast script (`tools/dashboard_contrast.py`)

Standard library only. It parses the two `:root` blocks of `app.css`, computes WCAG 2.1 ratios
and prints one line per pair and scheme. It exits 1 if a pair is below its threshold or a token
is missing, else 0. Pairs:

- 4.5:1: `--fg`, `--muted`, `--c-ok`, `--c-wait`, `--c-repeat`, `--c-fail`, `--c-cost` each on
  `--bg` and on `--card`; `--c-on-fail` on `--c-fail`; `--fg` on each `--c-time-N`.
- 3:1 (non-text): `--c-queue` and `--grey` on `--card`.

Muted text inside a time-filled node does not occur: node figures use `--fg`.

## Alternatives considered

- **Keep amber for repetition at 2 visits** — breaks "amber is only waiting".
- **Purple cost figures inside graph nodes** — purple on the darkest light-scheme time fill is
  below AA.
- **A colour-only timeout** — fails the "never the only signal" rule.
- **Inline SVG `<pattern>` for hatching** — needs `url()` references in SVG; an HTML swatch with
  a CSS gradient is enough.

## Acceptance criteria

- [ ] `app.css` declares every token of the table with those values in both schemes, and
  contains no `--green`, `--amber`, `--red`, `#1a7f37` or `#9a6700`.
- [ ] `python3 tools/dashboard_contrast.py` exits 0 on the shipped stylesheet, and exits 1
  naming the pair when a token is changed to fail its threshold or is removed.
- [ ] `meaningOf` returns `timeout`, `fail` and `wait` for the reasons listed, and `wait` for
  an unknown one; every reason in `queue.PARK_REASONS` is either in its timeout or fail list or
  in an explicit waiting list pinned by the test.
- [ ] A parked node, group frame and card badge carry the matching `mean-*` class; fail and
  timeout marks show `■` and `◷`; the existing `!`, `C`, `…` markers and badge texts are
  unchanged.
- [ ] `--c-wait` is referenced only by rules for waiting: `mean-wait`, the parked and waiting
  strokes, the amber health dot and the legend's waiting swatch.
- [ ] Nodes with 2 and 3+ visits get `is-repeat` / `is-repeat-high` and `↻`; the loop text
  follows the 2 / 3+ / at-limit rule; aggregate nodes get neither.
- [ ] Full-view nodes get `is-t1`..`is-t4` by the share thresholds, with the percentage in
  `aria-label` and `<title>`; a node without time gets none.
- [ ] `flow.overlay` returns `queue_s` as defined; the drilldown shows the hatched "queue wait"
  line only when it is positive.
- [ ] The cost bar is purple and `p.cost-note` reads as specified below 80%, from 80% and from
  100%; no note without a cap.
- [ ] Timed-out run rows and story lines carry `mean-timeout`; errored ones carry `mean-fail`;
  story `tone` values are unchanged.
- [ ] Each health level of the dot has its own glyph.
- [ ] Generic notices use neither `--c-wait` nor `--c-fail`.
- [ ] The legend is visible on the home, drilldown, roadmap and aggregate views and has one
  entry, with icon or pattern and words, per meaning.
- [ ] No `style` attribute, `<style>` element or `innerHTML` is added.
- [ ] In a browser, in light and in dark, the marks are distinguishable and readable.

## Test plan

- **Automated tests:**
  - New `tests/test_dashboard_tokens.py`, with the one module marker
    `pytestmark = pytest.mark.fast`: token presence and values in both schemes; removed names
    and literals absent; the contrast script exits 0 on the shipped CSS and 1 on copies with a
    failing and a missing token; `--c-wait` selectors limited as above; generic-notice
    selectors use neither `--c-wait` nor `--c-fail`; accent of `progress` is `--c-cost`; the
    four dot glyphs; the legend's entries and position in `index.html`; `meaningOf` covers
    every `queue.PARK_REASONS` member (run under node).
  - `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`): `mean-*`
    classes and glyphs on cards and graph; repetition classes at 1, 2, 3 and at the limit, and
    none in the aggregate; time steps at 9%, 10%, 25% and 50%; queue-wait line present and
    absent; `cost-note` at 79%, 80%, 100% and no cap; run row and story classes; existing
    marker and badge assertions still pass.
  - `tests/test_dashboard_flow_drill.py`: `queue_s` equals the ledger's queue and waiting
    seconds, and is `null` without any.
  - `tests/test_campaign_timeline.py`: `mark == "timeout"` on a timed-out run line and gate
    line, absent otherwise, `tone` unchanged.
- **Manual verification:** run `python3 tools/dashboard_contrast.py`. Serve the dashboard
  (`uv run nw dashboard serve`) with a data directory holding a parked `loop_exhausted`, a
  `gate_timeout`, a waiting and a looping campaign. In a browser at desktop and 390 px widths,
  with the OS or devtools colour scheme set to light and then dark, check the home, drilldown,
  roadmap and aggregate views and the legend; check that the marks remain distinguishable in a
  greyscale emulation. Record the result under "As shipped".
- **Regression guard:** affected tests
  (`python3 tools/affected_tests.py --run uv run pytest -q`), including
  `tests/test_dashboard_assets.py` (CSP and size pins); `python3 tools/test_tiers.py --check`
  exits 0; `python3 tools/spec_lint.py` exits 0.

## Rollout / migration

Static assets and two additive keys (`queue_s`, `mark`); no data migration. A running dashboard
picks the change up on restart, and an open page on reload.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected tests pass; manual light and dark checks performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).
