# Events, mailbox, conductor, escalations and stewards

This page covers how the loop talks to the people and sessions that run it: the event stream and its watchdog, the mailbox, the conductor, launching the conductor and stewards, escalations, and stewards. For starting and watching the loop, read [Operating the loop](operate-reference.md).

## Events and watchdog

`nw queue events` is the queue's alert stream: `<data_dir>/agentic/events.jsonl`,
one `nw.event.v1` JSON record per line — `admitted`, `parked`, `resumed`, `merged`,
`handed_off`, `abandoned`, `run_failed` (with `transient: true` for account limits and API
overload), `cost_warning`, `backlog`, and mailbox `message`s to the conductor. Events are
projected from the campaign ledgers exactly once, so the stream works with any loop version.
`nw queue events --follow --for conductor` streams new events forever with a per-reader cursor
(a restarted follower resumes after the last delivered event) and runs a **watchdog** outside
the loop: `runner_dead` (work pending, no runner), `lease_stale` (runner hung, no run in
flight), `run_overdue` (a persona run past its timeout), `campaign_silent` (no activity for a
long time), `backlog_blocked_long` (a queued item blocked past `blocked_after_s`, default 1200;
the quiet conductor stream holds it while every dependency it waits on is being built),
`state_stuck` (an active campaign in one state past `stuck_after_s`, default 900, unless a run
or gate is in flight within budget), `ready_not_admitted` (a ready item not starting with a
free slot past `ready_grace_s`, default 60), `waiting_not_admitted` (a WAITING campaign not
resumed although a slot has been free past `waiting_grace_s`, default 60) and
`runner_journal_silent` (the loop has not ticked for 3 poll intervals while the lease is held
and fresh, outside a declared long `open` / `close` / `drain` step). The loop counts
as alive while it marks progress inside a tick (`progress_at`), so a long tick with
several runs in flight is not a stall; the event carries `last_progress_at` and `last_tick_s`
(duration of the last completed tick). The runner publishes its loop state in the lease
(`tick_at`, `progress_at`, `last_tick_s`, `poll_interval_s`, `in_flight`, `slot_freed_at`,
`busy`) for these. `campaign_silent` skips a `CLOSING` campaign waiting in the close train
behind a live head, and the quiet stream holds one that still arrives while its
head is alive in the runner. Each watchdog condition fires once until it
clears. The follower also appends a `conductor_ping` every `ping_interval_s` (default 600) with a digest of blocked, stuck, parked (and whether the conductor decided),
waiting and ready-not-admitted items, so slow problems reach the conductor even when no
event fires.

## Mailbox

`nw mailbox send|follow|list|thread`: per-recipient JSONL inboxes for
`conductor`, `human` and `steward:<Project>`, `nw.message.v1` envelopes with `kind`
(question / answer / request / info), `campaign` and `re` threading. Messages to the
conductor also appear in its event stream, so one Monitor wakes it for both.

Campaign stamps: without `--campaign`, `nw mailbox send` stamps the campaign of
the `--re` message (found in any inbox), else the one existing campaign id its text names;
two or more, or none, leave `campaign` null. An inferred stamp adds `campaign_from`
(`"re"` or `"text"`) to the envelope; explicit and absent stamps carry none.
`--no-campaign` skips inference (and conflicts with `--campaign`). `nw queue decision`
infers the same way: without CAMPAIGN it uses the campaign of the `--event` queue event,
else the one campaign its rationale and `--action` name, recording `campaign_from`
(`"event"` or `"text"`) and treating the decision exactly like an explicit campaign (ledger
note, park coverage); it takes `--no-campaign` too. Old records are never rewritten.

## Conductor

`/nw-conduct` turns a session into the **conductor**: it arms a Monitor (Claude
Code or Cursor) on `nw queue events --follow --for conductor` and is woken by every event — a park,
a merge, a dead or hung runner, an overdue run, a steward's message — and resolves it from a
decision table (resume, raise the cap once, ask the project's steward, restart the loop,
reconcile ideas after a merge), escalating to the human only for design questions and the
human's own checkout. `nw queue conduct-status` is its one-call situation report. The
follower's reader lock means only one conductor can be armed.

`nw queue decision [CAMPAIGN] RATIONALE` records the conductor's choice in
`decisions.jsonl`. Without CAMPAIGN it stamps the campaign of the `--event N` queue event, else
the one existing campaign its rationale and `--action` name; the record then carries
`campaign_from` (`"event"` or `"text"`), counts like an explicit campaign (ledger note, park
coverage) and the output says it was inferred. `--no-campaign` skips inference. Details under
[Mailbox](#mailbox).

## Launching the conductor and stewards

`nw queue conductor-launch` and `nw queue steward-launch PROJECT` start the session with a
pinned model and effort, forced context limits and (on Claude) a tool allow/deny list
(push `nw/*` branches and open PRs; never push `main` or merge a PR). Default is `claude`.
`--runner cursor` starts `cursor-agent` instead (`cursor-agent login`; `--force --trust` plus
a policy footer — Cursor has no allow/deny CLI). Conductor `--runner` also writes host
`agentic.runner`; steward-launch does not. The session id is registered before the binary
starts, so Claude cost is tracked (`nw queue conductor-session`, `nw queue conductor-cost`).
`--dry-run [--json]` prints the plan; `--resume` restarts the newest launched session
(without `--runner`, it follows that session's stored backend). Settings live under
`agentic.conductor.launch` (a `steward:` sub-mapping overrides them for stewards).

Default permission rules (held in `launch.py`, a configured `allowed_tools` /
`disallowed_tools` list replaces the default wholesale and gets none of the widening):

- **Pushes.** `nw/*` and `wt/*` branches may be pushed as plain `git` or `git -C <dir>`, plain or
  `--force-with-lease` / `--force-with-lease=<ref>:<sha>`, refspec `<branch>` or `HEAD:<branch>`.
  Pushes to `main` / `master` in any refspec spelling, bare `--force` / `-f`, `+` refspecs, and any
  extra refspec or flag after the branch are denied; so is `gh pr merge`. A `:<dst>` after a
  namespaced ref (`nw/x:release`, `nw/x:heads/main`, a tag), a second remote or token hidden in
  a `--force-with-lease=` value, and any `git -C <dir>` command whose ` push ` is not the
  subcommand are denied too.
  Default rules never end in `:*`, because Claude Code reads that as the legacy prefix form; a
  configured rule list that ends in `:*` is read as a prefix with a literal `*`.
- **Steward rebase set.** `steward_allowed_tools` (top level or `steward:`; `[]` removes it) is
  added to the allow list for stewards only: `git fetch|rebase|add|commit|restore` and
  `checkout --ours|--theirs`, plain or with `-C <dir>`. It is merged into `--allowedTools`.
- **Steward guard.** Explicit denies for shell-executing and destructive git forms (`--exec`,
  `-x`, `-c`, `--upload-pack`, `--git-dir`, `reset --hard`, `branch -D`, `clean`, a push to
  another ref hidden behind a steward keyword, and subcommands such as `config`, `rm`,
  `update-ref`, `stash`, `remote`, `worktree` that a `git -C *` rule could otherwise swallow). The
  `git -C *` denies can also match a non-push command whose arguments contain `push`, `main`,
  `config`, `remote`, … as separate words (e.g. in a commit message); keep such words out of
  `-m` or use `-F`. The steward verbs are also pinned structurally: `git -C <dir> * <verb> *` for
  `fetch|rebase|add|commit|restore|checkout` is denied, so the verb must be the subcommand right
  after `-C <dir>` and no other subcommand (`grep -O<cmd>`, `log --output=<file>`,
  `clone --template=<dir>`, …) can hide behind a steward allow rule. New false positive: a
  `commit -m` message containing ` add `, ` commit `, ` fetch `, … is denied; use `commit -F`.
  `grep -O`/`--open-files-in-pager`, `--output` and `--template` are also denied by name. The
  guard is still a denylist for other shapes (a `-C` directory containing a space, word splitting
  through `$`/`${IFS}` or a tab). Because git accepts abbreviated long options and a stuck
  short-option value, the
  shell-exec flags are denied by their shortest unambiguous prefix (`--ex*`, `--upl*`, `--rece*`,
  `--config-e*`, `--git-d*`, `--wo*`), `-x` with nothing after it (`-x'cmd'`), and any dash option
  of `rebase` followed by an `x` (`-ix'cmd'`), so a `rebase` with a dash option and an `x` later
  in the line is denied.

Permission flags are fixed when a session starts: relaunch running conductors and stewards
(`nw queue steward-launch PROJECT --resume`) to pick up changed rules.

Claude launches exit 1 when the model has no price; Cursor launches skip the USD table.
nightwright ships no price table; set one for Claude (keys are model-name prefixes, longest
match wins; values are dollars per million tokens):

```yaml
agentic:
  conductor:
    prices:
      claude-: {input: 3, output: 15}
```

## Escalations

`nw escalations list|show|answer|withdraw`: when the conductor cannot decide, it
escalates (`nw queue escalate`) and the campaign parks as `human_decision`. `list` shows the
open ones (`--all`, `--json`); `answer ESC-NNNN` takes exactly one of `--choose` (option number
or label), `--text`, or `--waive` / `--attest` with `--reason` (override review findings), and
is a dry run without `--yes`. The answer wakes the conductor, which applies it.

## Stewards

`/nw-steward` turns a project session into `steward:<Project>`: a Monitor on
`nw mailbox follow --to steward:<Project>` wakes it for the conductor's questions about that
project's campaigns; it answers with a concrete action, and routes the human's queue requests
for the project to the conductor. One steward per project (reader lock); stewards advise and
never implement in campaign worktrees.

nightwright dogfoods itself: the repo's own `.nw/project.yaml` declares `uv run pytest -q -x` and
`python3 tools/spec_lint.py` as required gates, merge policy `merge` into `main`, and
`uv sync` as worktree setup. `nw projects config Meta-Tools` shows it.
