---
id: SPEC-0765
title: "Ask for the Cursor key only when something runs on Cursor"
short_title: "No needless key question"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1841
parent: none
kind: feature
---

## Context

ESC-0095 asked the human to unlock `pass:cursor/sdk`, while `agentic.runner` was `claude` and no live
campaign used cursor. The human chose the second option, "switch agentic.runner to claude". It was already
so, nothing changed, and the runner asked the same again one second later (ESC-0101).

## Goals / Non-goals

**Goals**
- A question about the key means that work is held for it.

**Non-goals**
- Resolving the key: it is still tried every tick, and its status is journaled and shown by `nw doctor`.

## Decision

`credentials._transition` files no question about `CURSOR_API_KEY`, and withdraws an open one, while
`runner.cursor_needed` is false: no model set, host default, project setting or live campaign uses cursor.
If that cannot be told, it asks as before. Other variables are asked about as before.

## Alternatives considered

- **Do not resolve the key at all when it is not needed** - a persona run started from the command line
  can still use cursor through the runner.

## Acceptance criteria

- [x] With nothing on cursor a locked key files no question, and an open one is withdrawn.
- [x] When cursor is needed again, the question is asked.

## Test plan

- **Automated tests:** `tests/test_credentials.py`, `tests/test_backend_preflight*.py`: 90 passed.
- **Manual verification:** `cursor_needed` on the live configuration: false.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
