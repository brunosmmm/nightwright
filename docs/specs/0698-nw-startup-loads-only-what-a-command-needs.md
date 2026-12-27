---
id: SPEC-0698
title: "nw startup: lazy imports for short commands, no heavy imports at decoration, nw --version"
short_title: "Faster nw startup"
status: done
owner: user
created: 2026-12-26
source_idea: none
tags: [performance, cli]
parent: SPEC-0694
---

## Context

Startup was about 1,000 ms CPU for every command, about 850 ms of it nw's own structure. Owned
files: `src/nightwright/{cli,completion,config}.py`, `agentic/cli_*.py`, `agentic/personas.py`,
`agentic/persona_registry.py` and new startup tests. Decorator-time references to heavy modules:
`cli.py:125`, `:223`, `:256`, `:2170`; `agentic/cli_queue.py:1716`; `cli_campaign.py:1022`;
`cli_mailbox.py:42`; `cli_hosts.py:50`; `campaign_export.py:95`. `personas.py:363` loads 12 YAML
files at import. `config.py:125` reads config YAML. `nw --version` exits 2.

Measured reference: lazy mode alone took `--help` from 971 to 518 ms, `gc` another -50; fixing the
decorators should bring help near 200 ms. Scripts are in the session scratch directory (`startup/`).

[SPEC-0687](./0687-fast-cli-and-watchers.md) since made the root and `projects` groups import
`agentic.cli` on demand (startup 0.65-1.0 s real, 0.47 s CPU at load 21) and `config.py` uses the
libyaml loader. Re-check the line numbers above before editing; some may already be moot.

## Goals / Non-goals

**Goals**
- `nw --help` and short commands import only what they use.
- `nw --version` works.

**Non-goals**
- A full LazyGroup rewrite, unless help stays above 350 ms CPU after the rest.
- Lazy imports in long-running processes or in library use.

## Decision

Turn on Python 3.15 lazy imports for the short-lived CLI only, freeze the GC around import, move
decorator-time data into light modules, load personas on first use and add `--version`.

## Design

**Common rules** (from [SPEC-0694](./0694-speed-the-nw-cli-on-large-data.md)): output
unchanged unless stated; a corrupt, missing, locked or old-version cache falls back to the source
files and never fails the command; writes are atomic; the schema or parser version is in the cache
file name; Python 3.12 keeps working.

1. At the very top of `cli.py`, before other nightwright imports, call
   `sys.set_lazy_imports("all")` when available. The installed console script imports
   `nightwright.cli:cli` and must work without reinstalling. Decide from argv before the imports:
   long-running commands (`queue run` / runner, dashboard / serve, tui, any `--follow`, herdr
   watch, workers) stay eager, because a late import could load newly merged code into an old
   process. Default to eager when unsure. Importing `nightwright.cli` from tests or as a library
   does not change the global mode (check that argv[0] is the `nw` entry).
2. `gc.disable()` during the import, then `gc.freeze()` and `gc.enable()` (restored on failure,
   and only for the CLI process).
3. Decorators take their choices and defaults from light constants modules, completers are lazy
   and checks move into click callbacks; a test holds the constants equal to the originals.
4. Personas load on first use; `PERSONAS` and `REVIEWER_PERSONAS` keep their names and behavior.
   Persona and config YAML go through `yamlio.safe_load`.
5. Add `nw --version`. As a new root option it also gets a lead in the conductor's verb deny
   (`launch._VERB_LEADS`, SPEC-0551).
6. Keep the names tests patch (`cli.load_config`, 34 uses) and keep `.commands` complete
   (`completion.py:607`, `cli.py:509`).

### As shipped

- Lazy mode is an allowlist (`cli._is_short_lived`): `--help`, `--version`, the bare dashboard and
  completion, the short top-level commands, and named subcommands of `campaign`, `escalations`,
  `hosts`, `mailbox`, `queue`, `spec` and `workers`. `--follow`/`-f`, `review --fix`,
  `digest --prose`, `doctor` and anything not listed stay eager. A new short command is eager
  until it is added.
- The GC is disabled for the `nw` entry whatever the mode, then frozen and re-enabled at the end
  of `cli.py`. A failed import ends the process, so there is no separate restore path (a `try`
  would also make the imports inside it eager).
- Decorator constants are in `agentic/cli_constants.py`. The persona tables are built by
  `personas._tables()` behind a module `__getattr__`. Persona and config YAML already used
  `yamlio.safe_load` (through `specmeta.load_yaml`), so nothing changed there.
- Lazy mode breaks an import made only for its side effect: `nw spec schemes` printed nothing
  because the built-in export schemes never registered. `export_schemes/__init__.py` now uses the
  names. The eager-versus-lazy output comparison in `tests/test_cli_startup.py` guards this; add
  new short commands to its `READ_ONLY` list.
- `NwRootGroup` re-raises click's exit exceptions before naming `org_write`'s exception.
- On 3.12 `--help` of an agentic group still imports the queue and so parses the personas.
- `queue --help` still imports every `cli_*.py` module (no LazyGroup: help is under 350 ms).

### Measured (CPU ms, median, load average about 19, base `nwperf/base` against this change)

| command | before | after |
| --- | --- | --- |
| `--help` | 1059 | 285 |
| `idea --help` | 570 | 279 |
| `queue --help` | 1156 | 352 |
| `queue list --help` | 1160 | 345 |
| `projects config` | 1226 | 478 |
| `workers list` | 1177 | 474 |
| `--version` | exit 2 | 212 |

## Alternatives considered

- **LazyGroup everywhere** - large change to command registration for what lazy mode gives.
- **Lazy mode for every process** - old long-running processes would import new code.

## Acceptance criteria

- [x] Every command's `--help` works in lazy mode, checked in one subprocess.
- [x] A set of real read-only commands runs in lazy mode against a synthetic data dir.
- [x] On 3.15, `nw --help` does not load `nightwright.agentic.queue`.
- [x] Long-running commands and `--follow` run eager; importing `nightwright.cli` leaves the lazy
      mode unchanged.
- [x] `nw --version` exits 0 and prints the version.
- [x] Moved constants equal the originals; no persona YAML is parsed on `--help`.
- [x] Python 3.12 behaves as before.

## Test plan

- **Automated tests:** the one-subprocess help walk; the synthetic read-only command set; an
  import-budget test on `sys.modules` (skipped below 3.15); argv classification cases; constants
  equality; a persona parse counter; `--version`.
- **Manual verification:** `python -X importtime` and CPU time of `nw --help` and `nw idea --help`
  before and after; a shell completion smoke check.
- **Regression guard:** existing CLI, completion, config and persona tests.

**Run:** `tests/test_cli_startup.py` 46 passed on 3.15; 44 passed, 2 skipped on 3.12. CLI,
completion, persona, doctor, export, mailbox, workers, conductor and federation test files
passed. Manual: the CPU table above, `python -X importtime`, and a bash completion smoke check
(`nw queue <TAB>`, `nw mailbox send --kind <TAB>`).

**Gates 2026-12-26** (worker box, no failure): on the merge with main the full regular, integration
and tui selections and `tests/test_history_perf.py` (GATEJOB-5177, 5175, 5176, 5178); after the
last SPEC-0695 change the affected, integration, tui and history tests (GATEJOB-5181, 5180, 5179,
5182).

## Rollout / migration

Effective on the next process; no reinstall. Long-running processes are unchanged by design.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated.

## Open questions

None.
