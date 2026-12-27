---
id: SPEC-0771
title: "A spec writer keeps running through a runner restart"
short_title: "Spec writer survives a restart"
status: in-progress
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1860
parent: SPEC-0651
depends_on: [SPEC-0678, SPEC-0750]
kind: feature
---

## Context

When nw's own code changes, the runner waits for the steps it cannot leave behind and then loads the new
code. While it waits for a close or a gate, SPEC-0678 lets spec writers start, because each was thought to
fit in that wait. It does not: a writer takes 8 to 15 minutes, a close 3.

On 2026-12-27 at 08:44 the runner waited for the close of IDEA-1843. A writer for IDEA-1851 started at 08:45.
From 08:47, when the close's gate was green, that writer alone held the restart, for more than 11 minutes,
with five campaigns deferred. The green close was among them.

SPEC-0678 rejected leaving a writer running, because its validation and commit happen in the runner after the
run. SPEC-0750 has since solved the same problem for the conflict resolver.

## Goals / Non-goals

**Goals**
- A spec writer neither holds a restart nor waits for one.

**Non-goals**
- The spec reviewer. It is still in the runner's process; the runner resets the worktree to the commit it
  noted at the start, and it would have to be recorded first.
- Closes, gates and the finishing of a split.

## Decision

The writer becomes detachable the way the resolver is.

## Design

In `src/nightwright/agentic/queue.py`:

- `_submit` gives a `write_spec` task `RunHooks` when the runner is detachable. A detached
  `_do_write_spec` returns at once and leaves the worktree to the live writer. Validating and committing
  is the `collect` phase; the exec waits for it, which takes seconds.
- `_adopt` already handed an open writer to `_do_write_spec` (SPEC-0441). It now passes the hooks, so a second
  restart can leave it running too, and `adopted`: a run that a human moved past is recorded and the worktree
  is not touched, and a stale `index.lock` is cleared.
- The fresh run after a failed session resume (SPEC-0572) keeps the hooks.
- If attaching raises, the writer is killed before the worktree is rolled back.
- `_tick`: `write_spec` is no longer deferred in a drain when the runner is detachable.

## Alternatives considered

- **Start no writer in a drain** - it would wait for the restart instead, and one already running when the
  drain begins would still hold it.

## Acceptance criteria

- [x] A running writer does not hold the restart, and one can start during a drain.
- [x] The next runner attaches to it, commits its spec and goes on to the review, with one run on the ledger;
      also after two restarts.
- [x] An adopted writer whose campaign a human parked is recorded, and its worktree is not touched.
- [x] The worktree is never rolled back under a live writer.
- [ ] (post-merge) A live restart leaves a spec writer running. Check: a `stop` record of `runner.jsonl` with
      reason `code_changed` lists a `spec_writer` run under `detached`, and that run is then adopted and its
      spec committed.

## Test plan

- **Automated tests:** `tests/test_agentic_spec_writer.py` (with a real detached process),
  `tests/test_agentic_reexec.py`, and the related files for adoption, resolver, restart, spec review, sessions
  and queue.
- **Manual verification:** the post-merge check.

### Test record (2026-12-27)

- All the files above: 849 passed.

## Definition of done

- [x] Acceptance criteria all met, but for the post-merge one.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
