# nightwright workflow — idea → shipped work

One-page cheatsheet for **humans**. Agent playbooks live in `skills/` (`nw-orient`,
`nw-new-work`, …); this page is what you keep in muscle memory.

## The pipeline

```
capture → explore (durable) → decide → author → generate → build → verify → (export if outbound)

nw idea "…"          park a thought (seconds)
/nw-seed             Cursor: distill conversation → idea (+ optional Summary/Log)
nw idea log …        append a Log note (date+time); was `nw idea explore`
nw idea summary …    set durable Summary (gate for promote)
                     bodies are org: quote code/paths/identifiers as ~x~ or =x= (left
                     untouched); multi-line code as #+begin_src (SPEC-0164)
nw idea show …       read headline + Summary / questions / Log
                     (TTY: Rich+Pygments org highlight; --plain / --json stay plain;
                     theme via config idea_show_theme, default nord)
nw ideas / nw next   triage; next says log/summary before promote
nw ideas --query …   related-idea search over open+closed (SPEC-0086)
nw ideas --json      agents: structured list (also: nw next --json, nw idea show ID --json)
/nw-related          Cursor: search before capture/promote
/nw-explore          Cursor: enrich idea, never promote
/nw-new-work         Cursor: explored idea → accepted spec (post-explore)
/nw-generate         Cursor: accepted spec → org tasks
nw spec review SPEC  agentic (SPEC-0188): reviewer persona; `queue add` needs an approving review
nw queue add SPEC    agentic loop (SPEC-0169/0176): queue an accepted spec; `--yes` writes
nw queue run / list  the loop (one process, lease) / what is in flight; PARKED = your turn
nw queue watch       live dashboard: runner, active campaigns, backlog, delivered
nw campaign log ID   every transition, run, gate, finding and dollar of one campaign
nw mailbox send|follow|list|thread   conductor <-> steward <-> human messages (SPEC-0183)
nw escalations list|show|answer|withdraw   questions the conductor escalated to you (SPEC-0232)
nw profiles list|show|check   workflow profiles and which file set each value (SPEC-0238)
nw personas list|show        persona registry across builtin/user/project layers (SPEC-0370)
nw queue conductor-launch [--runner cursor] / steward-launch PROJECT
                     start the conductor / a steward (Claude default; Cursor opt-in)
nw queue backend --host|--all cursor --yes   in-flight switch (next spawn; no SIGTERM)
implement            you or the agent
/nw-verify           Cursor: post-hoc DoD audit (global) — internal: `nw spec verify`;
                     outbound portable: audit the file in the target repo (`nw spec verify`
                     also accepts outbound ids)
/nw-rework           redesign (supersede) or extend incomplete epic
/nw-export           only if outbound → another repo
```

In a Cursor/Claude session you can say the stage instead of remembering flags:
“new work on IDEA-003”, “generate SPEC-0023”, “export ACME-0001”.

**Superpowers coexistence (SPEC-0138):** if Cursor injects Superpowers skills, they are
tactics only. Governing design stays in nightwright (`docs/specs/` / outbox portables). Agents:
`/nw-orient` — do not write governing docs under `docs/superpowers/`; “keep working” →
`nw hub` / `nw next`; claim done via `/nw-verify`.

## Idea states → what you do

| State | Meaning | Your move |
|-------|---------|-----------|
| `IDEA` | parked, not yet incubating | capture; optionally start explore |
| `INCUBATE` | exploring (durable notes on the idea) | `/nw-explore` / `nw idea log` — **not** promote yet ([SPEC-0024](./specs/0024-formal-explore-stage-wt-explore-skill.md), [SPEC-0031](./specs/0031-rename-idea-explore-to-log-datetime-log-stamps.md)) |
| `SPECCED` | a draft/accepted spec exists (`:SPEC:` set) | finish authoring → `accepted`, then generate (internal) or export (outbound); if design wrong or epic incomplete → `/nw-rework` |
| `PROMOTED` | internal: org tasks exist (`nw spec generate`) | build; track time against tasks; incomplete epic → `/nw-rework` (extend), not bare `nw tasks` |
| `EXPORTED` | outbound: handed off via `nw spec export` | build in the **target repo** on the portable spec (update `status` + AC); `nw spec pull-status` / `sweep` when portable is `done` → **SHIPPED** |
| `SHIPPED` | finished (post-export or outbound reconcile) | ignore (`nw ideas` hides these by default); force via `nw idea state … SHIPPED` or desk `m` → state |
| `DROPPED` | dead | ignore (`nw ideas` hides these by default) |
| `RESEARCHED` | explored, no implementation | ignore |

```bash
nw ideas                 # open only
nw ideas --all           # include PROMOTED/EXPORTED/SHIPPED/DROPPED/… and generated ideas
nw ideas --checks --failed-checks --leftovers   # also the ideas nw filed (SPEC-0864)
nw idea state IDEA-00N SHIPPED   # force lifecycle keyword (SPEC-0135)
nw state IDEA-00N DROPPED        # generic org state (any task)
COLUMNS=200 nw ideas | less -S    # piping: Rich falls back to 80 cols without COLUMNS
```

## Internal vs outbound

| Association | Where the spec lands | After `accepted` |
|-------------|----------------------|------------------|
| Meta-Tools / this repo (`:PROJECT:`, `--internal` or `default_project`) | `docs/specs/SPEC-NNNN` | `nw spec generate` → **PROMOTED** → implement here |
| `:PROJECT:` with `outbox_targets` entry | `<data_dir>/outbox/<project>/…` | `nw spec export` → **EXPORTED** → review, commit and push, then `nw queue add <SPEC>` (implemented in target, portable working copy); `pull-status`/`sweep` when portable `done` → **SHIPPED** |

An idea with no `:PROJECT:` and no work yet has no project (SPEC-0849). Promoting, reserving or
queueing it needs one: named in the command, or the `default_project` config key; otherwise the
command refuses and says to run `nw idea project IDEA-N --set NAME`.

`outbox_targets[project].repo_path` is also the **explore research root** for that project
(`nw idea show` → `research`; SPEC-0042). Meta-Tools is internal — explore uses this nightwright repo.
Projects with a `:PROJECT:` but no usable `repo_path` get `research.root: null` / `outbound:
false` until you register them (or explore from conversation only).

```bash
nw idea "…" --project Meta-Tools          # internal tooling
nw idea "…" --project Example               # outbound if Example has a repo_path
nw projects --json                        # agent map: name → research/outbound (SPEC-0095)
# register a missing project (SPEC-0137) — dry-run first, then --yes
nw projects add Example --repo ~/work/example-repo           # prints plan; does not write
nw projects add Example --repo ~/work/example-repo --yes     # commits to ~/.config/nightwright/config.yaml
nw projects add StubName --yes                      # association stub (outbound: false)
nw spec new --from-idea IDEA-00N          # routing follows the idea's :PROJECT:
nw spec new --from-idea IDEA-00N --internal   # force docs/specs/ even with a project
```

**Multi-project chats (SPEC-0095):** if the conversation names ≥2 tracked projects or paths,
preview a project map (`nw projects --json`), fan out as an epic + per-project children, and
do not write Summary until that map is confirmed. Unknown paths → `nw projects add …` (confirm
plan, then `--yes`). Soft-warn if continuing a single-root explore anyway.

## Commands you actually need

```bash
# Capture — ideas are seeds; actionable work is `nw add` (SPEC-0091)
nw idea "short thought" --project Meta-Tools --tag ergonomics
nw add "fix the flaky CI gate" --project Meta-Tools     # actionable → task
nw idea "systemic gate design" --kind bug --force-idea --project Meta-Tools
# `--kind bug` without --force-idea soft-warns and suggests `nw add` (still writes idea)
nw ideas --kind bug                                       # filter; kinds ≠ TODO states

# Triage
nw ideas
nw agenda                    # dated tasks for today

# Spec (CLI; or use /nw-new-work in Cursor)
nw spec new --from-idea IDEA-00N
# …author Decision/Design/AC/Test plan…
# set status: accepted in the spec frontmatter
python3 tools/spec_lint.py --write-ledger

# Tasks + build (internal)
nw spec generate SPEC-NNNN
nw tasks
# implement; mark tasks done with `nw done …`

# Outbound only (do NOT generate on PROJ-NNNN)
# Default scheme is nw-native: portable + contract; AC + Test plan; verify before done
# (docs/product/concepts/portable-default.md). Override with --scheme / outbox target.
nw spec export PROJ-NNNN          # → idea EXPORTED; portable file in target repo
# foreign agent updates portable status / AC in the target; close with /nw-verify
nw spec pull-status PROJ-NNNN     # required when portable is done → idea SHIPPED
nw spec schemes                   # nw-native (default), plain-md
# Optional id pin when a scheme allocates X.Y.Z ids:
# neighbors (e.g. 1.3.2 after 1.3.1) without juggling task_base —
#   frontmatter: task_id: "1.3.2"
#   or: nw spec export PROJ-NNNN --scheme nw-native --task-id 1.3.2 --to …
```

Exact flags: `nw <cmd> --help`. Bare `nw idea TEXT` captures; `nw idea show|log|…`
enrich/read; listing is `nw ideas`.

### Seeing the queue (SPEC-0356)

```bash
nw queue list          # Active / Needs you / Waiting / Backlog: title, pri, park reason, waiting-on
nw campaign list       # every open campaign, same columns (--all for terminal ones)
nw queue backlog       # admission order with what each item waits on
nw queue graph         # dependency tree: dependents under their dependencies, stubs for
                       # dependencies with no campaign, cycles listed apart (--project, --all)
nw queue unqueued      # specs/ideas with no campaign and why; `ready` rows (forgotten) first
nw queue roadmap       # every unfinished spec and live campaign by what can start and what
                       # blocks it, waiting rows under their blocker (--json)
nw campaign show ID    # includes a `remote gate #N on worker W  job J  running 3m12s` line
```

The list tables fit the terminal width (`COLUMNS`): the campaign id and the state are never
cut, the title flexes (min 12 cells), and other columns drop in this order as the width
shrinks: updated/age first, then size/tone/profile, loops, project, cost, pri; park reason and
blocked-by go last and fold into the title cell (`[budget_cap] …`, `⧗ SPEC-0337 …`) instead of
vanishing. Every view has a `--json` twin (`nw.queue.v1`, `nw.campaigns.v1`,
`nw.queue.backlog.v1`, `nw.queue.graph.v1`, `nw.queue.unqueued.v1`) carrying `title,
priority, depends_on, blocked_by, waiting_on, park_reason, cost_usd, cap_usd`.

`nw queue roadmap [--json]` (SPEC-0632, `nw.dashboard.roadmap.v1`) is the spec-first list: one row
per unfinished internal spec, epics included, plus every live campaign without one, in the
sections Running, Parked, Queued, Can start, Started but nobody working on it, Stopped earlier,
Needs acceptance, Blocked, Projects to close and Open projects. A waiting row sits under the
dependency that frees the most (`Frees N`); its other blockers are `also needs`. Each row starts
with its project and both numbers, `Meta-Tools IDEA-1630 / SPEC-0655` (SPEC-0676). Read-only.
The JSON document also carries `projects`, `map` and `ideas` (SPEC-0681): every project's
unfinished items with their unmet waits (`needs`, `remote_waits`, `other_waits`, and `holds`, how
many items wait on each) and epics, the open ideas with no spec that are not items, and each
project's color slot (0 to 7). Building them writes one file when a project is first seen,
`<data_dir>/project-colors.json`; a stored slot never changes unless you edit that file.
The dashboard's `#/roadmap` view (SPEC-0638, `GET /api/roadmap`) shows the same rows as project
lanes: one lane per open epic with a progress bar, its open specs as blocks in dependency columns
with lines between direct dependencies, then `Not in a project` and `Ready to close`. A block says
its state in words and `Holds up N`; green means nothing is in its way, a dashed border that
nothing has started. Selecting a block lights everything it needs and holds up, and opens a panel
with the full title, what it waits for and the link to its campaign's drilldown. At 760 px or less
lanes stack and start folded, and blocks say what they wait for instead of drawing lines. A refresh
keeps the selection, focus, open lanes and the reading position. An optional `short_title` (1 to 40
characters) in a spec's front matter names its block; it is not part of the spec-review hash.

The panel can also act (SPEC-0637), with a preview and a confirm step each time:

- **Add to queue**, on an accepted spec that `nw queue add SPEC-NNNN` would admit now and that
  needs nothing: it queues it with that command's defaults and mails the conductor that it did.
- **Ask the conductor to check and close**, on a ticked spec that is not closed and on an epic
  whose parts are all finished: it only mails the conductor a `request`. The conductor has
  `/nw-verify` run in a worktree, sets `done` and merges only if the audit passes, and answers the
  request. The panel shows `Close requested` until then, and the answer afterwards.

`nw campaign flow --aggregate [--project P] [--since D] [--until D] [--json]` and the
dashboard's `#/flow` page (SPEC-0614, `GET /api/flow/aggregate`) sum the flow over many
campaigns: transition counts, node time and cost, and loops, with the sample size.

## Interactive desk (`nw tui`)

`nw tui` is a human-only ideas desk (SPEC-0098/0099). Textual is a core dependency since
SPEC-0368 (the `tui` extra is an empty alias); agents keep the classic commands and
`--json`.

```bash
uv sync                      # from a checkout (Textual is a core dependency, SPEC-0368)
uv tool install --editable .   # from the nightwright checkout (NOT PyPI `nw` — that is a different tool)
# editable: skills/specs/Meta-Tools resolve from the checkout; non-editable needs nw_checkout: in config
nw tui
nw tui --tab queue           # tabs: ideas, hub, queue, events, mailbox (keys 1..5 switch)
nw tui --campaign ID         # one campaign's timeline, runs, gates and reviews
```

Tabs: **ideas** (SPEC-0495 board: a project rail with `open·in-flight` counts; `All` shows a
per-project scoreboard over a recent-activity feed; a project shows OPEN / IN FLIGHT / BUILT
buckets with each idea's spec and its real status, BUILT folded, `d` reveals DROPPED, `/`
searches every project and Enter jumps to the hit), **hub** (the triage union), **queue** (live
campaigns), **events** (queue event stream and watchdog conditions) and **mailbox** (inboxes,
threads, reply as the human).

## Agent skills (installed once)

```bash
nw skills install            # symlink into ~/.claude/skills
nw skills list
# Optional: Cursor / other hosts — same skills, different dest
# nw skills install --dest ~/.cursor/skills
```

| Skill | When |
|-------|------|
| `nw-orient` | Cold session; read once instead of `src/nightwright/` |
| `nw-capture` | Park a one-liner without breaking flow |
| `nw-seed` | Distill conversation → idea (+ optional Summary/Log) |
| `nw-related` | Search open+closed ideas before capture/promote |
| `nw-explore` | Enrich an idea durably (Summary/Log) — **never** promote |
| `nw-new-work` | Explored idea → lint-clean **accepted** spec (post-explore) |
| `nw-generate` | Accepted **internal** SPEC-NNNN → org tasks |
| `nw-rework` | Linked spec wrong → supersede; incomplete epic → scaffold children |
| `nw-export` | Outbound spec → target repo |
| `nw-implement-spec` | In the **target** repo: implement an exported portable spec (AC + Test plan + `status`) |
| `nw-verify` | Post-hoc Definition-of-Done audit (internal `nw spec verify`, or an outbound portable in place; `nw spec verify` also accepts outbound ids) |
| `nw-conduct` | Become the conductor: watch the queue's event stream and resolve parks and failures |
| `nw-steward` | Become a project's steward: answer the conductor's questions over the mailbox |
| `nw-sheet-sync` | Sync ideas against a project's external triage sheet |

**Triage:** `nw hub --json` unions open ideas + active internal specs + outbound outbox
(`nw.hub.v1`). No MCP server — use skills + CLI `--json` / hub (SPEC-0053).

After `nw spec export`, tell the foreign agent `/nw-implement-spec` (requires `nw skills
install` on that machine) instead of a bare “implement”. Record post-ship fit with
`nw spec fit-log <OUTBOUND-ID> --note "…"`. Outbound AC should include an outcome (“I can …”)
or `outcome:` (SPEC-0048).


## Day-to-day ritual

1. **Thought while coding** → `nw idea "…"` (don’t open org by hand). After a design chat →
   `/nw-seed`.
2. **Morning** → `nw ideas` + `nw agenda`. Promote one ripe idea or leave it.
3. **Transitions** → let `/nw-new-work` / `/nw-generate` drive the CLI; you pick *which* idea.

Optional fish abbreviations:

```fish
abbr wi 'nw idea'
abbr wis 'nw ideas'
abbr wn 'nw next'
abbr wtoday 'nw ideas; and nw agenda; and nw next'
```

## Tree guards in the test gates (SPEC-0421)

The loop and close pytest gates run only the tests a branch affects (`tools/affected_tests.py`).
A test that scans the tests or src tree (SPEC-0269 waits, SPEC-0409 textual skips, SPEC-0185 raw
prints) imports nothing it checks, so a branch that breaks it would not select it. Such a module
is a **tree guard**: it sets `pytestmark = pytest.mark.tree_guard` at module level (a list holding
it also works), and both gates pass `--guards`, which adds every marked module to every non-full
selection, read from the tree being tested. A changed or added file under `tests/` or
`src/nightwright/` also selects the tests that scan that tree. To register a new guard, add the
marker in the same commit as the test; `tests/test_guard_registry.py` fails for a tree-scanning
module that is neither marked nor listed in its `GUARD_EXEMPT` (with a reason).

## CLI next-step hints

```bash
nw next                 # open ideas + recommended command per row
nw next --all           # also PROMOTED / EXPORTED (build reminders) and generated ideas
nw ideas --json         # the hint per row, for agents (no `next` column on the table)
```

`nw next` is the home of the hint. `nw ideas` dropped its `next` column (SPEC-0075) so the
headline gets that width back; the hint is still in `nw ideas --json`.

`nw ideas` and `nw next` show the ideas a person filed. Post-merge check ideas, failed-check bugs
and review leftovers (`:ORIGIN:`) are left out and counted in the last line; ask for a class with
`--checks`, `--failed-checks` or `--leftovers`. `--query` searches every class.

Hints follow the state table above (`nw spec new …`, `author … → accepted`,
`nw spec generate …` for internal, `nw spec export …` / `implement in …` /
`nw spec pull-status …` for outbound, `/nw-rework …` for incomplete epics,
`nw tasks` for PROMOTED). Copy/paste the `next` cell.

## Shell completion (when extending the CLI)

Fish/bash/zsh scripts are **live** (SPEC-0022) — new subcommands show up without rewriting
completion files. New closed-set options/arguments still need `shell_complete=…` in
`cli.py` (e.g. idea `selector` → `complete_idea_id`). See README “Shell completion” and
`REQUIRED_SHELL_COMPLETE_NAMES` in `src/nightwright/completion.py` (enforced by pytest, SPEC-0039).
The guard is default-deny (SPEC-0582): every string-valued, non-flag param needs a completer,
a name in `FREE_TEXT_NAMES` (genuine free text), or an `UNCOMPLETED_EXEMPT` entry with a reason.
`UNCOMPLETED_EXEMPT` is a ratchet: remove entries as you wire completers (`stale_exemptions()`
fails on leftovers); never add one to hide a new dynamic param.

## Remote gate worker

A second machine can run gates for the queue over SSH (SPEC-0310). The worker side is
`nw worker` (SPEC-0336): `submit` reads one job (a `nw.job.v1` header line and a git bundle)
on stdin and starts it; the job runs the gate commands it was sent in a throwaway clone, and
`attach` streams its `nw.job.frame.v1` frames back. `info`, `have` and `gc` answer the
coordinator and keep the worker's object cache bounded. `nw worker gate-job`, which runs one
job in the calling process, is a local command for the `local` executor only; SSH refuses it.

**Threat model.** A gate is a command, so the worker's SSH key is equivalent to **shell access
as the worker user**. The forced command limits the SSH surface to `nw worker` subcommands; it
does not limit what a gate can do.

Setup on the worker (all of it is mandatory):

1. **A dedicated, unprivileged user** (e.g. `nw`) with no sudo, no group memberships that
   grant access to other users' data, and nothing in its home but nightwright and the job
   store. Never use your own account.
2. As that user: `uv tool install <path or git URL of nightwright>` (puts `nw` at
   `~/.local/bin/nw`), then check `nw worker info --json`.
3. In that user's `~/.ssh/authorized_keys`, one line per coordinator key, with the
   **absolute** path to `nw`:

   ```
   command="/home/nw/.local/bin/nw worker ssh-command",restrict ssh-ed25519 AAAA... coordinator
   ```

   `restrict` disables port, agent and X11 forwarding and the pty. `nw worker ssh-command`
   reads `SSH_ORIGINAL_COMMAND` and execs only `nw worker info [--json]`,
   `have --repo <key> <sha>...`, `gc [--keep-days <n>]` and the async job
   commands (SPEC-0340) `submit`, `attach <job> [--from <n>]`,
   `poll <job> [--from <n>] [--renew]`, `cancel <job>` and `jobs [--json]`; SPEC-0538's
   `config-set get`, `config-set get executor`, `config-set set executor local` and
   `config-set set executor slurm`; anything else exits 2
   with `refused: <reason>` and runs nothing.

**Async jobs (SPEC-0340).** `nw worker submit` takes the header and bundle, starts a detached job process and returns at once; the job survives the SSH
connection. `attach <job> --from <n>` replays and follows its numbered frames (exit 0 after
`done`, 3 after `error`, 4 when the job is `lost`) and renews the job lease while connected;
a job nobody renews for `agentic.workers.job_lease_s` (default 900 s) cancels itself. A job
process that stops heartbeating (`job_heartbeat_s`, default 10 s) for `job_lost_after_s`
(default 60 s), or dies, is `lost`; `cancel` and `gc` kill what is left of it.

**Executor (SPEC-0503).** How the worker host starts, cancels and admits a job is its
executor, chosen by the host's own `agentic.workers.executor` (default `local`: the detached
job process and gate slots above). An unknown name refuses `submit` and `gate-job` with an
`error` frame, `stage: "executor"`, and claims nothing (the `slurm` executor refuses
`gate-job` the same way); `nw worker info --json` reports
`executor` and the feature `executor:<name>`. The job body is also `nw worker run-job JOBDIR`
(started on the host by an executor, not over SSH); a rerun of the same dir is a new attempt
(`NW_JOB_ATTEMPT`) that starts from fresh scratch and writes an `attempt` frame first.

**Host config from the coordinator (SPEC-0538, SPEC-0578).** `nw workers config NAME get [KEY]`
and `set KEY VALUE` read and write the host's `agentic.workers.executor` over SSH. KEY may be
the short name `executor` or the full path `agentic.workers.executor`; both behave identically,
and `--help` lists the allowed keys. The worker-side `config-set` grammar stays short-key only.

Register a worker on the coordinator with the registry commands (SPEC-0337; not to be
confused with `nw worker`, which runs on the worker host): `nw workers add NAME --ssh me@box
[--slots N] [--nw PATH] [--no-check]` registers it (it runs `check` first unless `--no-check`),
and `nw workers check [NAME] [--json]` probes over SSH with `nw worker info --json` (exit 1 if
any probe fails; a version mismatch or a `worker stale` build id only warns). `nw workers
config NAME set executor slurm` records the desired executor on the worker and writes
`agentic.workers.executor` on the host. `nw workers list|on|off|rm` manage the rest.

**Bootstrap (SPEC-0354).** `nw workers bootstrap NAME --ssh nw@box [--slots N] [--install-key]
[--admin me@box] [--reinstall] [--dry-run]` does steps 2 and 3 and the registration, skipping what is already
done, and prints a status table (`done`, `skipped (already ...)`, `would run`, `failed`,
`not requested`, `not run`; exit 1 if a step failed):

- **admin** (only with `--admin`): probes `sudo -n true` on the admin account, then creates the
  worker user with `sudo -n useradd -m` when `id -u` says it is missing. With `--admin`, every
  worker-side command below runs through the admin account as `sudo -n -i -u USER`.
- **install**: needs `uv` for the worker user; `uv tool dir --bin` gives `<bin>`. When
  `<bin>/nw worker info --json` reports another **build id** than this checkout (SPEC-0367;
  an older worker reports none), or fails, a wheel built here with `uv build --wheel` is
  copied over and installed with `uv tool install --force` (with `--admin`, through a
  `mktemp -d` dir under `/tmp`). The build id (`b1:<sha256>`) hashes every shipped file, so
  it changes with any code change, with no version bump, and exists on wheel installs.
  `--reinstall` installs regardless. The status detail says why (`no build id (older
  worker)`, `build <old> -> <new>`, `--reinstall`).
- **verify**: `<bin>/nw worker info --json` must report this checkout's version and the build
  id of the wheel just installed (the working tree's, unless it is dirty: a note says so).
- **key**: the line `command="<bin>/nw worker ssh-command",restrict <worker public key>`.
  Without `--install-key` it is printed. With it, it is appended once to the worker's
  `~/.ssh/authorized_keys` (700/600). A root account (by name or uid 0) is refused, and so is
  a worker key already authorized by any other line. (A `root@...` `--ssh` is refused even
  without `--install-key`.)
- **register**: `nw workers add NAME --ssh DEST --nw <bin>/nw --identity <private key>`, with
  its check when `--install-key` (the check then goes through the forced command), else
  `--no-check`. A NAME already registered with other settings fails; `nw workers rm` it first.
  Already registered with the same settings, the step is skipped, but with `--install-key`
  its check still runs (the worker may have been added with `--no-check` before).

The worker key is **dedicated**: `agentic.workers.key` (in `config.yaml`, default
`~/.ssh/nw_worker_ed25519.pub`) names its public key, and the private key is the same path
without `.pub`. Both must exist (`ssh-keygen -t ed25519 -N '' -f ~/.ssh/nw_worker_ed25519`;
bootstrap never creates it). Never reuse your login key: sshd uses the first matching
`authorized_keys` line, so a forced line for a key that is already authorized has no effect.
The record's `identity` (`nw workers add --identity PATH`, an absolute path) makes every
coordinator connection to that worker add `-i <identity> -o IdentitiesOnly=yes`, and tags its
ControlMaster socket with a hash of the key (`%C-<tag>`), so it never rides a master opened
with another key for the same `user@host`. `IdentitiesOnly` still lets ssh fall back to
`IdentityFile` entries for that host in your ssh_config, so `nw workers check` on an
`identity` record also sends a command the forced command must refuse, and fails when it is
not refused. When that command runs (the key is not bound to the forced command), the check
closes the record's ControlMaster (`ssh -O exit`), so no later connection rides a session some
other key opened. A check that fails for any other reason (a timeout, an ssh error, missing
git) leaves the master alone, because running gate jobs share it. Bootstrap's own ssh/scp
sessions use `-o ControlPath=none`, so they never share the coordinator's ControlMaster
sockets.

The job store lives under `<data_dir>/agentic/worker/` (`repos/` object caches, `jobs/`).
Each job runs `gc` (default `--keep-days 2`) when it ends; `nw worker gc --keep-days 0`
empties everything no live job uses.

**Dispatch (SPEC-0338).** With a worker registered (`nw workers add`, SPEC-0337), every gate
run (the loop's GATING run, the close re-gate, `nw queue gates`) takes a slot from the
workers' pools. SPEC-0374: while any worker is placeable (enabled, not draining, out of
cooldown) a gate waits for a worker slot and never takes a local one; the wait re-reads the
registry, so a worker going into cooldown, off or draining sends its waiters to the local
pool. A remote run bundles the commit under test (a
`git stash create` commit when tracked files are modified, else HEAD) and the base against
what the worker already has (`nw worker have`), runs `nw worker submit` and `attach` over
SSH, and writes the returned `gates/<seq>-<name>.{log,json}` files where a local run writes them; the
`gate` event gains `worker: <name>`. A transport failure (SSH, protocol, an `error` frame,
a drop, a timeout) appends `worker_failed`, puts the worker in a 600 s cooldown, and re-runs
the same gates locally under the same seq. A gate that fails on the worker is a result and
is not re-run. A run stays local, with one `finding` per campaign saying why, when the
worktree has untracked non-ignored files (the bundle carries commits only), the project sets
`remote_gates: false` in `.nw/project.yaml`, or a gate sets `remote: false` (for gates that
read ignored files such as `.env`). A gate's writes to the tree (`spec_lint.py
--write-ledger`, a formatter, a code generator) stay in the worker's throwaway checkout: the
worker's `done` frame lists the files the gates changed there, and a run that changed any is
re-run locally under the same seq (`worker_failed` with `stage: "tree"`, no cooldown), so the
worktree the runner commits is always the one a local run leaves. A gate that writes the tree
on every run therefore never gains from a worker; give it `remote: false` to skip the wasted
remote run. A job
waiting for the worker's own slot is bounded by its deadline (below). The upload of the
header and bundle in `submit` has its own bound (`agentic.workers.slot_wait_s`, default 300,
plus one second per 256 KiB of bundle); past it the run falls back with `stage: "upload"` and
a cooldown, since a link too slow for the bundle fails the same way on the next run.
`nw queue gates <campaign> --worker <name>` forces one worker (its cooldown ignored);
`--local` never uses one. `nw workers off <name>` returns gates to local at any time.

**Merge gates (SPEC-0660).** With a worker registered, a close that merges locally runs its
final gates on a worker, bound to the commit that merges; the rebase, merge and push stay on
the coordinator. The gates run on the coordinator when a bound job cannot be placed or its
result does not match, with the reason in the `gate` event's `placement.reason`.
`agentic.workers.close_on_worker: false` keeps merge gates on the coordinator (default on).
The `merged` event's `gate_worker` names the box (empty means the coordinator); its
`gate_head` is the commit the close gate run ran on (SPEC-0670).

**Re-attach and adoption (SPEC-0341).** A remote job is `nw worker submit` followed by
`attach --from <n>`. A worker whose cached `info` (written by `nw workers check` / `add`)
lacks the `async` feature is sent nothing (`check` warns about it): a campaign gate runs
locally and records why, and a standalone job ends as a transport failure that names
`nw workers check`; neither sets a cooldown. Each job has a record at
`<data_dir>/agentic/remote-jobs/<job_id>.json` (`nw.remote_job.v1`: worker, attempt, gate seq,
the last applied frame `cursor`, `state`, `deadline_at`, `last_seen_at`). A dropped
connection backs off (2, 4, 8 … 60 s), runs `poll --renew` and re-attaches after its cursor;
the step gives up, appending `worker_job_lost {worker, job_id, attempt, reason}` and running
the gates locally, when the worker reports the job `lost`, stays unreachable longer than
`agentic.workers.worker_ttl_s` (default 300), or the record's `deadline_at` passes. The local
run is the job's next attempt: it appends `worker_job_retried {job_id, from_worker,
to_worker: null, attempt}`. Losses are counted per worker in
`<data_dir>/agentic/worker-losses.json`: three within a sliding hour raise one campaign-less
escalation (`kind: worker_lost`, options `off` / `keep`, nothing parked), and the queue tick
carries out the answer (`off` disables the worker as `nw workers off` does). A runner
exit (stop, code change, crash) leaves the job running on the worker: the next runner's gate
step finds the campaign's live record before it picks a seq, attaches from frame 0 and
finishes it under the same seq (rebuilding every result, rewriting no file already applied;
the `gate` event's `event_uid` keeps it from being written twice). A park or
`nw queue abandon` cancels the campaign's remote jobs.

**Drain (SPEC-0343).** `nw workers drain <name>` takes a worker out of service without losing
its jobs: no new gate is placed on it (a gate already waiting passes it over, and one that
took its slot in the race runs locally), while jobs already on it, adopted ones included,
finish there. `nw workers list` shows `draining (k jobs)`, `k` its non-final job records. Each
queue tick disables a draining worker once no live record names it and no slot of its pool is
held, emitting the queue event `worker_drained {worker}`; with no runner ticking it stays
draining. `on` cancels a drain, `off` disables at once (a gate that then lands on its slot runs
locally).

## Remote dashboard

`nw serve --dashboard` serves the phone page: live queue view (SSE with a 15 s polling
fallback, SPEC-0402), the decisions inbox where you answer escalations (choose, text or
override, then confirm; the same write as `nw escalations answer --yes`, SPEC-0429), and a
per-campaign drilldown with a live run tail (tap a campaign, SPEC-0430).

One server serves both places at once (default bind `auto:8791`, SPEC-0432):

- **Loopback, always:** `http://127.0.0.1:8791/`, no login (SPEC-0428; the page is protected
  against other web pages by a Host allowlist for `127.0.0.1` / `localhost` / `[::1]`,
  same-origin checks and a per-page CSRF value, and sends no CORS headers).
- **Tailnet, whenever this host has a Tailscale address:** `http://<tailnet-ip>:8791/` or the
  MagicDNS name, where every request passes the `tailscale whois` identity gate
  (`agentic.dashboard.allowed_logins`) and writes need the CSRF value too. The server checks
  `tailscale ip` every 15 s (`agentic.dashboard.tailnet_recheck_s`): it binds the tailnet
  address as soon as one appears and closes that listener when it goes away; loopback keeps
  serving throughout. A logged-out Tailscale is logged once (`tailnet: waiting for a Tailscale
  address (logged out)`) and is never an exit or a restart.

The auth rules belong to the socket a request arrives on, never to its `Host` header: a request
on the tailnet socket that claims `Host: 127.0.0.1` is refused. `--bind 127.0.0.1:PORT` serves
loopback only; `--bind tailscale[:PORT]` serves the tailnet only (and exits 3 when there is no
address, below).
Every answer, and every refused request, is a line in `<data_dir>/agentic/dashboard/audit.jsonl`
with the login and device (or `local`). `nw dashboard snapshot` prints the snapshot document
without a server. To keep the server running, install it as a **systemd user service** (SPEC-0427):

```
nw dashboard install [--bind auto|loopback|tailscale] [--port N] [--dry-run]
nw dashboard status [--json]        # unit, pid, listeners, code freshness, linger, log command
journalctl --user -u nw-dashboard -f
nw dashboard uninstall              # stop, disable, remove, daemon-reload
```

`install` writes `~/.config/systemd/user/nw-dashboard.service`, then runs `systemctl --user
daemon-reload` and `enable --now` (and `restart` when it was already running). `--dry-run`
prints the unit and the commands. The unit runs the `nw` of your `uv tool` install
(`~/.local/share/uv/tools/nightwright/bin/nw`; `--nw-bin PATH` overrides). It sets
`NW_CONFIG_DIR` / `NW_DATA_DIR` only when your shell resolves them to non-default
directories. Its output goes to the journal. The default `--bind auto` unit runs
`nw serve --dashboard --bind auto:8791`. Re-running `install` replaces the unit and prints what
changed (for example `bind tailscale:8791 (tailnet only) -> auto:8791 (loopback + tailnet)`).

How the unit reacts to the server's exit codes (SPEC-0404):

- **0**: a nightwright code change (the server's code watch, `agentic.dashboard.code_check_s`,
  default 10 s) or a clean stop. `Restart=always` with `RestartSec=5` starts it again on the new
  code. `systemctl --user stop` is not restarted.
- **2**: a refused bind or bad flag. `RestartPreventExitStatus=2` leaves the unit failed; fix
  the cause and re-run `nw dashboard install`.
- **3**: no tailnet address, only for a tailnet-only `--bind tailscale` unit while Tailscale is
  logged out or stopped (the default `auto` unit waits in-process instead). That unit passes
  `--tailnet-wait 60`: the server checks `tailscale ip` every 5 s for up to 60 s,
  then exits 3, and systemd starts it again 5 s later. A Tailscale outage is therefore about
  one restart a minute, and once Tailscale comes up the server binds within 5 s.
  `StartLimitBurst=20` in `StartLimitIntervalSec=300` stops only a real crash loop (exit 1,
  such as a port in use), which the exit-3 rhythm never reaches. The unit orders
  `After=tailscaled.service` when such a unit exists, but never requires it. A user manager
  cannot order against the system `tailscaled.service`, so for the usual install that line has
  no effect and `--tailnet-wait` is the real guard.

`nw dashboard status` prints one line per listener:

```
local    http://127.0.0.1:8791/ (no login)
tailnet  http://100.x.y.z:8791/ (whois)
tailnet  waiting: Tailscale logged out — run: sudo tailscale up     # instead, while logged out
```

It exits 1 on a problem: the unit is installed but not active, it is active but has not written
`server.json` yet, nothing is served (a tailnet-only unit waiting for Tailscale), or it runs
code older than the checkout's HEAD. A waiting tailnet next to a serving loopback is not a
problem. When linger is
off it prints the command that keeps the unit running after you log out,
`loginctl enable-linger $USER`. It never runs that command itself. `nw queue conduct-status`
prints a `dashboard:` line (JSON key `dashboard`), and `nw doctor` has an `agentic.dashboard`
check that warns when the unit is installed but not active.

Config (`agentic.dashboard` in `config.yaml`; a malformed value falls back to its default):
`bind` (`tailscale:8791`, not used by `nw serve`, whose default is `auto:8791`),
`allowed_logins` (`[]` means only your own Tailscale login), `refresh_s` (5), `max_stale_s`
(30), `max_clients` (8 open streams), `tail_poll_s` (1.0), `tailnet_recheck_s` (15) and
`code_check_s` (10; `0` turns the code watch off).

Tailscale, one time, for the phone: `sudo tailscale up` and log in, then
`sudo tailscale set --operator=$USER` so that `tailscale ip/status/whois` work without root.
Install the Tailscale app on the phone with the same account. Then run `nw dashboard install`
(the default bind) and open `http://<host-tailnet-ip>:8791/` (or the MagicDNS name) on the
phone; `http://127.0.0.1:8791/` keeps working on this host. A device on another login, a tagged
node, or any `whois` failure gets 403.

### Notifications (SPEC-0836)

The running dashboard tells you when a decision waits for you, the queue is stuck or you have new
mail.

**Desktop** (on by default): `notify-send` / `osascript` for a human-owned park that has no
escalation, a dead, stale or silent runner, and an overdue conductor park with no conductor.
Escalations keep their own notice and reminders (SPEC-0232). These notices are silent when
`agentic.escalations.notify` is not `"auto"`.

**Phone** (Web Push, off by default): every case above plus each open escalation. A push carries
only a count and a stuck flag, no campaign, spec or question text. It goes through the browser
vendor's push service (Apple, Google, Mozilla or Microsoft).

```yaml
agentic:
  dashboard:
    push:   {enabled: true, https_port: 8792, contact: "mailto:nightwright@example.com"}
    notify: {desktop: true, interval_s: 15, confirm_s: 120}
```

- `confirm_s` is how long a park or a stuck sign must last before it is reported, so a runner
  restart is not. A reminder follows every `agentic.escalations.remind_s` (`0`: never).
- Changes apply on a server restart. A malformed value falls back to its default.

One-time steps for the phone:

1. In the Tailscale admin console enable **MagicDNS** and **HTTPS certificates**. The host name
   then appears in public Certificate Transparency logs.
2. `sudo tailscale set --operator=$USER`, so the dashboard can run `tailscale cert`.
3. Set `push.enabled: true` and restart the dashboard. `nw dashboard status` shows the `https`
   listener, or why it is waiting.
4. Open `https://<host>.<tailnet>.ts.net:8792/` on the phone. On an iPhone, add the page to the
   home screen first and open it from there.
5. Tap the bell in the header. Tap it again to turn this device off.

**Mail** ([SPEC-0842](./specs/0842-notify-on-mail-addressed-to-the-human.md)): unread mail to
`human` is notified once on each of the two channels above, with the same switches, and never
reminded.

- A message is unread while it is past the cursor of `nw mailbox follow --to human`.
  `nw mailbox list` and the TUI move no cursor.
- Mail already in the inbox the first time a channel runs is not reported.
- The desktop notice names the sender and the start of each message (at most 5). A push carries
  only the number of messages; `nw mailbox list --to human` shows the text.
- Your own mail is not reported, nor is mail that another notice already covers (an escalation;
  on the desktop also an auto-applied one).

`nw dashboard push test` sends a test push to every subscribed device and prints the node and
HTTP status per device. Turning `push.enabled` off keeps the subscriptions and sends nothing.
Keys, certificate and subscriptions live in `<data_dir>/agentic/dashboard/push/`.

### Phone notifications through your own ntfy server (SPEC-0848)

For an Android phone on the tailnet, through an ntfy server you run on another computer of the
tailnet (never `ntfy.sh`). The full guide, with a lost phone, a new key and removal:
[phone notifications](./product/guides/phone-notifications.md). Off until enrolled; no config key;
works with `push.enabled: false`.

```bash
nw dashboard ntfy server-script          # prints the script you run with sudo on the server
nw dashboard ntfy enroll URL [--topic T] # http://<tailnet IP>:2586; asks for the send-only key
nw dashboard ntfy phone                  # the steps for the phone
nw dashboard ntfy test                   # one test notification; exit 1 if it cannot be sent
nw dashboard ntfy remove [--yes]         # forget the server and delete the stored key
```

nw holds no password: only the send-only key, encrypted with `systemd-creds --user`. A waiting
decision arrives with priority 4 (high), stuck work with 5 (max); the message names what waits and
a tap opens it on the dashboard (`#/q/<ESC-id>` or `#/c/<campaign>`). Holds, repeats and grouping
are those of the notices above, and only a running dashboard sends.
