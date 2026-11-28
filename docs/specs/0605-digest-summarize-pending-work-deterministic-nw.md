---
id: SPEC-0605
title: "Pending-work digest: deterministic nw.digest.v1 facts, optional cached model paragraph, a TUI Digest tab and configurable desktop nudges"
status: proposed
owner: user
created: 2026-11-28
kind: feature
tags: [digest, tui, notify, agentic]
source_idea: IDEA-1496
---

## Context

Everything a human has to act on is spread over several surfaces: `nw hub --json`
(`nw.hub.v1`, `report.hub_payload`) lists ideas, active specs and the agentic campaign
index; `nw escalations list` lists open escalation records
([SPEC-0232](./0232-escalation-records-wt-queue-escalate-and-notify.md)); the queue payload
carries `park_view` (`agentic/queue.py`, [SPEC-0222](./0222-queue-watch-needs-you-vs-conductor-handling.md)),
which says whether a parked campaign waits for the human or for the conductor; ideas carry
clocked hours (`explore.clock_fields`). Nothing answers "what is pending for me right now?"
in one place, and nothing nudges the human who is not looking at a terminal. The only
notification today is per escalation (`escalations.notify`: `notify-send` or a configured
argv).

Note on names: bare `nw digest` already means **tracked hours** (`cli.py` `digest_cmd`,
`report.digest`, [SPEC-0008](./0008-time-task-join-and-digests.md)). The pending digest is
therefore a **mode flag** (`--pending`) on that command, never a replacement for the hours view.

The idea first sketched an epic with three children (core, TUI tab, notifier). Those spec
numbers were never written, so this one spec carries all three as ordered phases. The
phases share one contract, the `nw.digest.v1` schema defined here, and can land as separate
changes in the order below.

## Goals / Non-goals

**Goals**
- G1. `nw digest --pending [--json]` computes a deterministic digest of pending work and
  prints it as `nw.digest.v1` (JSON) or a readable summary. No model is involved in the
  facts.
- G2. Every item is classified `needs_you` (the human must act) or `fyi` (the conductor or
  the queue is on it), using the existing ownership rules (`queue.park_owner`, SPEC-0222).
- G3. An optional prose paragraph (`--prose`) summarises the facts. It is cached with a
  timestamp and a facts fingerprint, and is generated only when explicitly asked for.
- G4. A **Digest** tab in the TUI renders the cached digest, refreshes on a key, and never
  calls the model on repaint.
- G5. A notifier sends a desktop nudge on a configurable cadence (default daily 09:00),
  quiet when there is nothing new to say, driven by a systemd user timer.

**Non-goals**
- Changing the tracked-hours `nw digest` output or the `nw digest --week/--last/--by` flags.
- Changing which situations park or escalate, or how escalations are answered
  ([SPEC-0235](./0235-escalation-answers-decide-waive-attest-conductor-applies.md)).
- Push, email or chat delivery. The nudge uses the local notify path only; other channels
  plug in as a configured argv, as they do for escalations.
- Acting on items from the digest (no answer/resume buttons). The tab shows each item's
  command hint and the existing tabs remain the place to act.
- Replacing the conductor's own periodic ping digest
  ([SPEC-0212](./0212-periodic-conductor-ping.md)); that one is for the conductor session, this one is for the human.

## Decision

Add a read-only collector, `nightwright/digest.py`, that builds `nw.digest.v1` by reusing the
existing readers (`hub_payload`, `escalations.open_live`, `queue.park_view`). It never
writes org files, specs, campaigns or escalation records. `nw digest --pending` exposes it.
Prose is a separate, opt-in, cached artifact stored next to (not inside) the facts. The TUI
tab and the notifier are both consumers of the same collector and of the same cache, so
neither calls a model on its own. The notifier is a one-shot command
(`nw digest --pending --notify`) that a systemd user timer runs; it keeps its own small state file for
"since last nudge" diffing and one-nudge-per-interval.

## Design

### Phase 1 — digest core (`src/nightwright/digest.py`, `nw digest --pending`)

**CLI.** `digest_cmd` gains `--pending` (mode flag), `--json`, `--prose`, `--project P`
(scope to one project, as `nw hub --project`), `--notify` (with `--dry-run`: evaluate and print the decision, send and record nothing) and
`--timer [install|uninstall|status]` (phase 3). `--pending` is mutually exclusive with `--week`, `--last`, `--by` and the date
argument; combining them is a usage error. Without `--pending`, behaviour is unchanged.

**Collector.** `digest.build(cfg, *, project=None, now=None) -> dict`. Sources and rules:

| Item `kind` | Source | Class |
|---|---|---|
| `open_escalation` | `escalations.open_live(cfg)` | `needs_you` |
| `parked_campaign` | campaigns in `PARKED` (`hub_payload()["agentic"]["campaigns"]`, `park_view`) | `needs_you` when `park_view.owner == "human"` (an open escalation for the same campaign is folded into the escalation item, not listed twice); `fyi` when the owner is `conductor` |
| `stale_spec` | `hub_payload()["internal"]` rows with `status: in-progress` whose `updated` is older than `digest.stale_days` (default 14) and that no non-terminal campaign references | `fyi` |
| `idea_no_summary` | open ideas (`hub_payload()["ideas"]`) in an actionable state whose `Summary` section is empty (`explore` section reader) | `fyi` |

Each item is `{kind, key, title, detail, class, ref, age_s, command}`. `key` is stable across
runs for the same underlying thing (`escalation:ESC-0007`, `campaign:<id>`, `spec:SPEC-0123`,
`idea:IDEA-0042`) so the notifier can diff on it. `command` is a copy-pasteable hint
(`nw escalations show ESC-0007`, `nw queue show <id>`, ...). Items are ordered `needs_you`
first, then by descending `age_s`, then by `key`, so output is deterministic for a given input.

**Payload.**

```json
{
  "schema": "nw.digest.v1",
  "generated_at": "2026-11-28T09:00:00+00:00",
  "scope": {"project": null},
  "needs_you": [ {"kind": "open_escalation", "key": "escalation:ESC-0007", "...": "..."} ],
  "fyi": [ ],
  "counts": {"needs_you": 1, "fyi": 0},
  "next_action": {"key": "escalation:ESC-0007", "command": "nw escalations show ESC-0007"},
  "clocked": [ {"spec_id": "SPEC-0123", "hours": 2.5} ],
  "fingerprint": "sha256 of the sorted item keys and classes",
  "prose": null
}
```

- `next_action` is the first `needs_you` item, else the first `fyi` item, else `null`.
- `clocked` lists closed-clock hours (`explore.clock_fields` / `Task.clock`) summed per spec
  across ideas whose `:SPEC:` names it; specs with 0 hours are omitted.
- `fingerprint` hashes only item keys and classes, so a changed `age_s` does not look like
  new work. `generated_at` and `age_s` are the only time-dependent fields; `build` takes
  `now` so tests are deterministic.
- A reader that fails (for example an unreadable campaign) drops its own items and adds
  `{"errors": [{"source": ..., "error": "..."}]}`; it never aborts the digest, mirroring
  `_hub_agentic`.

**Prose (opt-in, cached).** `nw digest --pending --prose` runs the facts through a one-shot
model call and stores the result in `<cache_dir>/digest/prose.json` as
`{"text", "generated_at", "fingerprint", "model"}`. The model command is
`digest.prose.command` (an argv list reading the prompt on stdin; default
`["claude", "-p"]`, the same CLI the repo already shells out to in `meetings.py`). The prompt contains only the deterministic
JSON, and the prose never alters the facts. Rules:
- `--pending` alone, with `--json` or not, never calls the model. If a cached paragraph
  exists it is attached as `prose` with its own `generated_at` and a `stale: true` flag when
  its fingerprint differs from the current one.
- `--prose` regenerates only when there is no cache, the fingerprint changed, or the cache
  is older than `digest.prose.max_age_s` (default 86400); otherwise it reuses the cache.
  `--prose --refresh` forces regeneration.
- If the model command is missing or fails, the digest still succeeds, `prose` is `null`,
  and `errors` has a `prose` entry. The exit code stays 0.
- The notifier and the TUI never request prose generation.

**Text output.** Without `--json`, `nw digest --pending` prints "Needs you" and "FYI"
sections (a `[dim]` "nothing pending" line when both are empty), the next action, and the
cached prose if present.

### Phase 2 — TUI Digest tab (`src/nightwright/tui/digest_tab.py`)

- A sixth tab `digest` (`TabPane("digest", id="tab-digest")`, key `6`, added to the
  `BINDINGS`/`action_tab` set in `tui/app.py`) hosting a `DigestView` widget.
- On activation it reads the cached digest file (`<cache_dir>/digest/last.json`, the
  `nw.digest.v1` payload written by every successful `build` call from the CLI or the tab) and renders the
  `needs_you` and `fyi` lists, the next action, the clocked hours and the prose paragraph
  with its age. If there is no cache it computes the facts once (deterministic, no model).
- `r` refreshes: it recomputes the facts in a worker thread (never on the UI thread) and
  rewrites `last.json`. It does **not** regenerate prose; `R` (shift) does, explicitly,
  and shows a "generating…" status while the model command runs.
- Repaint, tab switching, resize and the external-change poll never call the model and never
  recompute unless `r`/`R` was pressed or no cache exists.
- The digest state follows the SPEC-0251 pattern for sibling tabs: `activate()` /
  `deactivate()` hooks wired in `_tab_activated`, no timers while hidden.

### Phase 3 — notifier (`src/nightwright/digest_notify.py`, `nw digest --pending --notify`)

**Config** (`digest.notify.*` in the nightwright config; a malformed value falls back to
its default, as `escalations.settings` does):

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | master switch for `--notify` |
| `cadence` | `"daily"` | `"daily"` or an interval such as `"4h"` |
| `at` | `"09:00"` | local time of day for `daily` |
| `quiet_hours` | `"22:00-08:00"` | no nudge inside this local window (may span midnight); `""` disables |
| `skip_when_empty` | `true` | no nudge when `needs_you` is empty |
| `min_items` | `1` | minimum `needs_you` + new `fyi` items for a nudge |
| `only_new` | `false` | when true, nudge only if an item key was not in the previous nudge |
| `command` | `"auto"` | `"auto"`, `"none"`, or an argv list with `{title}`/`{body}` placeholders |

**Behaviour.** `--notify` is a one-shot, idempotent check meant to run often (the timer runs
it every 15 minutes). In order: not enabled, then not due (the last nudge is within the
cadence or `at` has not passed today), then inside quiet hours, then below `min_items` or empty, then nothing new
(`only_new`) all result in **no nudge** and exit 0, with a one-line reason on stdout. The
reason is also written to the state file (`last_reason`), except under `--dry-run`, which records nothing. Otherwise it
sends one notification whose title is `nw: N need you` and whose body lists up to five
`needs_you` titles plus `+K more` and the next-action command, then records the nudge.

**Delivery** reuses the SPEC-0232 notify path: `command: "auto"` picks `notify-send`
(Linux, `--app-name=nightwright`) or `osascript -e 'display notification …'` (macOS) via the
same `shutil.which` probing as `escalations._notify_argv`; a configured argv is substituted
the same way. The shared pieces (`_run_notify`, the timeout, never-raises outcome dict
`{via, ok, error, at}`) are reused or factored out of `agentic/escalations.py`, not duplicated.
A missing notifier tool is a recorded `ok: false` outcome, never an exception.

**State** is `<cache_dir>/digest/notify.json`:
`{"last_nudge_at", "last_keys": [...], "last_reason", "last_outcome"}`. It is written
atomically (temp file and rename) and under a lock file so two concurrent runs send one
nudge: the run that wins the lock claims the interval before it sends, and a failed send
releases the claim. A corrupt state file is treated as "never nudged".

**Timer.** `nw digest --pending --timer install` writes `nw-digest.service` (oneshot,
`ExecStart=<nw> digest --pending --notify`) and `nw-digest.timer`
(`OnCalendar=*:0/15`, `Persistent=true`) into the systemd user dir and enables the timer,
reusing the unit-dir helpers in `agentic/runner_unit.py` / `dashboard/lifecycle.py`
(`DIR_ENV` override so tests never touch the real `~/.config/systemd/user`).
`--timer uninstall` disables and removes both; `--timer status` prints whether they exist.
Install and uninstall are idempotent. Credentials are not placed in the unit; the PATH
handling matches `runner_unit.render_unit`.

## Alternatives considered

- **Model-written digest end to end** — non-deterministic, costs tokens on every view,
  and hard to test. The facts are computed; the model only paraphrases them on request.
- **A new top-level command (`nw pending`)** — would be a third place that "digest" means something. The idea chose a mode flag on the existing command.
- **The notifier as a long-lived follower** — the runner already supervises one daemon;
  a oneshot service on a timer is simpler, restartable and honours `Persistent=true`
  after a laptop sleep.
- **Computing the digest on every TUI repaint** — hub and queue reads are not free; a
  cached file plus an explicit refresh keeps the tab cheap and keeps the model out of it.
- **Three separate specs under an epic** — the shared `nw.digest.v1` contract is small
  enough to define once; the phases still land in order.

## Acceptance criteria

- [ ] `nw digest --pending --json` prints one JSON object with `schema: "nw.digest.v1"`
  and the keys `generated_at`, `scope`, `needs_you`, `fyi`, `counts`, `next_action`,
  `clocked`, `fingerprint`, `prose`.
- [ ] Bare `nw digest`, `--week`, `--last` and `--by` produce exactly the output they did
  before; `--pending` combined with `--week`, `--last`, `--by` or a date is a usage error.
- [ ] An open live escalation appears under `needs_you` once, with its campaign's park
  folded into it (no duplicate `parked_campaign` item).
- [ ] A campaign parked with a human-owned reason (`human_decision`, `main_not_on_base`,
  `restart`) is `needs_you`; one parked with a conductor-owned reason is `fyi`.
- [ ] An `in-progress` spec older than `digest.stale_days` with no live campaign is an
  `fyi` `stale_spec` item; a younger one, or one with a live campaign, is not listed.
- [ ] An open idea with an empty Summary is an `fyi` `idea_no_summary` item; one with a
  Summary is not.
- [ ] `next_action` is the first `needs_you` item, else the first `fyi` item, else `null`.
- [ ] `clocked` sums closed clock hours per spec and omits specs with zero hours.
- [ ] For identical inputs and `now`, two `build` calls return identical JSON, and the
  `fingerprint` does not change when only `age_s` changes.
- [ ] A failing source yields an `errors` entry and the rest of the digest; the command
  exits 0.
- [ ] Without `--prose`, no model command is run, in the CLI, the TUI and the notifier
  (asserted with a model command that fails the test if invoked).
- [ ] `--prose` writes `<cache_dir>/digest/prose.json` with `text`, `generated_at`,
  `fingerprint`, `model`; a second `--prose` with an unchanged fingerprint and a young cache
  does not call the model; `--prose --refresh` does; a changed fingerprint does.
- [ ] A cached paragraph whose fingerprint differs from the current facts is returned with
  `stale: true`; a missing or failing model command leaves `prose: null` and exit code 0.
- [ ] The TUI has a `digest` tab reachable with key `6` and by click, showing needs-you and
  FYI sections, the next action, clocked hours and the cached prose with its age.
- [ ] Switching to the tab, repainting and resizing do not run the model and do not
  recompute when a cache exists; `r` recomputes facts off the UI thread and rewrites
  `last.json`; `R` regenerates prose.
- [ ] `--notify` sends no nudge, and records the reason, when: disabled, within the
  cadence, before `at` today, inside quiet hours (including a window spanning midnight),
  `needs_you` empty with `skip_when_empty`, below `min_items`, or nothing new with
  `only_new`.
- [ ] When due, outside quiet hours and non-empty, `--notify` sends exactly one nudge whose
  title carries the `needs_you` count and whose body has at most five titles plus `+K more`
  and the next-action command; running it again in the same interval sends nothing.
- [ ] Two concurrent `--notify` runs send one nudge. A failed delivery is recorded as
  `ok: false`, does not raise, and does not consume the interval.
- [ ] `command: "auto"` resolves to `notify-send` on Linux or `osascript` on macOS and to a
  recorded `ok: false` when neither exists; a configured argv substitutes `{title}`/`{body}`.
- [ ] `--timer install` writes `nw-digest.service` and `nw-digest.timer` into the
  (overridable) systemd user dir, is idempotent, and `--timer uninstall` removes both.
- [ ] No digest code path writes org files, specs, campaigns, escalation records or the
  mailbox; only files under `<cache_dir>/digest/` and the timer units are written.

## Test plan

- **Automated tests.**
  - `tests/test_digest_pending.py` — new module, `pytestmark = pytest.mark.fast`. Builds a
    temp config with fixture ideas, specs, a parked campaign of each owner and an open
    escalation (reusing the helpers of `tests/test_hub.py` / `tests/test_agentic_e2e.py`).
    Asserts the schema keys, classification, folding of escalation + park, stale-spec and
    empty-Summary rules, `next_action`, `clocked`, determinism and fingerprint stability,
    the `errors` path, the `--pending` usage errors, that bare `nw digest` output is
    unchanged, and prose caching (no call without `--prose`, reuse, refresh, changed
    fingerprint, failing/missing command) with a fake model command that counts calls.
  - `tests/test_digest_notify.py` — new module, `pytestmark = pytest.mark.fast`. Fake
    clock and a recording notifier argv. Table-driven over every skip reason and the
    send path, quiet hours spanning midnight, one nudge per interval, `only_new` diffing,
    a corrupt state file, concurrent runs (two threads on the lock), failed delivery not
    consuming the interval, and `auto` resolution with `shutil.which` patched for
    `notify-send`, `osascript` and neither.
  - `tests/test_digest_timer_unit.py` — new module, `pytestmark = pytest.mark.fast`. With
    `NW_SYSTEMD_USER_DIR` pointed at a temp dir and `systemctl` faked as in
    `tests/test_runner_unit.py`: unit text, install idempotence, uninstall, status.
  - `tests/test_tui_digest_tab.py` — new module, `pytestmark = pytest.mark.tui`
    (Textual pilot, modelled on `tests/test_tui_events_tab.py`, waiting with
    `waits.pilot_until`). Asserts the tab and key `6`, rendering from a seeded cache,
    that activation/resize/repaint call neither the collector (when cached) nor the model,
    that `r` recomputes in a worker and `R` generates prose.
  - Extend `tests/test_hub.py` only if a shared helper is reused; it already has its one
    marker, so no second tier is added.
  - `python3 tools/test_tiers.py --check` exits 0 (every new module carries exactly one
    module-level marker from the SPEC-0490 taxonomy, as written above).
  - Run only affected tests while iterating:
    `python3 tools/affected_tests.py --run uv run pytest -q`.
- **Manual verification.**
  1. `uv run nw digest --pending --json | python3 -m json.tool` on the real data: schema and
     classification look right; `uv run nw digest` still prints today's hours.
  2. `uv run nw digest --pending --prose` once with the real model command, then `--pending`
     again: the paragraph is reused and no model process starts.
  3. `uv run nw tui`, press `6`, then `r`: the tab renders and refreshes; no model call.
  4. `uv run nw digest --pending --notify --dry-run` with `digest.notify.at` set to the
     current minute: a desktop notification appears once (drop `--dry-run`); running again
     says "already nudged"; with an empty digest it prints the skip reason.
  5. `uv run nw digest --pending --timer install` then `systemctl --user list-timers
     nw-digest.timer` shows it; `--timer uninstall` removes it.
- **Regression guard.** `tests/test_digest_pending.py` pins bare `nw digest` output;
  existing hub, escalations, queue and TUI tests run under the affected-tests gate;
  `python3 tools/spec_lint.py` exits 0.

## Rollout / migration

1. Phase 1 (core + `--pending` + prose cache) lands first and fixes the `nw.digest.v1`
   schema.
2. Phase 2 (TUI tab) and phase 3 (notifier, timer) depend only on that schema and land in
   either order.
3. No data migration. The cache lives under `<cache_dir>/digest/` and is safe to delete.
4. The timer is opt-in: nothing is installed until `--timer install` is run.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected automated tests pass; manual steps performed and noted.
- [ ] No regressions (affected tests at the close gate; `nw digest` hours view unchanged).
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` regenerated with `python3 tools/spec_lint.py --write-ledger`;
  `python3 tools/spec_lint.py` exits 0.

## Open questions

- None. Defaults (`stale_days` 14, cadence daily 09:00, quiet hours 22:00–08:00, a
  15-minute timer, `claude -p` for prose) are starting values; tune them from use.
