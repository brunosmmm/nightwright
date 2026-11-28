---
id: SPEC-0606
title: "Digest notifier: desktop nudges from the SPEC-0605 digest, digest.notify.* config, shared notify sender, hourly systemd user timer with a due() check"
status: proposed
owner: user
created: 2026-11-28
kind: feature
tags: [digest, notify, systemd]
depends_on: [SPEC-0605, SPEC-0232]
source_idea: IDEA-1499
---

## Context

[SPEC-0605](./0605-digest-summarize-pending-work-deterministic-nw.md) ships `nw digest --pending`:
a deterministic `nw.digest.v1` payload (`needs_you` / `fyi` items, `counts`, `next_action`,
`fingerprint`) and a cache under `<cache_dir>/digest/`. It only answers when the human asks. Nothing
tells them "three things wait for you" when they are not looking at a terminal. Its non-goals
reserved this follow-up: a notifier, with `digest.notify.*` config, a locked state file, delivery
through a notify path factored out of `agentic/escalations.py`, `--notify [--dry-run]` and a
systemd user timer.

The notify code today lives in [SPEC-0232](./0232-escalation-records-wt-queue-escalate-and-notify.md)'s
`agentic/escalations.py`: `_notify_argv` builds `notify-send --app-name=nightwright --urgency=critical`
(or a user argv template), `_run_notify` runs it with `NOTIFY_TIMEOUT_S = 5`, and `notify` shapes the
outcome `{via, ok, error, at}` and never raises. It is escalation-shaped (it takes a record) and has
no macOS path. Unit management has two precedents, `nw dashboard install`
(`agentic/dashboard/lifecycle.py`: `unit_dir`, `resolve_nw_bin`, `shell_line`, an injectable `run`
for systemctl) and `nw queue install` (SPEC-0483); neither writes a timer.

## Goals / Non-goals

**Goals**
- G1. A desktop nudge summarising what needs the human, built only from `digest.build()` facts (no
  model), at most once per configured interval (default daily at 09:00 local).
- G2. Noise control by config: quiet hours, skip-when-empty, `min_items`, and a since-last-nudge diff
  (what is new since the previous nudge).
- G3. One sender for all desktop notifications (`notify-send` on Linux, `osascript` on macOS) shared
  by the escalation path and the digest, so the delivery code exists once.
- G4. An hourly systemd user timer that runs `nw digest --notify`; the due decision is made by the
  command (`due()`), not by the timer, so a missed hour, a late boot or a laptop wake still nudges once.
- G5. Safe under concurrency and testable: a locked state file, `--dry-run`, injectable clock and runner.

**Non-goals**
- The TUI Digest tab (its own SPEC-0605 follow-up). The notifier does not read the TUI and the tab
  does not read the notifier state.
- Model prose in a nudge: the notifier never runs `digest.prose.command`.
- Click actions, notification buttons, mail, push services, or acting on items from a nudge. A custom
  `digest.notify.via` argv can reach other channels, but no integration is built here.
- Changing what the digest counts, the `nw.digest.v1` schema, or the escalation reminder cadence
  (`agentic.escalations.remind_s`).
- Installing the timer on any machine from a campaign (the human runs `nw digest-notify install`).
- A `nw doctor` check for the timer.

## Decision

1. Extract the sender into `src/nightwright/notify.py`: platform argv selection and the run-and-report
   step. `agentic/escalations.py` calls it and keeps its behaviour on Linux; `digest_notify.py` calls it
   too. macOS (`osascript`) is added there, so escalations gain it as a side effect.
2. Add `src/nightwright/digest_notify.py` with a pure `due(settings, state, now)` and a `run_once(...)`
   that decides, delivers and records, under a flock on a per-scope state file.
3. Expose it as `nw digest --notify [--dry-run] [--force] [--project P] [--json]` (implies the pending
   mode of SPEC-0605).
4. Add `nw digest-notify install | uninstall | status` which manages `nw-digest-notify.service`
   (`Type=oneshot`, `ExecStart=<nw> digest --notify`) and `nw-digest-notify.timer`
   (`OnCalendar=hourly`, `Persistent=true`).
5. Skips never consume an interval. Only a delivered nudge advances the state, so quiet hours,
   an empty digest or a failed delivery are retried on the next hourly tick within the same interval.

## Design

**Shared sender (`nightwright/notify.py`).**
- `auto_argv(title, body, *, urgency="normal", which=shutil.which, system=platform.system)` returns
  `(via, argv | None, error | None)`. Linux: `[notify-send, --app-name=nightwright, --urgency=<u>, --,
  title, body]`, or `("none", None, "notify-send not found")`. Darwin: `[osascript, -e, 'display
  notification "<body>" with title "<title>"']` with `\` and `"` escaped in both strings, or
  `("none", None, "osascript not found")`. Any other system: `("none", None, "no desktop notifier for
  <system>")`.
- `run_argv(argv, via, error=None, *, runner=None)` runs the argv with `NOTIFY_TIMEOUT_S = 5`, never
  raises, and returns `{via, ok, error, at}` exactly as `escalations.notify` does today (a non-zero
  exit, a timeout or an `OSError` is `ok: false` with `error` cut to 300 characters; `argv is None`
  with no error is `ok: true`).
- `agentic/escalations.py`: the `auto` branch of `_notify_argv` calls `auto_argv(title,
  rec["question"], urgency="critical")` and `notify` finishes through `run_argv`. `_run_notify` stays
  the single subprocess call so existing escalation tests keep patching it; `notify`'s signature, the
  `none` mode and the custom argv template are unchanged.

**Config (`digest.notify.*`, read by `digest_notify.settings(cfg)`; malformed values fall back to the
default and the problem is listed in the result's `warnings`, never raised).**

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | `false`: `--notify` decides `skipped: disabled` (the timer stays harmless) |
| `at` | `"09:00"` | local `HH:MM` anchor of the first slot of the day |
| `interval_h` | `24` | slot spacing in hours; must divide 24 (1, 2, 3, 4, 6, 8, 12, 24) |
| `quiet_hours` | `"22:00-08:00"` | local `HH:MM-HH:MM`, may wrap midnight; `""` disables |
| `skip_when_empty` | `true` | `false` also sends an all-clear nudge when nothing needs the human |
| `min_items` | `1` | skip when `0 < needs_you < min_items` |
| `only_new` | `false` | `true`: skip when no `needs_you` key is new since the last nudge |
| `via` | `"auto"` | `"auto"` (notify.auto_argv), `"none"`, or an argv list with `{title}`, `{body}`, `{count}`, `{new}` substituted |

**Slots and `due()`.** Slots are the local times `at + k * interval_h` hours modulo 24 h, every day
(a 24 h interval has one slot at `at`; 12 h gives 09:00 and 21:00). `latest_slot(at, interval_h, now)`
is the latest slot at or before `now`, looking at today and yesterday. `due(settings, state, now)`
returns `(True, slot)` when `state.last_nudge_at` is absent or earlier than that slot, else
`(False, "not_due")`. So one nudge is delivered per slot however often the timer fires, and a
machine that was off at 09:00 nudges once when it is next up (`Persistent=true` also fires the timer
at boot). A first run on a fresh state nudges at once if any slot has passed today.

**Counted items.** The nudge counts `needs_you` items only; `fyi` items never nudge. `new` is the
number of `needs_you` keys absent from `state.keys` (the keys of the previous delivered nudge; all of
them when there is no state).

**Decision order** (`run_once(cfg, *, project=None, now=None, dry_run=False, force=False,
runner=None, which=None)`), cheapest first so an hourly tick that is not due builds nothing:
1. `enabled` false → `skipped: disabled`.
2. Not due (skipped when `force`) → `skipped: not_due`.
3. Local time inside `quiet_hours` (skipped when `force`) → `skipped: quiet_hours`.
4. Open the state lock (`LOCK_EX | LOCK_NB`); held by another process → `skipped: busy`. `--dry-run`
   takes no lock and writes nothing.
5. Re-read the state under the lock and re-check due (a concurrent run may have just nudged) →
   `skipped: not_due`.
6. `digest.build(cfg, project=project, now=now)` (SPEC-0605; no model, no prose). Unless dry-run,
   `digest.write_last` refreshes `last.<scope>.json`, as `nw digest --pending` does.
7. `needs_you == 0` with `skip_when_empty` → `skipped: empty`; `0 < needs_you < min_items` →
   `skipped: below_min_items`; `only_new` and `new == 0` → `skipped: no_new_items`.
8. Deliver through `notify` (title, body below). Success: write the state; failure: write only
   `last_attempt_at` and `last_error`, leave `last_nudge_at` and `keys` alone, `action: failed`.
   `--dry-run` returns `action: would_send` and delivers nothing.

**Nudge text.** Title `nw: N need you` (`nw: nothing needs you` for an all-clear). Body: up to three
lines, the titles of the first three `needs_you` items (`+K more` when there are more), then
`K new since <last nudge, local HH:MM or "ever">` when `new > 0`, then `next: <next_action.command>`.
The whole body is cut to 300 characters. Urgency is `normal` (escalations stay `critical`).

**State** `<cache_dir>/digest/notify.<scope>.json` (scope keyed as in SPEC-0605), lock
`notify.<scope>.lock`, written atomically (`export._atomic_write`):
`{"schema": "nw.digest.notify.state.v1", "last_nudge_at", "slot", "keys": [...], "count", "via",
"last_attempt_at", "last_error"}`. Deleting it is safe: the next due tick nudges once. A corrupt file
is treated as absent. No org file, spec, campaign, escalation or mailbox message is written.

**Result** (`--json`; also what `run_once` returns): `{"schema": "nw.digest.notify.v1", "scope":
{"project"}, "action": "sent|skipped|would_send|failed", "reason": "sent|disabled|not_due|quiet_hours|
busy|empty|below_min_items|no_new_items|delivery_failed", "slot", "count", "new", "title", "body",
"delivery": {via, ok, error, at} | null, "dry_run": bool, "warnings": [...]}`. `title`, `body`, `count`
and `new` are null when the run stopped before building the digest.

**CLI.** `digest_cmd` gains `--notify`, `--dry-run` and `--force`. `--notify` implies pending mode and
is a usage error with `DATE`, `--week`, `--last`, `--by`, `--prose`, `--refresh` or `--no-cache`;
`--dry-run` and `--force` are usage errors without `--notify`; `--project` and `--json` keep their
SPEC-0605 meaning. Text output is one line (`digest notify: sent 3 items via notify-send`,
`digest notify: skipped (quiet_hours)`, ...) through `nightwright.console`. The exit code is 0 for
every decision including `failed`, so the timer unit never flaps; only usage errors exit non-zero.
Without `--notify`, `nw digest` and `nw digest --pending` behave exactly as SPEC-0605 shipped.

**Timer units (`nightwright/digest_unit.py`, group `nw digest-notify`).**
- `nw-digest-notify.service`: `Type=oneshot`; `ExecStart=<nw> digest --notify`;
  `Environment=PATH=...` (as the runner unit builds it) and `DBUS_SESSION_BUS_ADDRESS=unix:path=%t/bus`;
  `DISPLAY`, `WAYLAND_DISPLAY` and `XDG_RUNTIME_DIR` are copied from the installing shell when set.
- `nw-digest-notify.timer`: `OnCalendar=hourly`, `Persistent=true`, `AccuracySec=1min`,
  `Unit=nw-digest-notify.service`, `WantedBy=timers.target`. The cadence in the unit is deliberately
  fixed; `digest.notify.at` and `interval_h` are read by `due()` at each tick, so changing them needs
  no reinstall.
- `install [--dry-run] [--nw-bin PATH]` writes both files under `lifecycle.unit_dir()`
  (`$XDG_CONFIG_HOME/systemd/user`), then `systemctl --user daemon-reload` and
  `enable --now nw-digest-notify.timer`; re-running replaces the text. `--dry-run` prints both files
  and the commands and changes nothing. `uninstall` runs `disable --now`, removes both files, then
  `daemon-reload`. `status` prints installed / enabled / active, the next elapse time and the last
  state file (`last_nudge_at`, `last_error`), and works when `systemctl` is absent ("not installed").
  All systemctl calls go through an injectable `run` and reuse `lifecycle.resolve_nw_bin`,
  `shell_line` and `SYSTEMCTL_TIMEOUT_S`. Install without `systemctl` is a `ClickException`.

## Alternatives considered

- **One calendar timer at `09:00`** — loses the nudge when the machine is off at 09:00 beyond what
  `Persistent=true` covers, ties the cadence to the unit text (config change = reinstall) and cannot
  express quiet hours or "retry later in the interval". An hourly tick plus `due()` keeps the policy
  in tested Python.
- **A resident daemon or the queue runner delivering nudges** — a long-lived process for a daily
  message, and it would couple the notifier to the runner's lifetime.
- **Skips consume the interval** — a nudge held back by quiet hours or an empty digest would be lost
  for the day; skip-and-retry is the more useful and equally simple rule.
- **Copy `notify-send` handling into `digest_notify.py`** — two senders to keep in sync; the idea names
  the SPEC-0232 path, so it is factored out and shared.
- **A `--install-timer` flag on `nw digest`** — `digest` is not a group and already carries the hours
  view's arguments; a small `digest-notify` group mirrors `dashboard` and `queue`.

## Acceptance criteria

- [ ] `notify.auto_argv` returns the `notify-send` argv on Linux (urgency as given), the `osascript`
  argv on Darwin with `\` and `"` escaped in title and body, and `("none", None, <reason>)` when the
  tool is missing or the system is unsupported; `notify.run_argv` never raises and returns
  `{via, ok, error, at}` (non-zero exit, timeout and `OSError` are `ok: false`).
- [ ] Escalation notifications are unchanged on Linux: the existing `tests/test_agentic_escalations.py`
  notify tests pass unmodified (`auto`, `none`, custom argv with substitutions, `critical` urgency).
- [ ] `latest_slot` and `due()` implement the slot rule: default `at: 09:00`, `interval_h: 24` is due
  at 09:00 and later the same day only while `last_nudge_at` precedes today's 09:00; `interval_h: 12`
  gives 09:00 and 21:00; a machine that was off for days gets one nudge; a value of `interval_h` that
  does not divide 24 or an unparsable `at` falls back to the default with a `warnings` entry.
- [ ] `quiet_hours` (including a window that wraps midnight, and `""`) suppresses delivery as
  `skipped: quiet_hours` without writing state, and the next tick outside the window delivers the
  same slot's nudge.
- [ ] `skip_when_empty` (true: `skipped: empty`; false: an all-clear nudge), `min_items` and
  `only_new` decide as listed in the decision order; only `needs_you` items are counted, `fyi` never.
- [ ] The nudge title and body follow the text rules (first three titles, `+K more`, the `new` line,
  `next:` command, 300-character cut) and `new` is computed against `state.keys`.
- [ ] A delivered nudge writes `notify.<scope>.json` atomically with `last_nudge_at`, `slot`, `keys`;
  a failed delivery writes `last_attempt_at` / `last_error` only, so the next tick retries; a second
  call in the same slot is `not_due`; a corrupt or missing state file is treated as no state.
- [ ] Concurrency: with several simultaneous `run_once` calls on one due slot the notifier runs exactly
  once, and a call that finds the lock held returns `skipped: busy`.
- [ ] `--dry-run` delivers nothing and writes no state, no lock and no cache file, and reports
  `would_send` with the title and body; `--force` bypasses `not_due` and `quiet_hours` but not
  `enabled: false`.
- [ ] `nw digest --notify` refreshes `last.<scope>.json` (not under `--dry-run`), never runs the model
  command, never writes org, spec, campaign, escalation or mailbox files, and exits 0 for every
  decision including `failed`; the usage-error combinations listed under CLI exit non-zero; bare
  `nw digest` and `nw digest --pending` output is unchanged.
- [ ] `nw digest-notify install --dry-run` prints a service with `Type=oneshot` and
  `ExecStart=<nw> digest --notify` and a timer with `OnCalendar=hourly` and `Persistent=true`, and
  changes nothing; `install` writes both files, then runs `daemon-reload` and `enable --now
  nw-digest-notify.timer` through the injected runner; `uninstall` disables and removes both; `status`
  works without `systemctl`.

## Test plan

- **Automated tests.**
  - New `tests/test_notify.py` with `pytestmark = pytest.mark.fast` (SPEC-0490: no TUI, remote or
    integration imports): `auto_argv` per system with an injected `which`/`system`, osascript
    escaping, `run_argv` outcomes with an injected runner (ok, non-zero, timeout, `OSError`, `None`
    argv).
  - New `tests/test_digest_notify.py` with `pytestmark = pytest.mark.fast` (temp config helpers of
    `tests/test_digest_pending.py`, `now` and `runner` injected, `XDG_CONFIG_HOME` pointed at a temp
    directory, a fake systemctl runner; no real `notify-send` or `systemctl` is ever started).
    Fixtures: a digest source with N `needs_you` items, a fake notifier argv in `digest.notify.via`
    that appends its arguments to a temp file.
  - Existing `tests/test_agentic_escalations.py` (already carries its one marker) gains one test that
    the escalation `auto` path now goes through `notify.auto_argv` with `critical` urgency; its existing
    notify tests run unmodified.
- **Criterion to test map**

| Acceptance criterion | Test |
|---|---|
| sender argv and run outcomes | `tests/test_notify.py`: `test_auto_argv_linux`, `test_auto_argv_darwin_escapes`, `test_auto_argv_missing_tool_or_unsupported`, `test_run_argv_outcomes` |
| escalations unchanged | existing notify tests in `tests/test_agentic_escalations.py`; `test_escalation_auto_uses_shared_sender` |
| slots and due | `test_latest_slot_default_and_12h`, `test_due_once_per_slot`, `test_due_after_long_gap_nudges_once`, `test_bad_interval_or_at_falls_back_with_warning` |
| quiet hours | `test_quiet_hours_wrap_and_disabled`, `test_quiet_skip_does_not_consume_slot` |
| empty, min_items, only_new, counting | `test_skip_when_empty_true_false`, `test_min_items`, `test_only_new`, `test_fyi_items_never_counted` |
| text and diff | `test_nudge_text_titles_more_new_next`, `test_body_cut_at_300`, `test_new_vs_state_keys` |
| state and retry | `test_sent_writes_state_atomically`, `test_failed_delivery_retries_next_tick`, `test_same_slot_second_call_not_due`, `test_corrupt_state_is_absent` |
| concurrency | `test_concurrent_run_once_notifies_once` (threads, a slow fake runner), `test_lock_held_is_busy` |
| dry-run and force | `test_dry_run_writes_nothing`, `test_force_bypasses_due_and_quiet_not_disabled` |
| CLI | `test_cli_notify_exit_zero_and_json`, `test_cli_notify_refreshes_last_json`, `test_cli_notify_never_runs_model`, `test_cli_notify_usage_errors`, `test_digest_notify_writes_only_cache_dir`, `test_bare_digest_and_pending_unchanged` |
| units | `test_render_service_and_timer`, `test_install_dry_run_changes_nothing`, `test_install_writes_units_and_runs_systemctl`, `test_uninstall_removes_units`, `test_status_without_systemctl` |

- `python3 tools/test_tiers.py --check` exits 0 (the two new modules carry exactly one module-level
  marker each, `pytestmark = pytest.mark.fast`; the extended module keeps its own). While iterating run
  only affected tests: `python3 tools/affected_tests.py --run uv run pytest -q`.
- **Manual verification.**
  1. `uv run nw digest --notify --dry-run --json`: `action` is `would_send` or a named skip reason;
     `ls <cache_dir>/digest/` shows no new `notify.*` file.
  2. `uv run nw digest --notify --force`: a desktop notification appears (Linux with `notify-send`,
     macOS with `osascript`) and `notify.all.json` now exists; run it again without `--force`:
     `skipped (not_due)`.
  3. `uv run nw digest-notify install --dry-run`, then `install`, then `systemctl --user list-timers
     nw-digest-notify.timer` shows the next hourly elapse; `nw digest-notify status` agrees; `uninstall`
     removes both unit files.
  4. Set `digest.notify.quiet_hours` to a window containing now and run `nw digest --notify --force`:
     it still delivers (force), while without `--force` the reason is `quiet_hours`.
- **Regression guard.** The unmodified escalation notify tests, `test_bare_digest_and_pending_unchanged`
  and `tests/test_digest_pending.py` run under the affected-tests gate; `python3 tools/spec_lint.py`
  exits 0.

## Rollout / migration

No data migration. Order: the shared sender and the escalation refactor first (behaviour-preserving,
covered by the existing tests), then `digest_notify`, the CLI flags and the `digest-notify` group.
State and cache files are safe to delete. The timer exists only after the human runs
`nw digest-notify install`; uninstalling it leaves `digest.notify.*` config harmless.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected automated tests pass; manual steps performed and noted in the spec.
- [ ] No regressions (the unchanged escalation notify tests and the SPEC-0605 digest tests pass).
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` regenerated with `python3 tools/spec_lint.py --write-ledger`;
  `python3 tools/spec_lint.py` exits 0.

## Open questions

- None. The defaults (`at` 09:00, `interval_h` 24, quiet hours 22:00-08:00, `min_items` 1,
  `only_new` false, normal urgency) are starting values; tune them from use.
