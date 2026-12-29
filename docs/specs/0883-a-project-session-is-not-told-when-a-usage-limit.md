---
id: SPEC-0883
title: "A project session is told when a usage limit starts or ends"
short_title: "Usage limits reach a project's watch"
status: accepted
owner: user
kind: feature
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2220
parent: SPEC-0865
tags: [queue, observability]
---

## Context

[SPEC-0863](./0863-nw-queue-events-cannot-show-one-project-only.md) scopes `nw queue events` to
one project. A project view holds that project's events plus the types in `HEALTH_TYPES`
(`src/nightwright/agentic/cli_scope.py`).

[SPEC-0867](./0867-held-up-time-names-usage-limits-as-a-cause-of.md) writes `usage_limit_started` and
`usage_limit_ended` without a project or a campaign, and neither is in `HEALTH_TYPES`. On
2026-12-29 both were in the event log (#28058, #28122), but a steward's scoped view and watch did
not show them, also when asked for with `--type`. A usage limit concerns every project, like the
health of the runner.

`temp_pressure` was checked for the same fault and does not have it: it is in `HEALTH_TYPES`, and
`tests/test_agentic_event_scope.py` covers it.

Asking for a type that the view cannot hold prints nothing and gives no reason, so it looks as if
no such event happened.

```nw-picture
part: Command line and terminal app
picture: none
```

## Goals / Non-goals

**Goals**

- A project session sees when a usage limit starts and ends.
- A `--type` that the chosen view can never show is said on stderr.

**Non-goals**

- Changing what the usage limit events hold, when they are written, or how quiet mode treats them.
- `rate_limited`: it carries the campaign and project of the run that met it, and the idea does not
  name it.
- A warning for a misspelled or unknown `--type`: that is not about the scope.

## Decision

`usage_limit_started` and `usage_limit_ended` count as health events: every project view holds
them. When `--type` names a type that the project view or the `--campaign` view can never hold, the
command says so in one stderr line and otherwise runs as before.

## Design

All changes are in the command layer: `agentic/cli_scope.py` and `agentic/cli_conduct.py`.

### Health events

Add both usage limit types to `HEALTH_TYPES`. Its comment, and the `queue events` help text, say
that health covers the runner, the watchdog and usage limits. The filter runs when events are read,
so events already in the log appear too. `--campaign` still applies no health events.

### Types a view can never show

Two fixed sets in `cli_scope`, holding the types that nw never writes with what the view needs: a
campaign for `--campaign`; for a project view a project, a campaign, an escalation or a steward
sender, when the type is not a health type.

| Set | Types |
|---|---|
| never in a project view | `conductor_ping`, `conductor_unresponsive`, `orders_unconfirmed`, `host_mail_rejected` |
| never in a `--campaign` view | the four above, `runner_dead`, `lease_stale`, `runner_journal_silent`, `runner_draining`, `runner_config_invalid`, `temp_pressure`, `private_tmp_off`, `usage_limit_started`, `usage_limit_ended`, `worker_drained`, `worker_updated`, `worker_update_failed`, `host_unreachable`, `host_reachable`, `host_cursor_reset`, `launch_stale`, `sentinel`, `cadence`, `gate_job`, `red_main`, `red_main_cleared`, `red_main_fix_opened`, `order_live` |

Before fixing the sets, check every other type in `EVENT_TYPES` against its writer, and add any
that is never written with the key.

Left out although they may print nothing:

- `code_changed`, `code_reloaded` and `conductor_digest` are lines a follower makes itself and
  never writes to the event log. The helper watch prints `code_changed` in every view, also with
  `--campaign`, so a "never shows" line would be wrong.
- Types that are written with the key only in some cases, such as `note`, `queue_job_governed`,
  `rate_limited`, `order_late` and `host_event`: a view can show them.

A type outside these sets gets no line.

A function in `cli_scope` takes the `--type` values and the view (a project name, or a campaign) and
returns the line, or None. It names the requested types from the set, in the order given:

- project view: `--type conductor_ping: project P's view never shows it (only --all-projects does,
  for the conductor or a caller that is not an agent)`
- campaign view: `--type usage_limit_started: --campaign never shows it (it shows that campaign's
  events only)`

With several such types the one line lists them all, separated by commas.

`queue events` prints it with `R.note`, after the line that names the narrowed project, in history,
in the helper watch and in `--follow --for NAME` for a scoped reader. It is printed once, at the
start of a watch. It is printed for every caller, scripts included, because the request cannot be
met. There is no line in an all-projects view, for the conductor's watch, or in a post-merge command
check (`NW_EVENT_SCOPE=all`), also with `--project` or `--campaign` there. stdout and the exit code
do not change.

## Alternatives considered

- **Write one usage limit event per project** — repeats one fact and leaves out projects registered
  later.
- **Treat every event without a project as health** — would put `conductor_ping` in every steward's
  watch.
- **Refuse an impossible `--type` with an error** — breaks a command that also asks for types it can
  show.

## Acceptance criteria

- [ ] `usage_limit_started` and `usage_limit_ended` without a project are in a project view, in
      history and in the helper watch, both without `--type` and when asked for by `--type`.
- [ ] A scoped `--follow --for NAME` reader receives both (with quiet mode off).
- [ ] `temp_pressure` without a project is in a project view.
- [ ] A `--campaign` view holds neither usage limit event.
- [ ] In a project view, `--type conductor_ping` prints one stderr line naming the type and
      `--all-projects`, also for a caller that is not an agent and has no terminal; other types
      asked for in the same command are still printed on stdout, and the exit code is 0.
- [ ] With `--campaign`, `--type usage_limit_started --type temp_pressure` prints one stderr line
      naming both.
- [ ] In a project view `--type host_mail_rejected` prints the line; with `--campaign`,
      `--type worker_update_failed --type gate_job` prints one line naming both.
- [ ] Every member of both sets is a type in `EVENT_TYPES` and gets the line in its view.
- [ ] The helper watch and a scoped `--follow --for NAME` print that line once.
- [ ] No such line is printed in an all-projects view, for `--follow --for conductor`, in a
      post-merge command environment, without `--type`, or for a type the view can show
      (`usage_limit_started` and `temp_pressure` in a project view).

## Test plan

- **Automated tests:** extend `tests/test_agentic_event_scope.py` (it keeps its one `fast` marker):
  add both usage limit types to `test_health_types_are_in_every_view`; drive history, the helper
  watch and a scoped reader over usage limit and `temp_pressure` events appended without a project;
  and cover each case of the stderr line and of its absence named in the acceptance criteria; add
  one parametrized test over every member of both sets.
- **Regression guard:** run `tests/test_agentic_events.py`. `python3 tools/test_tiers.py --check`
  and `python3 tools/spec_lint.py` exit 0. The project's gates pass.

## Rollout / migration

No data moves. A running watch exits with `code_changed` after the merge, and its owner arms it
again with the new list.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
