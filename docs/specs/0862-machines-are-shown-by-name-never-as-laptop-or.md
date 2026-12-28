---
id: SPEC-0862
title: "Machines are shown by name, never as laptop or local"
short_title: "Machines by name"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2066
parent: SPEC-0844
kind: feature
depends_on: [SPEC-0846]
tags: [dashboard, cli, gates]
---

## Context

nw calls the main machine "this laptop", "laptop", "local" or "this machine", and the home page strip calls every worker
"server". These words are wrong for anyone whose main machine is not a laptop, and "local" or "this" means something
different to a person who reads the dashboard on another device. The stored value for the main machine is `local`
(`workers.LOCAL`, `gate_pools.local`, a run's `worker`); it is a key, not a name. [SPEC-0844](./0844-nw-ready-for-other-people.md)
asks that the main machine is shown only by `machine_name`, and that with one machine no place is named.

```nw-picture
part: Dashboard
picture: none
```

## Goals / Non-goals

**Goals**
- With one machine, no place is named. With several, each machine is named by its own name.
- The words are the same from any viewing device.
- One setting, `machine_name`, names the main machine.

**Non-goals**
- Stored values, JSON keys and values, config keys and option names (`local`, `--local`, `agentic.local_memory_max`,
  `gate_pools.local`, a run's `worker: local`). Only words shown to a reader change.
- Text outside the places in *Design*, such as `nw workers` help, `nw queue gates --local` help and setup instructions.
- Words about the reader's own device, such as phone notifications.
- Rewriting text already recorded in a ledger. An old park or finding keeps its words.
- Any new area or moved element on a page.

## Decision

The main machine is shown as `machine_name`, default the short host name. A place is named only when there are several
machines. No shown text in the places below calls a machine by a device type, "server", "local", "here" or "this".

## Design

### The setting and the rule

- `config.py` `DEFAULT_CONFIG` gets `machine_name: null`. `workers.machine_name(cfg)` returns the stripped string when it
  is set and not blank, else `socket.gethostname()` up to the first dot, else `main`. A value that is not a string counts
  as unset. The key is documented where `config.yaml` keys are described in `README.md`.
- **Several machines** means at least one worker is registered (`workers.load(cfg)` is not empty, whether or not it is
  enabled), or the record being shown names a worker (a past run on a worker that was removed since).
- One helper in `workers.py` turns a stored place into a shown one: a worker name stays as it is; `local` or no value
  gives `machine_name` with several machines and nothing with one. Every Python place below uses it. A sentence without
  a place drops the whole phrase ("on X"), not only the name.

### Dashboard

`_gate_pools_view` (`agentic/queue.py`) adds `name: machine_name(cfg)` to `gate_pools.local`. The page takes the name
only from there; `gate_pools` is absent when no worker is registered, which is the one-machine case. No wording depends
on the viewing device. In `dashboard/static/home.js`:

| Place | One machine | Several machines |
|---|---|---|
| strip | `checks 0/2` | `checks: studio 0/2, alpha 6/16`; each enabled worker by its name, in registry order, with its own count |
| "Where checks run" popover row of the main machine | counts and marks, empty name cell | `studio` |
| popover "Running" item without a percentage | no place | the worker's name, or `studio` for the stored `local` |
| running item on a card | `Checks` | `Checks, studio` or `Checks, alpha` |

The strip no longer sums the workers under "server". On a phone (`body.home.phone`) each machine name in the strip is its
own element, limited to about 10 characters with an ellipsis; its count is never cut. The popover shows full names and
lets them wrap. On a desktop the strip shows full names; the checks fact wraps onto a second line inside its own
button, as the slots fact with `counts` text does, and no name, count or later fact is cut off. `body.home #h-strip`
(`app.css`) is a fixed 42px with hidden overflow today: that height becomes a minimum, so the strip grows only if the
wrapped fact needs more.

### Command line, campaign texts and gates

- **`nw queue watch`** (`cli_queue.py` `_workers_line`): `🏠 local 1/2` becomes `🏠 studio 1/2`. The markers stay.
- **Campaign timeline** (`timeline.py`, used by `nw campaign log` and the campaign page): a gate row reads
  `Gate #3 on studio — passed (…)` with several machines, also when the event has no `worker`. The placement suffix
  `· local: <reason> (…)` becomes `· on studio: <reason> (…)`, and is left out with one machine. Reason codes stay as
  they are. The detail texts that reach a row are reworded the same way: the placement details in `gates.py` ("the caller
  asked for a local run"), the fall-back errors in `remote_gates.py` ("re-running locally") and the fall-back note in
  `queue.py` ("the local run …"). `nw campaign timeline`
  (`history.py`) shows recorded text as it is, so it needs no change: texts recorded from now on already follow the
  rule.
- **`nw campaign show`**: `remote_gate_line` ends `→ ran on studio` instead of `→ ran locally`. The "cost by worker" line
  shows `studio` for the `local` key, and is left out when there is one machine and `local` is its only key.
- **Out-of-memory park text** (`queue.py`, the `gate_oom` step for a local limit): `ran out of memory on studio twice`
  with several machines, `ran out of memory twice` with one. The limit and the setting's name stay.
- **Remote gate findings and notices** (`remote_gates.py` `ineligible`, the refused-job finding, `rejection_notice`):
  `gates run locally` and `running gates locally` become `gates run on studio` and `running gates on studio`.
- **`nw gate` help, errors and waiting reasons** (`cli_gate.py`, `gate_jobs.py`): "worker box" becomes "worker";
  "box unavailable" becomes "worker unavailable", "box busy" becomes "worker busy", "box-wide" is reworded to "across
  all workers", and "never run locally" becomes "run only on workers". Exit codes and `status` values are unchanged.
  `skills/nw-orient/SKILL.md`, which quotes "box unavailable", is updated with them.

## Alternatives considered

- **Always name the main machine** — noise for the common one-machine install, and SPEC-0844 rules it out.
- **One total for all workers in the strip ("workers 6/16")** — the idea asks for each machine's name.
- **Rename the stored value `local`** — old ledgers and exports would need a migration for no visible gain.

## Acceptance criteria

- [x] `machine_name` is used when set; unset, blank or not a string gives the short host name.
- [x] With no worker registered, the strip reads `checks N/M`, the popover row and the running items name no place, and
      `gate_pools` is absent from the dashboard data.
- [x] With workers registered, `gate_pools.local.name` is the machine name, and the strip, the popover (row and
      "Running") and the running item show machine names, never "laptop", "server" or "local".
- [x] The strip shows one name and count for each enabled worker.
- [x] At phone width, two long machine names are cut with an ellipsis, both counts stay visible, nothing scrolls
      sideways, and the popover shows the full names.
- [x] At desktop width, with two long-named workers, every name and count in the strip and every later fact is fully
      visible.
- [x] `nw queue watch`, the campaign timeline and `nw campaign show` show the machine name where they showed "local",
      and a one-machine campaign's timeline and show name no place.
- [x] The out-of-memory park text and the remote gate findings and notices follow the rule of *Design*.
- [x] No `nw gate` help, error or waiting reason contains "box" or "locally".
- [x] Stored values and JSON `local` keys and values are unchanged.

## Test plan

- **Automated tests:** a new `tests/test_machine_names.py` with `pytestmark = pytest.mark.fast`: the setting and its
  fallbacks; the place helper with one machine, several, and a record naming a removed worker; `gate_pools.local.name`
  present with a worker and `gate_pools` absent without; timeline rows, `remote_gate_line`, the cost line, the
  out-of-memory park text, the remote findings and notice, each with one and several machines where both occur; the help
  of every `nw gate` command; stored `local` values unchanged.
- **Page tests:** extend `tests/test_dashboard_layout.py` (no second marker): render the home page with no worker and
  with two long-named workers, at desktop and phone width, and check the strip, popover and running item texts, the
  ellipsis, the visible counts and no sideways scroll. At desktop width, check that each name and count in the strip and
  every later fact lies inside the strip's visible box, since hidden overflow passes a scroll check.
- **Existing tests updated for the new words:** `tests/test_agentic_watch_idle_cost.py`,
  `tests/test_agentic_queue_visibility.py`, `tests/test_gates_placement_reason.py`, `tests/test_gate_jobs.py`,
  `tests/test_gate_docs.py`, `tests/test_remote_gates.py` if an assertion reads a changed text, and
  `tests/js/page_logic.test.js` (it asserts `checks: laptop 1/2`, `checks: laptop 2/2 server 5/7` and
  `This laptop2 of 2`), run through `tests/test_dashboard_page_logic.py`.
- **Test tiers:** `python3 tools/test_tiers.py --check` exits 0.
- **Regression guard:** the project's gates pass.

### Test record (2026-12-28)

- `uv run pytest -q -n 4` on `tests/test_dashboard_page_logic.py`, `test_agentic_watch_idle_cost.py`,
  `test_agentic_queue_visibility.py`, `test_gates_placement_reason.py`, `test_gate_jobs.py`, `test_gate_docs.py`,
  `test_queue_exclusive_regate.py`, `test_remote_gates.py` and `test_machine_names.py`: 399 passed. An earlier run of
  the same set without the last file failed `test_page_logic_under_node` once; it passed alone and in the repeat.
- After the last added assertions: `test_remote_gates.py` 143 passed, `test_machine_names.py` 33 passed.
- `nw gate test --cmd 'uv run pytest -q -n 4 tests/test_dashboard_layout.py'` on a worker: 119 passed (GATEJOB-5428).
- `python3 tools/test_tiers.py --check`: exit 0. The affected tests were left to gating.
- After the first gate run (README over its line limit; a stale `ineligible` stub in `test_gate_update_wait.py`):
  `test_docs_readme_front_door.py` and `test_gate_update_wait.py`: 60 passed.
- After the second gate run (`test_machine_names.py` imported `remote_support`, which makes it remote tier):
  `test_the_asked_for_run_detail` moved to `test_remote_gates.py`. `test_test_tiers.py`, `test_machine_names.py`
  and `test_remote_gates.py` passed.
- After the review: `test_machine_names.py`, `test_gate_jobs.py`, `test_agentic_agent_tests.py`,
  `test_remote_agent_tests.py` and `test_gate_docs.py` passed. `test_dashboard_page_logic.py` and
  `test_dashboard_layout.py` passed on a worker (GATEJOB-5450); on this computer, under load, the former had
  timeouts.

Tests for each criterion (`tests/` omitted):

- AC1: `test_machine_names.py::test_machine_name_setting_and_its_fallbacks`
- AC2: `test_dashboard_layout.py::test_the_strip_popover_and_running_item_name_the_machines` (one machine);
  `test_machine_names.py::test_gate_pools_carry_the_name_and_are_absent_without_a_worker`; `js/page_logic.test.js`
  "home strip and dock" and "SPEC-0862 a running item's machine"
- AC3: the same three, with workers
- AC4: `test_dashboard_layout.py::…name_the_machines` (long names; the disabled worker is not named);
  `js/page_logic.test.js` "home strip and dock"
- AC5: `test_dashboard_layout.py::…name_the_machines[long-names-390]`
- AC6: `test_dashboard_layout.py::…name_the_machines[long-names-1280]`
- AC7: `test_agentic_watch_idle_cost.py::test_workers_strip_and_gate_markers`;
  `test_machine_names.py::test_timeline_gate_rows_with_one_and_several_machines`, `::test_show_*`,
  `::test_the_campaign_page_and_the_terminal_app_name_the_machine`
- AC8: `test_machine_names.py::test_the_out_of_memory_park_text`, `::test_the_queue_parks_with_the_machine_name`,
  `::test_ineligible_titles`, `::test_the_recorded_finding_names_the_machine`,
  `::test_the_rejection_notice_and_the_rerun_error_name_the_machine`
- AC9: `test_machine_names.py::test_no_gate_help_says_box_or_locally`, `::test_the_adhoc_cap_errors`; errors and
  waiting reasons in `test_gate_jobs.py`
- AC10: `test_machine_names.py::test_show_json_keeps_the_stored_local_values`,
  `::test_gate_pools_carry_the_name_and_are_absent_without_a_worker`

### As shipped (2026-12-28)

- "Several machines" for `nw campaign show`, the campaign page, the terminal app's campaign view and the time bar's
  steps counts the whole campaign ledger (a removed worker names the place on every row). Park texts and placement
  details are written from the registry.
- The node-failure placement detail reads `this run is on <name>`, the fall-back note `the run on <name> …`, and the
  `--local` detail `the caller asked for a run on <name>` (no `on …` with one machine).
- `docs/product/reference/index.md` (`gate` row) is updated with `skills/nw-orient/SKILL.md`.
- `nw campaign timeline` (`history.py`) is unchanged: it shows recorded text as it is.
- On a desktop the checks button has 4 px of padding above and below, so that its wrapped lines stay inside the strip.
- `nw gate test`'s help and its last line on exit 2, 3 or 4 no longer say "this computer", and the `--cpus`, `--mem` and
  `--licenses` cap errors say `on <name>` (nothing with one machine) instead of "on this host".
- `nw campaign log` prints the raw ledger and is unchanged; it does not use `timeline.py`.

## Rollout / migration

No data moves. An install with no `machine_name` shows its short host name once a worker is registered.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
