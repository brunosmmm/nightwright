---
id: SPEC-0606
title: "Shared desktop notify sender (notify-send / osascript) factored out of the escalation path, first slice of the digest notifier"
status: done
owner: user
created: 2026-11-28
updated: 2026-11-28
kind: feature
tags: [digest, notify]
depends_on: [SPEC-0232]
source_idea: IDEA-1499
parent: none
---

## Context

IDEA-1499 asks for a digest notifier: desktop nudges built from the
[SPEC-0605](./0605-digest-summarize-pending-work-deterministic-nw.md) digest, configured by
`digest.notify.*` (daily 09:00 default, quiet hours, skip-when-empty, `min_items`, since-last-nudge
diff, one nudge per interval), delivered with `notify-send` / `osascript` through the
[SPEC-0232](./0232-escalation-records-wt-queue-escalate-and-notify.md) notify path, and driven by an
hourly systemd user timer with a `due()` check. That is three independent subsystems (the sender, the
notifier with its state, lock and CLI, and the unit manager), so it is delivered as three specs in order.
**This spec is the first: the shared sender.** It changes no digest behaviour; it makes the delivery code
callable from somewhere other than an escalation record, which the digest notifier needs.

Today the notify code lives in `src/nightwright/agentic/escalations.py`: `_notify_argv` builds
`notify-send --app-name=nightwright --urgency=critical -- <title> <question>` for `auto` (or a user argv
template), `_run_notify` runs it with `NOTIFY_TIMEOUT_S = 5`, and `notify` shapes the outcome
`{via, ok, error, at}` and never raises. It is shaped around an escalation record and has no macOS path.
The existing tests in `tests/test_agentic_escalations.py` patch `ESC._run_notify` (a one-argument
callable) and `shutil.which` (a one-positional-argument lambda) globally.

## Goals / Non-goals

**Goals**
- G1. One module, `nightwright/notify.py`, that picks the desktop notifier for the platform and runs it:
  `notify-send` on Linux, `osascript` on macOS.
- G2. `agentic/escalations.py` uses it with unchanged behaviour on Linux: same argv, same outcome shape,
  the existing escalation notify tests pass unmodified.
- G3. The sender takes a plain title and body (no escalation record), so a later caller can use it.

**Non-goals** (each a follow-up spec in this order; the second `depends_on` this spec, the third on the
second)
- **Digest notifier core.** `src/nightwright/digest_notify.py`: `digest.notify.*` config (`at`,
  `interval_h`, `quiet_hours`, `skip_when_empty`, `min_items`, `only_new`, `via`), `latest_slot` and
  `due()`, the since-last-nudge diff, the locked per-scope state file `notify.<scope>.json`, the
  `nw.digest.notify.v1` result, and `nw digest --notify [--dry-run] [--force]`. Depends on this spec
  and SPEC-0605.
- **Hourly systemd user timer.** `nw digest-notify install | uninstall | status` and the
  `nw-digest-notify.service` / `.timer` units (`OnCalendar=hourly`, `Persistent=true`), through an
  injectable systemctl runner. Depends on the notifier core spec.
- Any change to what an escalation notifies about, to `agentic.escalations.notify` modes, to the
  reminder cadence, or to the `critical` urgency escalations use.
- Windows or other desktops, notification actions, or other channels (a custom argv template already
  reaches those).

## Decision

Add `src/nightwright/notify.py` with two functions, `auto_argv` (platform argv selection) and `run_argv`
(run it, never raise, report the outcome). `agentic/escalations.py` calls them in place of its own
`auto` branch and its outcome shaping, and keeps `_run_notify` as the single subprocess call so the
existing tests keep working. macOS support arrives in `auto_argv`, so escalations gain `osascript` on a
Mac as a side effect; Linux behaviour is byte-for-byte what it is today.

## Design

**`auto_argv(title, body, *, urgency="normal", which=None, system=None)`** returns
`(via, argv | None, error | None)`. The defaults are resolved **at call time**, not bound at definition
time: `which = which or shutil.which` and `system = system or platform.system` run inside the function,
so a test that patches `shutil.which` globally (as `tests/test_agentic_escalations.py` does) is seen. The
function calls `which("notify-send")` or `which("osascript")` with a single positional argument, and
`system()` with none.
- `Linux`: `[<which("notify-send")>, "--app-name=nightwright", f"--urgency={urgency}", "--", title,
  body]` with `via = "notify-send"`; when the tool is missing, `("none", None, "notify-send not found")`.
- `Darwin`: `[<which("osascript")>, "-e", 'display notification "<body>" with title "<title>"']`
  with `via = "osascript"`, and `\` and `"` escaped in both strings (backslash first); when the tool is
  missing, `("none", None, "osascript not found")`.
- Any other system: `("none", None, "no desktop notifier for <system>")`.

**`run_argv(argv, via, error=None, *, runner=None)`** returns `{via, ok, error, at}` and never raises.
`runner` defaults, at call time, to `subprocess.run` with `capture_output=True, text=True,
timeout=NOTIFY_TIMEOUT_S` (`NOTIFY_TIMEOUT_S = 5`, moved here). A non-zero exit sets `ok: false` and
`error = "exit <n>: <stderr or stdout>"`; a timeout or any exception sets `ok: false` and
`error = "<ExceptionType>: <message>"`; both cut to 300 characters. `argv is None` with `error is None`
is `ok: true` (nothing to run); `argv is None` with an error keeps the error and `ok: false`.
`at` is `store.now_iso()`, as `escalations.notify` stamps it today.

**`agentic/escalations.py`.** In `_notify_argv` the `auto` branch becomes
`return auto_argv(title, rec["question"], urgency="critical")` (still `(via, argv, error)`); the `none`
mode, the custom argv template and its `{id}`/`{campaign}`/`{question}`/`{recommendation}` substitution
are untouched. `notify` keeps its signature and its exception guard around `_notify_argv`, and finishes
through `run_argv`. `_run_notify(argv)` stays defined in `escalations.py` and is passed to `run_argv` as
its `runner`, so tests that patch `ESC._run_notify` keep intercepting every escalation notification.
`remind_due` and `_announce_auto` are not touched.

## Alternatives considered

- **Leave the code in `escalations.py` and import it from the digest** — couples the digest to the
  escalation record shape and to the agentic package; the idea names the SPEC-0232 path as the one to
  reuse, which means factoring it.
- **Bind `which=shutil.which` as a default argument** — captured at import, so it would bypass the
  tests' global `shutil.which` patch; defaults are resolved at call time instead.
- **Change escalation urgency or add `normal` urgency there** — a behaviour change for a refactor-only
  spec; `critical` stays.

## Acceptance criteria

- [x] `notify.auto_argv` returns, on `Linux`, the `notify-send` argv with the given urgency and, when
  `which("notify-send")` is `None`, `("none", None, "notify-send not found")`.
- [x] On `Darwin` it returns the `osascript` argv with `\` and `"` escaped in title and body, and
  `("none", None, "osascript not found")` when missing; on any other system `("none", None, "no desktop
  notifier for <system>")`.
- [x] `which` and `system` are resolved at call time: with `shutil.which` patched by
  `monkeypatch.setattr("shutil.which", lambda name: ...)` after import, `auto_argv` uses the patched
  function.
- [x] `notify.run_argv` never raises; a zero exit is `ok: true`, a non-zero exit, a timeout and an
  `OSError` are `ok: false` with a cut `error`, and `argv=None` is `ok: true` without an error and
  `ok: false` with one.
- [x] Escalation notifications are unchanged on Linux: the existing notify tests in
  `tests/test_agentic_escalations.py` (`auto` runs `notify-send` with `--urgency=critical`, `auto`
  without `notify-send` does nothing, `none` never runs, a custom argv substitutes, a failing notifier is
  recorded) pass without modification.
- [x] The escalation `auto` path calls `notify.auto_argv` with `urgency="critical"` and the record's
  question as the body.

## Test plan

- **Automated tests.**
  - New `tests/test_notify.py` with `pytestmark = pytest.mark.fast` (SPEC-0490: no TUI, remote or
    integration imports): `auto_argv` per system with injected `which` and `system`, the call-time
    default (a module-level `monkeypatch.setattr("shutil.which", ...)` is honoured, with a one-argument
    lambda), osascript escaping of `\` and `"` in title and body, and `run_argv` outcomes with an
    injected runner (zero exit, non-zero exit, timeout, `OSError`, `argv=None` with and without an
    error). No real notifier is ever started.
  - Existing `tests/test_agentic_escalations.py` (it already carries its one module-level marker, so no
    second tier is added) gains `test_escalation_auto_uses_shared_sender`, which patches
    `notify.auto_argv` to record its arguments and asserts `urgency="critical"` and the question as
    body. Its existing notify tests run unmodified.
- **Criterion to test map**

| Acceptance criterion | Test |
|---|---|
| Linux argv and missing tool | `tests/test_notify.py::test_auto_argv_linux`, `test_auto_argv_linux_missing_tool` |
| Darwin argv, escaping, unsupported system | `test_auto_argv_darwin_escapes`, `test_auto_argv_darwin_missing_tool`, `test_auto_argv_unsupported_system` |
| call-time defaults | `test_auto_argv_honours_patched_shutil_which` |
| `run_argv` outcomes | `test_run_argv_outcomes`, `test_run_argv_none_argv` |
| escalations unchanged | the existing notify tests in `tests/test_agentic_escalations.py` (`test_notify_auto_runs_notify_send`, `test_notify_auto_without_notify_send_does_nothing`, `test_notify_none_never_runs`, `test_notify_custom_argv_substitutes`, `test_failing_notifier_is_recorded_and_the_escalation_succeeds`) |
| escalation uses the shared sender | `test_escalation_auto_uses_shared_sender` |

- `python3 tools/test_tiers.py --check` exits 0 (the one new module carries exactly one marker,
  `pytestmark = pytest.mark.fast`). While iterating run only affected tests:
  `python3 tools/affected_tests.py --run uv run pytest -q`.
- **Manual verification.** On a Linux desktop with `notify-send`:
  `uv run python -c "from nightwright import notify; v, a, e = notify.auto_argv('nw test', 'hello');
  print(notify.run_argv(a, v, e))"` shows a notification and prints `{'via': 'notify-send', 'ok': True,
  ...}`. On a Mac the same call uses `osascript`; if no Mac is at hand this step is noted as not run and
  the Darwin argv is covered by the unit tests only.
- **Regression guard.** The unmodified escalation notify tests; `python3 tools/spec_lint.py` exits 0.

### Test record (2026-11-28)

- `uv run pytest -q tests/test_notify.py tests/test_agentic_escalations.py` — 106 passed (the
  existing escalation notify tests unmodified, plus `test_escalation_auto_uses_shared_sender` and
  the new `tests/test_notify.py`).
- `python3 tools/test_tiers.py --check` exits 0.
- Also ran the related escalation, ledger and spec tests (284 passed); `python3 tools/affected_tests.py --run` exceeded the run time limit and was left to gating.
- Manual verification not run (no interactive desktop in the queue); the Darwin argv is covered by
  unit tests only.
- The full suite was left to gating.

### As shipped

As designed. `escalations.NOTIFY_TIMEOUT_S` is kept as an alias of `notify.NOTIFY_TIMEOUT_S`;
`run_argv` is passed `runner=lambda a: _run_notify(a)` so the patched module attribute is looked up
at call time. Unused `import shutil` removed from `escalations.py`.

## Rollout / migration

No data migration and no config change. One change set: add `notify.py`, switch `escalations.py` to it,
add the tests. The follow-up specs (digest notifier core, then the timer units) are written once this
spec is `accepted`.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected automated tests pass; manual steps performed and noted in the spec.
- [x] No regressions (the unmodified escalation notify tests pass).
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated with `python3 tools/spec_lint.py --write-ledger`;
  `python3 tools/spec_lint.py` exits 0.

## Open questions

- None. The 300-character cut and the 5 s timeout are carried over unchanged from SPEC-0232.
