---
id: SPEC-0967
title: A queued item stores the real main checkout
short_title: "Queue from a worktree"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2338
parent: SPEC-0865
depends_on: [SPEC-0233]
---

## Context

On 2026-12-29 MERGE-20261229-80ae parked with `main_not_on_base`: "main checkout is on 'nwperf/final', not 'main'". The
main checkout was on `main` all the time. The merge had been requested with the `nw` of a linked worktree. For nw's own
project, `project_config` takes the checkout the running `nw` comes from as `_root`, so the campaign stored that worktree
as its main checkout and got its own worktree below it.

## Goals / Non-goals

**Goals**
- An item queued from any worktree stores the repository's main checkout and gets its worktree in the usual place.

**Non-goals**
- `project_config` and `project_root`: other commands run in a worktree are meant to read that worktree.

## Decision

The three plans that create a campaign take the main checkout from git, whatever checkout `nw` runs from.

## Design

- `agentic/gitops.py`, `main_checkout(path)`: the first entry of `git worktree list`; `path` itself outside a repository
  or when the repository is bare.
- `agentic/queue.py`: `plan_add`, `plan_merge` and `plan_add_idea` use it on `_root`.

## Alternatives considered

- **Refuse the request** - the right checkout is known, so there is nothing to ask for.

## Acceptance criteria

- [x] A merge request, a spec and an idea queued while `_root` is a linked worktree store the main checkout.
- [x] The campaign's own worktree goes where it goes when queued from the main checkout.
- [x] Outside a repository and with a bare one, the root stays as given.

## Test plan

- `tests/test_agentic_queue_merge.py`: `test_plan_from_a_linked_worktree_uses_the_main_checkout`,
  `test_the_main_checkout_of_a_path`.
- `tests/test_agentic_idea_campaign.py`: `test_plans_from_a_linked_worktree_use_the_main_checkout`.

## Definition of done

- [x] Acceptance criteria met
- [x] Test plan executed
- [x] Spec reflects what shipped
- [x] Ledger regenerated
- [x] Lint green
