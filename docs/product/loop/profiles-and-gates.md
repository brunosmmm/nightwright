# Profiles and gates

A profile sets the models, effort, budgets, loop limits and slots for a campaign, and the effort ceiling caps every persona run. Gates are the project's own proof commands, run in the campaign worktree in order. Close-tier reuse and the sentinel are on [Close-tier reuse and the sentinel](close-reuse-and-sentinel.md).

## Profiles

Models, effort, budgets, loop limits and slots are workflow profiles.
Builtin profiles `balanced` (default: Sonnet implementer and triager, $10 cap, 3 loops,
2 slots), `frugal` and `thorough` ship as YAML files in the package
(`src/nightwright/agentic/profile_defs/<name>.yaml`).

### Size x tone matrix

When you do not pass `--profile`, `nw queue add` picks the campaign profile from the spec's
approving (or revising) review, which records a **size** (`xs`, `s`, `m`, `l`; `xl` is too big
for one campaign and has no profile: split it) and a **tone** (`cost-effective`, `high-end`,
`critical`). Precedence: `--profile` flag, then the matrix, then `agentic.default_profile`.
The builtin matrix:

| Tone | xs | s | m | l |
|------|----|---|---|---|
| `cost-effective` | `frugal` | `frugal` | `balanced` | `balanced` |
| `high-end` | `balanced` | `balanced` | `balanced` | `thorough` |
| `critical` | `thorough` | `thorough` | `thorough` | `thorough` |

Override cells under `agentic.profile_matrix` in `config.yaml` (deep-merged over the builtin;
an unknown tone, size or profile, or an `xl` cell, is an error):

```yaml
agentic:
  profile_matrix:
    cost-effective: {l: thorough}
```

`nw profiles list|show|check` shows what each profile resolves to and which file set each value.

The lean flags (`agentic.lean`, `nw queue add --lean`) are described in [Lean mode](lean.md).

### Profile files and layers

Four layers define profiles; a higher layer wins, key by key:

1. builtin files (package data);
2. user files, `<config_dir>/profiles/*.yaml`;
3. the `agentic.profiles` deltas in `config.yaml`;
4. project files, `<repo>/.nw/profiles/*.yaml`, read from the project's **main checkout** (a
   campaign cannot change its own profile by editing its branch). `slots` are a property of the
   whole queue, so they ignore the project layer.

The profile name is the file stem (`^[a-z][a-z0-9_-]*$`; a `*.yml` file is an error). A file
is either complete, or a delta: it extends the same name in a lower layer (`extends: <own
name>`, or simply the same stem), or another profile (`extends: balanced`). A `config.yaml`-only
new name merges over `balanced`, as before. Files are re-read on every tick, so an edit applies
without restarting the runner.

```yaml
# <repo>/.nw/profiles/careful.yaml
schema: nw.profile.v1            # required in files
extends: balanced                # optional; a delta over the effective `balanced`
description: "opus implements, one more loop"
loop_max: 4
campaign_cap_usd: 20.0           # number > 0, or null for no cap
personas:
  implementer: {model: opus, effort: high, max_budget_usd: 8.0}
```

Keys: `slots`, `loop_max`, `run_timeout_s` (integers >= 1), `campaign_cap_usd`, `reviewers`, the
`review:` block (below) and `personas.<name>` with `model` (`opus|sonnet|haiku` or a
`claude-*` id; Cursor maps aliases via `cursor_map.yaml`), `effort`
(`low|medium|high|xhigh|max`), `max_budget_usd`, `permission_mode`
(`manual|acceptEdits|auto|bypassPermissions|dontAsk|plan`; `default` is a deprecated alias
of `manual`) and `read_only`. Every source is
validated: an unknown key, persona, model, effort or permission mode, or a wrong type, fails
with `<file>: <key.path>: <problem>`, and only the profile that file defines breaks. A campaign
of that profile parks `open_failed` with that message; `nw queue add` and `nw spec review` fail
with it. The resolved profile lists its `sources`, lowest layer first.

The `config.yaml` block holds the same deltas:

```yaml
agentic:
  default_profile: balanced
  runner: claude                 # or cursor or pi; default stays claude
  lease_ttl_s: 120
  history:
    cache: false                 # true opts campaign history into the <cache_dir>/history cache (SPEC-0536)
  profiles:
    balanced:
      personas:
        implementer: {max_budget_usd: 6.0}
```

### Effort ceiling (`agentic.effort_ceiling`)

Not a lean flag: it applies to every campaign. `agentic.effort_ceiling` defaults to `high`; no
persona run is sent above it. A run requested at `xhigh` or `max` is lowered to the ceiling
(also on Cursor ids such as `grok-4.7-xhigh`, and on the Pi thinking level), and the lowered
run records `effort_clamped_from`. Setting it to `null` turns the ceiling off.

## Gates

Gates are the project's own proof commands from `.nw/project.yaml` — tests, lint, anything
with an exit code. The loop runs them in the campaign worktree, **in order, and a failure does not
stop the rest**, so triage and humans see every failure at once rather than the
first one. Close-tier skips and reuse are on the [close-tier reuse page](close-reuse-and-sentinel.md). Each gate has a `timeout_s`; a timeout kills the gate's whole process group.
A campaign branch may raise a gate's `timeout_s` in its own `.nw/project.yaml` (up to the
nightwright-level `gate_budget_s`), never lower it, and the raise is recorded as a `gate-limits` finding;
nothing else in a gate is read from the branch.
`required: true` gates block the campaign; optional gates are recorded but never block.

A gate may add `paths:`, a list of globs. At the close re-gate the gate runs only
when the branch changes a path that matches one; otherwise it is skipped, counts as satisfied
and a `gate.skipped` event lands in the campaign ledger. A gate without `paths` always runs, and
when the changed paths cannot be computed every gate runs. Globs are anchored at the repo root:
`*` stays within one path segment, `**` crosses `/`, a trailing `/` means a directory, and a
pattern with no `/` matches that name at any depth. When unsure whether a test reads a file,
list it under the full-suite gate.

Neighboring gates with the same `parallel: <group>` run at the same time inside the run's one
worker job, which asks for the sum of their `resources`; each sees its own share as
`NW_GATE_CPUS`. When the job got less than that sum, they take turns. All of them finish even when
one fails. On the coordinator they run one after another like any other gates. A gate with `writes`
cannot be in a group.

A pytest gate whose command runs every test (no `-x` or `--maxfail`) may set `rerun_failing: true`
instead of `retries`: a red run reruns its failing ids once, through `retry_cmd`, and the gate is
green when they pass. The rerun is in `attempts` and the ids in `flaky`. More than 50 failing ids, or a
run that ended for another reason than failing tests, is red at once.

A merge whose close gate ran a cadence job's exact command green, on the merged commit, counts as a
run of that job.

A loop-tier pytest gate (`when: loop`, `results: {format: pytest}`) may set `failed_first: true`
(default off). A round after a red round then starts by running the failing ids of the
previous result *for that gate name* (pytest `--lf` semantics driven by the ledger), through the
gate's `retry_cmd` (else the expanded `cmd` followed by the ids), in the log
`gates/NNN-<name>.ff.log`. The prelude is attempt kind `failed-first` and runs only when the
previous result was red (not interrupted or timed out) with a complete failing-id list; the close
tier never gets one, and `last_gate` after a close run holds close gates, so no prelude follows it.
Its outcome: **still red** (exit code not 4 or 5) ends the round red with that one attempt, no main
run and no retry ladder; **interrupted** by a stop gives an interrupted result; **green, timed out
or not runnable** (pytest exit 4 or 5) falls through to the normal run and ladder, with the prelude
first in `attempts` and its time in `duration_s`. A gate named `<other>.ff` is rejected (it would
share the prelude's log).
Every gate writes one log under the campaign directory, `gates/NNN-<name>.log`, starting
with a header line that names the command and its working directory; the last 60 lines
travel with the result into the ledger (`gate` event) and into `nw campaign show`. Gate
commands see `NW_CAMPAIGN`, `NW_SPEC_ID`, `NW_WORKTREE`, `NW_BASE`, `NW_DATA_DIR` and
`NW_CONFIG_DIR` (loop gates also `NW_GREEN_BASE` after a green round, see
[Close-tier reuse](close-reuse-and-sentinel.md)), and may use `{spec_id}`, `{campaign}`, `{worktree}`, `{base}` placeholders.

A gate can hand nw pictures, for example a render or a screenshot. It finds an empty folder in
`NW_GATE_PICTURES` and writes PNG or JPEG files directly into it (no subfolders or symlinks, 2 MiB a
file, 12 per gate in a run). When the variable is unset (an older worker, or the folder could not be
made), it makes none. What it writes comes back from a worker with the gate's result. A campaign's
loop and close gates have their pictures kept with the campaign (20 MiB per campaign, apart from
agents' pictures), the file name as caption, and shown with its other pictures; `nw attachments list`
returns them. A `nw gate run` job keeps them in its own folder and prints where. A refused file makes
one info note and never changes the gate's result.

`nw queue gates CAMPAIGN` runs the gates on a campaign's worktree right now — for example
on a parked item — and logs a `gate` event. It never changes the campaign's state or its
`last_gate`, so a debug run cannot steer the queue. `--json` emits `nw.campaign.gate.v1`.
