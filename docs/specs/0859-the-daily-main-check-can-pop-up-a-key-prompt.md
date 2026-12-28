---
id: SPEC-0859
title: "Background git never asks for a key, and main status says why a project is unchecked"
short_title: "No key prompts from background git"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2117
parent: SPEC-0844
kind: feature
milestone: "M9: agentic workflow"
---

## Context

The daily main check ([SPEC-0847](./0847-check-every-project-s-main-once-a-day-when-it.md)) fetches
the remote base of a pull-request project from a background thread of the runner, with the
environment of the human's session. Seen on 2026-12-28: for comfort-assistant the SSH agent refused
after 44 s (fetch started 16:35:47, `sentinel_failed` at 16:36:31), so a passphrase or confirm
prompt probably appeared on the human's desktop. `sentinel.fetch_wanted` asks again every hour
(`FETCH_S`). The human has said to stop opening the key store. Main status meanwhile reads
"never checked" and does not say why.

The runner also talks to remotes elsewhere: opening a pull-request campaign
(`queue.py`, the base fetch), the close step (`close.py`: the base fetch, the push after a merge,
the push of the pull-request branch), post-merge checks (`postcheck.py`: push, fetch, `ls-remote`,
leased push) and split remainders (`remainders.py`, the base fetch).

No option of `git` or `ssh` stops an SSH agent from showing its own prompt, and a credential helper
can likewise unlock a key store. So a background call that uses either cannot be guaranteed silent.

## Goals / Non-goals

**Goals**

- No background git call of the runner causes a prompt: none on a terminal, from an askpass program,
  from an SSH agent or from a credential helper.
- A refused sign-in is not retried on a timer.
- A commit the human fetched is still checked, and its age is shown.
- Main status says that nw could not sign in, on the dashboard and in `nw queue main-status`.

**Non-goals**

- `gh` calls (pull request create and view) and `ssh` to worker machines. They are not git network
  calls.
- Fetches between local paths (`worker.py` bundles, `remote_personas.py`): they need no sign-in.
- The "checking now" state: IDEA-2118.
- Updating the local base branch or the human's checkout.

## Decision

Every git call the runner makes to a remote goes through one new module. By default it runs git
without the SSH agent, without credential helpers, without askpass programs and without a terminal
prompt. A key file that needs no passphrase, a public repository and a local remote keep working.
A key that only an agent can use is therefore not tried in the background.

A refused sign-in is remembered for the repository and remote. No further background call is made
to it until the configuration or the remote changes, or the human acts (a manual run or a resume
the human runs). If the human fetches the branch, the daily check tests that ref and main status
says how old it is.

One setting, `agentic.background_git.use_key_store` (default `false`), lets background git use the
SSH agent and credential helpers. It exists because without it a user whose key lives only in an
agent cannot run pull-request campaigns unattended. Turning it on says the agent does not ask.
Terminal and askpass prompts stay off, and a refused sign-in is still not retried.

The consequence with the default: such a project's pull-request campaigns park with the sign-in
reason, and its main is checked only after the human fetches or runs the check by hand.

```nw-picture
part: Merging
pictures:
  - type: design change
    title: The runner's git calls to a remote now go through one new part
    inside: system
    parts:
      - {name: Tests, mark: changed, says: Daily check fetches through it, file: sentinel.py}
      - {name: Queue, mark: changed, says: Opens pull-request work through it, file: queue.py}
      - {name: Merging, mark: changed, says: Closes and shows main status, file: close.py}
      - {name: Post-merge checks, mark: changed, says: Publishes results through it, file: postcheck.py}
      - {name: Ideas and specs, mark: changed, says: Reads merged specs through it, file: remainders.py}
      - {name: Remote git, mark: new, says: "No prompts by default, notes refusals", file: git_net.py}
      - {name: Your repositories}
    links:
      - [Tests, Remote git, fetches through]
      - [Queue, Remote git, fetches through]
      - [Merging, Remote git, fetches and pushes through]
      - [Post-merge checks, Remote git, fetches and pushes through]
      - [Ideas and specs, Remote git, fetches through]
      - [Remote git, Your repositories, signs in to]
  - type: order of events
    title: After a refused sign-in nw stops trying and tests what you fetch
    actors: [nw, GitHub, You]
    steps:
      - {from: nw, to: GitHub, says: "fetches, by default with no key agent", mark: changed}
      - {from: GitHub, to: nw, says: if it refuses the sign-in}
      - {at: nw, says: notes it and stops retrying, mark: new}
      - {from: You, to: GitHub, says: fetch main yourself}
      - {at: nw, says: tests that commit when a check is due, mark: new}
      - {at: nw, says: shows how long ago it was fetched, mark: new}
```

## Design

### One place for network git

New module `src/nightwright/agentic/git_net.py` with `fetch`, `push_branch`, `remote_tip` and
`push_leased`, taking `cfg`, the repository root and the remote, plus `foreground=False`. They
build on `gitops.git`. Every call listed in *Context* and `sentinel.fetch` use them. No other
module of `agentic/` contacts a remote, except the two local-path fetches named in Non-goals.

A background call (`foreground=False`) sets:

- `GIT_TERMINAL_PROMPT=0`, `GIT_ASKPASS=""`, `SSH_ASKPASS=""`, `SSH_ASKPASS_REQUIRE=never`,
  `GCM_INTERACTIVE=never`, `GIT_SSH_VARIANT=ssh`;
- `GIT_SSH_COMMAND`: the command git would have used (`GIT_SSH_COMMAND`, else `core.sshCommand`,
  else `GIT_SSH`, else `ssh`) with `-o BatchMode=yes` inserted right after the program, before the
  user's own options, because `ssh` takes the first value of an option.

With `use_key_store` false it also sets `SSH_AUTH_SOCK=""`, inserts `-o IdentityAgent=none`,
`-o ControlMaster=no` (an open master connection may be reused, none is created) and
`-o PubkeyAcceptedAlgorithms=-sk-*,webauthn-*` (no hardware-key touch), and passes
`-c credential.helper=` to git, which empties the helper list.

With `use_key_store` false an SSH remote is **not tried** when silence cannot be ensured: the SSH
program is not named `ssh`, or `ssh -G` for the host shows a `ProxyJump` or `ProxyCommand` (the
inner connection does not receive the options above). This counts as a refused sign-in, and the
journal line says which of the two it was.

A `foreground=True` call keeps today's environment. Only `nw queue sentinel run` and
`nw gate cadence run` use it: they are explicit runs.

`use_key_store` is read from `config.yaml`; a value that is not a boolean counts as `false`.
`docs/product/loop/close-reuse-and-sentinel.md` documents the setting and the rules of this spec.

### Refused sign-ins

A failed call is a refused sign-in when git's output matches one of: `Permission denied (`,
`agent refused operation`, `sign_and_send_pubkey`, `Host key verification failed`,
`Authentication failed`, `could not read Username`, `could not read Password`,
`terminal prompts disabled`, `returned error: 401`, `returned error: 403`,
`Repository not found`, `Permission to … denied`. With `use_key_store` on, a timeout of a call to a
non-local remote counts too, since it can be an unanswered prompt. Other failures (network, a
rejected push) keep today's handling and retries.

A refusal is written to `<agentic>/signin/<key>.<access>.json`, where `key` is derived from the
repository root and remote name and `access` is `read` or `write`:
`{root, remote, host, at, detail, config}`. `access` is `write` only when a push is refused
permission after signing in (`returned error: 403`, `Permission to … denied`). Every other refusal,
on a fetch or a push, is `read`. A `read` record blocks reads and writes of that remote; a `write`
record blocks only pushes. A blocked background call raises `git_net.SignInBlocked` (a
`GitError`) without starting git or ssh. One journal line `git_signin_failed` is written when the
record is created.

`config` is a fingerprint of: the remote's fetch and push URLs; the git config entries
`core.sshCommand`, `credential.*` and `url.*`; `.nw/project.yaml`; the size and time of
`~/.ssh/config`; and `agentic.background_git`. All are read locally. A blocked call whose
fingerprint differs removes the record and proceeds. A record is also removed by a successful
foreground call.

A resume by the human removes the records of the resumed campaign's repository, which allows one
new background attempt under the same no-prompt rules. That is `nw queue resume --yes` when the
actor is `human` (`--by`, else `NW_MAILBOX_ADDR`, else `human`), and the resume of the dashboard's
parked page and of the terminal app. A resume by the conductor or a steward, by the queue itself,
by an applied automatic answer (`park_apply.py`) or by a federation peer (`federation_actions.py`)
removes nothing, and neither does a dry run. The removal therefore belongs to the three human
callers: `by="human"` alone does not show it, since the federation action passes it too.

Callers keep their present failure handling, with the message "could not sign in to GitHub in the
background" and how to fix it (a key usable without an agent, or `use_key_store`). `GitHub` is used
for `github.com`; any other host is named by its host name. So a blocked campaign open parks
`open_failed`, and a blocked push after a merge stays a finding. Post-merge checks and split
remainders treat `SignInBlocked` as nothing to do and journal nothing more.

### Testing what the human fetched

While a `read` record exists whose `config` fingerprint equals the current one,
`sentinel.fetch_wanted` is false. When the fingerprint differs, `fetch_wanted` applies its normal
rules, without the one-attempt-an-hour limit (it removes nothing itself); the fetch it starts
removes the record and proceeds. So a project that only the daily check touches is tried again
after a change.

A fetch by the human is **evidence**
when, after the record's `at`, either the reflog of `refs/remotes/<remote>/<base>` has a new entry,
or `FETCH_HEAD` was written and names `<base>` with the commit at that ref's tip. Both are read from
files. The fetch time is the newest such time.

With evidence, `sentinel.fetched` is true for the project, at any age of the fetch, so the normal
due rules of SPEC-0847 apply to the tracking ref: a commit already checked is not checked again, and
the daily interval still holds. The network block stays.

### Main status

`main_state` rows of a pull-request project with a `read` record gain `signin` ("could not sign in
to GitHub") and `fetched_at` (the evidence time, or null). `main_state` starts no subprocess and
removes no record.

| State without the record | With the record |
|---|---|
| `never` or `not_checked` | `not_checked`, reason = `signin` |
| `passing`, no evidence | `not_checked`, reason = `signin` (nw cannot see whether main moved) |
| `passing` or `failing`, with evidence | unchanged, shown with "main as fetched N ago" |
| `failing`, no evidence | stays `failing`, shown with `signin` |
| `checking`, `not_set_up` | unchanged |

`nw queue main-status` appends the text to the row's detail; `--json` carries both keys. The
dashboard's `mainRow` (`home.js`) adds it as one line inside the existing row. No layout changes.
`main_state.signature` covers the records, `FETCH_HEAD` and the reflog, so the page refreshes.

### Map changes

- `Remote git`: Runs nw's fetches and pushes without prompts and notes refused sign-ins

`Remote git` is a part `in: Merging`, owns `src/nightwright/agentic/git_net.py`, and uses
`Your repositories`. `Tests`, `Queue`, `Merging`, `Post-merge checks` and `Ideas and specs` each gain
a `uses` of it.

`_records.yaml` gains the record `Refused sign-in` (where: data folder; fields: repository and
remote, reading or writing, what git said, when).

## Alternatives considered

- **Keep the agent and only add `BatchMode=yes`** — it does not stop the agent's own prompt, which
  is what happened.
- **Never use the agent, with no setting** — every project whose key lives only in an agent loses
  unattended pull-request work with no way back.
- **Ask the agent whether it would prompt** — agents do not report this.
- **Retry with a longer backoff** — still prompts the human, only less often.

## Acceptance criteria

- [x] With `use_key_store` unset, each of `git_net.fetch`, `push_branch`, `remote_tip` and
      `push_leased` runs git with the environment and options of *One place for network git*,
      including when the user has a `core.sshCommand` with its own options.
- [x] With `use_key_store` unset, a remote whose SSH setup has a `ProxyJump`, a `ProxyCommand` or a
      program other than `ssh` is not contacted.
- [x] With `use_key_store: true` the agent and credential helpers are available, and terminal and
      askpass prompts stay off.
- [x] No module of `agentic/` other than `git_net.py` contacts a remote, apart from the two
      local-path fetches, and a test fails when one does.
- [x] After a refused sign-in, later runner ticks start no git or ssh network process for that
      remote, however much time passes; a network failure is still retried after an hour.
- [x] A change of the remote URL or of the configuration, a successful manual run and a
      `nw queue resume` by the human each allow a new attempt, also for a project that only the
      daily check touches; a resume by the conductor or a steward does not.
- [x] A push refused for lack of permission does not block fetching; a sign-in refused during a push
      does.
- [x] A campaign open blocked this way parks with a detail that says nw could not sign in and how to
      fix it.
- [x] After the human fetches the branch, the daily check tests the fetched commit without any
      network call by nw.
- [x] Main status shows each case of the table in *Main status*, the dashboard data and
      `nw queue main-status` name the host, and a blocked project never checked is not shown as
      "never checked".
- [x] `nw queue sentinel run` and `nw gate cadence run` sign in as they did before.
- [ ] (post-merge) comfort-assistant is either checked or shown as unable to sign in, and the
      journal holds at most one sign-in refusal for it per block. Check:
      `nw queue main-status --json` and the queue journal, one day after the runner runs the merged
      code.

## Test plan

- **Automated tests:** new `tests/test_git_net.py`, marked `pytestmark = pytest.mark.fast`, with
  temporary repositories and a fake `ssh` program on `PATH` that records its arguments and
  environment, answers `-G` and refuses with `Permission denied (publickey)`. No real network and no
  real agent. It asserts the environment and options for all four functions, the user's
  `core.sshCommand`, the not-tried cases, `use_key_store`, the classification (refusal against
  network failure and timeout), the read and write records, each way a record is removed, and that
  only `git_net.py` and the named local fetches contact a remote (a scan of `agentic/*.py`). For
  pushes it asserts that `agent refused operation` writes a `read` record and no later fetch starts,
  and that `Permission to … denied` writes a `write` record and a fetch still runs.
- `tests/test_daily_main_check.py`: a refused fetch is not repeated after `FETCH_S`; a simulated
  human fetch (local bare remote, then `git fetch` in the test) makes the check run on that commit
  with no nw fetch; the manual commands fetch in the foreground; a blocked campaign open parks with
  the sign-in detail; after a refusal, changing the remote URL makes the next tick fetch again with
  no campaign or manual run; `nw queue resume --yes` by the human, the dashboard's resume and the
  terminal app's resume remove the record, while a resume by the conductor or a steward, an applied
  automatic answer and a federation action leave it.
- `tests/test_main_state.py`: every row of the status table, the `signin` and `fetched_at` keys, the
  `nw queue main-status` text, the watermark moving on a human fetch, and that `home.js` `mainRow`
  renders both keys.
- `python3 tools/test_tiers.py --check` exits 0.
- **Regression guard:** the project's gates pass.

### Test record (2026-12-28)

`uv run pytest -q` on `tests/test_git_net.py`, `tests/test_daily_main_check.py`,
`tests/test_main_state.py`, `tests/test_postmerge_run_e2e.py`, `tests/test_agentic_steward_notify.py`,
`tests/test_dashboard_parked.py`, `tests/test_agentic_close_inflight.py`,
`tests/test_agentic_gitops.py` and `tests/test_system_map.py`: passed. In one run of all of them,
`test_agentic_close_inflight.py::test_reexec_drains_inflight_close` (a timing test) failed once; its
file passed when run again alone.
`python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py`: exit 0. The real `ssh`
(OpenSSH 10.5) accepts the added options (`ssh -G`). The affected tests were left to gating.

- AC1: `test_git_net.py::test_a_background_call_cannot_prompt`,
  `::test_the_ssh_command_is_the_one_git_would_have_used`,
  `::test_variables_before_the_ssh_program_stay_before_it`
- AC2: `test_git_net.py::test_an_ssh_remote_is_not_tried_when_silence_cannot_be_ensured`
- AC3: `test_git_net.py::test_use_key_store_keeps_the_agent_and_helpers_but_no_prompts`
- AC4: `test_git_net.py::test_only_git_net_and_the_local_fetches_contact_a_remote`
- AC5: `test_git_net.py::test_a_refusal_is_remembered_and_no_process_starts_again`,
  `test_daily_main_check.py::test_a_refused_fetch_is_not_repeated_on_a_timer`,
  `::test_a_network_failure_is_retried_after_an_hour`; callers that stay quiet:
  `test_git_net.py::test_a_blocked_split_remainder_waits_and_says_nothing`,
  `::test_a_blocked_results_publish_keeps_the_reason_and_journals_nothing`,
  `::test_a_blocked_fetch_of_the_checks_tick_journals_nothing`,
  `test_postmerge_run_e2e.py::test_push_after_merge_and_a_failed_push`
- AC6: `test_git_net.py::test_a_configuration_change_allows_a_new_attempt`,
  `::test_a_foreground_call_signs_in_as_before_and_lifts_the_refusal`,
  `::test_only_the_humans_resume_on_the_command_line_lifts_it`,
  `::test_the_terminal_apps_resume_lifts_it`, `::test_a_federation_action_leaves_it`,
  `::test_only_the_three_human_callers_lift_a_refusal_by_resuming`,
  `test_dashboard_parked.py::test_the_pages_resume_lifts_a_refused_sign_in`,
  `test_daily_main_check.py::test_a_changed_remote_is_fetched_again_by_the_next_tick`
- AC7: `test_git_net.py::test_a_push_without_permission_does_not_block_fetching`,
  `::test_a_sign_in_refused_during_a_push_blocks_fetching`
- AC8: `test_agentic_steward_notify.py::test_pr_open_blocked_by_a_refused_sign_in_parks_with_the_way_to_fix_it`
- AC9: `test_daily_main_check.py::test_what_the_human_fetched_is_checked_with_no_fetch_by_nw`
- AC10: `test_main_state.py::test_each_state_with_a_refused_sign_in`,
  `::test_the_main_status_command_says_why`, `::test_the_dashboards_main_row_renders_both_keys`
- AC11: `test_daily_main_check.py::test_the_manual_commands_fetch_in_the_foreground`,
  `test_git_net.py::test_a_foreground_call_signs_in_as_before_and_lifts_the_refusal`

After review: the AC11 test now runs both commands through the real `sentinel.fetch` against the
fake `ssh` (it failed with `foreground` removed from `sentinel.fetch`), and tests were added for the
SSH command precedence, a `VAR=value ssh` command and a push refused with a 403.
`tests/test_git_net.py` and `tests/test_daily_main_check.py` passed.

### As shipped (2026-12-28)

As designed, with these points made exact:

- A fourth local-path git call exists besides the two in Non-goals: `worker.py` also clones its
  local cache folder. It needs no sign-in and the scan test names it.
- A blocked call still reads git's configuration locally to compare the fingerprint; it starts no
  network process and no `ssh`.
- When `ssh -G` itself fails the call fails as an ordinary error: nothing is contacted and no
  refusal is recorded.
- The reflog counts as evidence when the file was written after the refusal and its last entry is
  no older than it, so a rewrite by `git gc` does not count.
- The resume cases the Test plan names for `tests/test_daily_main_check.py` are in
  `tests/test_git_net.py` and `tests/test_dashboard_parked.py`. An applied automatic answer is
  covered by the test that only the three human callers lift a refusal.
- `tests/test_system_map.py` lists the new part and record.
- A successful foreground call removes both the read and the write record of the remote.
- Main status rows in `checking` and `not_set_up` carry no `signin` or `fetched_at` key.
- The picture above holds as drawn.

## Rollout / migration

No data migration. After the runner restarts on the merged code, the first attempt for a project
whose key needs the agent is silent, is refused and is recorded. A user who wants the agent used
sets `agentic.background_git.use_key_store: true`.

## Split remainders

None.

## Post-merge checks

- AC12 — pending — IDEA-2117-20261228-7fdc — `nw queue main-status --json` and the queue journal, one day after the runner runs the merged code.

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
