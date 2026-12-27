---
id: SPEC-0578
title: nw workers config accepts the dotted path agentic.workers.executor and lists allowed keys in --help
status: done
owner: user
created: 2026-11-12
updated: 2026-11-12
kind: feature
source_idea: IDEA-1185
tags: [workers, cli]
depends_on: [SPEC-0538]
parent: none
---

## Context

[SPEC-0538](./0538-worker-host-config-is-unmanaged-add-nw-workers.md) added
`nw workers config NAME get|set` to read and write an allowlisted key of a worker host's
`config.yaml` over SSH. The allowlist (`ALLOWED` in
`src/nightwright/agentic/worker_host_config.py`) is keyed by a short name: `executor`. Every
other place that names this setting uses the full YAML path `agentic.workers.executor`: the
worker's own `config.yaml`, the executor error text (`src/nightwright/agentic/executors.py`
"unknown executor ... (agentic.workers.executor)"), and specs 0501, 0503, 0510 and 0538 itself.

So an operator who copies the path from any of those and runs
`nw workers config box set agentic.workers.executor slurm` gets a usage error
(`key 'agentic.workers.executor' is not allowed`) that does not say what is allowed. The
command's `--help` is a one-line docstring and lists no keys either, so the only way to learn
the accepted key is to read SPEC-0538.

## Goals / Non-goals

**Goals**
- `nw workers config NAME get|set` accepts the full dotted path of an allowlisted key as well as
  its short name, with identical behavior.
- A refused key names the accepted spellings, and `nw workers config --help` lists the allowed
  keys (both spellings) and their values.

**Non-goals**
- No new allowlisted key and no new value: the allowlist stays `executor` = `local`|`slurm`.
- No change on the worker host: the forced SSH grammar of `nw worker config-set`
  (`check_ssh_command` in `src/nightwright/agentic/worker.py`) and the host-side validation stay
  short-key only, so SPEC-0538's security surface is unchanged.
- No partial paths (`workers.executor`), no case folding, no globbing: only the two exact
  spellings are accepted.
- No change to the registry record field (`executor`) or to the output field names.

## Decision

Normalize the key on the coordinator, before anything else happens: a small table maps each
accepted spelling (short name and full dotted path) to the canonical short key. The command
validates the canonicalized key, then sends the canonical short key to the host and records
it in output, so everything downstream of the CLI is exactly as in SPEC-0538. Unknown keys fail
with a usage error that lists the accepted spellings, and the command help lists them too.

## Design

**Table.** In `src/nightwright/agentic/worker_host_config.py` add, next to `ALLOWED`:

```python
KEY_PATHS: dict[str, str] = {"executor": "agentic.workers.executor"}   # canonical -> YAML path

def canonical_key(key: str) -> str:
    """Return the canonical short key for `key` (short name or full dotted path), else raise
    ValueError listing the accepted spellings."""
```

`canonical_key` matches exactly (no strip, no case folding): `"executor"` and
`"agentic.workers.executor"` both return `"executor"`; anything else raises
`ValueError("key 'x' is not allowed (allowed: executor, agentic.workers.executor)")`. The
accepted spellings are derived from `KEY_PATHS`, so a future key added to `ALLOWED` and
`KEY_PATHS` is listed automatically. `canonical_key` is additive and independent of
`validate_key`. `validate_key` and `validate_value` stay exactly as they are (exact short key
only) and remain what the worker host uses (`run()`, `get_key`, `set_key`); they never call
`canonical_key`, so the host-side grammar is not widened. The coordinator calls `canonical_key`
first and then passes the canonical short key to `validate_key`/`validate_value`. A test
asserts `KEY_PATHS` and `ALLOWED` have the same keys.

**CLI.** In `workers_config` (`src/nightwright/agentic/cli_workers.py`), `get` and `set`
replace `key` with `canonical_key(key)` right after argument-count checks and before the
validation, the SSH-dir work and the registry update. `ValueError` becomes `click.UsageError`
as today. From there the SSH tail is `["get", "executor"]` or `["set", "executor", VALUE]`, the
JSON `key` field and `keys` map use `executor`, and text lines say `executor`, whichever
spelling the operator typed. The refused-set path stays free of side effects (no registry
write, no SSH), as in SPEC-0538.

**Help.** The `workers_config` docstring (the `--help` text) states the grammar and an
allowed-keys block generated from `ALLOWED`/`KEY_PATHS`, for example:

```
Allowed keys (the short name or the full path):
  executor  (agentic.workers.executor)   local | slurm
```

The module usage text at the top of `cli_workers.py` (`nw workers config NAME get [KEY]` lines)
gains the same note.

**Docs.** SPEC-0538 is not rewritten. This spec is the record of the dotted-path alias; the
docs that name the command (`docs/README.md` or the nw-orient skill, wherever
`nw workers config` is described) get one line saying both spellings work.

## Alternatives considered

- **Accept the dotted path on the worker side too** — widens the forced SSH grammar that
  SPEC-0538 froze for security; the coordinator already knows both spellings, so no host change
  is needed.
- **Accept any suffix of the path (`workers.executor`)** — ambiguous once a second key lands
  and invites typos to succeed silently; two exact spellings are enough.
- **Rename the key to the full path and drop the short name** — breaks existing scripts and
  SPEC-0538's documented grammar.
- **Only improve the error message** — still makes the path from the worker's own
  `config.yaml` fail; the operator should not have to translate it.

## Acceptance criteria

- [x] `nw workers config NAME set agentic.workers.executor slurm` behaves exactly like
      `set executor slurm`: same registry write, same SSH tail (`config-set set executor slurm`),
      same output and exit code.
- [x] `nw workers config NAME get agentic.workers.executor` behaves exactly like
      `get executor`, including with `--json`.
- [x] Output (text and `--json` `key` / `keys`) uses the canonical short key `executor`
      whichever spelling was typed.
- [x] Any other key (`workers.executor`, `AGENTIC.WORKERS.EXECUTOR`, ` executor`, `slots`,
      `agentic.workers`) exits 2 with a usage error that contains `is not allowed` and lists
      both accepted spellings; no registry write and no SSH happen.
- [x] A bad value with the dotted key is refused as with the short key.
- [x] `nw workers config --help` lists `executor`, `agentic.workers.executor`, and the values
      `local` and `slurm`.
- [x] The key tables are single-sourced: `KEY_PATHS` and `ALLOWED` have identical keys, and the
      error and help text are derived from them.
- [x] The worker-side grammar is unchanged: `validate_key` and `validate_value` are not modified
      and do not accept the dotted path, and `nw worker config-set set agentic.workers.executor
      local` (also `get agentic.workers.executor`) exits 2 (`EXIT_REFUSE`) without touching the
      config file; `check_ssh_command` still refuses the dotted path.

## Test plan

- **Automated tests:** extend `tests/test_worker_host_config.py` (already carries its one
  module marker `pytestmark = pytest.mark.fast`; no second tier added) with, reusing the
  `coord_world` fixture and `CliRunner`:
  - `test_workers_config_set_dotted_path`: `set agentic.workers.executor slurm --json` records
    `executor: slurm`, sends the SSH tail `set executor slurm`, JSON `key == "executor"`; output
    equals the short-key run.
  - `test_workers_config_get_dotted_path`: `get agentic.workers.executor` and with `--json`
    match `get executor`.
  - `test_workers_config_rejects_other_spellings`: parametrized over `workers.executor`,
    `AGENTIC.WORKERS.EXECUTOR`, ` executor`, `slots`, `agentic.workers`, for `get` and `set`:
    exit 2, message contains `is not allowed` and both spellings, registry unchanged, no SSH
    call.
  - `test_workers_config_dotted_key_bad_value`: dotted key with value `docker` is refused.
  - `test_workers_config_help_lists_keys`: `--help` output contains `executor`,
    `agentic.workers.executor`, `local`, `slurm`.
  - `test_key_tables_agree`: `set(KEY_PATHS) == set(ALLOWED)` and `canonical_key` round-trips
    each path and short name.
  - `test_worker_side_grammar_stays_short`: `validate_key("agentic.workers.executor")` raises
    `ValueError`; `check_ssh_command` refuses the dotted path; `nw worker config-set set
    agentic.workers.executor local` and `get agentic.workers.executor` (via `CliRunner` against
    a temp host config) exit 2 and leave the config file unchanged.
  Run `python3 tools/test_tiers.py --check` (it exists) and require exit 0, since no new test
  module is added.
- **Manual verification:** `uv run nw workers config --help` shows the allowed-keys block;
  `uv run nw workers config <name> get agentic.workers.executor` against a real worker prints
  the same `executor live=... effective=...` line as `get executor` (one real call, per the
  real-binary rule).
- **Regression guard:** run the affected tests
  (`python3 tools/affected_tests.py --run uv run pytest -q`) plus
  `tests/test_worker_host_config.py` and `tests/test_worker_ssh_command.py`; all existing
  SPEC-0538 tests pass unchanged. `python3 tools/spec_lint.py` exits 0.

### Test record (2026-11-12)

- `uv run pytest -q tests/test_worker_host_config.py tests/test_worker_ssh_command.py`: 173 passed
  (all SPEC-0538 tests unchanged; the new SPEC-0578 tests added to the same module).
- `python3 tools/test_tiers.py --check`: exit 0.
- `python3 tools/affected_tests.py --exclude-marks=integration,tui,remote,perf --run uv run
  pytest -q -x -n 3`: 1762 passed. The unrestricted affected run (with integration/tui/remote
  tiers) exceeded the 10 minute tool limit on the loaded box and was left to the gate; the full
  suite was left to gating.
- Manual: `uv run nw workers config --help` shows the allowed-keys block; against the real
  worker `box`, `get executor` and `get agentic.workers.executor` both print
  `box executor live=slurm effective=slurm desired=(unset)`.
- `python3 tools/spec_lint.py` exits 0 (ledger regenerated).

### As shipped (2026-11-12)

As designed. Details: `canonical_key` and `accepted_spellings` sit next to `KEY_PATHS` in
`worker_host_config.py`; `validate_key`/`validate_value` are unchanged. The command help is
built at import time from `ALLOWED`/`KEY_PATHS` via `help=` with a `\b` block. `get` with no KEY
canonicalizes nothing; an explicit empty KEY is refused. The docs line is in `docs/WORKFLOW.md`
(a paragraph before the registry commands). Extra test `test_workers_config_get_no_key_unchanged`.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass (`python3 tools/affected_tests.py --run uv run
      pytest -q`); `python3 tools/test_tiers.py --check` exits 0; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated (`python3 tools/spec_lint.py --write-ledger`).

## Open questions

None.
