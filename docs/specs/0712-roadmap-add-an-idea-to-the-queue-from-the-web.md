---
id: SPEC-0712
title: "Queue an idea from the dashboard: action mark and preview/confirm route"
short_title: "Idea add-to-queue route"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
source_idea: IDEA-1733
parent: none
kind: feature
tags: [dashboard, roadmap, queue]
depends_on: [SPEC-0637, SPEC-0681]
---

## Context

[SPEC-0637](./0637-roadmap-page-step-3-add-to-queue-and-ask-the.md) gives accepted internal specs
an `Add to queue` button on the roadmap page: a preview, a plan token and a confirm
(`dashboard/roadmap_actions.py`, `roadmap_view.action_blocker`). Ideas without a spec have no
action. The queue already takes them: `nw queue add IDEA-n` (`queue.plan_add_idea` /
`apply_add_idea`) creates a campaign that opens into SPEC_WRITING.

IDEA-1733 asks for that action in the web dashboard. It is built in two parts. This spec is the
server part: the mark in the roadmap document and the route. The page part (the button, the
preview and confirm on the page) is in *Split remainders*.

## Goals / Non-goals

**Goals**
- The roadmap document says which ideas may be offered `Add to queue`, in any project the queue
  can run.
- The same preview and confirm as SPEC-0637, and the same write as `nw queue add`.
- A route that takes an idea id and needs nothing from the roadmap page, so the roadmap page and
  the planned ideas page can both use it.

**Non-goals**
- Any change to the dashboard page (`static/`). These move to the second part:
  - the reusable page control that takes an idea id;
  - `Add to queue` on idea lane blocks, on group ideas and on their card, by mouse, keyboard and
    touch;
  - the hover card line;
  - the queued state and the success message after confirm, without a reload.
- Choosing profile, priority or cost cap in the browser.
- Editing ideas, or queueing several at once.

## Decision

The roadmap document marks each idea that may be offered with an `action`, from cheap facts only.
Admission is checked when the preview is asked for, by a new route
`POST /api/ideas/<IDEA-n>/plan|apply` that runs `plan_add_idea` and, on confirm,
`apply_add_idea(by="human")`, then sends the conductor an `info` mail.

## Design

### The document (`roadmap_map.py`)

An entry of `map.items` with `kind: idea`, and an entry of `ideas`, gets
`"action": {"kind": "add", "idea": "IDEA-n"}` when all of these hold, else it has no `action` key:

- the id is an `IDEA-NNN` id (`queue._IDEA_ID_RE`);
- the idea is open (`queue.idea_is_open`) and is linked to no spec (the map's `specs_of`);
- it has no live campaign (the map's `live` pieces);
- its project's config loads (`project.project_config`). The project is the one the queue would
  use: the idea's `:PROJECT:`, else `Meta-Tools`. That rule moves into one `queue` helper that
  `plan_add_idea` uses too. The result is memoized per project for one build.

The entry's own `project` key is not changed: an idea with no `:PROJECT:` stays listed under
`unknown`, and the preview names `Meta-Tools`.

The build calls neither `plan_add_idea` nor `plan_add` for an idea and writes nothing. The keys
are additive in `nw.dashboard.roadmap.v1`; `nw queue roadmap`'s text output does not change. The
page ignores the key until the second part is built.

An offered idea can still be refused at preview time (for example a public request that already
cites a spec). The preview then answers with the reason and no token.

### The route (`dashboard/idea_actions.py`, `dashboard/server.py`)

`POST /api/ideas/<id>/plan` takes `{}`; `POST /api/ideas/<id>/apply` takes `{"plan_token": "…"}`.
Any other field, or a missing token on apply, is a 400. It goes through the same login,
same-origin, CSRF, audit (tagged `idea_id`), `no-store` and cache-expiry path as the SPEC-0637
route. The module imports neither `roadmap_view` nor `roadmap_map`, and no roadmap has to be
built before it answers.

The check, run on both calls, first refusal wins, each a 409 `{"error", "status": "not_applied"}`:

1. `queue.plan_add_idea(cfg, id)` with no other argument. Its message is the reason, verbatim:
   unknown idea, a `:SPEC:`, a closed idea, a live campaign, a request that cites a spec, a
   project that does not load. Any exception or `SystemExit` from it is such a refusal.
2. A spec that claims the idea without a `:SPEC:` on the heading (`source_idea`, read from the
   identity index). If such a spec is `kind: epic` the idea is an **epic idea**:
   `IDEA-n is the idea of epic SPEC-m: its parts are queued, not the epic`. Otherwise:
   `IDEA-n already has SPEC-m`. The join is the one `roadmap_map`'s `specs_of` uses, moved to a
   method of `identity.Index` so both call it.

An idea that is epic-sized but has no spec has no mark that code can read. It may be queued, and
the spec writer answers `blocked`, as for `nw queue add`
([SPEC-0209](./0209-queue-an-idea-idea-campaigns-that-open-into-spec.md)).

The plan response is `{"summary", "effects", "plan_token"}`. `summary` is
`Add IDEA-n to the queue: <title>`. `effects`, in order:

- `The queue writes the spec first: a campaign for IDEA-n is created and opens into spec writing.`
- the project;
- the profile and priority;
- the cost cap, or `No cost cap.`;
- the fix-loop limit, or `No fix-loop limit.`, and the base branch;
- what it waits for: each unmet entry of the plan's `after_status`, then
  `It is queued now and waits.`; with no unmet entry, `It waits for nothing.`;
- the slot line of SPEC-0637 (free slot, or waiting for one);
- only when the Summary that the campaign would get is empty (the agreed request's, when there is
  one): `This idea has no Summary: the spec writer has only the title.`

The lines that SPEC-0637's `_add_effects` shares are built by one helper for both.

The token is minted as in SPEC-0637 and binds the id, a hash of the idea's title, Summary and
state, and the plan's project, profile, profile hash, priority, cap, loop limit, base and `after`
refs. The plan's new campaign id is not bound. A token that no longer matches is a 409 with
`status: "changed"`.

`apply` repeats the check, verifies the token and calls
`queue.apply_add_idea(cfg, plan, by="human")`, whose re-check under `add_lock` turns a second
confirm into a 409. It then mails the conductor an `info` message:
`The human added IDEA-n to the queue from the dashboard as <campaign>. Already applied; nothing
to do.` The answer is `{"summary": "Added to queue as <campaign>", "campaign", "mail_error"?}`. A
failed mail does not undo the add.

## Alternatives considered

- **Reuse `/api/roadmap/<id>/…`** — its check builds a roadmap to find a spec row; the ideas page
  must not depend on that.
- **Run `plan_add_idea` for each idea in the build** — about 750 ideas; far too slow.
- **One spec for server and page** — too large for one campaign. The route can be built and
  tested without the page, and it is the part that creates campaigns that cost money.

## Acceptance criteria

- [x] An open `IDEA-NNN` with no spec and no live campaign, in a project whose config loads,
      carries `action: {"kind": "add", "idea": …}` in `ideas` or in its `map.items` entry, also
      when it has unmet waits or only finished or abandoned campaigns.
- [x] No `action` is set for an idea with a live campaign, with a linked spec, in a project whose
      config does not load, or without an `IDEA-NNN` id.
- [x] A roadmap build calls neither `plan_add_idea` nor `plan_add` for an idea, loads each
      project's config for this at most once, and writes nothing; the text output of
      `nw queue roadmap` is unchanged.
- [x] The plan answer says the queue writes the spec first and names the project, profile,
      priority, cost cap and what the idea waits for. Asking for it writes nothing.
- [x] An idea with unmet `:AFTER:` prerequisites can be confirmed; the preview says it waits, and
      the campaign carries the `after` list that `nw queue add` would give it.
- [x] An idea with an empty Summary can be confirmed and the preview warns that the spec writer
      has only the title; with a Summary there is no warning.
- [x] A refused plan carries the queue's own message verbatim, writes nothing and gives no token;
      a spec-claimed idea and an epic idea are refused with the texts in Design.
- [x] Confirm creates the campaign that `nw queue add IDEA-n` would create (same plan fields,
      `by="human"`, `:CAMPAIGN:` set) and sends one `info` mail to the conductor; a failed mail
      is reported and the add stays.
- [x] A changed idea or plan between preview and confirm gives `changed`, a second confirm gives a
      refusal, and in both cases no new campaign is created.
- [x] The route enforces login, same-origin and CSRF, rejects other body fields and a missing
      token, writes an audit record with the idea id, and answers without any roadmap having been
      built; the SPEC-0637 spec route answers as before.

## Test plan

- **Automated, new `tests/test_dashboard_idea_actions.py`** (`pytestmark = pytest.mark.fast`,
  fixtures as in `tests/test_dashboard_roadmap_actions.py`): preview lines (spec first, project,
  profile, priority, cap, waits met and unmet, empty and filled Summary); plan writes nothing;
  apply's campaign state compared with `plan_add_idea`, `:CAMPAIGN:`, the mail and a failing
  mail; each refusal (unknown, `:SPEC:`, closed, live campaign, request-cited spec, unloadable
  project, spec claim without `:SPEC:`, epic idea) with its text; token changed and double
  confirm; unknown body fields and missing token; login, CSRF, origin and audit over the server;
  no call to `roadmap_view.build`.
- **Automated, extend `tests/test_roadmap_map.py`:** `action` present and absent for each case of
  the first two criteria; `plan_add_idea` and `plan_add` patched to raise and the build still
  succeeds; `project_config` calls counted per project; no file written.
- **Speed tiers:** `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none; the route is exercised over the test server.
- **Regression guard:** `tests/test_dashboard_roadmap_actions.py`, `tests/test_dashboard_roadmap.py`,
  `tests/test_roadmap_view.py` and `tests/test_dashboard_page_logic.py` pass unchanged.

### Test record (2026-12-26)

- `uv run pytest` over `tests/test_dashboard_idea_actions.py`, `tests/test_roadmap_map.py`,
  `tests/test_dashboard_roadmap_actions.py`, `tests/test_dashboard_roadmap.py`,
  `tests/test_roadmap_view.py` and `tests/test_dashboard_page_logic.py`: 178 passed, 1 failed
  (a header-name casing mistake in a new test). After the fix,
  `tests/test_dashboard_idea_actions.py` and `tests/test_dashboard_audit.py`: 28 passed.
- `python3 tools/test_tiers.py --check` exits 0.
- The affected-test selection and the full suite were left to the queue's gates.
- The first gate failed `tests/test_specs_dir.py`'s fixture scan on the new test file, which did
  not name `specs_dir`. After naming it, that file and `tests/test_dashboard_idea_actions.py`:
  30 passed.

### As shipped

- `idea_id` is a new field of the audit record (`audit.FIELDS`), so
  `tests/test_dashboard_audit.py`'s key set gained it.
- No `action` is set either while a live idea campaign already names a spec that the identity
  index does not hold yet (its piece is then keyed by that spec, not by the idea).
- The route matches `IDEA-<digits>` ids only.
- The shared effect lines are `idea_actions.plan_lines` and `slot_line`, which
  `roadmap_actions._add_effects` calls.
- The queue's project rule is `queue.idea_queue_project`; the spec-claim join is
  `identity.Index.specs_of`.

## Rollout / migration

No data migration. The document keys and the route are additive; restart the dashboard server to
serve them. Update the route list in `dashboard/server.py`'s module docstring.

## Split remainders

- IDEA-1747 — Roadmap page: Add to queue on idea blocks and group ideas — The page part of IDEA-1733, on the
  route and `action` key of SPEC-0712; no change to the roadmap's layout (needs: this).
  A control `ideaQueueControl(ideaId, onApplied)` in the page takes an idea id and uses no roadmap
  state: button, preview, `Confirm`, `Cancel` and message, with SPEC-0637's busy state, focus
  moves, refusal text and "may have been applied" text; one per idea id, so a refresh keeps an
  open preview. An idea block's side panel holds it. A group entry with an `action` is a native
  button that opens one card per group under the grid (id, full title, the control, `Close`;
  `Escape` closes and returns focus), kept through refresh, search and paging.
  Both work by mouse, keyboard and touch, also at 760 px and below, with no hover needed. The
  hover card stays a read-only tooltip and gains `Select to add to the queue` for a block with an
  `action`.
  After confirm, with no page reload: after a successful add the control shows only the message,
  never `Add to queue` again, even while an older document still carries the action. The page
  selects the idea's block, found by idea id rather than key, in the first document that has it,
  switching the project filter to the block's project if it is hidden. Until then the group card
  or panel stays open with the message; on selection the group card closes. This applies to a lane
  block whose key changed too.
  A page test serves an old document first and the new one second, with an idea that moves from
  `unknown` to `Meta-Tools`: the block ends selected, the message is shown and no second
  `Add to queue` appears. SPEC-0637's spec row actions behave as before.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass (`uv run pytest`); manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
