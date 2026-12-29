---
id: SPEC-0905
title: The start check asks only for the Pi providers in use
short_title: "Start check: providers in use"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2272
parent: SPEC-0865
depends_on: [SPEC-0465, SPEC-0891]
---

## Context

When the runner starts, it checks the sign-ins of the providers Pi may use. On 2026-12-29 the first item was pinned to
the `gpt` model set (SPEC-0891) on a host that otherwise uses Claude. At the next restart the check also asked for
`anthropic` in Pi, which nothing used, and put ESC-0153 before the human: give Pi an Anthropic API key or change the
backend. The item itself ran on `openai` without a problem. The question would have come back at every restart.

`pi_map.probe_providers` added the host's own Pi map, whose default is `anthropic`, whenever the host's model set does not
use Pi, whatever the reason for the check was.

## Goals / Non-goals

**Goals**
- The check names only providers that a run would use.

**Non-goals**
- The checks before a single run and at the queue's gate, which already look at that run's own provider.

## Decision

The host's Pi map counts only where a run without a model set would use Pi: the host's runner or a project's runner is
`pi`, or an item is pinned to `pi`. An item with a model set adds that set's providers and nothing else. When nothing uses
Pi, the answer stays the host's map, as a worker's own `pi-check` expects.

## Design

`agentic/pi_map.py`, `probe_providers`: the condition above, a `continue` after an item's model set, and the host's map
for an item pinned to `pi` even before it has a worktree. Callers (the start check, `nw doctor`, `nw workers check`, the
worker's `pi-check`, the queue's gate) are unchanged.

## Alternatives considered

- **Leave out `anthropic` in the start check** - hides the fault on a host that does run Claude models through Pi with an
  API key.

## Acceptance criteria

- [x] With the host on Claude and one live item on the `gpt` set, the providers are `openai` alone.
- [x] In that state the start check files no question, also when `anthropic` in Pi would fail.
- [x] An item, a project or the host on `pi` without a model set still gets the host's map checked.

## Test plan

- `tests/test_pi_providers.py`: `test_one_gpt_item_does_not_make_the_host_need_anthropic`,
  `test_the_start_check_is_quiet_for_a_gpt_item`, `test_a_run_in_pi_without_a_set_still_needs_the_hosts_map`.
- Existing: `test_model_sets.py`, `test_backend_preflight_extend.py`, `test_remote_personas.py`,
  `test_runner_selfheal.py`, `test_pi_runner.py`, `test_doctor.py`.

## Definition of done

- [x] Acceptance criteria met
- [x] Test plan executed
- [x] Spec reflects what shipped
- [x] Ledger regenerated
- [x] Lint green
