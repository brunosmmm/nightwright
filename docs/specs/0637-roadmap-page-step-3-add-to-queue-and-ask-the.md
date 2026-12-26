---
id: SPEC-0637
title: "Roadmap page step 3: Add to queue, and Ask the conductor to check and close, with preview and confirm"
status: done
owner: user
created: 2026-12-23
updated: 2026-12-23
milestone: "M9: agentic workflow"
kind: feature
tags: [agentic, dashboard, observability, queue]
source_idea: IDEA-1572
depends_on: [SPEC-0635, SPEC-0636, SPEC-0629]
parent: none
---

## Context

This is the last of three steps of the approved `#/roadmap` redesign.
[SPEC-0635](./0635-roadmap-page-step-2-rows-open-in-place-to-show.md) drew the list of unfinished
specs and [SPEC-0636](./0636-roadmap-page-rows-open-in-place-refreshes-keep.md) made its rows open
in place. An opened row offers nothing to do. To queue a spec the human has to run `nw queue add`.
A spec whose boxes are all ticked, or an epic whose parts are all finished, stays listed until
somebody runs `/nw-verify` on it.

[SPEC-0629](./0629-dashboard-parked-campaign-handover-card-and-actions.md) set the pattern for
acting from the dashboard: a plan that writes nothing, a plan token, a confirm step, and the same
checks again on apply.

Note (2026-12-23): the page layout of this spec was replaced by SPEC-0638.

## Goals / Non-goals

**Goals**
- An opened row offers **Add to queue** when the spec can really be queued.
- An opened row offers **Ask the conductor to check and close** on ticked specs and finished epics.
- Both are previewed and confirmed, refused with a clear reason when the state changed, and not
  sent twice.

**Non-goals**
- Changing a spec's status, boxes or files from the page. Closing needs the `/nw-verify` audit.
- Choosing profile, priority, base, `after` or `--force` on the page; the add uses the defaults of
  `nw queue add SPEC-NNNN`.
- Queueing ideas, outbound specs or other projects' specs; acting on loose campaign rows; batch or
  epic-wide adds.
- Actions on parked or running campaigns (SPEC-0629 covers parked ones).
- A change to admission or dependency rules, section rules, row order or the text of
  `nw queue roadmap`.

## Decision

Every row of `nw.dashboard.roadmap.v1` gains an `action` key that says which of the two actions, if
any, it offers. **Add to queue** applies directly through `queue.plan_add` / `apply_add` with
`by="human"`, as `nw queue add --yes` does, and then tells the conductor by mail. **Ask the
conductor to check and close** sends one `request` mail to the conductor and changes nothing else.
Both use the preview, token and confirm pattern of SPEC-0629. The `nw-conduct` skill gains the rule
for handling the close request. Whether a request is still open is read from the mailbox, so there
is no new state file for it.
`nw spec verify` gains `--file`, so that the close audit can check the spec in its worktree.

## Design

### Which row offers what (`agentic/roadmap_view.py`)

One function, `action_blocker(cfg, row, kind) -> str | None`, returns why an action is not allowed,
in words for the human. The view and the apply route both use it, so they cannot disagree. Only
rows of listed specs (internal project) can have an action; a loose campaign row never does. A row
with unreadable front matter never does. A "live campaign" is a row `state` outside
`store.TERMINAL_STATES`.

**Close** is allowed when all hold:

- no live campaign (a campaign at work closes its own spec);
- the row is an epic with `parts.total > 0` and `parts.finished == parts.total`, or it is not an
  epic and `ticked_not_closed` is true.

Spec status and unmet dependencies do not matter here: the audit decides.

**Add** is allowed when all hold:

- `kind` is not `epic`, and `spec_status` is `accepted` (never a draft, never `--force`);
- no live campaign;
- the last campaign, if any, is not `MERGED` or `HANDED_OFF` (delivered or PR-open work must not be
  queued again; `ABANDONED` may be);
- `needs` and `cycle` are empty;
- close is not allowed for the row (ticked work is checked, not built again);
- `Q.plan_add(cfg, spec_id)` succeeds. Its refusal (no admissible review, active campaign, file
  outside the repo, unloadable project) is the reason. Any other error from it also means "not
  allowed", with its text as the reason; it never fails the build.

`plan_add` writes nothing and is called only for rows that pass the cheaper conditions.

`row["action"]` is one of:

| Value | Meaning |
|---|---|
| `null` | No action. |
| `{"kind": "add"}` | Offer Add to queue. |
| `{"kind": "close", "requested_at": null, "answer": null}` | Offer the close request. |
| `{"kind": "close", "requested_at": "<ts>", "answer": null}` | Sent and not answered: no button. |
| `{"kind": "close", "requested_at": null, "answer": {"at", "text"}}` | The conductor answered the newest request and the row still qualifies: show the answer and offer it again. |

`_row` defaults it to `null`; `_text_row` ignores it. The schema name stays, because the key is new.

**Request and answer.** A close request is a message in the `conductor` inbox with `from` =
`human`, `kind` = `request`, no `campaign`, and text that starts with `Check and close <spec id>:`
(one constant, used to write and to match). It is answered when the `human` inbox holds a message
of `kind` `answer` from `conductor` whose `re` is the request's `id`. Only the newest request per spec counts. The
answer text is collapsed to one line and cut at 500 characters. The inboxes are read at most once
per build. An unanswered request stays "sent" with no time limit.

### Server (`dashboard/roadmap_actions.py`, `dashboard/server.py`)

`POST /api/roadmap/<SPEC-NNNN>/plan` and `/apply`, behind the same checks as the SPEC-0629 routes
(size, JSON, same origin, CSRF, identity) and audited as `plan` / `apply` with the spec id and
form. The body is `{"form": "add" | "close"}`, plus `plan_token` on apply; any other field is a 400.

- Both routes build the roadmap fresh (not from the cache) and look the row up. A missing row
  ("finished or gone"), an `action_blocker` reason, or an already open close request is a 409 with
  `status: "not_applied"` and that reason as `error`.
- `plan` writes nothing and returns `summary`, `effects` and `plan_token`, signed as SPEC-0429's
  tokens are and bound to the caller, the spec id, the form, the SHA-256 of the spec file and, for
  an add, the plan's profile, priority, cost cap, loop limit, base, admission and split parts (for
  a close, the message), valid for `PLAN_TTL_S`. The slot line and the new campaign id are not
  bound: they change on a busy queue without changing what the human confirmed.
- `apply` re-checks the conditions first, then the token. A token that no longer matches is a 409
  `changed` ("preview it again"); an expired one is a 409 `plan_expired`.
- **Add:** `plan_add`, then `apply_add(cfg, plan, by="human")`. Its own guard under `add_lock`
  refuses a second campaign; that `ValueError` is a 409 `not_applied`. Then an `info` mail to the
  conductor, stamped with the new campaign: added from the dashboard, already applied, nothing to
  do. A mail failure is returned as `mail_error` and never undoes the add. The response carries
  `campaign`.
- **Close:** the re-check and the send run under one lock file in `agentic/dashboard/`, so two
  confirms send one mail. The text is `Check and close <spec id>: <title>. Requested from the
  dashboard's roadmap page. Run /nw-verify and answer this message.` A message that was not stored
  is a 500; stored but the conductor not woken is a success with `mail_error`. No spec file is
  touched.

Effects shown by the preview:

- **Add:** a campaign for the spec is created in `QUEUED`; the profile, priority, cost cap, loop
  limit and base branch from the plan; whether a slot is free or it waits for one; and, when the
  plan says so, that the spec writer first amends the spec, that the implementer gets the review
  findings, or that the campaign first splits the spec into the named parts.
- **Close:** the exact message that goes to the conductor; that the spec's status does not change
  now; and that the conductor runs the `/nw-verify` audit and closes it only if the audit passes.

A successful apply expires the snapshot cache, as the other write routes do, which expires the
roadmap cache too. The module docstrings of `server.py` that list the queue-side writes are updated.

### Page (`static/app.js`, `app.css`)

- The details of an opened row (SPEC-0636) get an action area after the campaign link: the button
  `Add to queue` or `Ask the conductor to check and close`, as `action` says. With `requested_at`
  set it shows `Close requested <time>, not answered yet` and no button, and the row button itself
  carries the mark `close requested`. With `answer` set it shows `Conductor answered: <text>` above
  the button.
- Activating the button posts `plan` with the CSRF header the SPEC-0629 forms send, and shows the
  summary and effects with `Confirm` and `Cancel`. `Cancel` sends nothing. `Confirm` posts `apply`.
  The result (`Added to queue as <campaign>` or `Request sent to the conductor`, with `mail_error`
  when present) or the refusal's `error` is shown in the same area. After any `apply` response or
  failure the page fetches the roadmap at once.
- While a request is in flight its button is `aria-disabled`, never `disabled`, and a second
  activation sends nothing. Both calls use `ROAD_READ_MS`. A timed-out or failed `apply` says it
  may have been applied and to check the row.
- The open preview and the result live in the row's SPEC-0636 entry. A refresh does not rebuild an
  open preview. When the refreshed `action` is null or of another kind, the preview is dropped; a
  shown result stays until the view is left.
- SPEC-0636's focus rule extends to the new buttons. After a plan or an apply, focus moves to the
  preview or the message. Changes of height go through SPEC-0636's scroll correction.
- Buttons are native, at least 44 px high, with a visible focus outline and SPEC-0620 tokens only.
  Text enters through `textContent`. No CSP change.

### Conductor (`skills/nw-conduct/SKILL.md`)

A new decision row `message.close_check`, ahead of `message.request` and `message.human_order`: a
`request` from `human` that starts `Check and close `. The conductor does not implement: it has a
fresh sub-agent run `/nw-verify` on the spec in a worktree.

**The sub-agent's brief** says that the human's close request is the instruction to set `done` if
the audit passes (this is the human's say-so that `/nw-verify`'s "never auto-mark `done` for the
human" asks for). The audit passes only when `nw spec verify <id> --strict --file <the worktree's
spec file>` exits 0 after the change and every acceptance criterion, Test plan step (manual ones
included, performed or already recorded as performed or waived in the spec) and Definition of done
item is true. Automated tests are run as `AGENTS.md` says (affected tests, never the full suite).
An epic also needs every child finished. A step the sub-agent cannot perform or find recorded is a
fail: nothing changes and the answer names it.

**Passing.** The sub-agent sets `done`, regenerates the ledger and commits. The conductor queues the
branch with `nw queue merge <branch> --by conductor --docs-only --note 'close request <msg_id>'`
(dry run, then `--yes`); when `--docs-only` is refused, the same without the flag (dry run, then
`--yes`). It does **not** answer yet. It answers only when that merge campaign is `MERGED`; the
note leads from the `merged` or `parked` event back to the request. Until then the request stays
open, the row shows `Close requested` and offers no button.

- `merged` arrives only in `conductor_digest`, so that row also says: for each campaign in `merged`
  whose `merge.note` starts `close request `, answer as `message.close_check` says.
- A park of the merge campaign follows the normal park row, and a replacement merge carries the
  same note. The conductor is the requester here, so a branch that needs a fix gets it from a
  sub-agent, not from mail to a requester.
- If the merge cannot land, the conductor first abandons the merge campaign, so that nothing is
  still in flight, and then answers saying why.

**Failing.** Nothing changes, and the conductor answers at once with what is missing.

Every answer is `nw mailbox send --to human --kind answer --re <msg_id> "…"`. The conductor sends
no `--kind answer` for the request before the final outcome, so no progress note reopens the row.

### A worktree's spec file (`cli.py`)

`nw spec verify` reads the registered specs directory, which during the audit still holds the
unchanged spec, so its `--strict` result would say nothing about the change. It gains
`--file PATH`: audit that file through the existing `verify.verify_spec_file`, with the file's
directory as `specs_dir`. A missing file, or one whose front matter `id` is not the given id, is an
error. Without the option nothing changes.

`docs/WORKFLOW.md` says what the two actions do.

## Alternatives considered

- **Mail the conductor to do the add too** — SPEC-0629 already settled it: an exact command is
  applied directly, works with no conductor running and cannot be misread.
- **Show Add on every accepted row and let the preview refuse** — the button must appear only when
  the spec can really be queued.
- **Compute the actions only in the dashboard** — the endpoint would no longer equal
  `nw queue roadmap --json`.
- **A dashboard file of sent requests** — a second record of what the mailbox already holds, with no
  way to learn of an answer.
- **Offer the request again after a time limit** — it would send the same request twice.

## Acceptance criteria

- [x] AC1: `action` is `{"kind": "add"}` exactly for rows that meet every Add condition: it is null
      for a draft, a proposed or `in-progress` spec, an epic, unmet `needs`, a cycle, a live
      campaign (queued, running or parked), a last campaign `MERGED` or `HANDED_OFF`, a spec
      `plan_add` refuses, a loose campaign row and unreadable front matter.
- [x] AC2: `action.kind` is `close` for a ticked, not closed spec and for an epic with every child
      finished, with no live campaign, and not for an epic with an unfinished or no child.
- [x] AC3: `GET /api/roadmap` still equals `nw queue roadmap --json`, the text of
      `nw queue roadmap` is unchanged, and building the view writes nothing.
- [x] AC4: `plan` returns the listed effects, including the split, revision and slot lines when
      they apply, and writes nothing outside `agentic/dashboard/`.
- [x] AC5: an applied add leaves the campaign state and ledger that `nw queue add --yes` leaves,
      apart from the actor, and mails the conductor once; a mail failure keeps the campaign.
- [x] AC6: an applied close request appends one `request` mail from `human` to `conductor` and
      changes no spec file; two confirms send one mail.
- [x] AC7: apply refuses with a 409 and a reason, writing nothing, when a condition no longer holds
      (campaign appeared, new unmet dependency, status changed, row gone, request already open),
      when the spec file or a bound plan value changed, and when the token expired or is bad.
- [x] AC8: both routes refuse a missing CSRF value, a foreign origin, a non-JSON body, an unknown
      field and a denied identity, and every attempt is audited.
- [x] AC9: `requested_at` is set from the newest unanswered request, survives a server restart, and
      is replaced by `answer` once the conductor replies to it.
- [x] AC10: the page shows the button, preview, Cancel, result, refusal, sent mark and answer as
      described; a second activation while busy sends nothing; a refresh keeps an open preview and
      focus, and drops the preview when the action goes away.
- [x] AC11: at 360 px, with a preview open, nothing scrolls sideways and the buttons are at least
      44 px high, in light and dark; no inline style, `innerHTML`, CSP or dependency change.
- [x] AC12: `skills/nw-conduct/SKILL.md` has the `message.close_check` row, with the same prefix
      the server writes, and it states: the brief authorises `done` if the audit passes; the pass
      rule (`nw spec verify <id> --strict --file …` exits 0 and every acceptance criterion, Test
      plan step and Definition of done item is true, manual steps performed or recorded as
      performed or waived); a step that cannot be performed or found recorded fails, changes
      nothing and is named in the answer; the merge is
      `nw queue merge <branch> --by conductor --docs-only --note 'close request <msg_id>'` (dry
      run, then `--yes`), or the same without `--docs-only` when refused (dry run, then `--yes`);
      a passing close is answered only when that merge is `MERGED`, or, if it cannot land, after
      the merge campaign is abandoned, with the reason; a failing one at once. The
      `conductor_digest` row sends `merged` close-request campaigns to it, and a merge park
      follows the normal park row with any replacement merge keeping the note.
- [x] AC13: `nw spec verify <id> --file PATH` audits that file, not the registered copy, and fails
      on a missing file or another id; without `--file` it behaves as before.
- [x] AC14: `docs/WORKFLOW.md` describes both actions.

## Test plan

One new module, `tests/test_dashboard_roadmap_actions.py`, with
`pytestmark = pytest.mark.fast`. Extended modules keep their one marker.
`python3 tools/test_tiers.py --check` must exit 0.

- **View** (`tests/test_roadmap_view.py`), AC1, AC2, AC3, AC9: one case per allowed and refused
  condition; a message of another kind with the request's `re` leaves it open; `plan_add` not called for rows the cheap conditions exclude; a `plan_add` that raises
  gives null and a complete document; sent, answered and newest-request-wins from seeded inboxes;
  two builds give identical JSON; no file written.
- **Routes** (new module, real sockets, as `tests/test_dashboard_parked.py`), AC4 to AC9: plan
  effects with no write; add compared with a CLI twin; close mail and unchanged spec files;
  concurrent double apply for each form; every 409 case in AC7; the write checks and audit lines;
  mail failure and wake failure; roadmap cache expired after apply. It also checks AC12: the skill
  file holds the row, the request prefix constant, the merge command with `--by conductor`,
  `--docs-only`, `--note 'close request` and `--yes`, and `--strict --file`.
- **Verify CLI** (`tests/test_verify.py`), AC13: with `--file`, a `done` copy with an unchecked box
  exits 1 under `--strict` while the registered copy passes; missing file and wrong id fail.
- **Endpoint** (`tests/test_dashboard_roadmap.py`), AC3: CLI parity still passes with `action`.
- **Page** (`tests/js/page_logic.test.js` with `tests/js/fakedom.js`, run by
  `tests/test_dashboard_page_logic.py`), AC10: both buttons and none; preview, Cancel with no
  apply, Confirm with token and CSRF header; busy double activation; refusal text; timeout text;
  refetch after apply; sent mark and answer; preview and focus kept across a 200; preview dropped
  when the action becomes null.
- **Assets** (`tests/test_dashboard_assets.py`), AC11: 44 px and wrapping rules for the new
  elements; the existing no-inline-style, `innerHTML` and CSP checks pass.
- **Manual verification** (recorded here), AC4 to AC14: on a seeded fixture data dir and repo
  served from the worktree, never the real queue, in a browser at 1280 px and 360 px, light and
  dark: preview and confirm both actions, queue the spec from the CLI between preview and confirm
  and see the refusal, answer the close request with `nw mailbox send` and see the answer. On the
  real data dir, read only, list which rows offer which action, compare with the conditions, and
  record the build time. Read the new skill rows against AC12 and the `docs/WORKFLOW.md` text
  (AC14).
- **Regression guard:** run the affected tests
  (`python3 tools/affected_tests.py --run uv run pytest -q`), which include the skill, import-graph,
  read-only and CSP tests; `tools/dashboard_contrast.py`; `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-23)

- New `tests/test_dashboard_roadmap_actions.py` (routes over real sockets, AC4 to AC9, AC12), and new
  cases in `tests/test_roadmap_view.py` (AC1 to AC3, AC9), `tests/test_verify.py` (AC13),
  `tests/js/page_logic.test.js` (AC10) and `tests/test_dashboard_assets.py` (AC11): pass.
- `python3 tools/affected_tests.py --guards --exclude-marks integration,tui,remote,perf --run uv run
  pytest -q -n 6`: 7229 passed, 7 skipped, 2 failed. `test_skills` failed on the new skill row's
  event cell, which was reworded; `test_federation_mail::test_outbox_batches_are_capped_by_count_and_bytes`
  passed when run again. Both files then passed. The full suite was left to gating.
- `python3 tools/test_tiers.py --check`, `python3 tools/dashboard_contrast.py` and
  `python3 tools/spec_lint.py` exit 0.
- Manual, fixture repo and data dir served from the worktree, headless Chromium at 1280 px and
  360 px, light and dark: previewed both actions (focus on the preview, no sideways scroll at
  360 px, buttons 44 px or more); with the page's roadmap refetch held, queued the spec from the CLI
  between preview and Confirm and saw `... has a live campaign ... (QUEUED)`; added another spec;
  sent a close request (`close requested` mark), answered it with `nw mailbox send` and saw
  `Conductor answered: ...` with the button back. When the refetch is not held, the refresh drops the
  preview as soon as the action goes away.
- Manual, real data dir, read only: Add was offered on SPEC-0411 (accepted, abandoned campaign);
  Close on the finished epics SPEC-0055, 0087, 0148, 0310, 0348, 0400 and 0608 and on the ticked
  SPEC-0465 and SPEC-0506. Accepted specs without an action had a live campaign (SPEC-0637), no
  review (SPEC-0496) or an unmet dependency (SPEC-0572). Build time 1.42 s with the `plan_add`
  calls and 0.70 s without: under the 1 s limit on the difference.
- The `nw-conduct` rows were read against AC12 and the `docs/WORKFLOW.md` text against AC14.
- After review: the result and preview nodes now carry `tabindex="-1"` from the paint that makes
  them, so a refetch cannot drop the focus. In headless Chromium, `document.activeElement` was
  still the result message 8 s after the roadmap showed the change, for both actions. Added tests
  for that focus, for the token's binding to the spec text (both forms), for the sender and
  campaign filters on requests and answers, and for the two actions in `docs/WORKFLOW.md`; the
  focus, token and filter tests each failed with the guarded code removed.

### As shipped

- A dashboard audit line has a new `spec_id` field for these routes (`dashboard/audit.py`).
- A plan token that is malformed or does not match is a 409 `changed`.
- `nw spec verify --file` goes through a new `verify.verify_spec_copy`.

## Rollout / migration

Ship the view key, routes, page and skill row together; they are in one package. An open tab needs
one reload. A running conductor re-reads the skill through its `code_changed` event. No data
migration and no flag.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual steps performed and recorded.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated.

## Open questions

None.
