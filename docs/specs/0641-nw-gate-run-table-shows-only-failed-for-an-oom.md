---
id: SPEC-0641
title: "nw gate run shows oom for an OOM kill; add nw projects remove"
short_title: "Gate oom label and nw projects remove"
status: proposed
owner: user
kind: feature
created: 2026-12-23
source_idea: IDEA-1592
tags: [gates, projects, cli]
---

## Context

Two gaps showed up while checking `nw gate run` live (IDEA-1592). Both are small, so one spec
covers them.

1. **The OOM kill is hidden.** A gate that Slurm or the cgroup kills for memory carries
   `GateResult.infra = "oom"` (SPEC-0515). `_rows` in
   `src/nightwright/agentic/gate_jobs.py:510` builds the gate job's result rows without that
   field. `_report` in `src/nightwright/agentic/cli_gate.py:49` then prints `name: FAIL` under a
   `failed` header, the same as a red test.
2. **A project cannot be unregistered.** `nw projects` has `add` and `rename`, but no
   `remove`. A throwaway project registered for a live check stays in `config.yaml` until
   someone edits the file by hand.

## Goals / Non-goals

**Goals**
- A standalone gate job says `oom` (or the other SPEC-0515 infra label) where an infra outcome
  happened, in the printed output and in `nw.gatejob.v1` JSON.
- `nw projects remove NAME` undoes `nw projects add NAME`, as a dry run unless `--yes`.

**Non-goals**
- No change to gate job statuses or exit codes: an OOM job is still `failed`, exit 1.
- No change to how an infra outcome is detected, or to `nw gate list` and `nw gate stats`.
- `remove` never deletes a repo, a repo's `.nw/project.yaml`, ideas, outbound spec files,
  campaign records or gate job records.
- `remove` does not edit topic mappings (`nw map` owns them).
- No rewrite of records of gate jobs that already ran.

## Decision

Carry `infra` through the gate job's result rows and print its label in place of `FAIL`, and
beside the `failed` status on the header line.

Add `nw projects remove NAME [--yes] [--force] [--json]`. It drops `outbox_targets[NAME]` and
`idea_extensions[NAME]` from the user's `config.yaml`, and removes the project's outbox
directory only when that directory is empty. It refuses while the project has live work. It
refuses without `--force` when open ideas or outbox content would be left behind.

## Design

### Infra label on gate jobs

`gate_jobs._rows` adds `"infra": r.infra` to every row (`null` when there is none). The key is
additive, so the schema stays `nw.gatejob.v1`, and `payload()` passes it through as it does the
other row keys.

`cli_gate._report` imports `INFRA_LABELS` from `agentic/journey.py` (one table for campaign and
standalone output). A label is `INFRA_LABELS.get(infra, infra)`. Readers use `g.get("infra")`,
so records written before this change print as they do today.

| Row | Mark today | Mark with `infra` set |
|---|---|---|
| passing | `ok` | `ok` (infra is ignored) |
| required, not ok | `FAIL` | label, e.g. `oom` |
| optional, not ok | `fail (optional)` | `<label> (optional)` |

The header line adds the distinct labels of the required, not-ok rows after the status, in row
order and comma separated: `GATEJOB-0001: failed (oom) on box in 3.1s`. With no such row the
header is unchanged.

### `nw projects remove`

The command sits next to `rename` in `src/nightwright/cli.py`. The logic is
`plan_project_remove(cfg, name, *, force=False)` and `apply_project_remove(cfg, plan)` in
`src/nightwright/outbox_migrate.py`, beside the rename pair. The `projects` group docstring
lists the new command.

**Errors** (`ValueError` from the plan, shown as a CLI error, exit 1, in dry run too):

- `NAME` is not a single safe path segment (`_safe_segment`).
- `NAME` is `Meta-Tools` (`rules.INTERNAL_PROJECT`).
- `NAME` is not a key of `outbox_targets`. When it is a mapping bucket, the message says it is
  registered by topic mappings only and points to `nw map`.

**Plan fields:** `action` (`"remove"`), `name`, `config_path`, `before`,
`idea_extensions_key`, `outbox_dir`, `outbox_state` (`absent`, `empty` or `has-content`),
`open_ideas` (ids), `closed_idea_count`, `live_campaigns` (ids), `live_gate_jobs` (ids),
`still_registered`, `blockers` and `warnings` (lists of strings).

**Blockers** stop `--yes` with exit 1 and nothing written:

| Condition | `--force` overrides |
|---|---|
| A non-terminal campaign of the project (`store.list_campaigns(cfg, project=name)`) | no |
| A gate job of the project whose `status_of` is neither final nor `lost` | no |
| An idea with `:PROJECT: NAME` that is not done (`Task.is_done` false) | yes |
| `<outbox>/NAME/` exists and has any entry | yes |

The two campaign and gate-job checks import the `agentic` modules inside the function. With
`--force`, the overridden conditions move from `blockers` to `warnings`.

**Other warnings:** closed ideas still name the project; the entry has a `sheet` target (the
external rows are untouched); `still_registered` is true because topic mappings still name the
bucket; the repo still holds `.nw/project.yaml`.

**Apply.** `apply_project_remove` plans again against the live state and raises on any blocker,
so a stale plan writes nothing. It then loads the on-disk user `config.yaml` only, writes a
`config.yaml.bak.<timestamp>` backup, removes the two keys, replaces the file atomically (the
same steps as `apply_project_rename`) and updates the in-memory `cfg`. If `outbox_targets[NAME]`
is missing on disk, it raises before writing. Last, it `rmdir`s the outbox directory when the
state is `empty`.

**Output.** The dry run prints the plan, its blockers and warnings, then
`not written — re-run with --yes to apply`, and exits 0 even with blockers. `--json` emits
`{"schema": "nw.projects.remove.v1", ...plan, "written": bool}`. A refused `--yes` prints the
blockers as the error and emits no JSON.

**Docs.** Add one `nw projects remove` line beside the `add` examples in `docs/WORKFLOW.md`,
and name the command where `skills/nw-orient/SKILL.md` says projects are registered with
`nw projects add`.

## Alternatives considered

- **A new gate job status `oom`** — changes the `EXIT` map and every reader of `status`; the
  label is enough to tell an OOM kill from a red test.
- **Two specs** — each change is a few lines of design and they came from one live check.
- **`remove` deletes the outbox directory and repo config** — destroys work that cannot be
  recovered; a throwaway project's leftovers are cheap to delete by hand.
- **`--force` also overrides live work** — a running campaign or gate job would lose its
  project; abandoning or cancelling it first is always possible.

## Acceptance criteria

- [ ] Every row in the `gates` list of a new gate job's JSON has an `infra` key: `"oom"` for an
      OOM-killed gate, `null` otherwise.
- [ ] For a required OOM-killed gate, the printed row reads `<name>: oom` and the header reads
      `failed (oom)`; the exit code is 1.
- [ ] For an optional OOM-killed gate, the row reads `oom (optional)` and the header has no
      `(oom)` suffix.
- [ ] A red gate without `infra`, and a stored record whose rows lack the key, print as before.
- [ ] `nw projects remove NAME` without `--yes` changes no file.
- [ ] With `--yes`, a project made by `nw projects add` is gone from `outbox_targets`,
      `idea_extensions` and `nw projects --json`, a config backup exists, and an empty outbox
      directory is removed.
- [ ] Other projects' entries and other config keys keep their values.
- [ ] An unsafe name, `Meta-Tools`, an unknown name and a mapping-only bucket each exit 1 and
      write nothing.
- [ ] A live campaign or live gate job blocks `--yes`, with and without `--force`.
- [ ] An open idea or a non-empty outbox directory blocks `--yes` without `--force`; with
      `--force` the config keys are removed and the ideas and outbox files are unchanged.
- [ ] A project that topic mappings still name is reported with `still_registered: true` and a
      warning.
- [ ] `--json` emits schema `nw.projects.remove.v1` with the plan fields above and `written`.
- [ ] `docs/WORKFLOW.md` and `skills/nw-orient/SKILL.md` name `nw projects remove`.

## Test plan

- **Automated tests, gate jobs:** extend `tests/test_gate_jobs.py` (already marked). Let the
  fake `run_detached` set `infra` and `required` on its `GateResult`s. Cover: a required `oom`
  gate (JSON `infra`, row mark, header suffix, exit 1); an optional `oom` gate; a red gate with
  no infra (`infra` is `null`, output still says `FAIL`); and `_report` on a record whose rows
  have no `infra` key.
- **Automated tests, remove:** new `tests/test_projects_remove.py` with exactly one
  module-level marker, `pytestmark = pytest.mark.fast`, using temporary config, data and org
  directories. Cover: dry run writes nothing; `add` then `remove --yes` (config keys, backup,
  `projects --json`, empty outbox directory, other entries kept); each name error; live
  campaign and live gate job with and without `--force`; a `lost` gate job and a terminal
  campaign do not block; open idea and non-empty outbox with and without `--force`; a closed
  idea only warns; a mapping bucket with an outbox entry reports `still_registered`; `--json`
  shape; `apply_project_remove` raises on a blocker that appeared after the plan.
- `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** make a temporary git repo with one commit, then:
  1. `uv run nw projects add nw-oom-check --repo <tmp-repo> --yes`
  2. `uv run nw gate run --project nw-oom-check --worktree <tmp-repo> --mem 256M --cmd
     'python3 -c "bytearray(2*10**9)"'` — the output shows `failed (oom)` and a row marked
     `oom`. If it exits 3 (no placeable worker), record that in this spec; the automated tests
     then stand as the proof of the label.
  3. `uv run nw projects remove nw-oom-check`, then again with `--yes` —
     `uv run nw projects --json` no longer lists it.
- **Regression guard:** `python3 tools/affected_tests.py --run uv run pytest -q`, including
  `tests/test_projects_add.py` and `tests/test_outbox_migrate.py`, and
  `python3 tools/spec_lint.py`.

## Rollout / migration

No data migration. Old gate job records have no `infra` key and print as before.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected tests pass; manual steps performed or the skip recorded.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` regenerated (status + date).

## Open questions

None.
