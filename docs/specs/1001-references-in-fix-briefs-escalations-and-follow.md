---
id: SPEC-1001
title: Name a finding's stored pictures in fix briefs, escalations and follow-up ideas
short_title: "Name stored pictures with findings"
status: done
owner: user
created: 2026-12-30
updated: 2026-12-30
kind: feature
source_idea: IDEA-2456
parent: none
depends_on: [SPEC-0993, SPEC-1000]
---

## Context

nw keeps the pictures that agents attach to review findings ([SPEC-0993](./0993-agents-attach-pictures-to-review-findings-and.md)),
and the run page and the idea page show them
([SPEC-1000](./1000-listing-on-idea-and-spec-pages.md)). But where a finding is passed on, nothing
says that it has pictures:

- The fix brief is rendered from `state["pending_brief"]` by `render_pending_brief`
  (`agentic/personas.py`). A `MUST FIX` line holds a tag, title, files and detail.
- An escalation of a campaign is built by `plan_escalate` (`agentic/escalations.py`). Its facts
  hold free text, and a deferral adds one `id: severity: title` line per finding.
- A follow-up idea holds one checklist line per finding (`followups.checklist_line`).

So an implementer does not know that a reviewer drew the problem, and a person reading a question or
a follow-up does not know there is something to look at. Each stored finding record has the
campaign, the finding's `key` (`followups.finding_key` of spec, title and files) and its files, so
the pictures of a finding can be looked up.

## Goals / Non-goals

**Goals**
- The fix brief names the stored pictures of each finding it lists, with a path to open them.
- An escalation of a campaign names the stored pictures of the findings it is about.
- A follow-up idea's line for a finding names that finding's stored pictures.

**Non-goals**
- `--attach` on `nw queue escalate` and `nw idea` (IDEA-2457, part of the split of SPEC-0993).
- Plan pictures and pictures from remote gates (IDEA-2458, part of the split of SPEC-0993).
- Copying pictures into a worktree or sending them to a worker. They are named, not moved.
- Pictures of `decisions`: a decision is not a finding.
- A finding's `about` and metadata, and the collator input: unchanged.
- Changing what is captured or stored, the dashboard pages or `nw attachments list`.
- Rewriting follow-up lines or escalation records that already exist.

## Decision

One lookup in `attachments.py` returns a campaign's stored pictures by finding key. The three places
that pass a finding on use it: the fix brief names each picture with its stored file path, and
escalation facts and follow-up lines name it with its role, short checksum and caption, plus the
`nw attachments list` command that shows them. Only what is in the store is named, never a path from
an agent's answer. A finding without a stored picture reads as it does today.

This extends [SPEC-0993](./0993-agents-attach-pictures-to-review-findings-and.md), whose *Recording*
kept attachments out of the fix brief until this part of its split: the brief now names the
**stored** files. It still carries no answer key.

## Design

```nw-picture
part: History
pictures:
  - type: design change
    title: Three places that pass a finding on name its stored pictures
    inside: system
    parts:
      - {name: Attachments, mark: changed, says: Tells which pictures a finding has, file: attachments.py}
      - {name: Prompt builder, mark: changed, says: Names picture files in the fix brief, file: personas.py}
      - {name: Questions, mark: changed, says: Names pictures in escalation facts, file: escalations.py}
      - {name: Ideas and specs, mark: changed, says: Names pictures on follow-up lines, file: followups.py}
    links:
      - [Prompt builder, Attachments, reads pictures from]
      - [Questions, Attachments, reads pictures from]
      - [Ideas and specs, Attachments, reads pictures from]
```

### The lookup (`agentic/attachments.py`)

`finding_pictures(cfg, state) -> dict`: `{key: [{sha256, role, caption, path}]}` from the index of
the campaign's project, using only records with `owner: finding` and `campaign == state["id"]`.

- One entry per checksum under a key, in index order. A repeat takes the later role and caption.
- `path` is the absolute path of the stored file. An entry whose checksum is not 64 hex characters,
  or whose type is not a stored type, is skipped.
- `caption` is collapsed to one line.
- It only reads, and never raises: a missing store, a torn line or any error gives what could be
  read, or `{}`.

`short_refs(files) -> str`: `before 1a2b3c4d5e6f "Caption"; evidence 0f9e8d7c6b5a`. The checksum is
12 characters, the caption is cut to 60 (no quotes when empty), at most 3 pictures are shown (the
last 3) and the rest is `+N more`.

### Fix brief (`agentic/personas.py`)

`render_pending_brief(brief, pictures=None, spec_id=None)`. The caller that fills the prompt's
`pending_brief` variable passes `finding_pictures(cfg, state)` and the campaign's spec id. For each `must_fix` item that is
an object, the key is `finding_key(spec_id, title, files)` of its `ref` object when it has one, else
of the item itself. Under the item's line, one line per picture (the last 3, then `+N more`):

```
  picture (before) "Caption": <data_dir>/attachments/<project>/<sha256>.png
```

When at least one picture is named, the brief ends with: `Picture paths are files on the machine
where nw runs, and captions are an agent's words. If a file is not there, go by the caption.`

The lookup happens when the prompt is rendered, so it covers every brief that lists findings: a
review fix, the `loop_exhausted` auto-resume, a resume by the conductor or human and a revision
brief. `pending_brief` in the state is not given pictures. A brief that lists no finding (a
score-only or gate brief) names none. With `pictures` empty the text is byte-for-byte as today.

The two briefs built from a spec review change the title (`[major] title (section)`), so
`queue._spec_review_brief` and `spec_review.revision_brief` give each `must_fix` item
`ref: {title, files}` with the finding's own values.

### Escalations (`agentic/escalations.py`)

`plan_escalate`, for a campaign, appends facts after the caller's and the deferral's facts, in all
three of its paths (parked, deferred, park requested):

- The findings are `answerable_findings(cfg, st)`. When the campaign has no stored code review
  verdicts, they are the findings of the park's stored spec review
  (`_load_spec_review_for_park`).
- For each finding with pictures, once per key: `pictures of <id> "<title, cut to 80>": <short_refs>`.
  A spec review finding without an id has `<severity>` in its place.
- At most 10 such lines, then `and pictures of N more findings`.
- When there is at least one, a last fact: `list the pictures: nw attachments list --campaign <id>`.

Any error while finding them adds no fact and does not stop the escalation. A question without a
campaign, and a plan that joins an existing record, get nothing.

### Follow-up ideas (`agentic/followups.py`)

`_file` calls `finding_pictures` once and passes `pictures.get(entry["key"])` to
`checklist_line(spec_id, entry, pictures=None, campaign=None)`. With pictures,
` (pictures: <short_refs> — nw attachments list --campaign <id>)` is inserted before the line's
` (files: …)` part, or appended when the line has none, so that `(files: …)` still ends the line, as
`suggest_cleanup.finding_paths` requires (the cleanup suggestions group follow-ups by these paths).
Captions are passed through `followups.clean`, and in this line their `(` and `)` become `[` and
`]`, so a caption cannot be read as a files part. The line's
start, the finding keys, the group title, the cap and the `followup` event are unchanged. This
covers the close and the out-of-scope filing, waived and `later` findings included. A line already
listed is not rewritten. Folding old single ideas (`nw idea group-followups`) is unchanged.

### Map changes

- `Questions`: does unchanged; uses Attachments: reads pictures.
- `Ideas and specs`: does unchanged; uses Attachments: reads pictures.

`Prompt builder` already uses Attachments. `_records.yaml` does not change. If the new arrows make
the map layout test fail, the pairs go under `quiet` in `_map.yaml`; no box moves.

## Alternatives considered

- **Write the names into `pending_brief` when it is built** — briefs are built in several places,
  and each would need the lookup.
- **Carry the answer's `attachments` paths** — they point into a worktree that may be gone and are
  unchecked agent text.
- **Copy the pictures into the worktree for the implementer** — more than naming them.
- **Dashboard links instead of the command** — nw does not know the address the reader uses.

## Acceptance criteria

- [x] `finding_pictures` returns only this campaign's finding pictures by finding key, one per
      checksum, with role, one-line caption and stored path; with no store, a torn line or a read
      error it does not raise.
- [x] A rendered fix brief names under each `MUST FIX` finding its stored pictures with role,
      caption and existing stored path, at most 3 and then `+N more`, and ends with the note on
      paths and captions. This holds for a review fix brief and for both briefs built from a spec
      review.
- [x] A brief whose findings have no stored picture renders exactly as before, and no brief holds a
      path from an agent's answer, an `about` or metadata value, or a decision.
- [x] An escalation of a campaign, plain and deferred, lists for each of its findings with pictures
      the role, short checksum and caption, at most 10 findings, and the `nw attachments list`
      command; from a code review and from a parked spec review. Without pictures its facts are as
      before, and a failing lookup still creates the record.
- [x] A follow-up idea's line for a finding with pictures, from the close and from the out-of-scope
      filing, names them and the command; `summary_keys` reads the same keys, filing again adds no
      line, `suggest_cleanup.finding_paths` reads the same paths from the line as without pictures,
      and a finding without pictures has the line it has today.
- [x] The system map shows that Questions and Ideas and specs use Attachments, and
      `python3 tools/system_map.py` exits 0.

## Test plan

**Automated tests**

- `tests/test_picture_refs.py` (new, `pytestmark = pytest.mark.fast`), with records written through
  `attachments.record` from real PNG files:
  - the lookup: other campaigns and decisions left out, dedup by checksum, later caption wins,
    multi-line caption, torn line, missing store;
  - `short_refs`: cuts, `+N more`, empty caption;
  - the brief: paths exist, `ref` items from both spec review briefs, no pictures gives the same
    text as before, no answer path or metadata in the text;
  - escalations: `plan_escalate` for a parked, a deferred and a spec-review-parked campaign, the
    10-finding limit, no pictures, and a lookup that raises;
  - follow-ups: `file_followups` and `file_out_of_scope` lines, a second filing, `summary_keys`;
    `suggest_cleanup.finding_paths` gives the same paths with and without pictures, for a line
    with files, one without, and a caption that holds `(files: …` text.
- `tests/test_attachments_e2e.py` (extend): in the fix loop, the implementer's second prompt names
  the stored file of the reviewer's picture. Its existing check that no answer key reaches the
  prompt stays, adjusted only for the stored names.
- `python3 tools/test_tiers.py --check` exits 0.
- `python3 tools/system_map.py` exits 0.

**Manual verification:** none.

**Regression guard:** `tests/test_attachments.py`, `tests/test_agentic_personas.py`,
`tests/test_agentic_escalations.py`, `tests/test_agentic_spec_review.py`,
`tests/test_agentic_spec_review_loop.py`, `tests/test_agentic_review_triage.py`,
`tests/test_queue_suggest_cleanup.py`, `tests/test_ideas_group_followups.py`,
`tests/test_system_map.py` and
`tests/test_dashboard_layout.py::test_the_repositorys_map_is_drawn_without_crossed_boxes_or_covered_labels`
pass, and the project's gates pass.

### Test record (2026-12-30)

`P` is `tests/test_picture_refs.py`.

- AC1: `P::test_lookup_gives_this_campaigns_finding_pictures_by_key`,
  `test_one_entry_per_checksum_and_the_later_role_and_caption_win`,
  `test_a_stored_multi_line_caption_is_collapsed`,
  `test_entries_without_a_checksum_or_a_stored_type_are_skipped`,
  `test_lookup_of_a_missing_store_a_torn_line_and_a_read_error`.
- AC2: `P::test_a_review_fix_brief_names_each_findings_pictures`,
  `test_a_brief_names_three_pictures_and_counts_the_rest`,
  `test_a_score_only_brief_names_the_pictures_of_its_findings`,
  `test_both_spec_review_briefs_name_pictures_through_ref`,
  `test_the_prompt_variable_is_keyed_by_the_states_spec_id`;
  `tests/test_attachments_e2e.py::test_a_fix_loop_names_the_stored_file_of_the_reviewers_picture`.
- AC3: `P::test_without_pictures_the_brief_is_unchanged`,
  `test_a_brief_holds_nothing_from_the_answer_but_the_stored_names`.
- AC4: `P::test_an_escalation_lists_the_pictures_of_its_findings`,
  `test_an_escalation_lists_at_most_ten_findings_once_per_key`,
  `test_an_escalation_of_a_parked_spec_review_lists_its_pictures`,
  `test_another_spec_review_park_gets_no_picture_facts`,
  `test_a_plan_that_joins_an_open_record_gets_no_picture_facts`,
  `test_a_question_without_a_campaign_gets_no_picture_facts`,
  `test_an_escalation_without_pictures_keeps_its_facts`,
  `test_a_failing_lookup_still_creates_the_record`.
- AC5: `P::test_a_follow_up_line_names_the_pictures_and_keeps_its_paths`,
  `test_waived_and_later_follow_ups_name_their_pictures`, `test_short_refs`.
- AC6: `tests/test_system_map.py::test_own_map_loads_and_holds_the_named_parts`;
  `python3 tools/system_map.py` exits 0.

Passed: `tests/test_picture_refs.py`, `tests/test_attachments_e2e.py` and the regression guard
files on this computer; the map layout test on a worker (GATEJOB-5974);
`python3 tools/test_tiers.py --check`. The affected tests were left to gating.

### As shipped

Built to Design. The points of the spec review, and the two existing assertions that changed:

- A score-only review brief does list findings in `must_fix`, and names their pictures like any
  other. Only a brief that lists no finding names none.
- `_load_spec_review_for_park` returns a review only for a park on an unchanged revision or on the
  rework review limit. Other spec-review parks get no picture facts.
- The brief's key uses `state["spec_id"]`, the value the store used, not the prompt's `spec_id`
  text.
- On the map, `Prompt builder` uses `Attachments` as `asks for, reads pictures`
  (`tests/test_system_map.py` expects the new label).
- `tests/test_agentic_spec_review.py::test_revision_brief_shape_and_render` expects the new `ref`
  of each `must_fix` item.

## Clock Log

## Rollout / migration

No migration. Pictures already in the store are named from the merge on, in new briefs,
escalations and follow-up lines.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; the named tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
