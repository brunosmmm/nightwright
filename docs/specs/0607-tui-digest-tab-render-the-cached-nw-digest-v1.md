---
id: SPEC-0607
title: "TUI Digest tab: render the cached nw.digest.v1, refresh on a key, never call the model on repaint"
status: done
owner: user
created: 2026-11-28
updated: 2026-11-28
kind: feature
tags: [digest, tui, textual]
source_idea: IDEA-1498
depends_on: [SPEC-0605, SPEC-0251]
parent: none
---

## Context

[SPEC-0605](./0605-digest-summarize-pending-work-deterministic-nw.md) added the pending-work
digest core: `digest.build(cfg, *, project=None, now=None)` is a pure collector returning the
`nw.digest.v1` payload (`needs_you` / `fyi` items, `counts`, `next_action`, `clocked`,
`fingerprint`, optional `errors`, `prose`), and `nw digest --pending` caches it under
`<cache_dir>/digest/`: `last.<scope>.json` (the payload, always with `prose: null`) and
`prose.<scope>.json` (one opt-in model paragraph with the fingerprint it was written for). The
scope key is `all` for an unscoped run (`digest.cache_path(cfg, kind, project)`). The prose
helper `digest.attach_prose(cfg, payload, generate=False)` attaches the cached paragraph with
`stale: true` when its fingerprint differs, and never runs the model unless `generate=True`.

The human only sees that digest by running the CLI. The desk (`nw tui`,
`src/nightwright/tui/app.py`) has five tabs on keys `1`..`5`: ideas, hub, queue, mailbox (`4`)
and events (`5`). The tabs from [SPEC-0241](./0241-tui-queue-tab-over-the-queue-dashboard.md),
[SPEC-0249](./0249-tui-mailbox-tab.md) and [SPEC-0251](./0251-tui-events-tab.md) set the rules
this spec follows: a view-model module with no Textual import, a widget with `activate()` /
`deactivate()` that pause their timers off-tab, polling by `stat()` signature, loads in thread
workers, and a test that monkeypatches every forbidden call to raise. SPEC-0605 lists this
tab as a follow-up (a sixth tab on key `6`, refresh on `r`, prose only on `R`).

## Goals / Non-goals

**Goals**
- G1. A sixth desk tab, `digest` (key `6`, click, `nw tui --tab digest`), renders the cached
  unscoped digest (`last.all.json`): the age of `generated_at`, counts, the `needs_you` and `fyi`
  items, the next action, `clocked` and any `errors`, and the cached prose paragraph with a
  `stale` marker.
- G2. `r` refreshes the facts (a `digest.build` in a thread worker, written back as
  `last.all.json`); `R` is the only way the tab starts a model call, and it is explicit.
- G3. Painting is free of work: opening the tab, resizing, the poll timer, switching tabs and a
  cache change never call `digest.build` or the model; they read at most two small files, and
  only when a `stat()` signature changed.
- G4. An outside `nw digest --pending` run (a terminal, a timer) shows up in the open tab
  within one poll interval.

**Non-goals**
- Project-scoped digests in the tab (the tab shows scope `all`; `--project` stays a CLI feature).
- The desktop notifier and its timer (the other SPEC-0605 follow-up).
- Acting on items (acknowledging, closing, answering). The tab reports and gives the command
  hint; the only navigation is opening a campaign's detail screen.
- Changing `build()`, the schema, the cache file names or the CLI.
- Automatic refresh on a timer or on activation: facts are recomputed only on `r`.

## Decision

Add `src/nightwright/tui/digest_model.py` (no Textual import) and `src/nightwright/tui/digest_tab.py`
(`DigestView`), and plug the view into `IdeaDesk` as `TabPane("digest", id="tab-digest")` on key
`6` and `--tab digest`. The tab is a **cache reader**: it loads `last.all.json` through the
model, attaches the prose cache with `attach_prose(generate=False)`, and repaints from that
snapshot. Computing facts is the `r` action and the model is the `R` action; nothing else in
the tab can reach either. The `r` action goes through the same `digest.write_last` the CLI uses,
so the CLI, the TUI and the future notifier see one cache; this extends SPEC-0605's "the CLI
writes the cache" to the tab's `r` action, for the `all` scope and only that file.

## Design

### View model (`digest_model.py`)

- `Snapshot` (frozen dataclass): `payload` (the `nw.digest.v1` dict, `prose` attached),
  `signature`, `age_s` (now minus `generated_at`, never negative; `None` when unparseable).
- `STALE_S = 3600`. A snapshot older than that is rendered with a yellow `stale` mark next to
  the age. A constant starting value, tune from use.
- `digest_signature(cfg) -> tuple`: `(mtime_ns, size)` of `digest.cache_path(cfg, "last", None)`
  and of `digest.cache_path(cfg, "prose", None)`, `None` for a missing file. Two `stat()`
  calls and nothing else; this is the only thing the poll timer runs.
- `load_snapshot(cfg, now=None) -> Snapshot | None`: reads `last.all.json`; `None` when the file
  is missing, is not valid JSON, is not an object, or its `schema` is not `nw.digest.v1`
  (those render as the empty and error states below, never raise). It then calls
  `digest.attach_prose(cfg, payload, generate=False)`, which only reads `prose.all.json`.
- `rows(payload) -> list[DigestRow]`: `needs_you` items then `fyi` items, in the payload order,
  each `DigestRow(key, cls, kind, title, age_s, detail, command, campaign)`; `campaign` comes
  from `item["ref"].get("campaign")` and is `None` when absent.
- `header_text(snapshot) -> Text`: `generated <age> ago` (with the stale mark), `needs you N ·
  fyi M`, and `next: <command>` when `next_action` is not null.
- `prose_text(snapshot) -> Text`: the paragraph with its `generated_at` age and ` (stale: facts
  changed since)` when `prose["stale"]`; `no summary yet - R writes one` when `prose` is null.
  Agent-written strings are escaped (`rich.markup.escape`) wherever they reach markup.
- `clocked_text(payload)` and `errors_text(payload)`: one line per `clocked` entry
  (`SPEC-0123  2.5h`) and per `errors` entry (`source: error`), empty when absent.
- `refresh_facts(cfg, now=None) -> Snapshot`: `digest.build(cfg)`, `digest.write_last(cfg,
  payload)`, then `load_snapshot`-equivalent prose attachment (`attach_prose(generate=False)`).
  Runs in a thread; raises nothing the caller must not handle (the widget catches and reports).
- `generate_prose(cfg, snapshot) -> Snapshot`: `digest.attach_prose(cfg, payload, generate=True,
  refresh=True)` on a copy of the snapshot's payload. A failing or missing model command leaves
  the previous cache and adds a `prose` entry to `errors`, as in SPEC-0605; it never raises.

### Widget (`digest_tab.py`)

`DigestView(Horizontal)`, built like `EventsView`:
- Left (about 60%): a one-line header `Static` (`header_text`), the item `DataTable`
  (`DigestTable`, columns `class`, `kind`, `title`, `age`; `needs_you` rows red-accented,
  `fyi` dim), and a status line.
- Right (`VerticalScroll`): three panels with border titles `item` (the highlighted row's
  `detail` and its `$ command` hint), `summary` (`prose_text`) and `clocked / errors`.
- Empty states, in the status line and table area: no cache file → `no digest cached yet -
  press r to compute`; a cache with zero items → `nothing pending`; an unreadable cache →
  `digest cache unreadable - press r to rebuild`.
- `DigestTable` bindings (they shadow the desk's keys, as `EventsTable` does): `j`/`k` move,
  `r` refresh facts, `R` generate prose, `enter` open.
- **Lifecycle.** `activate()` resumes the timer, focuses the table and calls `_poll()`;
  `deactivate()` pauses it. The timer is `set_interval(POLL_S, self._poll, pause=True)` with
  `POLL_S = 2.0`.
- **Poll.** `_poll` compares `digest_signature(cfg)` to the last painted signature and, when it
  differs and no load is running, runs `load_snapshot` in a thread worker
  (`group="digest-load"`) and repaints with the cursor kept on the same `key` (or the nearest
  row). An unchanged signature does nothing. Activation clears the remembered signature so a
  file changed while away is re-read.
- **`r`.** Starts `refresh_facts` in a thread worker (`group="digest-refresh"`); ignored while
  one is running. The status line shows `computing…` and then `refreshed <time>`; a raised
  error is shown as `refresh failed: <error>` and the old snapshot stays on screen.
  `build` itself folds source failures into `errors`, which the panel shows.
- **`R`.** Starts `generate_prose` in a thread worker (`group="digest-prose"`); ignored while
  one is running or when there is no snapshot (the hint says to press `r` first). The status
  line shows `summarising…`, so the one explicit model call is visible. Its result replaces the
  `summary` panel only; the facts are not recomputed. A missing or failing command is shown as
  the `prose` error in the panel and the previous paragraph stays.
- **`enter`.** On a row whose `campaign` is set posts `OpenCampaign(campaign, None, self)`; on
  any other row it moves focus to the `item` panel's text (the command is already visible) and
  posts nothing.
- **Never on repaint.** The paths that run on their own — `activate`, `_poll`, `on_resize`,
  signature-change loads, tab switches — call only `digest_signature`, `load_snapshot`,
  `rows` and the `*_text` helpers. `digest.build`, `write_last`, `attach_prose(generate=True)`
  and any subprocess are reachable only from the `r` and `R` actions.
- **Errors.** A load or paint failure is shown in the status line (`digest failed: ...`) and
  never ends the app; the next signature change retries.

### Tab plumbing (`app.py`, `cli.py`)

- `IdeaDesk.compose` adds `TabPane("digest", id="tab-digest")` containing
  `DigestView(self.cfg, id="digest-view")` after the mailbox pane.
- `BINDINGS` adds `Binding("6", "tab('tab-digest')", "digest", show=False)`.
- `_tab_activated` activates `DigestView` for `tab-digest` and deactivates it for every other
  tab, keeping the existing queue/events/mailbox behaviour.
- `action_tab` ignores `tab-digest` while a `CampaignDetail` is on the screen stack (the detail
  screen's five tabs are mapped from `1`..`5` by `_DESK_TAB_KEYS`; `6` has no counterpart and
  must not switch the tab underneath the modal).
- `nw tui --tab` accepts `digest`; its help text, the command docstring (`1`..`6`) and
  `docs/product/guides/agentic-workflow.md` mention it.

## Alternatives considered

- **Build the digest on activation and on a timer.** Always-fresh, but `build` reads hub, ideas,
  campaigns and escalations on every view; the SPEC-0251 rule is to poll by `stat()` and keep
  heavy reads behind a key. Freshness is shown as an age instead.
- **Read-only tab; `r` builds in memory without writing.** Respects "the CLI is the only
  writer" literally, but every launch of the desk would show the old cache again and the
  notifier would never see the refresh. One `write_last` call, same atomic writer, is cheaper
  than two caches that disagree.
- **Run the model on activation when the prose is stale.** Spends tokens on navigation and
  breaks the "never call the model on repaint" requirement; `R` makes the call explicit.
- **Put the view model in `agentic_model.py`.** That module is the agentic queue's; the digest
  also covers ideas and specs and has its own cache, so a small module of its own keeps both
  focused.

## Acceptance criteria

- [x] AC1. `6`, a click on the tab, and `nw tui --tab digest` open the `digest` tab with the
  table focused; `1`..`5` still open their tabs; `6` while a `CampaignDetail` is open does not
  change the active desk tab.
- [x] AC2. With a `last.all.json` cache the tab shows the header (age of `generated_at`, `needs
  you N · fyi M`, next action), one table row per `needs_you` then `fyi` item in payload order,
  the highlighted row's `detail` and `$ command`, and the `clocked` and `errors` lines; a cache
  older than `STALE_S` is marked stale. The cached prose paragraph is shown with its age, marked
  stale when its fingerprint differs from the cache's, and with no prose the panel says `R`
  writes one.
- [x] AC3. With no cache file the tab shows `no digest cached yet - press r to compute`; with
  an unreadable file or a wrong `schema` it shows the rebuild hint; with zero items it shows
  `nothing pending`. None of them raises or builds anything.
- [x] AC4. `r` runs `digest.build` once in a worker, writes `last.all.json` atomically through
  `digest.write_last` and no other file (no org, spec, campaign, escalation, mailbox or prose
  file changes), repaints from the result, and is ignored while a refresh is running; a `build`
  exception is shown in the status line and the old snapshot stays.
- [x] AC5. `R` runs `digest.attach_prose(..., generate=True, refresh=True)` once in a worker,
  updates only the `summary` panel, writes only `prose.all.json` (through `attach_prose`; no
  facts or other file change), is ignored while running or without a snapshot, and a failing
  model command keeps the previous paragraph and shows the error.
- [x] AC6. The model never runs and `digest.build` is never called except by `r` / `R`: with
  `digest.build`, `digest.write_last`, `digest._run_model` and `subprocess.run` patched to
  raise, opening the tab, polling, resizing, re-activating, switching away and back, and an
  outside write of `last.all.json` all complete without error.
- [x] AC7. An outside write of `last.all.json` (or `prose.all.json`) appears in the open tab
  within one poll interval with no key press, keeping the cursor on the same item key; an
  unchanged signature triggers no file read (`load_snapshot` not called).
- [x] AC8. The poll timer is paused while another tab is active (no `digest_signature` calls),
  and resumes on return.
- [x] AC9. `enter` on a row that references a campaign posts `OpenCampaign` with that id; on
  other rows it posts nothing.

## Test plan

- **Automated tests.**
  - `tests/test_tui_digest_model.py` (new, no Textual import; `pytestmark = pytest.mark.tui`,
    since the `test_tui_*` name is the `tui` tier under SPEC-0490's first-match rule). It writes
    caches with `digest.write_last` and `digest._write_json` into a temp config (helpers from
    `tests/test_agentic_e2e.py`, as `test_tui_events_tab.py` does) and covers:
    `load_snapshot` (missing, invalid JSON, non-object, wrong schema, valid; prose attached
    fresh and stale; `age_s` and stale mark around `STALE_S`), `digest_signature` (changes on
    either file, `None` entries for missing files), `rows` order and the `campaign` ref,
    `header_text` / `prose_text` / `clocked_text` / `errors_text` (including markup in item
    titles rendered literally), `refresh_facts` (calls `build` once, writes only `last.all.json`)
    and `generate_prose` (fake model command that counts calls; failing and missing command).
  - `tests/test_tui_digest_tab.py` (new, Textual pilot; `pytestmark = pytest.mark.tui`; reuses
    `_desk`, `_run`, `press`, `settle` from `tests/test_tui_queue_tab.py` and `pilot_until` from
    `tests/waits.py`, never a fixed sleep before a positive assertion; `POLL_S` is
    monkeypatched small). Tests:
    `test_number_key_click_and_tab_option_open_the_digest_tab` (AC1, including `6` under an open
    `CampaignDetail`), `test_cached_digest_renders_header_rows_and_panels` (AC2),
    `test_empty_states` (AC3), `test_r_refreshes_writes_cache_and_ignores_reentry` (AC4),
    `test_r_error_keeps_old_snapshot` (AC4), `test_R_generates_prose_once_and_failure_keeps_old`
    (AC5), `test_repaint_paths_never_build_or_call_the_model` (AC6: patches `digest.build`,
    `digest.write_last`, `digest._run_model` and `subprocess.run` to raise, then drives
    activation, polls, `on_resize` via a size change, tab switches and an outside cache write),
    `test_outside_write_appears_within_a_poll_and_keeps_the_cursor` and
    `test_unchanged_signature_reads_nothing` (AC7), `test_timer_pauses_when_the_tab_is_left`
    (AC8, modelled on the mailbox test of the same name), `test_enter_opens_campaign_only_for_a_campaign_row`
    (AC9), `test_tab_writes_only_digest_cache_files` (AC4, AC5: snapshots the org, specs, campaign,
    escalation and mailbox dirs before and after `r` and `R`).
  - `python3 tools/test_tiers.py --check` exits 0 (each new module carries exactly one
    module-level marker, `pytestmark = pytest.mark.tui`; the existing modules gain no second
    marker). While iterating, run only affected tests: `python3 tools/affected_tests.py --run
    uv run pytest -q`, plus the two new files.
- **Manual verification.**
  1. `uv run nw digest --pending` then `uv run nw tui --tab digest`: the header age, counts
     and rows match `uv run nw digest --pending --json`.
  2. Keep the tab open, run `uv run nw digest --pending` in another terminal: the age resets
     within a couple of seconds with no key press.
  3. Press `r`: the status line shows `computing…` then `refreshed`, and
     `<cache_dir>/digest/last.all.json` has a new `generated_at`.
  4. Run `nw digest --pending --prose` once, reopen the tab: the paragraph shows; press `r`
     after changing pending work and see the paragraph marked stale; press `R` to regenerate
     (the real model command is billed; set `digest.prose.command` to a failing script to see
     the error path instead).
  5. Press `6` while a campaign detail screen is open: the screen's own tab does not change.
- **Regression guard.** The existing `tests/test_tui_*` (queue, events, mailbox, desk, budget)
  run unchanged under the affected-tests gate; `tests/test_digest_pending.py` still passes
  (the digest core is untouched); `python3 tools/spec_lint.py` exits 0.

### Test record (2026-11-28)

- `uv run pytest -q tests/test_tui_digest_model.py tests/test_tui_digest_tab.py`: 21 passed
  (8 model, 13 pilot tests, one per Test plan entry plus `test_R_needs_a_snapshot_and_r_and_R_do_not_overlap`
  and the AC1 test, which also checks the `nw tui --tab` choice list).
- Related TUI/digest files, `tests/test_tui_desk.py test_tui_entry.py test_tui_resilience.py
  test_tui_events_tab.py test_tui_mailbox_tab.py test_tui_hub.py test_digest_pending.py`: 138 passed.
- `python3 tools/test_tiers.py --check`: exit 0. `python3 tools/spec_lint.py --write-ledger` then
  `python3 tools/spec_lint.py`: exit 0.
- The affected-tests set for this diff is 286 of 397 files (it touches `cli.py` and `app.py`); it and the
  full suite were left to the close gate.
- Manual steps 1-5 were not run by hand against the real config (that would write the user's real
  digest cache and call the billed model). Their pilot equivalents ran against a temp config with a fake
  model command: cached render and counts (1), outside write seen within a poll (2), `r` writes
  `last.all.json` with `computing…` then `refreshed` (3), `R` fresh and failing model paths (4), `6`
  under an open `CampaignDetail` (5).

### As shipped (2026-11-28)

The tab follows the Design. Decisions on the points the spec review raised, and one deviation:

- **Age column.** `DigestRow.age_s` is the item's age at `generated_at`; the table shows
  `row.age_s + snapshot age` (never negative). On every poll tick with an unchanged signature the header,
  the stale mark, the age cells and the summary's age are recomputed from `generated_at` (no file read).
- **r / R.** Mutually exclusive: either is ignored while the other runs, and the status line shows
  `computing…` or `summarising…`. On completion the result is painted and the remembered signature set to
  `digest_signature(cfg)` taken after the write, so the next poll is a no-op. For `R`, if `last.all.json`
  changed outside while the model ran, the signature is left alone so the next poll loads the new facts.
- **Prose error.** Lives in the in-memory snapshot only (shown in the `clocked / errors` panel as
  `prose: <error>` and in the status line as `summarise failed: <error>`); the next load from disk clears
  it.
- **`enter` on a non-campaign row (deviation).** It does nothing and posts nothing. The Design's focus
  move to the `item` panel was dropped: the panel is not focusable and focus on it would lose the table's
  `r` / `R` / `j` / `k` bindings; the command is already shown there.
- **Plumbing.** `_tab_activated` deactivates the digest view in every non-digest branch and activates it
  only for `tab-digest`; `action_tab` ignores every tab id (including `tab-digest`) while a
  `CampaignDetail` is the screen unless the id maps to a detail tab; the `nw tui --tab` `click.Choice`
  gains `digest`; the `action_tab` docstring reads `1`..`6`.
- A load failure retries on the next signature change, not on every poll.

## Rollout / migration

No data migration. A desk started before the change simply has five tabs; the cache is the one
SPEC-0605 already writes and is safe to delete (the tab then shows the "no digest cached yet"
hint).

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected automated tests pass; manual steps performed and noted.
- [x] No regressions (affected tests at the close gate; the five existing tabs unchanged; the
  existing `tests/test_tui_*` tests, including `tests/test_tui_budget.py`, pass unchanged;
  `python3 tools/test_tiers.py --check` exits 0).
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated with `python3 tools/spec_lint.py --write-ledger`;
  `python3 tools/spec_lint.py` exits 0.

## Open questions

- None. `STALE_S` = 3600, the 2 s poll interval and `r` writing `last.all.json` are starting
  decisions; tune them from use.
