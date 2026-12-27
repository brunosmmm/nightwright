---
id: SPEC-0712
title: "Roadmap: add an idea to the queue from the web dashboard, with preview and confirm"
short_title: "Queue an idea from the roadmap"
status: proposed
owner: user
created: 2026-12-26
source_idea: IDEA-1733
parent: none
kind: feature
tags: [dashboard, roadmap, queue]
depends_on: [SPEC-0637, SPEC-0706]
---

## Context

[SPEC-0637](./0637-roadmap-page-step-3-add-to-queue-and-ask-the.md) gives accepted internal specs
an `Add to queue` button on the roadmap page: a preview, a plan token and a confirm
(`dashboard/roadmap_actions.py`, `roadmap_view.action_blocker`). Ideas without a spec have no
action, neither in the "Ideas without a spec" group
([SPEC-0706](./0706-roadmap-ideas-bounded-group-folded-idea-chains.md)) nor as idea blocks in the
lanes. The queue already takes them: `nw queue add IDEA-n` (`queue.plan_add_idea` /
`apply_add_idea`) creates a campaign that opens into SPEC_WRITING.

SPEC-0706 left "a panel or any action for an idea of the group" out of its scope. This spec adds
both.

## Goals / Non-goals

**Goals**
- An idea with no spec, in any project the queue can run, offers `Add to queue` in the ideas
  group, on its lane block and on their card, by mouse, keyboard and touch.
- The same preview and confirm as SPEC-0637, and the same write as `nw queue add`.
- An endpoint and a page control that take an idea id and need nothing from the roadmap page, so
  the planned ideas page can reuse them.

**Non-goals**
- Choosing profile, priority or cost cap in the browser.
- Editing ideas, or queueing several at once.
- Changing the roadmap's layout: the lanes, blocks, group grid and panel keep their places.
- A button inside the hover card (see *Alternatives considered*).

## Decision

The roadmap document marks each idea that may be offered with an `action`, from cheap facts only.
Admission is checked when the preview opens, by a new route `POST /api/ideas/<IDEA-n>/plan|apply`
that runs `plan_add_idea` and, on confirm, `apply_add_idea(by="human")`, then sends the conductor
an `info` mail.

The card that carries the button is the one a click, a tap or Enter opens: for a lane block the
existing side panel, for an idea of the group a card inside that group. The hover card of
SPEC-0706 stays a read-only tooltip and gains one line that says where the action is.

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

The build calls neither `plan_add_idea` nor `plan_add` for an idea and writes nothing. The keys
are additive in `nw.dashboard.roadmap.v1`; `nw queue roadmap`'s text output does not change.
`lanes.js` already copies an item's keys onto its block.

An offered idea can still be refused at preview time (for example a public request that already
cites a spec). The preview then shows the reason and no `Confirm`.

### The route (`dashboard/idea_actions.py`, `dashboard/server.py`)

`POST /api/ideas/<id>/plan` takes `{}`; `POST /api/ideas/<id>/apply` takes `{"plan_token": "…"}`.
Any other field, or a missing token on apply, is a 400. It goes through the same login,
same-origin, CSRF, audit (tagged `idea_id`), `no-store` and cache-expiry path as the SPEC-0637
route. The module imports neither `roadmap_view` nor `roadmap_map`.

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

### The page (`static/app.js`, `static/app.css`)

**The control.** `ideaQueueControl(ideaId, onApplied)` returns one DOM node with the
`Add to queue` button, the preview (lines, `Confirm`, `Cancel`) and the result message. It uses
the page's `post`, CSRF refresh and refusal text, and no roadmap state. It reuses SPEC-0637's
preview styles and behavior: busy state, focus moved to the preview or message, and the "may have
been applied" text for no answer or a 5xx. The page keeps one control per idea id, so a refresh
does not rebuild an open preview or lose a message. A document that stops offering the action
drops the preview and the button and keeps the message.

**Lane block.** A block's action is its row's, else its own `action`. With `action.idea` set the
panel's action area holds the idea's control. Opening the panel is unchanged (click, tap, Enter,
Space).

**Group entry.** An entry with an `action` holds a native `button` with its id and title
(`aria-expanded`), styled to keep the grid cell's size and look. Activating it opens the group's
card, one per group, under the grid: id, full title, the control and `Close`. Activating the same
entry again, `Close` or `Escape` closes it and returns focus to the entry. An entry without an
`action` is as today. A rebuild of the grid keeps the focus on the same idea. The card stays
through search, filter and paging, and is hidden with a folded group.

**Hover card.** For a block with an `action` it gets a last line `Select to add to the queue`.

**After confirm.** The page reloads the roadmap (`loadRoad("rev")`), with no page reload. The
idea appears as a block in its queued or waiting state. When it was confirmed in a group card,
the page then selects that block, so the panel shows the same control with its message.

## Alternatives considered

- **A button inside the hover card** — the card is a `role="tooltip"` that goes on blur and
  `mouseleave`, and a touch screen has none. Making it interactive needs a second card behavior;
  one click already opens a card with the button.
- **A button on each block or grid cell** — a block is itself a button, and it changes the layout.
- **Reuse `/api/roadmap/<id>/…`** — its check builds a roadmap to find a spec row; the ideas page
  must not depend on that.
- **Run `plan_add_idea` for each idea in the build** — about 750 ideas; far too slow.

## Acceptance criteria

- [ ] An open `IDEA-NNN` with no spec and no live campaign, in a project whose config loads,
      carries `action: {"kind": "add", "idea": …}` in `ideas` or in its `map.items` entry, also
      when it has unmet waits or only finished or abandoned campaigns.
- [ ] No `action` is set for an idea with a live campaign, with a linked spec, in a project whose
      config does not load, or without an `IDEA-NNN` id.
- [ ] A roadmap build calls neither `plan_add_idea` nor `plan_add` for an idea, loads each
      project's config for this at most once, and writes nothing.
- [ ] An idea block's panel and, for a group idea, the group's card offer `Add to queue`, each
      reached and operated with a mouse click, with Tab and Enter or Space, and with a tap, at
      desktop width and at 760 px and below, with no hover needed.
- [ ] The hover card of an offered block says `Select to add to the queue`; no other block's does.
- [ ] The preview says the queue writes the spec first and names the project, profile, priority,
      cost cap and what the idea waits for. Opening it writes nothing.
- [ ] An idea with unmet `:AFTER:` prerequisites can be confirmed; the preview says it waits, and
      the campaign carries the `after` list that `nw queue add` would give it.
- [ ] An idea with an empty Summary can be confirmed and the preview warns that the spec writer
      has only the title; with a Summary there is no warning.
- [ ] A refused preview shows the queue's own message verbatim, writes nothing and offers no
      `Confirm`; a spec-claimed idea and an epic idea are refused with the texts in Design.
- [ ] Confirm creates the campaign that `nw queue add IDEA-n` would create (same plan fields,
      `by="human"`, `:CAMPAIGN:` set) and sends one `info` mail to the conductor; a failed mail
      is reported and the add stays.
- [ ] A changed idea or plan between preview and confirm gives `changed`, a second confirm gives a
      refusal, and in both cases no new campaign is created.
- [ ] The route enforces login, same-origin and CSRF, writes an audit record with the idea id, and
      answers without any roadmap having been built.
- [ ] After confirm the idea shows as a queued or waiting block without a page reload, and the
      success message stays visible in the panel.
- [ ] The page control takes an idea id and uses no roadmap state.
- [ ] The spec rows' `Add to queue` and close actions of SPEC-0637 behave as before.

## Test plan

- **Automated, new `tests/test_dashboard_idea_actions.py`** (`pytestmark = pytest.mark.fast`,
  fixtures as in `tests/test_dashboard_roadmap_actions.py`): preview lines (spec first, project,
  profile, priority, cap, waits met and unmet, empty and filled Summary); plan writes nothing;
  apply's campaign state compared with `plan_add_idea`, `:CAMPAIGN:`, the mail and a failing
  mail; each refusal (unknown, `:SPEC:`, closed, live campaign, request-cited spec, unloadable
  project, spec claim without `:SPEC:`, epic idea) with its text; token changed and double
  confirm; unknown body fields and missing token; CSRF, origin and audit over the server; no
  call to `roadmap_view.build`.
- **Automated, extend `tests/test_roadmap_map.py`:** `action` present and absent for each case of
  the first two criteria; `plan_add_idea` and `plan_add` patched to raise and the build still
  succeeds; `project_config` calls counted per project; no file written.
- **Automated, extend `tests/js/page_logic.test.js`** (run by
  `tests/test_dashboard_page_logic.py`, with its idea fixture): the group entry is a button only
  with an `action`; open, preview, confirm, cancel, refusal and close with focus; the panel of an
  idea block; the hover card line; a refresh keeps preview and message; search and paging keep the
  card; the group-to-block selection after confirm; the control built on its own with an id and no
  roadmap loaded. Existing SPEC-0637 page tests stay and pass.
- **Automated, extend `tests/test_dashboard_page_logic.py`:** the style rules that keep the grid
  cell's size for a button entry.
- **Speed tiers:** `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** on a dashboard over a test config, at desktop width and at 390 px: add
  one group idea by keyboard only and one lane block by touch emulation; read each preview; check
  the block turns queued without a reload and the conductor's inbox has the mail.
- **Regression guard:** `tests/test_dashboard_roadmap_actions.py`, `tests/test_dashboard_roadmap.py`
  and `tests/test_roadmap_view.py` pass unchanged.

## Rollout / migration

No data migration. The document keys and the route are additive; restart the dashboard server to
serve them. Update the route list in `dashboard/server.py`'s module docstring.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass (`uv run pytest`); manual steps performed.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
