# Configuration, campaigns and the ledger

Three things sit under the loop: the committed `.nw/project.yaml` that declares a project's gates, merge policy, worktrees and agent settings; the per-campaign state and ledger that record every step; and outbound projects, whose specs are queued like any other. Profiles and gates are on [Profiles and gates](profiles-and-gates.md). The overview is [How it works](index.md).

## Project configuration

`<repo>/.nw/project.yaml` is committed with the project and declares what the loop needs
to know about it:

- `gates`: ordered shell commands (`name`, `cmd`, `cwd`, `timeout_s`, `required`) run
  inside the campaign worktree; `required` gates block, optional ones only report.
- `merge`: `policy` (`merge` | `pr` | `draft-pr`), `base`, `remote`, `push_after_merge`,
  `delete_branch`, `post_cmds`, `pr.labels` / `reviewers` / `title_prefix`.
- `worktrees`: `root` (default `<repo>/../.nw-worktrees/<project>`), `setup` commands,
  `cleanup` (`on_merge` | `on_close` | `never`).
- `agents`: `context_files` read first by every persona, `permission_mode`,
  `allowed_tools`, `commit_trailer`, optional `runner` (`claude` | `cursor` | `pi`).

Unknown keys fail; every problem is reported by key path. Gate commands may use the
placeholders `{spec_id}`, `{campaign}`, `{worktree}`, `{base}`.

nightwright finds the file through the project registry (`nw projects --json`): an outbound
project's `repo_path`, or this nightwright checkout for `Meta-Tools`. Never from the current
directory alone.

```bash
nw projects config Meta-Tools          # resolved document, defaults filled
nw projects config --json              # nw.project.config.v1 (project from cwd)
nw projects init acme                  # print a starter; --yes writes it, --force overwrites
```

## Campaigns and the ledger

A campaign is one spec's trip through the loop. Each lives under
`<data_dir>/agentic/campaigns/<id>/` as an atomically written `state.json` (schema
`nw.campaign.v1`: state, counters, cost, last gate, park reason) plus an append-only
`ledger.jsonl` with one event per line (`open`, `transition`, `run.start`/`run.end`,
`commit`, `gate`, `finding`, `cost`, `note`, `park`, `resume`, `close`, plus the backlog
`backlog` and `priority` events), each carrying a
monotonic `seq`. Writers hold the campaign's `flock`, so the loop and a human command can
touch the same campaign safely. Campaign ids are `<SPEC-ID>-<YYYYMMDD>-<hex>`.

```bash
nw campaign list                 # open campaigns (--all for terminal ones)
nw campaign show CAMPAIGN        # state + last events (--json → nw.campaign.v1)
nw campaign log CAMPAIGN --tail 20   # the ledger (--json → nw.campaign.log.v1)
nw campaign note CAMPAIGN "text" # append a note; inside a persona run $NW_CAMPAIGN is set
```

A single `nw queue run` holds the runner lease (`queue.lock` + `queue.lease.json` with a
heartbeat); a second runner is refused and names the holder. A heartbeat older than
`agentic.lease_ttl_s` is reported as `stale`, never taken over.

Each gate and persona run that the runner starts on its own machine has a memory limit, so one
runaway process is killed alone. `agentic.local_memory_max` in the user config sets it: a share of
RAM (`50%`, the default), a size (`8G`) or `off`. A quarter of it is allowed as swap on top. It
needs a systemd user session; without one there is no limit. Worker jobs keep the memory limit of
their own Slurm job.

### Outbound projects

An outbound spec (`ACME-0001`, authored in the outbox) is queued like any other once it has
been exported: `nw spec export ACME-0001`, then `nw queue add ACME-0001`. When its campaign
reaches `MERGED` the close step runs `nw spec pull-status` for it: the outbox copy takes the
merged file's `status` and the linked `EXPORTED` idea becomes `SHIPPED`, with an
`outbound_pulled` event in the ledger. A pull failure is a minor `bookkeeping` finding and
never undoes the merge. A `HANDED_OFF` campaign pulls nothing; the PR sweep (`nw queue
sweep-prs`) runs the pull when it records the merge, which needs the target checkout to have
pulled the merged file (otherwise a finding says to pull and rerun `nw spec pull-status`).
