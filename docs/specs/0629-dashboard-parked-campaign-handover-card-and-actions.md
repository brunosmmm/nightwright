---
id: SPEC-0629
title: "Dashboard drilldown of a parked campaign: a handover card, resume / abandon / ask actions and folded history"
status: done
owner: user
created: 2026-12-22
updated: 2026-12-22
kind: feature
source_idea: IDEA-1563
depends_on: [SPEC-0429, SPEC-0620, SPEC-0625]
tags: [dashboard]
parent: none
---

## Context

The drilldown of a parked campaign does not answer the three questions its reader has: why did it
stop, whose move is it, and is another try worth it. On IDEA-1160 (parked `loop_exhausted`) the
park block lists 136 findings from every loop, oldest first, ahead of the flow and the timeline.
Only 18 come from the last review. 33 of its 69 runs are 11 consecutive review rounds that all
failed on a usage limit, each shown as its own line. The conductor recorded `wait` ("leave it
parked"), so nothing would ever move it, while the page said the conductor was handling it.

The page also offers no way to act: the human has to find the right `nw queue resume` flags.

## Goals / Non-goals

**Goals**
- A parked campaign opens on a handover card: cause, whose move, the last word, score history.
- Resume and abandon from the page, previewed and confirmed; a free-text question to the conductor.
- Findings of the last review first; older ones and repeated failures folded.

**Non-goals**
- Actions on campaigns that are not parked; priority changes.
- Opening an escalation when a steward defers to the human (a separate idea). The card only
  reports what was recorded.
- The time bar (IDEA-1564).

## Decision

Resume and abandon apply **directly** through `queue.plan_resume` / `apply_resume` and
`plan_abandon` / `apply_abandon` with `by="human"`, as `nw queue resume|abandon --yes` does, behind
a plan token and a confirm step. The human chose this over mailing the conductor: the commands are
exact, work with no conductor running and cannot be misread. The conductor is told by mail
afterwards. Only "Ask the conductor" is mail alone.

## Design

### Server (`dashboard/parked.py`, `dashboard/server.py`)

`POST /api/campaigns/<cid>/plan` and `/apply`, behind the same checks as the escalation routes
(size, JSON, same origin, CSRF, identity), audited as `plan` / `apply` with the campaign and form.
Body by `form` (a field of another form is refused):

- `resume`: `mode` = `continue` (where it parked, loop count kept) | `review` (`REVIEWING`) |
  `fresh` (where it parked, loop count reset); optional `note`, `raise_cap` (finite, above the
  current cap).
- `abandon`: `keep_worktree` (default false).
- `ask`: `text`. `apply` only, no token: it changes no campaign.

`plan` writes nothing and returns `summary`, `effects` and `plan_token`, an HMAC bound to the
caller, the campaign's `updated_at` and park, and the exact request, valid for `PLAN_TTL_S`.
`apply` re-plans first. A campaign no longer parked, or changed since the plan, is a 409. After a
successful write the conductor gets an `info` mail; a mail failure is returned as `mail_error`
and never undoes the write.

### Payload (`dashboard/campaign.py`)

An additive `handover` key, null unless parked: `parked_at`, `owner`, `waits_on`
(`you` | `conductor`), `decision` (the last one recorded since the park), `word` (the newest
steward answer about this campaign since the park), `rounds` (`review_outcome` events: score, pass
score, major, must_fix), `loops`, `loop_max`, `estimated_usd`, `resume_to`, `modes`.
The rules for `waits_on`, `question`, `resume_at` and `last_review` are under As shipped.

### Page (`static/app.js`, `static/app.css`)

When `handover` is present the state block becomes the card, in reading order: title, one sentence
of cause, whose move, the last word, the score strip, the actions, the last review's findings, and
a closed "Other findings" list. The strip draws one column per scored round against the pass
line, with every score written. The ended "Current run" card is hidden.
In the timeline, older loops are closed to their header, and two or more consecutive review rounds
that all errored fold into one line with the count and the error. Colours are SPEC-0620's tokens.

### As shipped

- "Waiting on you" uses `--c-wait`; the abandon buttons are neutral, because SPEC-0620 keeps red
  for failures. The confirm button is filled with `--fg`.
- Older loops start closed only for a parked campaign; every other timeline is unchanged.
  Failed rounds fold in every timeline. A note between two runs of failures splits the fold.
- **The implementer is told what to fix.** The queue drops the implementer's brief at a
  `loop_exhausted` park. A resume from the page to `IMPLEMENTING` therefore puts the park's text in
  the note, ahead of the human's own. `nw queue resume` still has that gap (its own idea).
- **Whose move.** `waits_on` is `queue` when `park.auto` will resume it (with `resume_at`), `you`
  when the park is the human's or the conductor recorded `wait` on a park it did not make itself,
  else `conductor`. The queue's own bookkeeping waits are ignored.
- **Open questions.** `question` carries a live escalation. The card points to it, and both
  previews say that acting withdraws it unanswered.
- **The last review** is `last_review`: the finding keys of the `REVIEWING` visit that holds the
  newest `review_outcome`. Loop numbers are not used, because a resume does not advance them.
- **Apply checks the token and writes under one `store.item_lock`**, so what was previewed is what
  is written. A token that no longer matches is a 409 `changed`.
- Any exception on these routes and the escalation routes is an audited JSON 500. A mail failure
  of any kind is `mail_error`; an `ask` whose line was stored is reported as sent.
- `ask` needs a parked campaign. A resume at or above its cost cap says it will likely stop again.
- After a plan or an apply the focus moves to the preview or the message. Busy buttons are
  `aria-disabled`, never `disabled`, which would drop the focus. An open form is not rebuilt for a
  ticking age.

Test record (2026-12-22): an independent review of the first version raised 14 findings, all
addressed. Nine deliberate breakages of the shipped behaviour are each caught by a test. Manual: a
copy of IDEA-1160 on a scratch server, resume previewed and applied on the copy, checked wide, and
with the 390 px layout and dark colours forced by script (not on a phone).

## Alternatives considered

- **Mail the conductor for every action** - slower, needs a live conductor, and an exact command
  is re-read by a model.
- **Stat tiles** - they show the figures but not whether another loop is worth it.
- **Compute the card in the page** - the mailbox and scores are not in the page's payload.

## Acceptance criteria

- [x] `resume` and `abandon` from the page leave the same campaign state and ledger as the CLI.
- [x] `plan` writes nothing outside `agentic/dashboard/`; `apply` without a valid token is refused.
- [x] A campaign resumed or changed between plan and apply is a 409 and nothing is written.
- [x] Both routes refuse a missing CSRF value, a foreign origin and a non-JSON body.
- [x] `ask` appends one `request` mail from `human` to `conductor`, stamped with the campaign.
- [x] `handover` is null for a campaign that is not parked, and `waits_on` follows the rules under As shipped.
- [x] The page shows only the last review's findings before "Other findings".
- [x] Consecutive all-error review rounds show as one line with their count.
- [x] A reload every 10 s keeps an open form, its text and the focus.

## Test plan

- **Automated tests:** `tests/test_dashboard_parked.py` over real sockets (CLI twin for resume and
  abandon, token, conflict, write checks, mail, payload); `tests/js/parked.test.js` under node for
  the card, forms, findings order and folding.
- **Manual verification:** a copy of IDEA-1160 served from the worktree, checked in a browser at
  desktop and phone width, light and dark; resume applied on the copy only.
- **Regression guard:** affected tests, `tools/dashboard_contrast.py`, `spec_lint`.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated.
