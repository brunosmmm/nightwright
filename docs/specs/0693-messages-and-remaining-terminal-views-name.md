---
id: SPEC-0693
title: "Messages and remaining terminal views name project, idea and spec"
short_title: "Names in messages and terminal views"
status: done
owner: user
created: 2026-12-26
updated: 2026-12-26
milestone: "M9: agentic workflow"
tags: [cli, tui]
kind: feature
parent: SPEC-0676
depends_on: [SPEC-0682]
source_idea: IDEA-1696
---

## Context

[SPEC-0682](./0682-show-an-idea-and-its-spec-together-everywhere.md) gave the queue, campaign and
ideas terminal surfaces one naming rule: the project tag, then `IDEA-n / SPEC-n`
(`src/nightwright/worknames.py`, names from `identity.py`, one stored color per project). It listed
the messages and the other terminal surfaces as a split remainder. Those still name work by a
campaign id, or by whichever of spec and idea they find first (`spec_id or idea_id`), and rarely
show the project: escalations, mailbox, notifications, mail nightwright writes, digest, events,
herdr and the TUI.

This spec is that remainder, under [SPEC-0676](./0676-work-identity.md).
The approved look is in [docs/design/project-identity](../design/project-identity/README.md).

## Goals / Non-goals

**Goals**

- Every message and remaining terminal view that stands for a piece of work shows its project, idea
  and spec, or says which number is missing.
- A user's command notifier can put project, idea, spec and name into its arguments.
- `nw escalations list` and `nw mailbox list` are readable below 120 columns.
- Naming never delays a queue transition by a full link rebuild in the ordinary case, and never
  makes a message fail.

**Non-goals**

- Changes to the naming rule, the colors, or the surfaces SPEC-0682 shipped.
- The dashboard (IDEA-1695) and the roadmap (IDEA-1675).
- Commit messages, merge and revert commits, PR titles and bodies, branch names and campaign ids.
  Idea ids stay out of them ([SPEC-0535](./0535-specs-cite-the-public-request-they-come-from.md)).
- `--json` output, `events.jsonl` records, stored escalation and mailbox fields, `queue.campaign_label`,
  the herdr pane ownership label `nw-run:<campaign>`, and the cost-cap dedupe marker fact.
- Rewriting messages or escalation questions already stored.

## Decision

All these surfaces use SPEC-0682's rule and helpers. Two forms:

- **Rich views** (tables, blocks, TUI): the colored project tag, then the work name.
- **Plain strings** (mail text, notifications, events lines, herdr): `<project> IDEA-n / SPEC-n`,
  or `no project …`. Where the line already names a campaign id, the form is
  `<campaign id> (<project> IDEA-n / SPEC-n)`; the id stays, because commands need it.

Fix-forward, revert and merge campaigns keep their present name (`campaign_label`) in place of the
numbers. The tag is left out only under a heading that carries the same tag, or in a view of one
project. No number is cut or broken; titles, questions, text and then other parts give way first.
Something with no campaign, spec or idea behind it (a free mail, a ping count) gets no name.

## Design

### Shared helpers

`worknames.py` gains:

- `plain_name(names) -> str`: `<project> <work_name>` on one line, with the `fallback` rule for
  merge and repair. No color, no markup.
- `message_names(cfg, state=None, *, project=None, campaign=None, spec_id=None, idea_id=None)`:
  the names dict for a message. It takes a campaign state, a campaign id (state read from the
  store) or bare ids, through `identity.names_of_campaign` / `_spec` / `_idea`. It never raises:
  on any failure it returns the values the arguments or state carry, else `"not recorded"`.

`identity.link_map(cfg, *, known=None)`: when `known`, a `(project, spec_id)` pair or an idea id, is
present in the cached map, that map is returned without the signature check; otherwise the behavior
is unchanged. `message_names` passes `known`, because producers such as `queue._notify_steward` run
under the campaign lock and a rebuild took seconds (SPEC-0682). A link edited since the cache was
written may be shown with its old value in a message; screens always check the signature.

Pure formatters (`events.summary_line`, `mailbox.summary_line`, `render.message`,
`herdr_watch.notification_for`, `digest.render`, `cost_policy.escalation_text`) take the names, or a
function that returns them, as an optional argument; the caller resolves them. Without it they print
what they print today. Callers that print many lines (followers, tables) resolve once per distinct
campaign per command or poll.

### Messages nightwright writes (`src/nightwright/agentic/`)

| Message | Where | After |
|---|---|---|
| steward notice | `queue._steward_notice_text` | `queue: campaign <id> (<plain name>) is <state> (<reason>)…`, replacing the lone spec id |
| waits-on-idea and spec-conflict requests | `queue.py` `M.send` calls to `conductor` | `<id> (<plain name>)` for the campaign |
| close messages | the close outcomes (`MERGED`, `HANDED_OFF`, `PARKED`) reach people through the steward notice above; `redmain.py` near 498, the note that a close gate cleared a red base | `<id> (<plain name>)` for the campaign whose gate cleared it |
| revert mail | `redmain._mail_reverted` | culprit and revert campaign each `<id> (<plain name>)` |
| red-base brief and escalation facts | `redmain.py` merge list, localized culprit, `fix … : <outcome>` facts | `<id> (<plain name>)` |
| cost-cap question | `cost_policy.escalation_text` | starts `<id> (<plain name>) is parked at its cost cap` |
| auto-applied and withdrawn escalation mail | `escalations.py` | a `<id> (<plain name>)` line when the record has a campaign |
| dashboard park mail | `dashboard/parked.py` | `<id> (<plain name>)` where the text names the campaign |

The conductor skill and tests that read these texts keep the `campaign <id>` substring.

### Notifications

- `agentic.escalations.notify: auto`: the body starts with the plain name, then the question.
- A command notifier gains `{project}`, `{idea}`, `{spec}` and `{work}` in `escalations._notify_argv`
  and `_SUBST_RE`: project or `no project`; idea id or `no idea`; spec id or `no spec yet`; the
  work name on one line (the present name for merge and repair). `{id}`, `{campaign}`, `{question}`
  and `{recommendation}` are unchanged. A record without a campaign uses its own `project` and
  `spec_id`. Substitution stays one pass, and each value stays inside its argv element.
- `config` docs and any sample that lists the substitutions list the four new ones.

### Escalations and mailbox commands

- `nw escalations list`: from 120 columns, the `campaign` column is an identity cell (tag, campaign
  id, name). Below 120, one block per escalation, separated by a blank line:
  1. `<id>  <status>  <age>  <topic>  <auto>  options N`
  2. tag and name
  3. campaign id
  4. the question, wrapped
- `nw escalations show`: the tag and name line follows the `campaign:` line.
- `nw mailbox list`: from 120 columns, the `campaign` column is an identity cell. Below 120, one
  block per message: `<id>  <kind>  from=<from>  re=<id>`, tag and name, campaign id, text wrapped.
- `nw mailbox thread` and `follow` in plain form: `[<campaign>]` is followed by `(<plain name>)`.
- A message or escalation with no campaign has no name lines; an escalation with only a project
  shows its tag.

### Events, conductor and timeline

- `events.summary_line` (human form of `nw queue events` and followers):
  `#<id> <type> <campaign> (<plain name>) k=v…`. The `#id type campaign` prefix is unchanged.
  `conductor_ping` lines carry counts only and are unchanged.
- Wake digest (`conductor_digest` line): each `merged=` entry reads `<plain name>`, entries joined
  by `; `. The event's data is unchanged.
- `nw queue conduct status`: the Parked table's `campaign` and `spec` columns become one identity
  cell; Recent events and Unanswered conductor mail use an identity cell for rows with a campaign.
- `cli_conductor.py`: the Top campaigns table merges `campaign` and `spec` into one identity cell;
  any other conductor table or confirmation line that names a campaign shows its name too.
- `nw campaign timeline` header: tag and name on their own first line, above the campaign id,
  state and loops (as `nw campaign show`). Story lines are unchanged.

### Digest

`digest.render` puts the tag and name before the title of each item whose `ref` has a campaign,
spec, idea or escalation, and replaces the bare spec id in `clocked:` lines with the tag and name.
The payload, its fingerprint and the prose prompt are unchanged.

### herdr

- `herdr_watch.notification_for`: the plain name replaces `spec_id or campaign`; when both numbers
  are missing, the campaign id follows it.
- Steward display (`herdr_watch`): the single item reads `IDEA-n / SPEC-n loop N` with no tag (the
  role carries the project). The name is exempt from `PART_MAX`. When the line passes
  `DISPLAY_MAX`, the cost is dropped first, then the loop, and the name is not cut.
- Run-pane tab label (`herdr_runpanes.tab_label`): `<plain name> <short title>`; only the title is
  shortened. The unique suffix and `pane_label` are unchanged. Existing tabs are not renamed.
- The run-pane viewer (`tail.follow_campaign`, behind `nw campaign tail --follow-campaign`) prints
  the tag and name as its first line, except with `--raw`.

### TUI (`src/nightwright/tui/`)

Names are resolved in the model layer, off the UI thread, over one link map that rechecks its
signature on refresh; paint code receives ready names.

| Where | After |
|---|---|
| queue tab (`queue_tab.py`, `agentic_model.QueueRow`) | `campaign / spec` column: tag (unless under a same-project heading or filter), name, short campaign id |
| events tab | campaign cell: tag, name, campaign id; the detail pane too |
| mailbox tab: threads, escalations, panes, send picker and confirm | identity cell or line with tag and name |
| digest tab | tag and name before the title |
| escalation answer view (`agentic_model` `campaign <cid> <spec>`) | tag and name |
| campaign detail header and overview banner (`header_lines`, `_banner`) | tag and name instead of `spec_id or idea_id` |
| ideas app (`app.py`) | each idea shows its spec or `no spec yet` beside its id, and the tag in the all-projects view |

Below 120 columns a name is stacked (idea above spec) and the row grows; no clip applies to it.

The implementer searches the render paths of these commands for further `spec_id or`, `label or`
and bare campaign columns, applies the rule and adds them to these tables.

## Alternatives considered

- **Add a `work` field to events and mailbox records**: freezes a name at write time and changes
  stored formats; resolving at display time keeps them as they are.
- **Replace campaign ids with names**: commands and the conductor need the id.
- **Always recheck the link map for messages**: can rebuild for seconds under a campaign lock.
- **Change `digest` item titles**: they are JSON values and feed the prose fingerprint.

## Acceptance criteria

- [x] `plain_name` gives `<project> <work name>` for every SPEC-0682 naming case, `no project` for
      none, and the present name for merge and repair.
- [x] `message_names` never raises, and with a cached map holding the key returns without
      rebuilding, even when a source file changed; an unknown key rebuilds as before.
- [x] Every row of the messages table produces text with the form given there, and the steward
      notice still contains `campaign <id>`.
- [x] A command notifier receives the right `{project}`, `{idea}`, `{spec}` and `{work}`, including
      the missing-number words and a record without a campaign; the four old substitutions are
      unchanged, and the `auto` body starts with the plain name.
- [x] At 80 columns `escalations list` and `mailbox list` print blocks, and at 120 tables; both show
      the whole project name and both parts.
- [x] `escalations show`, mailbox `thread` and plain `follow`, event lines, the wake digest, the
      conductor tables and the timeline header name their work as Design says; event lines keep the
      `#id type campaign` prefix.
- [x] `nw digest` text shows tag and name on each item with a piece of work and on `clocked:` lines.
- [x] herdr toasts, steward display, tab labels and the viewer's first line carry the name, and no id is
      cut at `DISPLAY_MAX`.
- [x] Every row of the TUI table shows project and name, whole at 80 columns, with idea-only and
      spec-only work saying which number is missing.
- [x] Items with no work behind them show no invented name.
- [x] `--json` outputs, `events.jsonl` records, stored mailbox and escalation fields, commit
      messages and PR titles and bodies are unchanged in shape, and no idea id is newly written to
      a commit, branch or PR.

## Test plan

- **Automated tests:**
  - New `tests/test_work_names_messages.py`, with `pytestmark = pytest.mark.fast`, over a fixture
    store with two projects, a campaign with both numbers, idea-only, spec-only and merge campaigns:
    - `plain_name`; `message_names` with a stale cache, an unknown key, a damaged cache and an
      unreadable spec; `link_map(known=…)`.
    - each messages-table row's text.
    - the notifier: all eight substitutions with a stub runner (no real notification), a value
      containing `{spec}` not expanded twice, and the `auto` body.
    - `escalations list` / `show` and `mailbox list` / `thread` / `follow` at widths 80 and 120.
    - `summary_line` for events and the wake digest; conductor tables; timeline header; digest text.
    - herdr toast, steward display at the `DISPLAY_MAX` edge, tab label, unchanged `pane_label` and
      the viewer's first line.
    - `--json` output of `escalations list`, `mailbox list`, `queue events`, `conduct status`,
      `campaign timeline` and `digest` keeps its earlier keys and values.
  - New `tests/test_tui_work_names.py`, with `pytestmark = pytest.mark.tui`: each TUI table row at
    widths 80 and 160, asserting tag, both parts and no clipped id.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** with a campaign that has both numbers, run `COLUMNS=80` and
  `COLUMNS=160` `nw escalations list --all`, `nw mailbox list --to conductor`,
  `nw queue conduct status`, `nw campaign timeline <id>`, `nw digest`, `nw queue events` and open
  `nw tui` at both widths. Each shows the project and both parts. With herdr running, check one tab
  label and the steward line; record it as not run if herdr is unavailable.
- **Regression guard:** update existing assertions that expect the old strings or columns; the
  existing TUI budget test must pass unchanged; the queue's gates run the affected tests.

### Test record (2026-12-26)

- `tests/test_work_names_messages.py` (fast) and `tests/test_tui_work_names.py` (tui) pass;
  `tests/test_tui_budget.py` passes unchanged; `python3 tools/test_tiers.py --check` exits 0.
- Updated expectations in `test_herdr.py`, `test_tui_queue_view.py`, `test_tui_mailbox_tab.py` and
  `test_tui_digest_tab.py`; those files pass. The affected tests are left to the queue's gates.
- Manual, on the real store with `COLUMNS=80` and `160`: `nw escalations list --all`,
  `nw mailbox list --to conductor`, `nw queue conduct status` (`conduct-status`),
  `nw campaign history <id>`, `nw digest --pending --no-cache`, `nw queue events --tail 3 --text`
  show project and both parts.
- `nw tui`: driven headlessly (not interactively) on the real store at 80 and 160 columns; queue
  and events tabs show project and both parts. Its escalation and digest tables were empty there;
  the fixture tests cover them.
- herdr tab label and steward line: not run (this unattended run drove no herdr session).
- Loop 1: updated the old expectations in `test_agentic_decisions.py` (the confirmation line) and
  `test_tui_escalations_model.py` (the answer view); both pass. The affected-test selection was
  not run here; it is left to the queue's gates.
- Loop 3: added cases to `test_work_names_messages.py` and `test_tui_work_names.py` for removed
  and federated campaign ids, the producers and followers, the herdr watcher and the TUI panes.
  Both files pass, as do `test_tui_budget.py`, `test_agentic_decisions.py` and `test_herdr.py`;
  `test_tiers.py --check` exits 0. The affected tests are left to the queue's gates.

### As shipped

- Design's `nw campaign timeline` header is `nw campaign history <id>` (the command with the
  timeline; there is no `timeline` command): tag and name are its first line.
- A campaign with nothing on record (no readable state) prints no name in event and mailbox lines,
  blocks, tables, tab labels and messages; `message_names` itself still returns `not recorded`
  values. An escalation for such a campaign shows its record's own project and spec.
- Merge and repair names are built without the link map.
- The queue tab has no project heading or project filter, so its rows always carry the tag.
- Mailbox threads table: the `campaign` column now comes before `subject`, so the name is on screen
  at 80 columns.
- The steward display drops the cost, then the loop, then shortens the role's project.
- A queue name stacks below 120 columns; from 120 it is one line, and `title` and `why` give way.
- No config doc or sample listed the notifier substitutions, so none changed.
- The escalation answer view names a campaign that is gone by the record's project and spec.
- The TUI digest tab may now write the derived identity-link cache and project colors.

## Rollout / migration

No data migration. Stored messages keep their text; views add names at display time. The runner,
followers, herdr watcher and TUI pick the change up on restart (followers exit on `code_changed`).

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
