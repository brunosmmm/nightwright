# Closing, the queue and gate slots

Closing is the step that guards the base branch. The queue is the engine that moves each campaign between states, admits backlog items into free slots, and parks what needs a human. Gate runs share a host-wide pool of slots. The full state machine is on [The state machine](states.md), and the park reasons are on [Operating the loop](operate-reference.md).

## Closing

Closing is the step that guards the base branch, and for nightwright itself the live editable install
. It is plain Python over the git wrapper and the gate executor, and it never
forces anything:

1. The spec in the worktree must verify (`nw spec verify` checks) **and** be `status: done`;
   otherwise the campaign goes back to triage with a synthetic `spec-dod` gate naming what is
   missing.
2. Anything uncommitted in the worktree is snapshotted into a commit.
3. The worktree is rebased onto the target (the local base for `merge`; the fetched remote
   base for `pr` / `draft-pr`). Declared generated files are regenerated. Any
   other conflict dispatches a `conflict_resolver` persona run inside the campaign (up to 2 per entry into CLOSING, `merge.resolver: false` opts out): it performs the rebase,
   a runner-side check verifies the result (attached branch, no dropped or added commit,
   clean tree) and `rebase_resolved` lists every path and how it was resolved; the close then
   redoes its guard, rebase and re-gate. An unresolved conflict parks the campaign
   (`rebase_conflict`) with the worktree restored byte-for-byte.
4. **Every gate runs again on the rebased tree.** A required failure goes to triage.
5. `merge` policy: the main checkout must be on the base branch and have no uncommitted
   tracked changes (untracked files are fine), and the base must not have moved since it
   was captured — else `main_not_on_base`, `main_dirty`, or (after two attempts)
   `base_moving`. A `main_dirty` park belongs to the conductor: it classifies the edit
   (`nw queue main-dirty-plan`) and escalates once per checkout with the exact commands.
   A trivial edit is cleared by the conductor itself with the one flagged command
   `nw queue main-dirty-apply --trivial-only` (it refuses any other class with
   `not trivial: <action>` and writes nothing, so the conductor escalates the rest; without
   the flag the verb is for a human or steward and the conductor is denied it): it re-plans, refuses a merge in progress, a stale plan, unsafe
   paths and partial staging without writing, and commits the planned paths.
   Then `git merge --ff-only`, the configured `post_cmds`, and an optional
   push.
6. `pr` / `draft-pr` policy: push the branch and `gh pr create` with a generated body (the
   spec's Decision, its acceptance checklist, the gate table, campaign cost). A failing `gh`
   parks (`gh_failed`).
7. Cleanup per `worktrees.cleanup`; a merged branch is deleted, a PR branch kept.

Idea states are not touched here; `/nw-conduct` runs `nw spec reconcile --apply` after merges.

## Queue

The queue is the engine. Python decides every transition; personas only produce
commits and one verdict. One process runs the loop at a time (the lease), two or three
campaigns advance concurrently (the profile's `slots`).

Admission does not require an approving review of the current text.
`nw spec review SPEC-NNNN` runs the read-only `spec_reviewer` persona once and stores the
verdict under the data dir at `agentic/reviews/SPEC-NNNN/<sha256>.json`. A second review
without `--force` errors. `nw queue add` admits an `approve` of the current sha, a `revise`
or `split` whose text then changed, and an unchanged internal `revise` (the writer amends
it, no second review). An unchanged outbound `revise` is refused until the spec is edited.
`docs/specs/reviews/SPEC-NNNN.json` is only a legacy sidecar, and only an `approve` whose
sha still matches is consulted. `nw queue add --force` skips the check and records
`review: forced`.

```bash
nw spec review SPEC-NNNN          # approve | revise | split, with findings
nw spec review SPEC-NNNN --show   # read the stored review; runs nothing
nw spec reviews --verdict revise  # the latest review of every spec
nw queue add SPEC-NNNN            # plan only (dry-run)
nw queue add SPEC-NNNN --yes      # create the campaign in QUEUED
nw queue add SPEC-NNNN --runner cursor --yes   # pin this campaign to Cursor
nw queue list                     # Active (slots) and Backlog (admission order) tables
nw queue backlog                  # only the backlog: priority, what each item waits on
nw queue add SPEC-NNNN --priority 1 --yes   # 1 (first).. 5; default 3
nw queue prioritize CAMPAIGN 2 --yes        # re-prioritize a QUEUED / PARKED item
nw queue watch                    # the same, live
nw queue run                      # the loop; nw queue tick = one iteration
```


Any state can go to PARKED (humans only); `nw queue resume` or `nw queue abandon` ends the
stop. The full set of states and transitions is on the
[state machine page](states.md).

- **OPENING** creates the worktree and branch and runs `worktrees.setup`.
- **IMPLEMENTING** spawns a fresh implementer; the runner commits whatever changed.
- **GATING** runs every gate; all required green ⇒ REVIEWING, else TRIAGING.
- **TRIAGING** spawns the read-only gate triager only after a failure.
- **DIVERGENCE_TRIAGE** runs when the fix rounds stop converging. One read-only persona picks one extra implement round (once per campaign), a spec rework, or a human escalation.
- **REVIEWING** spawns the read-only reviewers in parallel (see [Reviews](reviews.md)); all pass ⇒ CLOSING.
- **CLOSING** rebases, re-gates, audits the spec's Definition of Done, then fast-forwards
  the base or opens a PR.

### Backlog and admission

`QUEUED` is the inactive backlog: items claim a free slot on their own. Each
tick picks, among backlog items that are **ready**, the highest priority (`1` first, default
`3`), oldest first among equals, up to the free slots. Ready means, re-read from the project's
base checkout at admission time: the spec is still `accepted` (`in-progress` for a `--force`
add) and every `depends_on` spec is `done` or `superseded`. Anything else keeps the item
queued with a `blocked_by` reason (`spec status is draft`, `waiting on SPEC-NNNN (accepted)`,
`SPEC-NNNN not found`, `spec file missing`) — so a chain can be queued in one go and opens
link by link as each spec lands on the base. Each admission records a transition with reason
`admitted`; an item becoming blocked or unblocked records one `backlog` ledger event (none
per unchanged tick), and `nw queue prioritize` records a `priority{from,to}` event.

Park reasons include `cost_cap` (checked pessimistically before every spawn),
`loop_exhausted`, `implementer_blocked`, `triage_escalated`, `review_escalated`,
`open_failed`, `rebase_conflict`, `main_dirty`, `main_not_on_base`, `base_moving`,
`gh_failed`, and `human`. The full set, including `config_invalid`, `gates_failed`,
`spec_review_exhausted`, `diverging`, and `gate_timeout`, is in
[When something parks](operate-reference.md#when-something-parks).
A parked item keeps its worktree; `nw queue resume ID [--to STATE] [--note …]
[--raise-cap USD] [--reset-loops] --yes` continues it, `nw queue abandon ID --yes` ends it.
With a loop running, `nw queue park` applies after the current step is recorded.

Every transition, run (with cost), gate run, finding, park and close is in the campaign's
ledger (`nw campaign log ID`). `--json` shapes: `nw.queue.v1`, `nw.queue.add.v1`,
`nw.queue.backlog.v1`, `nw.queue.prioritize.v1`, `nw.queue.tick.v1`, `nw.queue.park.v1`,
`nw.queue.resume.v1`, `nw.queue.abandon.v1`.

## Gate slots

Gate runs share a host-wide pool of `agentic.gates.slots` slots (default 2, an integer from 1 to
16). A gate run takes one slot for all its gates, so concurrent parallel-pytest gates
never oversubscribe the CPU. A campaign waiting for a slot is not reported `campaign_silent` or
`state_stuck`, and the wait does not count against its gate budget. A wait over 30 s writes a
`gate_waiting` event, and the gate result records `slot_wait_s`. `nw queue gate-slots [--json]`
shows the holders and the waiters.
The quiet conductor stream also holds `campaign_silent` / `state_stuck` for a
campaign waiting for or holding a gate slot, or whose gate is deferred behind a drain or another
gate, until the hold, drain or deferral passes its bound.

While a project's base is red, a held close runs once. The queue starts it again only when the
hold no longer applies, or when the episode, its failing tests, the branch, the worktree or
`allow_untouched` changed (SPEC-0832). The quiet stream holds `campaign_silent` / `state_stuck`
for such a campaign, and for those waiting behind it, while the runner is up.

**Remote workers.** A second machine can run gates and persona jobs. Gate
dispatch, persona dispatch, drain, bootstrap, and self-update are implemented. The coordinator still owns the queue, ledger,
rebase, and merge. A campaign gate falls back locally when its worker transport fails. A
sentinel transport failure does not. What is not built is federation: a project
host running its own queue and steward, with one conductor and a networked mailbox.
The remote-workers epic stays accepted until that child lands.

The coordinator registry is `nw workers` (`add` with `--ssh`, `bootstrap`,
`list`, `check`, `set`, `on`, `off`, `drain`, `clear-cooldown`, `rm`, `update`).
The worker host answers `nw worker` (`have`, `info`, `ssh-command`, async
`submit` / `attach` / `poll` / `cancel` / `jobs`, `gc`, `update`, `serve`, and
`claude-check` / `cursor-check` / `pi-check`). `add` and `bootstrap` register gate jobs
only; persona dispatch needs `nw workers set NAME --kinds gate,persona`. Setup and the
threat model are in `docs/WORKFLOW.md` (Remote gate worker). `nw gate` runs the same gates
with no campaign.
