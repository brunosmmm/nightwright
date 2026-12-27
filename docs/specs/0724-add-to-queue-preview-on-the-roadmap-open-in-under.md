---
id: SPEC-0724
title: "Add to queue preview for an idea: open in under half a second, plain wait sentences, one slot count"
short_title: "Fast, plain Add to queue preview"
status: done
owner: user
kind: feature
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1759
parent: none
---

## Context

On 2026-12-27, Add to queue on IDEA-1737 on the roadmap took 3.2 s from click to preview. The
preview had two further faults:

- A wait read `IDEA-1736 (idea, no campaign queued for IDEA-1736)`. This is the dry-run text of
  `queue._after_status`, not a sentence.
- It said `All slots are busy` while the page header said `1 free slot`.

The preview is `POST /api/ideas/<IDEA-n>/plan` (`agentic/dashboard/idea_actions.py`, SPEC-0712).
Profiled on the real corpus while writing this spec, `idea_actions._plan` takes 1.5 to 3 s:

- `ID.Index(cfg)` in `_check` is the largest part, 0.7 to 1.9 s. Its `_link_breakdowns` step alone
  is 0.3 to 0.8 s, and the preview reads nothing that step builds.
- The org corpus is loaded twice, in `queue.plan_add_idea` and again in `_idea`, about 0.3 s each.
- The route does not run inside `queue.read_once(reuse_parsed=True)`, as other dashboard views do.

Header and preview already use the same counting rule (campaigns in `SLOT_STATES` against
`slots_for(cfg)`), written twice: in `roadmap_view.build` and in `idea_actions.slot_line`. They
differ in time: the header comes from a cached roadmap document, the preview is counted live.

## Goals / Non-goals

**Goals**
- On the roadmap, an idea's Add to queue preview shows within 0.5 s of the click.
- Every unmet prerequisite is said as a sentence.
- Header and open preview show the same slot count.

**Non-goals**
- A faster Confirm (`apply`). It keeps reading everything afresh.
- A faster preview for a roadmap **spec** row (`roadmap_actions`, which builds the whole roadmap).
  See Split remainders.
- Changes to admission rules, to what the queue writes, or to the `nw queue add` CLI text.
- Making the home page count differently. It already applies the same rule to live data.

## Decision

The idea preview is made fast on the server by reading each input once and building only what it
needs. It words each wait as a sentence. One function counts slots for the header and the
preview, and a preview answer brings the header up to the count it was written from.

## Design

### Speed (`idea_actions.py`, `identity.py`)

1. `idea_actions.plan` runs `_plan` inside `Q.read_once(reuse_parsed=True)`. `apply` does not: it
   checks and writes on fresh reads, and the plan token catches a preview that has gone stale.
   With the org ideas memoized, `plan_add_idea` and `_idea` share one load.
2. `identity.Index` gains a keyword `breakdowns: bool = True`. With `False` it skips
   `_link_breakdowns` and leaves `breakdowns` and `_listed` empty. `idea_actions._check` passes
   `False`; it uses only `ideas`, `specs_of` and `_is_epic`, so its refusals do not change.
3. `_effects` evaluates each `after` entry with `Q.after_met` once, for its sentence, and does not
   read `after_status`.
4. **Budget:** `idea_actions.plan` takes at most 0.35 s (median of five warm calls in one process,
   on the real corpus). The rest of the 0.5 s is for the request and the paint. Warm means the
   process has served one earlier preview or roadmap document. If steps 1 to 3 do not meet the
   budget, profile again and remove the next cost on the preview path. Keeping the claim index
   between requests is allowed only if it is reused while the `(mtime_ns, size, inode)` of every
   file it was built from and the list of those files are unchanged, and `apply` never uses it.

### Wait sentences (`idea_actions.py`)

A function `wait_line(entry, why) -> str` turns the `why` of an unmet `after_met` into one
sentence. `<ref>` is `entry["ref"]`. The first matching row wins:

| `why` | Sentence |
|---|---|
| contains `no campaign queued for` | `Waits for <ref>, which is not in the queue.` |
| names `campaign <C> abandoned` | `Waits for <ref>, whose campaign <C> was abandoned.` |
| names `campaign <C> is <STATE>` | `Waits for <ref>, whose campaign <C> is <state>.` |
| ends `not found` | `Waits for <ref>, which was not found.` |
| anything else | `Waits for <ref>, which is not finished.` |

`<state>` is the state in lower case with `_` as a space. When the entry's kind is `campaign`,
the campaign is the ref, so the sentences are `Waits for campaign <ref>, which is <state>.`,
`… which was abandoned.` and `… which was not found.`

The line `It is queued now and waits.` still follows the sentences, and `It waits for nothing.`
still replaces them when there are none.

### One slot count

- `queue.slot_counts(cfg, states=None) -> {"total", "busy", "free"}`: `total = slots_for(cfg)`,
  `busy` counts `states` (default: the states of `store.list_campaigns(cfg)`) in `SLOT_STATES`,
  `free = max(0, total - busy)`.
- `roadmap_view.build` fills `summary.slots` from it. `idea_actions.slot_line` words it:
  `free == 0` gives `All slots are busy, so it waits for a free one.`, otherwise
  `A slot is free.`
- The plan answer of `idea_actions.plan`, and of `roadmap_actions.plan` for form `add`, gains
  `slots`, the same counts its slot sentence was written from (one call, used for both). It is
  not part of the plan token. A `close` answer has no slot sentence and no `slots`, and it leaves
  the header as it is.
- `static/app.js`: while an add preview is open on the roadmap, the header's free-slot number is
  the `slots.free` of the latest plan answer, also across a repaint from a newer or older roadmap
  document. It is applied in the same paint that opens the preview. When that preview closes
  (Cancel, Confirm, or the offer going away), the header shows the document's `summary.slots`
  again. This holds for both kinds of roadmap preview: an idea preview (the idea control tells
  the roadmap page through a hook; on the other pages that use the control nothing else changes)
  and a spec row's add preview (`planRow` / `applyRow` / Cancel, and a refresh that takes the
  action away).

## Alternatives considered

- **Fetch the preview before the click** (when the block is selected). It hides the cost, spends a
  plan on every selection, and shows a slot count and waits from an earlier moment.
- **Answer the preview from the cached roadmap or ideas document.** Fast, but the preview would
  state facts that may be stale, and admission checks would be duplicated.
- **Have the header poll faster.** The two can still disagree between polls.

## Acceptance criteria

- [x] One `idea_actions.plan` call parses the org corpus at most once, scans the campaign states
      at most once, and does not call `identity.Index._link_breakdowns`.
- [x] `idea_actions.apply` still reads afresh: an idea changed after the preview is refused with
      `status: changed`, and every refusal of SPEC-0712's `_check` is unchanged.
- [x] `idea_actions.plan` on the real corpus has a warm median of at most 0.35 s over five calls.
      The before and after numbers are recorded in this spec.
- [x] For a prerequisite idea with no campaign, the effects contain exactly
      `Waits for IDEA-<n>, which is not in the queue.`
- [x] Each other row of the wait-sentence table, and the `campaign` kind, gives its sentence; no
      effect line contains `(after:`, `(idea,` or `(spec,`.
- [x] `roadmap_view.build` and both preview routes count slots with `queue.slot_counts`, and
      both add-preview answers carry `slots` matching their slot sentence. A `close` plan answer
      carries no `slots`.
- [x] With a roadmap document saying 1 free slot and a plan answer saying 0, the header reads
      `0 free slots` while the idea preview is open, also after a repaint from that document, and
      reads `1 free slot` again after Cancel. The same holds for a spec row's add preview.
- [x] (post-merge) On the running dashboard, the roadmap's Add to queue preview for an idea shows
      within 0.5 s of the click. Check: after one earlier preview, time the `…/plan` request and
      paint in the browser's network and performance panels, three times.

## Test plan

- **Automated tests:**
  - `tests/test_dashboard_idea_actions.py` (existing module, tier `fast`, no second marker):
    count calls of the org load, the campaign scan and `_link_breakdowns` during one `plan`;
    one case per wait sentence through `plan`, plus `wait_line` directly for the rows a fixture
    cannot reach; `slots` and the slot sentence with all slots busy and with one free; `apply`
    refuses after the idea changed. Update the assertions that expect the old wait text.
  - `tests/test_dashboard_roadmap_actions.py`: the spec row's add plan answer carries `slots`
    matching its sentence; the `close` plan answer carries no `slots`.
  - `tests/test_roadmap_view.py`: `summary.slots` equals `queue.slot_counts(cfg)`, with a GATING
    campaign not counted.
  - `tests/js/page_logic.test.js` (run by `tests/test_dashboard_page_logic.py`): the header case
    of the acceptance criteria, once for an idea preview and once for a spec row's add preview,
    each also going back after Confirm; a spec row's add preview whose action a refresh takes
    away gives the header back; a `close` preview leaves the header unchanged.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** with the normal config, in one `uv run python` process, call
  `idea_actions._plan` inside `queue.read_once(reuse_parsed=True)` six times for an open idea with
  no spec and time the last five. `_plan` writes no campaign or idea. Record the median here,
  before and after the change.
- **Regression guard:** the existing idea-action, roadmap-action, roadmap-view, identity and page
  logic tests pass; `Index(cfg)` without the keyword links breakdowns as before.

### Test record (2026-12-27)

- `uv run pytest tests/test_dashboard_idea_actions.py tests/test_dashboard_roadmap_actions.py
  tests/test_roadmap_view.py tests/test_identity.py`: 164 passed.
- `uv run pytest tests/test_dashboard_page_logic.py` (runs `page_logic.test.js`): 21 passed.
- `python3 tools/test_tiers.py --check`: exit 0.
- The affected tests of the other changed modules (`store`, `org`, `project`, `queue`) are left
  to gating.
- Timings on the real corpus, IDEA-1760 (open, no spec), median of the last five of six calls, on
  an 8-core machine that other work was loading (load average about 4 to 9):

  | Call | Before | After |
  |---|---|---|
  | `_plan` inside `queue.read_once(reuse_parsed=True)` (the manual step), `uv run python` | 0.71 s first run; 0.53 to 0.62 s re-run on a copy of the base | 0.39 to 0.56 s |
  | `idea_actions.plan` (the route; token minting stubbed), the installed `nw` interpreter and `uv run python` | 0.79 to 0.88 s | 0.14 to 0.15 s (six runs) |

  The manual step's form does not use the two per-preview holds that `plan` adds, so it stays
  above the budget. The budget is on `idea_actions.plan`.
- The post-merge browser timing is not done.
- After the first gate run: `store._scan` bound `_load_state_cached` as a default argument, so
  `test_an_indexed_terminal_campaign_is_not_parsed` could not replace it. It is looked up per call
  again. `uv run pytest tests/test_incremental_reads.py` and the four files above: 175 passed. The
  rest of the affected tests are left to gating.
- After review: tests added that a slot taken between preview and confirm does not change the
  plan token (idea add and spec add), and that a refresh withdrawing an idea preview's offer gives
  the first line back. Each was seen to fail with that behaviour broken in the source.
  `test_dashboard_idea_actions.py` and `test_dashboard_roadmap_actions.py`: 67 passed;
  `test_dashboard_page_logic.py`: 21 passed.

### As shipped (2026-12-27)

- Steps 1 to 3 did not meet the budget, so step 4 removed the next costs on the preview path.
  `identity.Index` is not kept between requests. Instead:
  - `store.one_listing(hold_terminal=True)`, used only by `idea_actions.plan`, keeps each parsed
    **terminal** campaign state while its `(mtime_ns, size, inode)` is unchanged. The campaigns
    directory is still scanned on every preview, and `apply` never reads a held state. This was
    the largest saving.
  - `org.one_listing()` expands the org paths once per preview (it was four times).
  - `project.load_project_config` parses unchanged YAML text once per process. The file is still
    read each time.
  - `identity._read_spec` deep-copies only the front matter values that are not immutable.
- `queue.slot_counts` is called once per add preview; `roadmap_actions.apply` counts again when it
  rebuilds the effects.
- `:AFTER:` cannot hold a campaign id (only its leading `IDEA-<n>` or `SPEC-<n>` is read), so an idea
  preview does not reach the `campaign` kind. `wait_line` still words it.
- On the page, a preview is on screen when it is in the roadmap list with no folded ancestor. The
  idea group is folded by default in All projects, so a card's preview does not count there.

## Rollout / migration

No data migration. Restart the dashboard to load the server and page changes.

## Split remainders

- IDEA-1777 — Add to queue preview for a roadmap spec row in under half a second — `roadmap_actions.plan` builds the whole roadmap to check one row (about 1.8 s for that build alone, measured 2026-12-27); check the one row without it (needs: this)

## Post-merge checks

- AC8 — passed 2026-12-27 — IDEA-1759-20261227-9d3c — after one earlier preview, time the `…/plan` request and paint in the browser's network and performance panels, three times. — evidence: live dashboard at eac1fb5a, IDEA-1737, click to painted preview: 207, 208 and 246 ms after a first one of 532 ms

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass (`uv run pytest`); manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
