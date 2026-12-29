# Persona runs, backends and declared personas

The roster of every builtin persona is on the [Personas](personas.md) page. This page covers how a persona run is built and routed, which backend runs it, and how a project declares its own personas.

Each judgment step is one fresh headless run: a persona
markdown template (`implementer`, `gate_triager`, `conformance_reviewer`) is filled with the
campaign's context — the spec text as it is on the branch, the worktree path, the last gate
logs, the brief from the previous loop — and ends with a fixed invariant block (work only in
the worktree, do not commit, finish with the JSON verdict). Default is `claude -p` with
`--json-schema`. Opt in to Cursor and the run goes through the local Cursor Python SDK
(`cursor-sdk`, the optional `cursor` extra) with `CURSOR_API_KEY`, inside the same detached
wrapper. Cursor has no schema flag, so the same JSON object is asked for in a prompt footer.
Pi is a third persona runner (`--runner pi`): a Node child around the Pi SDK.
Set `agentic.model_set: gpt` to run personas on the built-in GPT set through Pi:
`openai/gpt-6.1-terra` for writers, `openai/gpt-5.6-sol` for design and security review,
and `openai/gpt-5.6-luna` for tests and triage. A `model_sets/gpt.yaml` in the config
directory replaces that set. Pi and an OpenAI credential have to be on every host that
runs those personas. Conductor and steward keep their own interactive backends, and
their launch does not accept `pi`.
Each run gets a budget and a wall-clock timeout. When the account returns SDK usage cost, the
result carries that dollar amount; otherwise the queue estimates from the cap. Read-only
personas keep the file-inspection tools (read, grep, glob, ls) and do not get Shell or the
edit tools. Cost, usage and session id come back in the result and
go to the ledger. Identical inputs give a byte-identical prompt; `nw campaign prompt
CAMPAIGN PERSONA` prints it without running anything.

For tests and dry runs, `agentic.runner: fake` (or `NW_AGENTIC_RUNNER=fake`) replays a JSON
script of scripted edits and canned verdicts instead of calling `claude`, the Cursor SDK, or Pi.
### Backend (Claude, Cursor, or Pi)

Default is `claude`. Cursor and Pi are opt-in persona runners. Conductor and steward
launch stay `claude` or `cursor`. A queue process may mix backends. Resolution is per
spawn, highest first:

1. `NW_AGENTIC_RUNNER` (`claude` / `cursor` / `pi` / `fake`; `fake` is valid only here)
2. campaign pin `state.runner`
3. `agentic.project_runners[project]`
4. `.nw/project.yaml` `agents.runner`
5. host `agentic.runner` in user `config.yaml`
6. `claude`

An in-flight persona finishes on the backend it started; the next spawn uses the new
resolution. Nothing is SIGTERM'd. A cursor persona spawn runs the local SDK child.
Conductor and steward `--runner cursor` still start the `cursor-agent` CLI.

```bash
nw queue add SPEC-NNNN --runner cursor --yes     # pin this campaign (claude|cursor|pi)
nw queue backend CAMPAIGN cursor --yes           # pin or clear (`default`); pi is accepted too
nw queue backend --host cursor --yes             # write user agentic.runner (loop reloads)
nw queue backend --all cursor --yes              # pin every non-terminal campaign
nw queue backend --host --all cursor --yes       # full in-flight switch
```

`--host` and `--all` take the backend as the only argument (`nw queue backend --host cursor`).
`conductor-launch --runner cursor` also writes the host default; `steward-launch --runner`
does not.

Profile `model: opus|sonnet|haiku` is unchanged. On a Cursor spawn those aliases map through
YAML (`src/nightwright/agentic/cursor_map.yaml`, overlay
`<config_dir>/cursor_map.yaml`, `agentic.cursor` in config, `<project>/.nw/cursor_map.yaml`).
A persona may set `cursor_model:` in a user/project profile to pin a Cursor id.
### Declared personas

A project can declare its own personas in its repo (a crypto repo a security reviewer, a UI repo
an accessibility reviewer) without patching nightwright: one `nw.persona.v1` YAML file per
persona in `<main checkout>/.nw/personas/` (or, for every project, in the user config dir's
`personas/`), with its markdown template next to it.

```yaml
# <project main checkout>/.nw/personas/security_reviewer.yaml
schema: nw.persona.v1
name: security_reviewer
role: reviewer
template: security_reviewer.md
description: "crypto misuse, secrets, injection"
category: [key_handling, timing, randomness]
model: opus                 # opus|sonnet|haiku or a claude-* model id
effort: high                # low|medium|high|xhigh|max
max_budget_usd: 2.0         # a finite number > 0
required: true              # reviewer only; default true (blocking vs advisory)
when:                       # reviewer only; omitted or {} means always
  paths: ["src/crypto/**", "**/*.rs"]
  labels: [security, crypto]
```

The role, not the file, fixes the output schema and the permissions:

| role | output schema | read-only | template placeholders |
|---|---|---|---|
| `implementer` | the implementer verdict | no (the project's `agents.permission_mode` / allowlist) | the implementer's |
| `reviewer` | the shared findings schema, `category` = the file's `category` list plus `other` | yes (`dontAsk`) | the reviewers' (diff, test files, changed files,...) |
| `triager` | the gate triager verdict | yes (`dontAsk`) | the gate triager's |

Keys beyond the registry's common ones (`schema`, `name`, `role`, `template`, `description`,
`category`):

- `model`, `effort`, `max_budget_usd`: the persona's own run defaults. A run request layers
  nightwright defaults (`sonnet`, `medium`, $1.00) < the profile's entry for the role's builtin
  (`conformance_reviewer`, `implementer`, `gate_triager`) < these keys < an explicit profile
  `personas.<name>` entry. A read-only role is always `read_only: true` / `dontAsk`.
- `required` (bool) and `when` (`paths` and/or `labels`, each a non-empty list of non-empty
  strings; both given means both must match): reviewer-role routing metadata for the review set.
- `read_only`, `permission_mode`, `output_schema` and `invariant` are refused; so are a builtin's
  name and the new keys in a builtin definition. A reviewer's prompt gets a generated `## Output`
  section (verdict, score, findings with its category list, fix brief), so the template carries
  only the review lens.

`nw personas list [--project P] [--json]` lists every definition (builtin, user, project) with
its origin; `nw personas show NAME` adds the run settings, `required`, `when` and the template's
sha256; `nw personas validate [--project P]` reports every problem of every declared file in one
run and exits 1 on any. Definitions are read only from the project's main checkout, never from a
campaign worktree.

**A profile may list a declared reviewer, and the queue runs the listed reviewers.** A profile in
the project's `.nw/profiles/` may name that project's declared reviewers in `reviewers:`, next to
or in place of the builtin ones, and may override their run settings under `personas.<name>`.
Names are checked against the main checkout's `.nw/personas/` when the profile is resolved, so a
listed declaration that is broken or removed parks the campaign `config_invalid` until it
resolves again. Builtin, user and `config.yaml` profiles cannot name them, nor can a profile list
a reviewer declared in the user config dir. The queue picks the review set once per loop. A
reviewer with `when` runs only if a changed file matches `when.paths` and a spec tag is in
`when.labels` (each only when given). `required: false` makes a reviewer advisory: it runs and its
findings are listed, but they cause no fix loop (a security `major` or `must_fix` still does), and
it is left out instead of parking when it returns no usable verdict. A set without a required
reviewer also runs `conformance_reviewer`.
