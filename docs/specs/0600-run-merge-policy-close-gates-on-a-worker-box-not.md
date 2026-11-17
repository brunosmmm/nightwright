---
id: SPEC-0600
title: "Run merge-policy close gates on a worker box, bound to the commit that merges"
status: proposed
owner: user
kind: feature
created: 2026-11-16
source_idea: IDEA-1461
tags: [agentic, remote, workers, close, gates]
depends_on: [SPEC-0338, SPEC-0341, SPEC-0346]
---

## Context

A close re-gates the rebased tree before it lands. With `policy == "merge"` the close
then merges the campaign branch into the base branch on the coordinator, and
`close.py` (the `G.run_all(..., tier="close", local=(policy == "merge"))` call at
`src/nightwright/agentic/close.py:1093`) forces that re-gate to run on the coordinator. The
rule comes from [SPEC-0346](./0346-remote-workers-integration-suite.md) (its
"credentials and merge locality" case: the merge follows a coordinator re-gate, a `gate`
event with no `worker` key) and from [SPEC-0310](./0310-remote-workers-run-gates-persona-runs-and.md)
("rebase, re-gate and merge stay on the coordinator"). `pr` and `draft-pr` closes push and
open a PR instead of merging, so their close gates already go to a worker.

The rule bought one thing: the merge decision is provably tied to a gate run on the exact
code that merges. The price is that every merge-policy close runs its heavy suites on the
desk machine, competes with the human's work for its gate slots, and depends on the
coordinator's `PATH` and toolchain. The worker box exists for exactly this load.

What a worker run already gives us: the gate job bundles one commit
(`remote_gates.commit_under_test`, SPEC-0368) and the `gate` event already records the
`head` and `tree` the run gated (`gates.as_payload`, SPEC-0359). `nw workers check` already
detects a worker whose `build_id` differs from the coordinator's
(`workers.py`, "worker stale"), but only as a warning at check time; nothing checks it when a
job is dispatched. So the local-only rule can be relaxed safely only if the same guarantee is
rebuilt from verifiable facts instead of from "it ran here".

## Goals / Non-goals

**Goals**
- A merge-policy close gate runs on a worker when, and only when, three conditions hold:
  1. the job runs on the exact rebased commit that will be merged;
  2. the worker's `build_id` equals the coordinator's;
  3. the recorded result is bound to that commit's sha, and the merge step verifies the
     binding before it merges.
- When any condition fails, or the worker is stale or unreachable, the close gate runs on
  the coordinator exactly as today, and the `gate` event says why.
- The merge decision stays provably tied to a gate run on the merged code: the ledger holds
  the sha, tree, worker and build id of the gate run the merge relied on.

**Non-goals**
- Moving the rebase, the conflict handling, the merge or the push to a worker. They stay on
  the coordinator.
- Adding a second coordinator re-gate after a worker gate (the point is to avoid it).
- Changing `pr` / `draft-pr` close placement, the loop's GATING step, or loop-green reuse
  ([SPEC-0359](./0359-close-tier-reuse-of-a-green-loop-gate-with-a-full.md) semantics are untouched).
- Re-dispatching a refused close gate to a second worker; a refusal falls back to the
  coordinator (a later spec can add the retry).
- Changing how a stale worker is repaired (`nw workers bootstrap --reinstall` /
  `nw workers update` stay the only way).

## Decision

Supersede the merge-locality rule of SPEC-0346 (and the matching sentence in SPEC-0310)
with this spec. SPEC-0346 stays `done`: it is a test suite whose other cases still hold, so
it is not marked `superseded`; the case it names "credentials and merge locality" is
rewritten by this spec's implementation to the conditions below.

A close that will merge locally dispatches its gates through the normal remote path
(`local=False`) with a *merge-bound* job. The job is accepted only if the worker proves
the build id and echoes the commit sha it gated; the coordinator accepts the result only if
the echoed sha and tree equal the rebased `HEAD`; the merge step then refuses any gate result
whose recorded `head` is not the `HEAD` it is about to merge. Every failure of those checks,
and every stale or unreachable worker, falls back to a coordinator run of the same gates
(the existing SPEC-0338 fallback), never to a merge on an unbound result. The switch
`agentic.workers.close_on_worker` (default `true`) restores the old behaviour when set to
`false`; with no workers registered, nothing changes.

## Design

**1. Placement (`close.py`, `remote_gates.py`).** `close.py:1093` stops passing
`local=(policy == "merge")`. It passes `local=(policy == "merge" and not
G.close_on_worker(cfg))` and, for a merge policy, `bind_commit=rebased_head`, where
`rebased_head = git.rev_parse(worktree)` taken after the rebase and fix-forward steps and
after the worktree is clean (step 5 starts only then). `run_all` threads `bind_commit` to
`remote_gates.prepare/cut` and to retry/adoption (a close job is never adopted, SPEC-0341,
so only the first dispatch matters). `agentic.workers.close_on_worker` is read like
`remote_gates.settings`; anything but a boolean is `true`.

**2. Condition 1, exact commit.** In `remote_gates.cut`, when `bind_commit` is set:
`commit_under_test(worktree)` must equal `bind_commit`. A dirty tree makes it a stash commit
and an unexpected HEAD makes it a different sha; either raises `RemoteFailure("bind",
...)` with `cooldown=False` (the worker did nothing wrong) and the run goes local with
placement reason `close_unbound`. The job header sets `commit = bind_commit` and
`payload.bind = {"commit": <sha>, "tree": <tree sha>, "build_id": <coordinator build_id>}`.
A merge-bound header omits `payload.writes_ok` (SPEC-0506): a gate that wrote files during
the run would leave the merged tree different from the gated one, so such a run takes the
existing `tree` failure and re-runs locally.

**3. Condition 2, build id.** The coordinator's `buildid.local()` is the reference. If it is
empty or unavailable, a merge-bound job is not placed (local, reason `build_mismatch`,
detail `coordinator build id unknown`): fail closed. On the worker (`worker.py`, the gate-job
handler), a header with `payload.bind` is refused before any bundle is unpacked or gate runs
when the worker's own `buildid.local()` differs, with error code `build_mismatch` and both
ids in the message. The worker also writes its own `build_id` into the gate result frame.
The coordinator, on receiving a bound result, checks the echoed `build_id` against its own
(this covers an older worker that ignores `payload.bind`: it echoes no `build_id`, which
counts as a mismatch). A `build_mismatch` refusal raises `RemoteFailure("build", ...)` *with*
cooldown, so the stale worker is skipped by later placements until the cooldown ends, and
`rejection_notice` names it with the existing `nw workers bootstrap ... --reinstall` hint.

**4. Condition 3, binding.** The result frame of a bound job carries `commit` (the sha the
worker checked out) and `tree` (`<commit>^{tree}`). The coordinator requires
`frame.commit == bind.commit` and `frame.tree == git rev-parse <bind.commit>^{tree}`;
otherwise the result is discarded (`RemoteFailure("bind", ...)`, with cooldown, because a
worker that gated another commit is faulty) and the run goes local.
The `gate` event of an accepted run already carries `head`, `tree` and `worker`; it gains
`build_id` (the worker's, as verified) and `bound: true`. For a local fallback the event
carries the `placement` block with the reason, as today.

**5. The merge step verifies, it does not trust.** Just before the merge at
`close.py:1171`, `_gate_binds_merge(gate_run, worktree)` checks that the run it relied on has
`head == git rev-parse HEAD` and `tree == git rev-parse HEAD^{tree}`, and, when
`gate_run.worker` is set, that the run's `build_id` equals `buildid.local()`. A gate result
reused from the loop (SPEC-0359) is already tree-bound and is accepted by tree equality as
today. If the check fails (HEAD moved since the gate, for example by a snapshot or a
regenerated file), the close does not merge on that result: it runs the close gates locally
on the current `HEAD` once, and a green local run, which binds by construction, proceeds; a
red one parks as any red close gate does. The `merge` event gains `gate_head`
(the sha the relied-on gate gated) and `gate_worker` (its worker id, or `null` when local),
so the ledger ties each merge to a gate run on that code.

**6. Fallback matrix.** Placement is decided per close, never remembered:

| Situation | Result | `placement.reason` |
|---|---|---|
| `close_on_worker: false`, or no enabled worker | coordinator run, as today | `requested_local` / `no_placeable_worker` |
| tree dirty or HEAD differs from the rebased sha | coordinator run | `close_unbound` (new) |
| worker `build_id` differs, absent, or coordinator's unknown | coordinator run; worker on cooldown | `build_mismatch` (new) |
| worker stale: `payload.bind` refused or result echoed no `build_id` | same as above | `build_mismatch` |
| worker unreachable, transport failure, lease lost | coordinator run (SPEC-0338/0342 fallback) | `transport` / `retries_exhausted` |
| the gates wrote files on the worker | coordinator run (SPEC-0506 `tree`) | `tree` |
| result sha or tree differs from the rebased commit | result discarded, coordinator run | `close_unbound` |

`LOCAL_REASONS` (`gates.py:105`) gains `close_unbound` and `build_mismatch`;
`nw campaign export` and the placement display list them like the others. A fallback
costs one wasted dispatch at most; it never blocks or parks a close.

**7. Docs and the superseded rule.** The comment above `close.py:1089` (SPEC-0346 note) is
rewritten to point at this spec. `docs/` gets a short note on the page that describes
workers, naming the three conditions, the switch and the fallback table.

## Alternatives considered

- **Keep the coordinator re-gate after a worker gate.** Safe, but it keeps the heavy suite on
  the desk machine, which is the whole problem.
- **Bind only on the sha, not the build id.** The sha proves what was tested, not what tested
  it; a stale worker with an older gate runner or toolchain could pass a gate the current
  build would fail. The build id is cheap to check and closes that.
- **Trust the worker's `ok` and skip the merge-time check.** A gate that ran on commit A while
  the merge lands commit B (a snapshot between gate and merge) would merge unverified code.
  The merge step re-checks the binding at the last moment.
- **Retry a refused close on another worker.** Useful but adds placement state to the most
  sensitive step; left to a follow-up.
- **Supersede SPEC-0346 wholesale.** It is mostly a test suite for unrelated behaviour
  (killed workers, restarts, forged events); marking it superseded would hide that
  coverage from the ledger.

## Acceptance criteria

- [ ] With one enabled worker whose `build_id` equals the coordinator's and a clean rebased
      worktree, a `policy: merge` close runs its close gates on that worker: the `gate` event
      has `worker`, `head` equal to the merged commit, `tree`, `build_id` and `bound: true`,
      and no coordinator `gate` event follows it before the `merge` event.
- [ ] `agentic.workers.close_on_worker: false` (and a registry with no enabled worker)
      keeps the previous behaviour: the close gate runs on the coordinator and its event has
      no `worker` key.
- [ ] The job header of a merge-bound close has `commit` equal to the rebased `HEAD`, and
      `payload.bind` with `commit`, `tree` and the coordinator's `build_id`, and no
      `payload.writes_ok`.
- [ ] If the worktree is dirty or `commit_under_test` differs from the rebased `HEAD`, no job
      is sent, the gates run on the coordinator, and the `gate` event has
      `placement.reason == "close_unbound"`.
- [ ] A worker whose `build_id` differs refuses a bound job before any gate runs
      (`build_mismatch`, both ids in the message), the close gates run on the coordinator
      (`placement.reason == "build_mismatch"`), the worker is on cooldown, and the notice names
      `nw workers bootstrap ... --reinstall`.
- [ ] A worker that echoes no `build_id` (an old worker) is treated as a mismatch; an unknown
      coordinator build id places no merge-bound job.
- [ ] An unreachable worker, a transport failure or a lost lease makes the close gates run on
      the coordinator with the existing placement reason, and the close still merges when
      that run is green.
- [ ] A result whose echoed `commit` or `tree` differs from the rebased commit is discarded,
      nothing from it is recorded as a passing gate, and the gates run on the coordinator.
- [ ] Gates that wrote files on the worker re-run on the coordinator (`placement.reason ==
      "tree"`).
- [ ] The merge step does not merge on a gate result whose `head`/`tree` differ from the
      current `HEAD` (or whose worker `build_id` differs): it re-gates locally once and merges
      only on green; on red the close parks.
- [ ] The `merge` event has `gate_head` and `gate_worker`; for a worker-gated merge,
      `gate_head` equals the merged commit's sha.
- [ ] `pr` and `draft-pr` closes and the loop's GATING step place gates exactly as before.
- [ ] The SPEC-0346 "credentials and merge locality" case in
      `tests/test_remote_workers_integration.py` is updated to the new rule: the merge
      happens on the coordinator and follows a worker gate bound to the merged sha, with no
      coordinator re-gate; the other SPEC-0346 cases still pass.
- [ ] The comment at `close.py:1089` and the workers docs page describe the three conditions,
      the switch and the fallback table.
- [ ] `python3 tools/spec_lint.py` exits 0.

## Test plan

- **Automated tests**
  - `tests/test_agentic_close.py` (module marker already `pytestmark = pytest.mark.fast`;
    no second tier): `close_on_worker` on/off and `policy` merge vs `pr` pass the expected
    `local` and `bind_commit` to `G.run_all` (stubbed); `_gate_binds_merge` accepts a matching
    `head`/`tree`/`build_id`, rejects each mismatch, and the close then re-gates locally once;
    the `merge` event carries `gate_head` and `gate_worker`.
  - `tests/test_remote_gates.py` (module marker already `pytestmark = pytest.mark.remote`):
    on the loopback worker, a bound job header has the right `commit`/`bind` and no
    `writes_ok`; dirty tree and wrong `commit_under_test` give `close_unbound` with no job
    sent; a worker with a patched `build_id` refuses (`build_mismatch`), goes on cooldown and
    the run is local; a worker that omits `build_id` and one that echoes another `commit` or
    `tree` are rejected; an unreachable worker falls back locally; a gate that writes files
    gives `tree`. Waits use `tests/waits.py`, never a fixed sleep.
  - `tests/test_remote_workers_integration.py` (module marker already
    `pytestmark = pytest.mark.remote`): the whole-campaign merge case is rewritten as in the
    acceptance criteria (worker gate event with `head` == merged sha, then the merge, no
    local `gate` event between); a variant with a stale worker merges after a coordinator
    gate. Other cases unchanged.
  - Extending these three modules adds no new speed-tier marker. If a new `tests/test_*.py`
    module proves necessary, it carries exactly one module-level `pytestmark =
    pytest.mark.<tier>` chosen by the SPEC-0490 taxonomy. When `tools/test_tiers.py` exists,
    `python3 tools/test_tiers.py --check` must exit 0.
  - Run while iterating with `python3 tools/affected_tests.py --run uv run pytest -q` plus
    the three files above.
- **Manual verification** (a real worker, not the loopback fake): on the human's second
  machine, `nw workers check` shows build ids equal; close a throwaway `policy: merge`
  campaign and confirm from `nw campaign export` and the ledger that the close `gate` event
  has `worker`, `head` equal to the merged commit and `build_id`, and the `merge` event's
  `gate_head` matches. Then make the worker stale (skip its update), close another throwaway
  campaign, and confirm the gates ran locally with `placement.reason == "build_mismatch"` and
  the notice with the reinstall hint, and that the close still merged.
- **Regression guard:** with `close_on_worker: false` and with no `workers.json`, the
  no-workers golden (`tests/data/remote_workers/no_workers_golden.json`) is unchanged;
  `pr`/`draft-pr` close placement tests are unchanged; `python3 tools/spec_lint.py` exits 0.

## Rollout / migration

1. Ship the worker side first (`payload.bind` handling, `build_id` and `commit`/`tree` in the
   result frame). It is backward compatible: a header without `payload.bind` behaves as before.
2. Ship the coordinator side with `close_on_worker` default `true`. A worker that was not
   updated yet answers without `build_id`, so merge closes fall back to the coordinator with
   `build_mismatch` until `nw workers update` has run; nothing merges unbound in between.
3. Run `nw workers update` on every worker, then confirm one real close per the manual step.
4. Roll back with `agentic.workers.close_on_worker: false`; no data migration is needed (the
   new event fields are additive).

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; affected automated tests pass; manual steps performed and noted.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

- None. Retrying a refused close on a second worker is deferred by decision (see Non-goals).
