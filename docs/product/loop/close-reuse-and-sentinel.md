# Close-tier reuse and the sentinel

At the close, a gate that has already run green on the loop can be reused when the rebase leaves the gated code unchanged. The sentinel is the periodic full run on the base branch that keeps reuse honest. Gates themselves are on [Profiles and gates](profiles-and-gates.md).

### Close-tier reuse and the sentinel

Every gate sees `NW_GATE_REPORT` (`gates/NNN-<name>.report.json`); a gate that writes a JSON
selection report there (`tools/affected_tests.py` does) carries it as `report` on its result
(dropped at 64 KiB or more). Gate payloads and `last_gate` record the worktree `head` and `tree`
the run gated, and the campaign keeps `last_green_loop`, the last green loop-tier payload (a red
loop run clears it).

A close gate may set `reuse_from: <loop gate>` (validated: the gate is `when: close`, the name a
`when: loop` gate). At the close it is then skipped, and the loop gate's green result stands for
it, when the rebase is clean by rules R1-R7: **R1** reuse is enabled (`merge.policy: merge`, not
a merge request, no `close.force_full`, no `NW_CLOSE_FULL=1` in the runner's environment, no red
or overdue sentinel, a readable `gate_reuse.json`); **R2** the green source result has a report
whose `head_sha` is the gated head `G`, and `G` is still a commit, and no full close run of the
gate was red in this campaign since its last green full run (the campaign state's `close_red`;
so a triage `retry_gate` whose loop gate goes green again does not skip the suite that just
failed); **R3** no file the branch
changes differs between `G` and the rebased head `H`; **R4** main's delta `D` (`git diff G H`)
touches no `.nw/**` file and does not select the full suite, and neither `D` nor the branch
changes the reuse tooling (`tools/affected_tests.py`, or any `tools/*.py` the close gate or its
`reuse_from` gate runs), so a branch is never judged by its own edited selector; **R5** the branch's selection
recomputed on `H` did not grow; **R6** the forward static closure of the branch's tests contains
no path in `D`, and that of `D`'s tests no branch path; **R7** `G` was gated less than
`close.reuse_max_age_s` (86400) ago and `D` has at most `close.reuse_max_delta` (200) paths. Any
error or timeout of `git` or `affected_tests.py --json [--closure]` declines with the rule being
evaluated. A reuse appends `gate.reused` (with its evidence), a decline `gate.reuse_declined`
(the first failing rule) and the gate runs. `close.force_full: true` in `.nw/project.yaml`, or
`NW_CLOSE_FULL=1`, turns reuse off.

**Delta rounds (SPEC-0685).** A loop round after a green one gets `NW_GREEN_BASE`, the head that round
passed, and `tools/affected_tests.py` selects from the changes since it. A round selects from the whole
branch when no round has passed yet, the last one was red, a close gate or spec check ran since, the
branch was rebased or took in base commits, a gate definition or the selector changed, or the campaign
runs the full suite. The `gate` event says which: `selection` (`branch` or `delta`), `selection_base`,
and `selection_detail.why`. Close gates never get the variable. A delta round stands for a close gate
only when the ledger proves an unbroken chain of green rounds back to a whole-branch one; otherwise R2
declines. R5 then compares with every test the chain ran, and R7 uses the age of its oldest round.

A reused close that **merges** is counted in `<agentic>/projects/<project>/gate_reuse.json`
(`reuses_since_green`, `suspects`); nothing else moves the counter. The **sentinel** is due after
`sentinel.after_reuses` (3) such merges, or one and no green sentinel within
`sentinel.max_age_s` (86400 s). When it is due and no campaign waits for a gate slot (a run that a red
episode waits on starts anyway, see below), the queue
runner runs the project's close gates (no `paths` skip, no reuse) on the base HEAD in a detached
worktree `<agentic>/sentinel/<project>`, under a normal gate slot. Green settles the suspects the
tested sha contains; red sets `force_full_close` (every close of the project runs full), names
those suspects in a `sentinel` queue event and opens an escalation. Reuse also declines while
the sentinel is overdue (due for longer than `max_age_s`, or disabled with `after_reuses`
reuses pending). A missing state file is rebuilt from the queue events (a red last sentinel
keeps `force_full_close`); an unreadable one declines reuse until a sentinel run rewrites it.

Runs of one project are serialized by `<agentic>/sentinel/<project>.lock` (a non-blocking lock
held for the worktree reset, the gates and the settle); the runner skips a locked project. Each
finished run is noted in `<project>.last.json`, and the runner does not rerun the sentinel at the
base sha the last run tested when that run was green or its red was cleared, nor a red or failed
run there within an hour; a moved base always runs. A red run at the sha the previous red
`sentinel` event already reported does not escalate again. A green run settles only suspects
that are its tested sha or an ancestor of it; one git cannot answer for (an unknown sha, a git
error) stays a suspect, and one git knows but that is no longer on the base branch (a rewritten
base) stays too and is named as `orphans` on the event. A git error (an unresolvable
`merge.base`) is journaled as `sentinel_failed` and never stops the runner. The worktree's
`worktrees.setup` is rerun until it has succeeded once (`<project>.setup.json`), and again when
the setup commands change.

**Runs a red episode waits on.** While an open red episode waits on a run (the sentinel, or the
cadence job that opened it), the runner starts that run when it is due, before any routine run and
even while campaigns wait for a gate slot. The run waits for its slot at priority 1, and a routine
sentinel or cadence run in flight is cut for it (`sentinel_cut` names both; the cut run stays due).
A run of it that failed or crashed is retried after 300 s instead of an hour:

- a sentinel run that raised is held only at an unmoved base, and one lost to a runner death is
  not held;
- a cadence job is held whatever its schedule or the base say, unless it is forced (a fix merge).
  A failure while its worktree is prepared counts as a failed run.

A red result at an unmoved base still waits the hour. While the awaited run keeps failing, each
retry cuts the routine run in the slot, so routine runs longer than 300 s may not finish until it
succeeds or the episode closes. An adopted run is never cut.

**Full close and the clock sentinel.** nightwright's own close tier runs the whole `fast`, `tui` and
`integration` suites in parallel (SPEC-0714), so it sets no `reuse_from`. A project whose close gate runs
`tools/affected_tests.py` instead tests what the branch affects against
`merge-base($NW_BASE, HEAD)`; its fallbacks are narrowed
(nested conftest, metadata-only `pyproject.toml`, own-version `uv.lock` bump, removed modules,
hub-only modules, unmapped files and the old 40% cap no longer force the full suite) and
`close.force_full` / `NW_CLOSE_FULL` only turn reuse off. The full suite runs on the sentinel: `affected_tests.py`
selects everything under `NW_SENTINEL` (local run), an `NW_CAMPAIGN` starting `sentinel-` (the
worker run) or `NW_AFFECTED_FULL=1`. The run takes a worker-box gate slot while a worker is placeable
(never a local overflow) and runs there through `remote_gates.run_detached`; a
worker transport failure is a failed run (retried after the hour or when the base moves), not a
local fallback.

**The daily check (SPEC-0847).** Every registered project with a required close gate and no
`cadence:` is checked, whether or not it ever merged through nw: the runner starts its sentinel
when main has moved since the last result and that result is at least
`agentic.sentinel.interval_hours` old (nw config, default 24; 0, `false` or null turns the clock
off). The last result is the newest of the sentinel's last finished run, its last green and a
merge whose close gates all ran and passed on the merged commit. A project without a required
close gate is not set up: nothing runs and nothing is recorded as passing. With
`sentinel.enabled: false` no sentinel run starts on its own.

For `merge.policy: pr` or `draft-pr` the check is about the remote's base: the runner fetches it
(at most once an hour; the local branch and your checkout are not touched), and
`nw queue sentinel run` and `nw gate cadence run` fetch first and fail when the fetch fails. Gates
there may see a local `NW_BASE` older than the tested commit.

**Background git never asks for a key (SPEC-0859).** Every fetch and push the runner makes runs
with no terminal or askpass prompt, without the SSH agent and without credential helpers; a key
file with no passphrase, a public repository and a local remote keep working. An SSH setup with a
`ProxyJump`, a `ProxyCommand` or a program other than `ssh` is not tried. Set this in the nw
`config.yaml` to let background git use the agent and credential helpers (it says the agent does
not ask; only the value `true` counts):

```yaml
agentic:
  background_git:
    use_key_store: true
```

A refused sign-in is not retried on a timer. A new attempt is made after the remote's URL, the
git or SSH configuration, `.nw/project.yaml` or this setting changes, after a successful
`nw queue sentinel run` or `nw gate cadence run` (both sign in as your shell does), or after you
resume one of the repository's parked campaigns (`nw queue resume --yes`, the dashboard or the
terminal app; a resume by the conductor, a steward or the queue does not count). A push refused
for lack of permission blocks only pushes. If you fetch the branch yourself, the daily check tests
what you fetched, and main status says how long ago that was.

A red commit is run once more after an hour and then waits for main to move (cadence jobs too),
except for one run that confirms a red episode awaiting refresh. `nw queue sentinel run` always
runs. A run that did not finish is retried as before. The breaking merge is found with pytest on
the failing tests when the failed gates report pytest results, and otherwise by re-running the
failed gates.

- `nw queue sentinel run --project P` runs the sentinel now (waits for a gate slot; `--json`
  emits `nw.queue.sentinel.v1`). When a red episode opened by a cadence job is open after it,
  the same command then runs that job on the base HEAD under the same run lock, so a green base
  closes the episode. It exits 1 when the sentinel is red, when another run of `P` holds the
  lock, when that job is not green, or when any red episode is still open at the end.
- `nw queue sentinel clear --project P` clears `force_full_close` and `due_since`; the suspects
  stay, and the runner does not rerun the cleared red sha.
