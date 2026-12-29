# Operating the loop (full manual)

The short version is [When it stops](operate.md). This page is the full day-to-day manual: how to start the loop, how to watch it, and what to do
when a campaign stops and asks for you.

## Starting up

```mermaid
flowchart LR
    A["1. Project config<br/><code>nw projects init P --yes</code><br/>.nw/project.yaml"] --> B["2. Runner<br/><code>nw queue run</code><br/>(background)"]
    B --> C["3. Conductor session<br/><code>/nw-conduct</code>"]
    C --> D["4. Steward session<br/><code>/nw-steward</code><br/>(optional, per project)"]
    D --> E["5. Queue work<br/><code>nw queue add SPEC-… --yes</code>"]
```

1. **Describe the project once.** `.nw/project.yaml` lives in the repo and says how to run
   your gates, how to merge (`merge`, `pr` or `draft-pr`) and how to set up a worktree.
   `nw projects init <Project>` prints a starter, `--yes` writes it, and `nw projects config`
   shows the result.
2. **Start the runner.** There is one `nw queue run` per machine; a lease stops a second one.
   The conductor starts it for you if it isn't running. It picks up merged changes to nightwright
   itself by re-executing between ticks, so you never have to restart it after an upgrade.
3. **Open a conductor session.** In Claude Code or Cursor, run `/nw-conduct`, or let
   nightwright start the session with `nw queue conductor-launch` (see below; `--runner cursor`
   for Cursor). It watches the event stream and reacts to every park, merge, failure or stuck
   run using its decision table. It never writes code.
4. **Optionally, a steward per project.** In a session that knows the project, run
   `/nw-steward`, or start one with `nw queue steward-launch <Project>`. The conductor asks it
   project questions over the mailbox. Everything still works without one.
5. **Queue work.** `nw queue add SPEC-0042 --yes` (a dry run without `--yes`). The spec must
   be `accepted`. An `approve` of the current text admits it, and so does a `revise` or
   `split` whose text then changed (`nw spec review SPEC-0042`, once).

### Launching the conductor and stewards

`nw queue conductor-launch` and `nw queue steward-launch PROJECT` start the session for you.
Default is Claude Code: a pinned model and effort, forced context limits (`autocompact`,
output caps), a tool allow/deny list that lets it push `nw/*` branches and open PRs but never
push to `main` or merge a PR, and a session id registered before `claude` starts so the
conductor's cost can be tracked. `--runner cursor` starts `cursor-agent` instead (logged in
with `cursor-agent login`; no `CURSOR_API_KEY`). Cursor has no allow/deny CLI: the launch
passes `--force --trust` and a policy footer. Conductor `--runner cursor|claude` also writes
host `agentic.runner` so unpinned personas follow; steward-launch does not.
`--dry-run` prints the plan (add `--json`) without starting anything; `--resume` restarts the
newest launched session (without `--runner`, it follows that session's stored backend).
Defaults live under `agentic.conductor.launch` (a `steward:` sub-mapping overrides them for
stewards).

!!! warning "Claude launches exit 1 until you configure prices"
    A **Claude** launch is refused when the model has no price, so every conductor session's
    spend can be reported (`nw queue conductor-cost`). Cursor launches skip the USD table.
    nightwright ships no price table: add one to `config.yaml` for Claude. Keys are model-name
    **prefixes** (the longest match wins) and values are dollars per million tokens:

    ```yaml
    agentic:
      conductor:
        prices:
          claude-: {input: 3, output: 15}
    ```

    The error reads `no price for model …; set agentic.conductor.prices.<model-prefix>`.
    Check the numbers against your plan; the same table prices `nw queue conductor-cost`.

## Watching

```bash
nw queue watch            # live dashboard: runner, active panels, waiting, backlog, delivered
nw queue list             # compact table of what's in flight
nw campaign show C        # one campaign: state, counters, cost, last events
nw campaign log C --tail 20
nw campaign runs C        # every persona run: cost, exit, verdict
nw campaign tail C -f     # one run as a live transcript: tool calls, text, cost vs budget
nw campaign tail C --follow-campaign   # every run of C as it comes, until Ctrl-C
nw queue runner-log       # what the runner did, start/stop/crash records
nw queue followers        # who is watching: conductor, stewards, their lag
```

The dashboard shows, for each active campaign, its phase, what it's doing right now (for
example "implementer · sonnet/high · 4m12s / 30m"), its cost against its cap, the last gate
results and the last verdict. Below that come the started work waiting for a slot, the
backlog with what each item waits on, and what was recently delivered.

`nw campaign tail C` reads one persona run (the newest by default; `--run 003` picks one) from
its `runs/<run>/stream.jsonl` capture: each tool call with a one-line summary (`→ Read
src/x.py`, `→ Bash uv run pytest -q`) and its result (`← 12 lines: …`), the agent's text, a
running cost estimate against the run's budget (priced with `agentic.conductor.prices`;
token counts when the model has no price) and the final result. `-f` follows a running run
until it ends; `--follow-campaign` follows the campaign across its runs (a footer when a run
ends, the next run when it starts) until Ctrl-C, as herdr run tabs do; `--raw` prints the
stream-json lines. Runs started before stream capture have no
stream; for them it says so and shows the result. `agentic.stream_runs: false` turns capture
off for new runs.

## When something parks

A park always carries a **reason**, a **detail**, and the **state it resumes to**. The
conductor handles most of them from its table; this is what each one means, and what you or
it would do.

| Reason | What happened | Usual next step |
|---|---|---|
| `cost_cap` | The next run would pass the campaign's dollar cap | Resume once with `--raise-cap` (up to 2× the profile cap) and a note. A second cost park → look at why it's expensive |
| `loop_exhausted` | The fix loop hit `loop_max` without passing. The queue already resumed once, by itself, when the must-fix set was smaller than at the start of the window | This park is the second exhaustion, or the set did not shrink. Do not `--reset-loops` to buy another budget. Rework the spec, or abandon |
| `diverging` | A campaign parked this way before the divergence triager. New trips go to `DIVERGENCE_TRIAGE` instead | A leftover park: the conductor reads the `loop_divergence` evidence and picks continue (`nw queue resume`), rework (`nw queue abandon`, then `/nw-rework`) or escalate |
| `diverging_rework` | The divergence triager compared the blockers with the spec and the spec is the problem | Abandon, then `/nw-rework`. The only resume target is `SPEC_WRITING`; the queue rejects every other target |
| `triage_escalated` | The gate triager couldn't decide twice, or chose escalate | Read the gate log tail. Resume to GATING if it was flaky, with a note if it's a real decision |
| `implementer_blocked` | The implementer reported the spec can't be built as written | Read its blockers. Usually the spec needs a fix: rework it |
| `review_escalated` | The conformance reviewer produced no usable verdict twice | Re-run the review (resume to REVIEWING), or read the diff yourself |
| `spec_write_failed` | The spec writer's output was rejected twice (wrong file, bad front matter, missing section, placeholder, failing generated-file command), it answered `blocked`, or its idea's `:EPIC:` names no epic spec | Read the detail; resume with a `--note` to steer the writer (the idea snapshot is refreshed and the retry count reset), or abandon |
| `spec_review_exhausted` | The spec phase stopped (one review per campaign): the writer's revision did not change the spec (resumes to the writer), the reviewer failed twice or changed the worktree, the worktree had uncommitted tracked changes, or the accept commit failed (these resume to the review) | Read the detail. Resume (add a `--note` to steer the writer), or abandon |
| `spec_review_unavailable` | Legacy park (the spec review is now part of the campaign) | Resume: it goes to the spec review, or to the writer when you give a `--note` |
| `spec_writer_unavailable` | Legacy park of an idea campaign from before the spec writer shipped | Resume: it now runs the writer |
| `rebase_conflict` | Main moved and the branch no longer rebases cleanly | Resolve on the branch, or resume to GATING after main settles. Generated-file conflicts are resolved automatically |
| `base_moving` | Main changed while the close step was merging | Resume; it retries the close on the new main |
| `main_dirty` | Someone left uncommitted changes in the main checkout | The conductor classifies the edit (`nw queue main-dirty-plan`). A trivial edit it commits itself with `nw queue main-dirty-apply --trivial-only --root <root>`, mails the owner and resumes the campaign: nothing for you to do. Anything else it escalates once with the exact commands (the same verb without the flag, which you or a steward run, saves the edits to a `wip/main-dirty-*` branch in a worktree, restores main and leaves the branch for you to inspect); run them, then answer the escalation and it resumes the campaign. Never edit the main checkout while the loop runs |
| `main_not_on_base` | The main checkout isn't on the base branch | Switch it back, then resume |
| `gates_failed` | A merge request (`nw queue merge`) failed its re-gate; its branch is left rebased onto main | Tell the requester; once the branch is fixed, resume |
| `worktree_dirty` | A merge request's worktree has uncommitted or untracked changes (nothing is committed for the requester) | Commit or stash them, then resume |
| `human_decision` | The conductor escalated a decision to you (`nw queue escalate`): the detail starts with the `ESC-NNNN` id and the question | `nw escalations show ESC-NNNN`. If it resolves without you, `nw escalations withdraw` it and resume the campaign |
| `not_docs_only` | A `nw queue merge --docs-only` request changes a path outside `merge.docs_only_paths` (checked again after the rebase); no gate has covered it | A resume would park again: `nw queue abandon <id> --yes` (the worktree and branch are kept), then `nw queue merge <branch> --yes` without `--docs-only` |
| `regenerate_failed` | After the rebase, a `merge.regenerate` command failed, or it left undeclared files changed; nothing was merged and the worktree is back at HEAD | Read the detail, fix the command or the source it reads, then `nw queue resume <id>` (back to `CLOSING`) |
| `gate_timeout` | Gates timed out on three consecutive runs, two of them serialized re-gates; no fix loop was spent | Likely machine load or a `timeout_s` that is too low: raise it or wait for the load to drop, then `nw queue resume <id>` (re-gates alone, first) |
| `gate_oom` | A gate, or a process it started, was killed for memory inside its Slurm job twice, the second time with 1.5x memory (SPEC-0515, SPEC-0982); no fix loop was spent. When the second run names failing tests the campaign goes to triage instead. A gate that ran on this machine parks the same way after two kills, and the detail names the local limit | Worker: raise the gate's `resources.mem` in `.nw/project.yaml` (the park detail suggests a value). This machine: fix what grows, or raise `agentic.local_memory_max`. Then `nw queue resume <id>` (fresh OOM budget) |
| `restart` | `nw queue restart` parked an in-process step (open / gate / close) across the runner restart and did not get to resume it: the restart crashed or was interrupted | `nw queue restart --continue --yes` resumes it in priority order and starts the runner; `nw queue resume <id>` also works |
| `fixforward_weakens` | A red-base fix-forward campaign deleted, skipped, xfailed or importorskipped a test, or removed test functions; its close refused the diff before any gate ran | Nothing: the queue counts it a failed attempt, abandons it and, with the project's `repair` on, opens the next fix or the revert (with repair off it asks you again) |
| `revert_conflict` | The queue's revert of the culprit merge of a red episode conflicted outside the generated files | Nothing: the queue escalates the episode once; answer that escalation |
| `spec_status` | Close failed only because the spec is not `done` (`spec-dod`). No other gate ran | Mark the spec done, or record the waiver, then resume. The only resume target is `CLOSING`; every other target is rejected |
| `round_budget` | A cursor campaign used its review-round budget (`2 × loop_max` review-driven implement rounds). A resume to implement, review or close does not zero the count | The only resume target is `SPEC_WRITING`, which resets the count (a rewritten spec is a new design basis), or abandon. Every other target is rejected and no flag raises the budget |
| `apply_error` | Applying a finished step's result raised (a bug in nightwright, SPEC-0484). Only this campaign parked; its runs are closed so a restart does not re-apply them. The detail holds the exception | Read `nw queue runner-log --tail 30` (`apply_error` carries the traceback). Resume once after the fix lands; a second `apply_error` with the same detail is a bug report, not a retry |
| `judgement_undone` | A person undid an applied park judgement (`nw queue undo-judgement`) and something besides the ledger had changed since it was applied (SPEC-0719) | Resume. The only resume target is `GATING`, so the change is gated and reviewed before close; abandon also works |
| `open_failed` | Creating the worktree or a step failed unexpectedly | Read the detail and retry once; if it fails again, investigate |
| `gh_failed` | Opening the PR (`pr` / `draft-pr` policy) failed | Check `gh auth`, then resume |
| `config_invalid` | `.nw/project.yaml` didn't load | Fix the config. The campaign resumes **by itself** once it loads |
| `human` | Someone ran `nw queue park` | Resume when you're ready |

```bash
nw queue resume C --note "the flaky test is test_x; retry" --yes   # back to its resume state
nw queue resume C --to GATING --yes                                # pick the state explicitly
nw queue resume C --raise-cap 15 --note "large but legitimate" --yes
nw queue resume C --reset-loops --yes                              # after transient failures
nw queue abandon C --yes                                           # give up; removes the worktree
nw queue gc                                                        # list leftover worktrees/merged branches of finished campaigns; --yes removes them (with their ignored files)
```

Every queue write (`add`, `resume`, `park`, `abandon`, `gc`, `prioritize`) is a dry run until you
add `--yes`. A resumed campaign goes straight back to work if a slot is free, or to **WAITING** (first in
line) if not.

## When the base turns red

The full-suite sentinel runs the project's close gates on the base branch. When it is red the
queue records the **red episode**, holds every other close of the project in CLOSING and reports
it to you. A green run of the episode's source (the sentinel, or the cadence job that opened it) closes the
episode and releases the held merges; `nw queue sentinel run --project P` runs that source by hand.

By default the queue changes nothing to repair it: **automatic repair is off** for every project.
It asks you once, saying that nobody is working on it, and the hold reason and the dashboard say the
same. You can turn it on per project in `config.yaml` (the key is the registered project name):

```yaml
agentic:
  red_main:
    projects:
      Meta-Tools: {repair: true, revert: true}
```

- `repair: true` lets the queue open a priority-1 `fixforward` campaign briefed with the failing
  tests and the merges since the last green.
- `revert: true` also lets it revert the culprit merge after the fix attempts fail. It does nothing
  without `repair`, and a global `agentic.red_main.revert: false` still forbids every revert.
- With repair off, `resume-fix --yes` asks for **one** repair attempt. If that fails, the queue
  asks again; it never reverts. Turning repair on or off during an open episode replaces the
  question filed under the other setting.

```bash
nw queue sentinel status --project P            # the episode: failing tests, merges, fixes, repair
nw queue merge my-fix --fixes-red --yes         # land a hand-made fix (full suite, not held)
nw queue sentinel resume-fix --project P --yes  # repair off: one attempt; on: one more attempt
nw queue sentinel clear --project P             # accept red for now: closes the episode
```

`agentic.red_main.enabled: false` turns this off (the sentinel escalates per red sha instead).

## Questions for you: escalations

When the conductor meets a decision it must not make, it escalates: the campaign parks as
`human_decision` and an `ESC-NNNN` record holds the question, the options and a
recommendation.

```bash
nw escalations list                          # open and unapplied (--all, --unapplied, --json)
nw escalations show ESC-0001                 # question, options, recommendation, facts
nw escalations answer ESC-0001 --choose 2 --yes        # an option, by number or label
nw escalations answer ESC-0001 --text "use the old API" --yes
nw escalations answer ESC-0001 --waive <finding-id> --reason "…" --yes   # override a review finding
nw escalations applied ESC-0001 --result "…" --yes     # no campaign: record what was done
nw escalations withdraw ESC-0001 --reason "…" --yes
```

`answer` is a dry run without `--yes`. It records the answer and wakes the conductor, which
applies it; the campaign stays parked until then. `--waive` and `--attest` (with `--reason`)
override review findings or mark an unmet acceptance criterion as met.

`show` says whether the answer counts as yours (`human decision: yes|no`) and where it came from.
The agents act on an answer that counts without asking you again.

A question without a campaign (`nw queue escalate` with no campaign id) names one **carrier**,
who carries out the answer: the steward that asked, else the conductor, or the one given with
`--carrier conductor|steward:<Project>` (the steward of the record's project). Once answered it
shows as `answered, not yet applied` in `nw escalations list` and on the dashboard's Home page,
until the carrier (or you) records the result with `nw escalations applied` (a dry run without
`--yes`). While it is unapplied the queue mails the carrier again every
`agentic.escalations.apply_remind_s` seconds (default 1800; 0 disables). It never reminds you.

The conductor applies every answer on a campaign, whoever asked (`carried out by: conductor`).
Such a record is unapplied while the campaign stays parked `human_decision` on it (and you do not
hold it), and the conductor is reminded every `agentic.escalations.park_apply_remind_s` seconds
(default 300; 0 disables). Moving the campaign ends this with nothing to record;
`nw escalations applied` is for an answer that leaves it parked.

`--json` without `--all` or `--unapplied` still lists only the open records.

## Costs and profiles

A **profile** sets how many slots run at once, how many fix loops are allowed, the timeout
per run, and each persona's model and budget. The builtin profiles are `balanced` (the
default), `frugal` and `thorough`. `nw queue add … --profile thorough` picks one per campaign.
Every run's cost is charged to its campaign and shown in `nw queue watch` and
`nw campaign runs`.

## Working outside the queue

Not everything has to go through the queue. To build something by hand:
1. Work on a **branch in its own worktree** (`git worktree add -b my-change../nw-my-change
   main`). Never edit the main checkout in place, because it is the runner's code and the
   merge target.
2. Commit, run the tests, keep the spec truthful.
3. Ask the conductor to merge it: `nw mailbox send --to conductor --kind request "please
   merge branch my-change …"`. It holds the merge until no campaign is closing, so it never
   pulls main out from under one.

## The conductor and stewards

- **The conductor** (`/nw-conduct`) is woken by events and works through a fixed decision
  table. It does quick reads and writes itself, and sends anything slow (investigating a
  stuck run, reading a diff) to background helpers, so it never blocks. It sends a periodic
  digest of what's blocked, stuck or waiting on a decision.
- **A steward** (`/nw-steward`) is a session that knows one project. It answers the
  conductor's project questions and relays your requests for that project to the conductor.
  It never edits a campaign's worktree.
- **You** talk to either. Requests that change the queue end up with the conductor, so one
  place decides.
