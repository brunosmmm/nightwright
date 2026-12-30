# Command reference

Live CLI is authoritative: `nw --help` and `nw <command> --help`. This page is a
**curated index** of top-level commands (synced by test to `nw --help`). It does not
duplicate every flag.

Bare `nw` (no subcommand) prints the today + this-week dashboard. Add `--split` for the
Claude-generating vs your-turn diagnostic.

## Index

| Command | Purpose | See also |
|---------|---------|----------|
| *(bare)* `nw` | Dashboard: today + this week | [Report](../capabilities/report.md) |
| `add` | Capture a new org task | [Tasks](../capabilities/tasks-agenda.md) |
| `agenda` | Tasks by SCHEDULED/DEADLINE (+ overdue) | [Tasks](../capabilities/tasks-agenda.md) |
| `backups` | Org-file backup retention: `prune` (dry run unless `--yes`) | [Tasks](../capabilities/tasks-agenda.md), [Ideas](../capabilities/ideas.md) |
| `campaign` | Campaign state, ledger and notes (agentic loop) | [Agentic loop](../capabilities/agentic.md) |
| `completion` | Generate / install shell completion | [Completion](../capabilities/completion.md) |
| `dashboard` | Agentic dashboard: `snapshot [--json]` prints the read-only `nw.dashboard.v1` document and writes nothing. `install` writes `~/.config/systemd/user/nw-dashboard.service` and enables it. `status [--json]` (`nw.dashboard.status.v1`). `uninstall` removes the unit | [Agentic loop](../capabilities/agentic.md) |
| `data` | Agentic data dir report: `usage [--json]` prints a read-only per-source size, file count, source-specific count, oldest/newest mtime and retention rule (with the effective configured value) for every source under `<data_dir>/agentic`; rows partition the dir so they add up to its total; `--json` emits `nw.data.usage.v1`; writes, touches and locks nothing. Cleanup stays with `nw queue disk-clean` (SPEC-0580) | [Agentic loop](../capabilities/agentic.md) |
| `attachments` | Stored pictures, metadata and decisions agents reported: `list` prints the `nw.attachment.list.v1` JSON of the stored records and writes nothing; filters: `--project`, `--idea`, `--spec`, `--campaign`, `--run`, `--commit` and `--meta KEY=VALUE` (repeatable) (SPEC-0994) | [Agentic loop](../capabilities/agentic.md) |
| `system` | The system around the work items: `timeline [--since T] [--until T] [--project NAME \| --all-projects] [--json]` shows periods of system state (runner, usage limits, red main, settings changes, machines, slots, low disk or memory) with the waiting inside each, then the window's waiting by cause and by item; `--json` emits `nw.system.timeline.v1` (SPEC-0880) | [Agentic loop](../capabilities/agentic.md) |
| `doctor` | Read-only, offline install health check: tools, config, skills, completion, agentic queue, projects; `--fix-hints`, `--json` (`nw.doctor.v1`), `--project NAME`; exit 1 on any fail | [Get started](../guides/get-started.md) |
| `digest` | Hours joined to org tasks by JIRA key | [Report](../capabilities/report.md) |
| `done` | Mark a task done | [Tasks](../capabilities/tasks-agenda.md) |
| `export` | Save date/topic/hours/facets dataset | [Report](../capabilities/report.md) |
| `hosts` | Hub's federation host registry (`<agentic_dir>/hosts.json`; token and HMAC secret live in 0600 files under `<config_dir>/secrets/hosts/`): `add NAME --url URL` registers a host and prints its enrol secret blob (JSON) once on stdout / `list` / `rm NAME` deletes the record and secrets locally and never contacts the host (run `unenrol` there) / `on NAME` / `off NAME` / `check` calls the signed `GET /v1/status` on each enabled host, caches it, and exits 1 on an unreachable host or a project on two places / `enrol` (on the host) reads the blob from stdin and writes `federation.json` / `unenrol` (on the host) deletes it, so a running `nw serve --federate` answers an unsigned 401 on the next request | [Agentic loop](../capabilities/agentic.md) |
| `hub` | Read-only triage JSON (ideas + specs + tasks) | [Hub](../capabilities/hub.md) |
| `idea` | Capture or enrich ideas (subcommands below) | [Ideas](../capabilities/ideas.md) |
| `ideas` | List / filter / query / tree ideas | [Ideas](../capabilities/ideas.md) |
| `ingest-meetings` | Filter a raw calendar JSON dump | [Meetings](../capabilities/meetings.md) |
| `links` | Links between project, epic, idea, spec and waits. `check [--project NAME] [--json] [--strict]` lists broken ones, read-only (`--json` prints `nw.links.v1`; `--strict` exits 1 on any finding). `repair [--only internal,outbox,ideas,campaigns] [--include-checkouts] [--json] [--yes]` prints a plan that fills missing links (`nw.links.repair.v1`) and writes it only with `--yes`, after backing up; `restore BACKUP_DIR [--yes]` puts a backup back | [Ideas](../capabilities/ideas.md) |
| `mailbox` | Conductor ↔ steward messages (agentic loop) | [Agentic loop](../capabilities/agentic.md) |
| `escalations` | Questions escalated to the human: `list [--all] [--json]` / `show` / `answer ID (--choose\|--text\|--waive\|--attest) [--yes]` / `withdraw` (agentic loop) | [Agentic loop](../capabilities/agentic.md) |
| `gate` | Standalone remote gate jobs on workers, no campaign: `run [--project P] [--worktree PATH\|--branch B] [--base REF] [--tier loop\|close\|all] [--cmd CMD... [--cpus N] [--mem SIZE] [--licenses NAME[:N]...]] [--by WHO] [--wait\|--detach] [--wait-s S] [--json]` (exit 0 green / 1 red / 2 cannot start / 3 worker unavailable / 4 transport / 130 cancelled), `status ID [--json]` (`nw.gatejob.v1`), `logs ID [GATE]`, `cancel ID`, `list` (no job id); config `agentic.gate_jobs.{enabled,max_per_requester,max_slots,retention_days,wait_s}` (waiters served first come first served; `max_slots` defaults to every worker slot while no campaign holds or waits, half otherwise; requester defaults to `$USER@<project>`; `wait_s` 1800). Ad-hoc `--cmd` gates default to 3 cpus / 3G; `--cpus/--mem/--licenses` size their Slurm request, capped by `agentic.gate_jobs.adhoc` (`max_cpus` 8, `max_mem` 16G, `licenses` allowlist, default empty); an over-cap request exits 2 before anything is bundled (SPEC-0571) | [Agentic loop](../capabilities/agentic.md) |
| `herdr` | herdr sidebar tokens + notifications for the queue: `watch [--interval S] [--conductor-pane ID] [--workspace ID] [--once] [--run-panes] [--run-pane-linger S]`, `status [--json]`; the conductor's follower starts `watch` by itself inside herdr (`agentic.herdr.auto_watch`, log `<data_dir>/agentic/conductor/herdr_watch.log`); a no-op outside herdr; `--run-panes` opens a tab per campaign with a running run, named after the work (see `docs/herdr.md` in the repo) | [Agentic loop](../capabilities/agentic.md) |
| `map` | Assign facets to a base topic | [Report](../capabilities/report.md) |
| `migrate-from-wt` | One-time move of a pre-rename `wt` install to nightwright's config/data dirs (dry run unless `--yes`) | [Get started](../guides/get-started.md) |
| `next` | Next-step hints for open ideas | [Ideas](../capabilities/ideas.md) |
| `order` | Orders from a person and whether each is live: `status [REF] [--project P] [--json]` (`nw.order.status.v1`), `add REF --why TEXT [--project P]`, `drop REF --why TEXT [--by WHO] [--project P]` | [Agentic loop](../capabilities/agentic.md) |
| `override` | Time-scoped reclassification | [Report](../capabilities/report.md) |
| `personas` | Agentic persona registry: `list` / `show NAME` / `validate [--project NAME] [--json]` over the builtin, user (config dir `personas/`) and project (main-checkout `.nw/personas/`) layers, with each definition's origin file, and for a declared one its run settings, `required` / `when` and template sha256; `validate` exits 1 on any problem | [Agentic loop](../capabilities/agentic.md) |
| `profiles` | Agentic workflow profiles: list / show (with sources) / check | [Agentic loop](../capabilities/agentic.md) |
| `projects` | List / register outbox + research targets | [Projects](../capabilities/projects.md) |
| `queue` | Agentic work queue: add / list / watch / run / park / resume, conductor tooling (subcommands below) | [Agentic loop](../capabilities/agentic.md) |
| `refresh-meetings` | Pull Outlook meetings into meetings.jsonl | [Meetings](../capabilities/meetings.md) |
| `release-archive` | Pack git HEAD + ideas slice tarball | [Release archive](../capabilities/release-archive.md) |
| `report` | Per-topic hours | [Report](../capabilities/report.md), [Track time](../guides/track-time.md) |
| `review` | Segment timeline / unclassified / orphans | [Report](../capabilities/report.md) |
| `serve` | `serve --dashboard [--bind ADDR:PORT]` serves the dashboard (`GET /api/snapshot`, strong `ETag` = `rev`, `304` on `If-None-Match`; live stream, decisions inbox, campaign drilldown) with Host/Origin checks, CSRF on writes, an audit log and a runtime record `server.json`. The default bind `auto[:PORT]` serves `127.0.0.1:8791` at once with no login and also this host's own tailnet address on the same port behind the `tailscale whois` identity gate whenever Tailscale has one, re-checked every 15 s and bound or closed live (a logged-out Tailscale is never an exit); `server.json` lists both listeners. A loopback `--bind` serves loopback only; wildcard, LAN and foreign tailnet addresses and any TLS flag are refused with exit 2. `--bind tailscale[:PORT]` (tailnet only) resolves to this host's own tailnet address (`tailscale ip`); a host with no tailnet address (`tailscale` missing, logged out or stopped), including an explicit address in the tailnet ranges, exits **3** (after `--tailnet-wait SECONDS`) with a message naming `tailscale up`. Exactly one of `--dashboard` and `--federate` is required. `serve --federate [--bind ADDR:PORT] [--tls-cert F --tls-key F]` serves the signed host channel (`GET /v1/status`, HMAC-signed requests and responses; needs `federation.json` from `nw hosts enrol`; default bind `127.0.0.1:8792`; without TLS only loopback or Tailscale binds are allowed). | [Agentic loop](../capabilities/agentic.md) |
| `sheet` | Sheet-sync plan/record (JSON-only) | [Sheet](../capabilities/sheet.md) |
| `skills` | Install/list agent workflow skills | [Skills](../capabilities/skills.md) |
| `snapshot` | Archive past days to history.jsonl | [Track time](../guides/track-time.md) |
| `spec` | Spec scaffold / generate / export / verify | [Idea → ship](../guides/idea-to-ship.md), [Outbound](../guides/outbound.md) |
| `state` | Set a task's TODO state | [Tasks](../capabilities/tasks-agenda.md) |
| `tasks` | List org tasks | [Tasks](../capabilities/tasks-agenda.md) |
| `topics` | Discovered base topics + facets | [Report](../capabilities/report.md) |
| `tui` | Interactive desk (Textual is a core dependency; the `tui` extra is an empty alias): tabs ideas / hub / queue / mailbox / events (`--tab`, keys `1`..`5`), campaign screen (`--campaign`) | [Desk](../capabilities/tui.md) |
| `worker` | Remote worker, run on the worker host: `have` / `gc` / `info` / `ssh-command`, async `submit` / `attach` / `poll` / `cancel` / `jobs`, `update`, `claude-check` / `cursor-check` / `pi-check`; `gate-job` is a local command only (`local` executor) | [Agentic loop](../capabilities/agentic.md) |
| `workers` | Coordinator's worker registry (`<agentic_dir>/workers.json`), distinct from `nw worker` which runs on the worker host: `bootstrap NAME --ssh DEST [--install-key]` installs and registers a worker / `add NAME --ssh DEST [--slots N] [--nw CMD] [--no-check]` / `list [--json]` (with each worker's last known free disk and its age) / `check [NAME] [--json]` (prints the free disk) / `gc NAME [--keep-days N] [--json]` runs `nw worker gc` on the worker over its SSH command and prints what was removed and the free disk (`--keep-days 0` removes every finished job dir, so an unfetched result is lost) / `set NAME [--slots N] [--kinds K] [--persona-slots N]` (`--slots` 1..16 changes gate slots in place: raising applies on the next tick, lowering never kills a held slot, which drains naturally) / `on NAME` / `off NAME` / `drain NAME` (no new gates; disabled once idle) / `clear-cooldown NAME` (cooldown only) / `rm NAME` / `update NAME [--force] [--dry-run]` upgrades a worker to this checkout's build over its restricted key; `update NAME --when-idle` drains it; the queue reconciles live records against `nw worker jobs` and a non-renewing `poll` and marks jobs those agree are gone as `lost`, then updates once idle and resumes (`agentic.workers.update_drain_timeout_h` default 6, `agentic.workers.auto_update` default false). While no other worker can take them, gates wait for that update up to `agentic.workers.update_gate_wait_max_min` minutes from the start of the drain (default 60, 0 = off), then run on this computer, sized from at most `agentic.gates.local_cpus` cpus (default 5). A job-level error from a live worker (ENOSPC, a bug in a gate run) no longer cools the worker down: the job's gates run locally; a worker below `agentic.workers.min_free_gb` (default 5) runs one default `gc` before a new job and refuses it only if still below. Disk guard: a job whose process is gone has its `tree`/`tmp`/`out` removed by the worker after `agentic.workers.reap_lost_after_min` (default 10; caches and `repos/` are never touched); a running job whose host falls below `agentic.workers.abort_free_gb` (default 2, 0 = off) kills the largest job with a `job_error` frame; `nw worker jobs [--json]` shows per-job `size_bytes`; `update` fails before uploading unless the worker has 3x the wheel free | [Agentic loop](../capabilities/agentic.md) |

## Nested groups (high level)

### `nw idea …`

Capture (`nw idea "…"`), `show`, `summary`, `log`, `questions`, `mark-explored`,
`clock-in` / `clock-out`, `state`, `project`, `tags`, `kind`, `priority`, `workstream`,
`retitle`, `close`, `ext`, `epic`, `spec-link`, `backfill-stamps`, plus maintenance helpers
(`normalize-logs`, …). Full list:
`nw idea --help`.

### `nw spec …`

`new`, `generate`, `verify`, `status`, `export`, `pull-status`, `pull-clock`, `sweep`, `reconcile`,
`schemes`, `seed-children`, `fit-log`, `postmortem`, plus the review and numbering helpers:
`review` (reviewer persona; `--show`, `--profile`, `--path`), `reviews` (latest stored review
of every spec), `reserve` / `reservations` / `release` (SPEC-number reservations visible
across branches and worktrees). Full list: `nw spec --help`.

### `nw projects …`

`list` (the default), `add`, `rename OLD NEW` (dry run unless `--yes`), and `config` / `init`
for the per-project `.nw/project.yaml` ([Agentic loop](../capabilities/agentic.md)).

### `nw queue …`

`add` (specs or `IDEA-NNN`; `--runner claude|cursor|pi` pins the campaign; `--lean` /
`--lean-flags a,b` / `--cohort NAME` opt one campaign into the lean loop), `list` (`status`
is an alias), `watch`, `run`, `tick`, `stop`, `restart`, `park` (needs `--reason`),
`resume`, `abandon`, `prioritize`, `backlog`, `after`, `unqueued`, `graph`, `flaky`,
`cost-policy`, `backend` (per-campaign pin, or `--host` / `--all`; the choice is
`claude|cursor|pi|default`), `merge`, `gc`, `gates`, `gate-slots`, `sweep-prs`,
`conductor-guard`, `main-dirty-plan` (read-only plan to clear a dirty base checkout), `main-dirty-apply`
(human or steward run: commits a trivial dirty base checkout and saves non-trivial dirt to a `wip/main-dirty-*` branch in a worktree before restoring main; a `hold` then switches to the base; the conductor is denied it except as `--trivial-only`, which refuses with `not trivial: <action>` and writes nothing unless the live plan is a trivial commit),
`sentinel` (`run`, `clear`, `status`, `resume-fix`), plus the conductor
tooling: `events`, `followers`, `wakeups`, `runner-log`, `decision` (needs a rationale
argument), `decisions`, `escalate`, `conduct-status`, `conductor-brief`, `conductor-cost`,
`conductor-session`, `conductor-launch` / `steward-launch` (`--runner claude|cursor`) and
`mvp-report`. Full list: `nw queue --help`.

### `nw dashboard …`

`snapshot` (text summary) and `snapshot --json` (the `nw.dashboard.v1` document) build the
dashboard view in-process and write nothing. `install` and `uninstall` manage
the user systemd unit. `status [--json]` reports whether that unit is running. Full list:
`nw dashboard --help`.

### `nw sheet …` / `nw skills …` / `nw completion …` / `nw campaign …`

Subcommands via `nw <group> --help`.

### Federation host channel wire MAC (`nw serve --federate`)

Every request and every enrolled response is signed with HMAC-SHA256, keyed with the secret's UTF-8
bytes, over an ASCII line (fields joined by `|`, no trailing newline); the MAC is lowercase hex.
The direction tag keeps a request MAC and a response MAC from ever verifying in each other's place.

- Request line: `nw-req|METHOD|PATH|BODYSHA|TS`
- Response line: `nw-resp|STATUS|METHOD|PATH|BODYSHA|TS`

| Field | Definition |
|---|---|
| METHOD | The request method, uppercase. On a response, the method of the request being answered. |
| PATH | The request target exactly as sent (path plus `?query` if any, including any hub URL path prefix). On a response, the target of the request being answered. |
| BODYSHA | Lowercase hex SHA-256 of the raw body bytes: the request body for a request, the response body as sent for a response. HEAD responses sign the empty body. |
| TS | Decimal unix seconds; the skew window is 120 s. |
| STATUS | The response's decimal HTTP status code, e.g. `200`, `401`, `405`. |

Headers: a request carries `Authorization: Bearer TOKEN`, `X-NW-Req-Ts`, `X-NW-Req-Sig` and
`X-NW-Sig-V: 2`; a signed response carries `X-NW-Sig-Ts`, `X-NW-Sig` and `X-NW-Sig-V: 2` (names are
case-insensitive, the version must be exactly `2`). The host's unenrolled `401 unauthorized` is
unsigned and carries none of them. There is no dual-version acceptance.

Test vectors (secret `abc`, `GET /v1/status`, empty body, ts `1700000000`; BODYSHA is
`e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`):

- `nw-req|GET|/v1/status|e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855|1700000000`
  gives `a4879c456e4e8357b2b486928f5d4ed18b6a92754b581fc173ba3e787f56f61b`
- `nw-resp|200|GET|/v1/status|e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855|1700000000`
  gives `9a6a671ded7c7fdcd11b3b6fd50c812a6f0a8b73724caa3ae8b8106ee9e8b8dd`

Host check order: unenrolled (no `federation.json`) gives an unsigned `401 unauthorized`; bad bearer
token gives a signed `401 unauthorized`; missing or non-`2` `X-NW-Sig-V` gives a signed
`401 {"error":"sig_version"}`; a GET or HEAD that carries a body, a bad timestamp, an unreadable
body, or a bad or stale request MAC each give a signed `401 unauthorized`; then routing (`404`,
`405`, `200`). Every signed reply, errors included, carries `X-NW-Sig-V: 2`.

`HubClient` check order for every response: (1) a `401 {"error":"unauthorized"}` with no
`X-NW-Sig` headers raises `host not enrolled`; (2) a missing or non-`2` marker raises `host uses an
old signature version`; (3) missing signature headers, a bad timestamp or a bad MAC raises
`missing response signature`, `stale signature` or `bad signature` (never a terminal outcome);
(4) a verified non-200 raises `HTTP <n>`; (5) a verified 200 returns.

## Date scopes

Shared by `report`, `agenda`, and `digest`. `review` has `--week` / `-w` and a date, and
rejects `--last`. `refresh-meetings` has `--week` and `--days` (default 7), and rejects
`--last`:

```bash
nw report                 # today
nw report --week          # this week
nw report 2026-06-01      # that day
nw report -w 2026-06-01   # week containing that date
nw report --last 7
```
