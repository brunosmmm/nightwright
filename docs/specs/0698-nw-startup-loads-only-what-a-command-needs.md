---
id: SPEC-0698
title: "nw startup: lazy imports for short commands, no heavy imports at decoration, nw --version"
short_title: "Faster nw startup"
status: accepted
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
5. Add `nw --version`.
6. Keep the names tests patch (`cli.load_config`, 34 uses) and keep `.commands` complete
   (`completion.py:607`, `cli.py:509`).

## Alternatives considered

- **LazyGroup everywhere** - large change to command registration for what lazy mode gives.
- **Lazy mode for every process** - old long-running processes would import new code.

## Acceptance criteria

- [ ] Every command's `--help` works in lazy mode, checked in one subprocess.
- [ ] A set of real read-only commands runs in lazy mode against a synthetic data dir.
- [ ] On 3.15, `nw --help` does not load `nightwright.agentic.queue`.
- [ ] Long-running commands and `--follow` run eager; importing `nightwright.cli` leaves the lazy
      mode unchanged.
- [ ] `nw --version` exits 0 and prints the version.
- [ ] Moved constants equal the originals; no persona YAML is parsed on `--help`.
- [ ] Python 3.12 behaves as before.

## Test plan

- **Automated tests:** the one-subprocess help walk; the synthetic read-only command set; an
  import-budget test on `sys.modules` (skipped below 3.15); argv classification cases; constants
  equality; a persona parse counter; `--version`.
- **Manual verification:** `python -X importtime` and CPU time of `nw --help` and `nw idea --help`
  before and after; a shell completion smoke check.
- **Regression guard:** existing CLI, completion, config and persona tests.

## Rollout / migration

Effective on the next process; no reinstall. Long-running processes are unchanged by design.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated.

## Open questions

None.
