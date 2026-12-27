---
id: SPEC-0756
title: "The queue pauses on Claude's 5-hour limit until the reset it names, and no step spends a retry on it"
short_title: "Pause on Claude's limit until its reset"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1826
parent: none
kind: feature
---

## Context

On 2026-12-27 at 04:56 the claude CLI started to answer every run with
`You've hit your 5-hour limit · resets 5:20am (America/New_York)`. SPEC-0468 has a host-wide pause for
an account that is out of usage, but it knew only Cursor's wordings, so it never started:

- IDEA-1823 / SPEC-0754: the implementer was cut off, the half-done work went to the gates as
  "implemented", and the triager failed twice. Parked.
- IDEA-1810 / SPEC-0751: the fix run was cut off and also counted as "implemented" (it had just
  committed the fix), then three reviewers failed three times each. Parked.

The conductor resumed both by hand after the reset.

## Goals / Non-goals

**Goals**
- The pause starts on the claude CLI's wordings and ends at the reset time they name.
- A step that the limit cuts off stays where it is, keeps its brief and spends no retry.

**Non-goals**
- A limit of one model ("You've hit your Opus limit"): the other models still answer, so it does not
  pause the host and is handled as before.
- Noticing that a limit was lifted early. Deleting `usage-pause.json` in the agentic data directory
  ends a pause.

## Decision

Extend the existing pause instead of adding a second mechanism.

## Design

In `agentic/persona_gate.py`:

- `is_usage_exhausted` also accepts the account-limit wordings that `is_rate_limit` already
  excludes. The message must be one line of at most `LIMIT_MESSAGE_MAX` (300) characters from a run
  that did not time out, so an agent's own text about limits is not one.
- `reset_at` reads `resets 5:20am (<zone>)` (the next such time; without a zone, local time) and
  `limit reached|<epoch>`, plus a margin of 60 s. A reset more than 6 h away, such as a weekly
  limit, gives none, and the pause is then the 15 minutes of SPEC-0468, repeated while it lasts.
- `note_usage(result=...)` pauses until then. `every: true` in the pause file marks one that holds spec
  reviews as well: the claude account's, or one a spec review ran into. Spec reviews are outside the
  dispatch gate, and another account's pause still leaves them alone.

In `agentic/queue.py`, a run cut off by the limit leaves its step in place with the reason
`usage_paused` for `implement` (its commit and `pending_brief` are kept), `resolve`, `divergence`,
`write_spec` and `spec_review`, as for `triage` and `review` before. A cut-off spec writer's leftover
files are treated as after a failed attempt (`spec_write.cut_off`).

`events._TRANSIENT_MARKERS` knows the wordings, so `run_failed` says `transient: true`.

## Alternatives considered

- **Resume parked items at the reset** - they would still have lost their place and their retries, and
  a cut-off implementer would still pass as done.
- **Probe the account** - each probe costs a run; the message already names the time.

## Acceptance criteria

- [x] The claude wordings of an account limit count as out of usage; a limit of one model, an API rate
      limit, a timed-out run and a report that quotes the message do not.
- [x] The pause ends 60 s after the named reset, and lasts 15 minutes when none within 6 h is named.
- [x] A cut-off implementer stays in IMPLEMENTING with its commit and brief.
- [x] A cut-off triage, divergence, resolve, spec write and spec review stay in place, repeatedly,
      and spend no retry.
- [x] The claude account's pause holds spec reviews; another account's does not.

## Test plan

- **Automated tests:** `tests/test_thrash_brakes.py` covers every criterion.
- **Affected existing tests:** `tests/test_remote_persona_limits.py`,
  `tests/test_backend_preflight_extend.py`, `tests/test_agentic_queue.py`,
  `tests/test_agentic_spec_review_loop.py`.
- **Manual verification:** run the recognition on the recorded results of the runs that failed on
  2026-12-27.

### Test record (2026-12-27)

- `test_thrash_brakes`, `test_remote_persona_limits`, `test_backend_preflight_extend` and all
  `test_agentic_queue*`, spec review and spec writer files: 1095 passed.
- On the recorded results of IDEA-1810, IDEA-1813 and IDEA-1823, the 15 failed runs of that night are
  all recognized, with the pause ending at 05:21.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
