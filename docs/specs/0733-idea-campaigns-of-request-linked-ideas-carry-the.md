---
id: SPEC-0733
title: Idea campaigns of request-linked ideas are named after the request
short_title: "Request-named idea campaigns"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
kind: feature
parent: SPEC-0676
source_idea: IDEA-1773
tags: [queue, public-backlog]
---

## Context

`plan_add_idea` (`src/nightwright/agentic/queue.py:12335`) mints an idea campaign's id with
`store.new_campaign_id(cfg, idea_id)`. The branch is `nw/<campaign id>`, and the queue's commit
subjects are `nw(<campaign id>): …`. So the private `IDEA-NNN` reaches the repository's history
even when the idea has `:REQ:`, that is, when it is published as a public request
([SPEC-0535](./0535-specs-cite-the-public-request-they-come-from.md)). Private idea ids are meant
to stay out of commits, branches and PR titles.

`plan_add_idea` already loads the request (`idea_link.load_agreed_request`) before it mints the id,
so the public `REQ-` id is at hand.

## Goals / Non-goals

**Goals**

- For the campaign of a request-linked idea, nightwright composes no campaign id, branch name,
  worktree path, commit message or PR title with the idea id.
- An idea with no `:REQ:` is named as today.

**Non-goals**

- Filtering text that agents write (spec title, run summary, their own commit messages). An idea id
  an agent writes there is not removed.
- Renaming campaigns that already exist. A campaign queued before its idea was published keeps its
  `IDEA-NNN-…` name, also if `:REQ:` is set while it runs.
- The contents of committed files. The spec keeps `source_idea` beside `source_request`, as
  SPEC-0535 decided.
- What nightwright shows locally. A campaign's label, record, messages and `:CAMPAIGN:` link still
  use the idea id.
- `request_only` campaigns and spec campaigns, which `plan_add_idea` does not name.

## Decision

An idea campaign whose idea has `:REQ:` takes its name from the request id:
`REQ-XXXXXXXX-YYYYMMDD-hhhh`, with branch `nw/REQ-…`. An add whose plan no longer matches the
idea's `:REQ:` is refused.

## Design

**Plan.** In `plan_add_idea` the prefix given to `store.new_campaign_id` is `agreed.req_id` when
`load_agreed_request` returned a request, else `idea_id`. `branch` and `worktree` already derive
from the campaign id. A drifted or unreadable request still refuses the plan, as today.

**Apply.** `apply_add_idea` already reloads the request under the add lock. It then computes the
same prefix, and raises `ValueError` when `plan["campaign"]` does not start with `<prefix>-`:
`<IDEA-NNN>'s :REQ: changed since the plan; run the add again`. This covers `:REQ:` set, removed or
replaced between plan and apply. The check runs before any write, so no `:EPIC:`, campaign or
`:CAMPAIGN:` is left behind.

**Nothing else reads the prefix.** `idea.id` in the campaign record stays `IDEA-NNN`, and the queue
finds an idea's campaign through it (`_open_idea_campaign`). `request_only` is a flag in the record,
not a property of the name.

**Terminal queue tab.** `_ident` (`src/nightwright/tui/queue_tab.py:251`) shortens a campaign id by
dropping its spec or idea prefix. It also drops a leading `REQ-XXXXXXXX-`, so the cell stays short.

## Alternatives considered

- **A name with no id at all** (for example `IDEA-<hash>`) — nobody could tell which request a
  branch belongs to, and the request id is already public and unique.
- **Keep the campaign id and change only the branch and commit subjects** — every writer of a
  subject would need a second name, and one missed writer would leak the id.
- **Rename when the spec is written** — the branch and worktree already exist by then, and earlier
  commits keep the old subject.

## Acceptance criteria

- [x] Adding an idea that has `:REQ:` gives a campaign id `<REQ id>-<8 digits>-<4 hex>`, branch
      `nw/<campaign id>` and a worktree directory of the same name. None contains the idea id.
- [x] Such a campaign, driven to the end with agent text that does not mention the idea, has no
      idea id in any commit message it adds to its branch or the base branch, nor in its PR title
      when the merge policy opens a PR: nightwright itself puts none there.
- [x] Its record keeps `idea.id` = `IDEA-NNN`, the idea's `:CAMPAIGN:` holds the new name, and a
      second add of the same idea is refused as already having an active campaign.
- [x] Adding an idea with no `:REQ:` still gives an `IDEA-NNN-…` campaign id.
- [x] Applying a plan after `:REQ:` was set or removed is refused, and creates no campaign and
      writes neither `:EPIC:` nor `:CAMPAIGN:`.
- [x] The queue tab shows a `REQ-` named campaign by its date and hex suffix.

## Test plan

- **Automated tests:** `tests/test_request_privacy_integration.py`, the privacy test SPEC-0729
  plans. Add to it if it exists. If this spec lands first, create it with the one module-level
  marker `pytestmark = pytest.mark.integration`; SPEC-0729 then adds its cases to it. Use a fixture
  repository, a published idea (as `_publish_for_campaign` in `tests/test_agentic_spec_writer.py`
  does) and the fake runner. The fake runner's spec titles, run summaries and commit messages do
  not mention the idea.
  - A request-linked idea campaign driven to the end, once with the merge policy that merges and
    once with the one that opens a PR (push and PR creation stubbed, title captured). It asserts
    the campaign id shape, and that the idea id is absent from the id, branch, worktree path,
    `git log <base>..<ref> --format=%B` and the captured title. It asserts `idea.id`, `:CAMPAIGN:`
    and the refusal of a second add.
  - An unlinked idea's plan keeps the `IDEA-NNN-` prefix.
  - Plan, then set `:REQ:` (and, separately, plan a linked idea and remove it), then apply: it
    raises, and no campaign, `:EPIC:` (plan made with `set_epic`) or `:CAMPAIGN:` appears.
- **Queue tab:** a case in `tests/test_tui_queue_view.py` for `_ident` with a `REQ-` named row.
- **Manual verification:** none; the fixtures cover the names and the history.
- **Regression guard:** `tests/test_agentic_spec_writer.py`, `tests/test_spec_source_request.py`,
  `tests/test_request_source.py` and `tests/test_agentic_idea_campaign.py` pass, and
  `python3 tools/test_tiers.py --check` exits 0.

### Test record (2026-12-27)

- `uv run pytest -q tests/test_request_privacy_integration.py tests/test_tui_queue_view.py`:
  19 passed. The privacy test is new (SPEC-0729 had not landed).
- `uv run pytest -q tests/test_agentic_spec_writer.py tests/test_spec_source_request.py
  tests/test_request_source.py tests/test_agentic_idea_campaign.py`: 202 passed.
- `python3 tools/test_tiers.py --check`: exit 0. `python3 tools/spec_lint.py`: exit 0.
- The affected-test selection and the full suite were left to gating.

### As shipped (2026-12-27)

- Built to Design. The apply check also refuses a `:REQ:` replaced with another published request;
  `test_apply_refuses_a_plan_made_before_req_changed` covers set, removed and replaced.
- The PR policy case also asserts that the PR body's `## Campaign` section names the `REQ-`
  campaign id and does not contain the idea id.

## Rollout / migration

No data moves. Campaigns queued before this lands keep their names. It takes effect for the next
add.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass (`uv run pytest`).
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
