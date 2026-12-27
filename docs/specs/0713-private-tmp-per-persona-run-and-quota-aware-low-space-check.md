---
id: SPEC-0713
title: "Queue runs get their own /tmp, and the low-space check sees the user's quota"
short_title: "Private /tmp per run, quota check"
status: done
owner: user
created: 2026-12-26
milestone: "M9: agentic workflow"
kind: feature
tags: [agentic, disk, bug]
depends_on: [SPEC-0225, SPEC-0253, SPEC-0524]
source_idea: IDEA-1732
parent: none
---

## Context

The human: "work that is done in the queue keeps filling up /tmp and the work stops because of it.
nw need to clean up after itself to prevent this" (IDEA-1732).

SPEC-0253 gives each persona run a private `TMPDIR` (`<campaign_dir>/tmp/run-<id>`) that is removed
when the run's result is recorded. Personas, mostly the implementer, also write to literal `/tmp/...`
paths, which `TMPDIR` does not affect. Nothing removes those. Seven such runs were confirmed from
their `stream.jsonl` on 2026-12-26 (for example `/tmp/s0521`, 41 MB).

On this host `/tmp` is a 7.7 GB tmpfs mounted `usrquota`; the user's limit is 6284 MB.
`events.temp_pressure` uses `statvfs`, which does not know the quota: with the quota full it still
sees about 1.5 GB free, more than `tmp_min_free_mb` (512), so admission never pauses. Two runs that
day had commands fail with "Disk quota exceeded" (IDEA-1697 run 004, IDEA-1711 run 003).

## Goals / Non-goals

**Goals**
- What a local persona run writes under `/tmp` goes to a private folder on disk that is removed
  with the run.
- The low-space check uses the smaller of the filesystem's free space and the user's remaining quota.
- The low-space event names the largest `/tmp` entries and who they seem to belong to.
- nw never deletes anything it cannot prove its own run created.

**Non-goals**
- Removing the folders already in `/tmp`; the human decides about those.
- Gate commands and remote worker boxes (see Design, "What is not covered").
- `/var/tmp`, `/dev/shm`, `$HOME` and other places a run may write to.
- A security sandbox. The run still sees the whole filesystem, all processes and the network.

## Decision

Start each local persona run under `bwrap` (Bubblewrap) with the run's SPEC-0253 folder mounted over
`/tmp`. The folder's lifecycle does not change, so every existing cleanup path covers it. If the
mount cannot be made, the run starts as before and one `private_tmp_off` event says why. Read the
quota with the `quotactl_fd` system call. Setting: `agentic.private_tmp.enabled`, default `true`.

## Design

### The mount

`personas.build_request` and `spec_review` set a new `RunRequest` field, `private_tmp`, when the
setting is on. `ClaudeRunner.run` then writes the folder to `launch.json`, taken from the run's own
`TMPDIR` because a re-run gets a folder of its own; the cursor and Pi runners inherit that method, so
all three backends are covered. The detached wrapper
(`runproc.main`) then starts, in place of `<cmd>`:

    bwrap --dev-bind / / --bind <run tmp> /tmp [bind-backs] [ssh copies] env --default-signal=TERM <cmd>

`TMPDIR` keeps its value and is the same folder, so a file has two names inside the run and one place
on disk. The new module `private_tmp.py` holds the setting, the argument builder and
the probe; `tmp_space.py` holds the quota call and the scan of the largest entries.

Checked on this host with bwrap 0.13.1 before choosing:

- **Process group, pid, liveness.** There is no pid namespace. bwrap stays as the group leader and
  the command is its child in the same group, so `child.json`, `group_alive`, adoption and the group
  KILL work as before. Without a pid namespace, `nw` commands that a persona runs still see correct
  pids in locks and leases.
- **TERM.** Plain bwrap dies at once on TERM, and the wrapper then KILLs the group, so the agent would
  lose its grace period. bwrap is therefore started with SIGTERM ignored, and `env
  --default-signal=TERM` restores it for the command.
- **Exit status.** bwrap reports a command killed by signal N as `128+N`. The wrapper turns that back
  into "killed by N", except for TERM, INT and HUP, where a program may itself exit with that code.
- **stdin, stdout, stderr** are inherited unchanged.
- **ssh.** In a user namespace, files owned by root appear owned by `nobody`, and ssh then refuses
  the included system config files ("Bad owner or permissions"). The probe runs `ssh -G localhost`,
  and for every file ssh rejects it adds an in-memory copy (`--ro-bind-data`) over that path, until
  ssh accepts them. Nothing is written to disk and the resulting `ssh -G` output is the same as
  outside. If ssh works outside but not inside, the run is not wrapped.
- **Sockets under `/tmp`.** Bound back when they exist: `/tmp/.X11-unix`; the ssh control
  folder of this run's own data dir, `/tmp/nw-ssh-<uid>-<hash>`; and the paths in `SSH_AUTH_SOCK`, `XAUTHORITY`, `XDG_RUNTIME_DIR` and
  `DBUS_SESSION_BUS_ADDRESS` when they are under `/tmp`. Only the one ssh folder, not all that match:
  this host had 8553 of them, and bwrap accepts at most 9000 arguments. The first check with the real
  `claude` found that; the run fell back to unwrapped.
- **Claude Code's own `/tmp/claude-<uid>`** is created inside the private folder and goes with it.
- **Nested sandboxes** (Claude Code's own bwrap) work.

Known limits, accepted: setuid programs (`sudo`, `newuidmap`, so rootless podman) do not work inside a
wrapped run; no recorded run has used one. A run can no longer read what another run or a session left
in `/tmp`, and a resumed session does not find its earlier `/tmp` files; hand-offs between runs belong
in the worktree or the campaign folder.

### When a run is not wrapped

The probe runs the same arguments with `true` (and ssh) just before each launch, about 0.1 s, with a
10 s limit per command. It is not cached, so installing bwrap takes effect at the next run. Two kinds
of reason, both written to the run's `private-tmp.json` as `{active, why, scope}`:

- `host`: bwrap is missing or a probe failed. The wrapper also writes the outcome to
  `<agentic_dir>/private-tmp.json`. The watchdog reads that small file and appends `private_tmp_off`
  (`data`: `why`, `run`) once while the condition lasts; the next wrapped run clears it. The
  watchdog itself never runs bwrap, because the dashboard calls the same checks.
- `run`: the worktree, run folder, data or config folder, `HOME`, nw's Python environment, the program,
  any argument that is an existing path, or the private folder is itself under `/tmp`, so mounting over it would hide it. No event.

A command that is not on `PATH` is also started unwrapped, so its error message stays the same.

### Cleanup

Unchanged for campaigns: `run.end`, the terminal state and the tick sweep remove the folder. Mounts
exist only in the run's own namespace, so the host-side removal sees plain folders and cannot follow a
bind-back. A spec review outside a campaign had no removal: `spec_review` now removes its `tmp` when the
run ends, and the hourly sweep (SPEC-0524) removes the `tmp` of reviews whose process was killed (no
live run process, older than one day).

### What is not covered

- **Gate runs.** They have a private `TMPDIR` (SPEC-0253). No confirmed large leftover came from a gate, and
  no project's gate command names `/tmp`. nw's own tests did leave something small: with a long
  `TMPDIR` and no `XDG_RUNTIME_DIR` they put empty `nw-ssh-<uid>-<hash>` folders in `/tmp` (100 in one
  partial run of three test files). A fixture in `tests/conftest.py` now removes the ones a test
  created. Other checkouts keep leaving them until they have this commit. Gates run a project's own
  programs, and the namespace's side effects (file owners, no setuid) could turn a good gate red,
  which costs more than the leak. Revisit if a gate is shown to leak.
- **Remote worker boxes.** Not changed. The field is not sent to workers. Those runs have their own
  `TMPDIR` and no leftover was reported there.

### The low-space check

For each checked folder, `temp_pressure` also asks for the user's quota with `quotactl_fd(fd,
Q_GETQUOTA)` through `ctypes`. It works unprivileged on tmpfs and answers for exactly the filesystem of
the open folder; the `quota` program prints both tmpfs mounts under the same name, `tmpfs`. The smallest
non-zero limit (hard or soft) counts. `free_mb`, `free_inodes` and `free_inodes_pct` become the smaller
of the two sources; `quota_free_mb` and `quota_limit_mb` are added when there is a space limit. No
limit, an error or a kernel without the call (`ENOSYS`, `EPERM`) behaves as before.

### Naming the largest entries

When a new `temp_pressure` event is about a temp folder (not the agentic folder), nw adds `largest`: up
to five entries `{path, mb, owner, run?}`, and `largest_partial: true` when time ran out. The scan
has 2 s in all, stays on one filesystem, follows no links and changes nothing. It runs once per
new event, in `events.sync` before `events.lock` is taken (SPEC-0695), not in the admission check or the
dashboard. `owner` is:

- `session`: under Claude Code's `claude-<uid>`, which is listed one level down, per project folder, and
  its `s` folder one level more, per session;
- `queue`: a project folder there whose name ends with a campaign id, an `nw-ssh-<uid>-*` folder, or a
  path that a campaign run's `stream.jsonl` names (newest first; `run` says which);
- `unknown`: anything else.

It is a hint for the human. A run may name a folder it did not create, so nothing is ever deleted
because of it.

## Alternatives considered

- **Tell personas not to use `/tmp`.** Prompts already set `TMPDIR`; tools and habits ignore it.
- **Find and delete a run's `/tmp` files afterwards** (by owner, time or transcript). Sessions and runs
  share one user, so nw could not prove who made a file.
- **`unshare` or a Python mount namespace.** Same namespace effects as bwrap, more code.
- **`bwrap --unshare-pid --die-with-parent`.** Would break pids in nw's locks and today's adoption of a
  run whose wrapper died.
- **Parse `quota` text.** Ambiguous when two tmpfs mounts have quotas, and one more process.

## Acceptance criteria

- [x] A local persona run that writes to a literal `/tmp` path creates the file in its
      `<campaign_dir>/tmp/run-<id>`, not in the host's `/tmp`, and the file is gone after `run.end`.
- [x] TERM reaches the agent, which keeps its grace period; TERM and KILL leave no process behind.
- [x] Exit codes, the prompt on stdin and the stream file are the same as in an unwrapped run.
- [x] `ssh -G localhost` gives the same result inside a wrapped run as outside.
- [x] With bwrap missing or failing its probe, the run starts unwrapped and exactly one
      `private_tmp_off` event is appended while that lasts.
- [x] `agentic.private_tmp.enabled: false` starts runs exactly as before and emits no event.
- [x] A run whose worktree, data or run folder is under the mount target is not wrapped.
- [x] `temp_pressure` fires when the quota is nearly used up although `statvfs` shows space, for
      space and inodes; without a readable quota its result is as before.
- [x] A new `temp_pressure` event for a temp folder names the largest entries with an owner, within
      the time limit.
- [x] A spec review's `tmp` is removed when it ends, and the sweep removes that of a killed one.
- [x] No code path deletes an entry of the shared `/tmp`.

## Test plan

- **Automated tests:**
  - `tests/test_private_tmp.py`: settings; arguments and bind-backs; skip reasons; ssh copy loop with a
    fake runner; host marker and the once-only event; with real bwrap (skipped where it does not work)
    and a temp folder as the mount target: redirected write, exit codes, TERM grace, KILL leaves no
    process, removal after `run.end`, fallback when bwrap is missing or fails; review `tmp` removal.
  - `tests/test_tmp_quota.py`: the quota structure's decoding, limits, errors; `temp_pressure` with a
    quota below and above the filesystem figures; largest entries, owners, time limit, no deletion.
  - Existing: `tests/test_agentic_tmp_isolation.py`, `test_agentic_runproc.py`,
    `test_agentic_runner.py`, `test_agentic_personas.py`, `test_agentic_events.py`,
    `test_agentic_quiet.py`, `test_disk_clean.py`, `test_agentic_spec_review.py`,
    `test_pi_runner.py`, `test_cursor_runner.py`, `test_remote_personas.py`, `test_skills.py`.
- **Manual verification:** with a throwaway data folder on disk and the real `claude`, start one short
  run through `build_request` and `ClaudeRunner` that writes `/tmp/<unique name>`; show the file in the
  private folder and not in the host's `/tmp`, then gone after `run.end`; start a second run, terminate
  it, and show that no process of its group is left. Read the real quota and compare it with `quota`.
  - Done 2026-12-26, `claude` with haiku, bwrap 0.13.1. Run 1 wrote `/tmp/nw0713-8e836785`: found in
    `tmp/run-001-implementer/` with its content, absent from the host's `/tmp`, folder gone after
    `run.end`. Run 2 was stopped by `terminate_run` during `sleep 200`: exit 143, killed by signal 15,
    none of bwrap, claude, bash and sleep left, campaign `tmp` gone after the terminal cleanup.
  - Quota: `user_quota('/tmp')` gave a limit of 6283.35 MB; `quota` printed 6434150 KB, the same.
  - The cursor and Pi backends use the same launch code but had no real run.
  - 2026-12-27, merged with SPEC-0721: the memory scope goes around the mount
    (`systemd-run … bwrap … <cmd>`). `test_a_wrapped_run_is_inside_its_memory_scope` checks both with
    the real programs: the redirected file, the limit's scope, the exit code and a stop.
- **Regression guard:** the existing files above, and the queue's close gate.

## Clock Log

Recorded on IDEA-1732 (`nw idea clock-in` / `clock-out`).

## Rollout / migration

No data moves. The runner must restart to use the new code; runs already in progress finish as they
started. To turn it off, set `agentic.private_tmp.enabled: false`.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions. The close gate passed on a0b9405a (GATEJOB-5188) before `main` was merged in; the
      merged head goes through the queue's merge gate.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
