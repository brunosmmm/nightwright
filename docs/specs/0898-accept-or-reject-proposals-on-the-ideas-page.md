---
id: SPEC-0898
title: "Accept or reject proposals on the Ideas page"
short_title: "Proposals on the Ideas page"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
kind: feature
parent: SPEC-0651
source_idea: IDEA-2257
depends_on: [SPEC-0896, SPEC-0894]
---

## Context

[SPEC-0896](./0896-propose-project-epic-and-duplicates-for-ideas.md) makes `nw` propose a project,
an epic or a duplicate for open ideas that lack one (`agentic/idea_sort.py`, `listing`, `accept`,
`reject`). A person can see and answer a proposal only with `nw idea care`.

[SPEC-0894](./0894-ideas-page-shows-what-nw-did.md) shows on the dashboard's Ideas page what `nw`
closed, asks and checked, with Undo, Close and Keep open (`dashboard/ideas_build.py`,
`dashboard/care_actions.py`, `static/ideas.js`, `static/ideas_reader.js`). It reads
`idea_care.view` with `proposals=False`, so no proposal reaches the page.

## Goals / Non-goals

**Goals**
- A person who opens an idea sees each proposal `nw` made for it, and why.
- The ideas with a proposal are among those the page lists as `nw asks`.
- A person accepts or rejects each proposal on the page.

**Non-goals**
- Changing when `nw` proposes, what it proposes, or when a proposal is dropped.
- Showing a duplicate proposal on the idea it names as the target. It shows on the idea that
  accepting would close (SPEC-0896 §3).
- Accepting or rejecting several proposals with one press.
- Choosing another project, epic or idea than the proposed one on the page.
- The terminal app.

## Decision

The dashboard's ideas document carries each idea's standing proposals beside what SPEC-0894 already
carries. The Ideas page shows them in places it already has: one line per proposal under the idea's
title, **Accept** and **Reject** buttons in the idea's row of actions, the `nw asks N` filter and
the `nw asks` lines of "What changed lately". A press is previewed, then confirmed, and goes through
the functions behind `nw idea care accept` and `reject`, recorded as decided and carried out by a
person. Nothing on the page's layout moves and no panel, section, column or card is added.

```nw-picture
part: Dashboard
picture: none
```

## Design

### 1. The date of a proposal (`agentic/idea_sort.py`)

A stored proposal gets `date`, the day it was made (`_proposal`). A rule pass that finds the same
value for the same text keeps the stored entry, date included. `listing` returns `date` with each
row, `"none"` for a proposal stored before this spec, so `nw idea care --json` carries it too. The
text output is unchanged.

### 2. Data (`dashboard/ideas_build.py`)

`_care_lists` calls `idea_care.view(cfg)` with its proposals and groups them by idea id. `care` of a
row and a detail (SPEC-0894 §1) gets the key `proposals`, a list in the order project, epic,
duplicate, each `{kind, value, title, why, date}` (`title` is the listing's `value_title`, empty for
a project). `care` is `"none"` only when `closed`, `ask` and `checked` are null and the list is
empty. When `view` raises, the document is built as SPEC-0894 §1 says. The watermark already holds
the care store.

### 3. "What changed lately"

- An idea gets one `nw-asks` entry when its question or one of its proposals has a date. The entry
  is dated the newest of those dates. There is never more than one per idea.
- An idea with a proposal is not counted in a `nw-checked` line, which says nothing was asked.

### 4. The filter (`static/ideas.js`)

`nw asks N` holds the ideas that have a question, a proposal or both, each once. They are ordered by
the newest date among the two, ideas with no date last. The rest of SPEC-0894 §3 is unchanged.

### 5. On the idea (`static/ideas_reader.js`, `static/ideas.js`, `static/app.js`)

Under the title, after the line of SPEC-0894 §4 (if any), one line per proposal:

| Kind | Line |
|---|---|
| `project` | `nw proposes the project <value>. <why>` |
| `epic` | `nw proposes the epic <value> (<title>). <why>` |
| `duplicate` | `nw proposes: this repeats <value> (<title>). Accepting closes this idea. <why>` |

Ids in a line are links, as elsewhere. The text is set as text, never as markup.

The idea's row of actions gets, per proposal, **Accept project** and **Reject project**, **Accept
epic** and **Reject epic**, or **Accept duplicate** and **Reject duplicate**, after Close and Keep
open where those show. They use the control of SPEC-0894: preview, confirm, kept across redraws,
and the list and idea loaded again after an apply. A saved build without `care.proposals` shows none
of this.

### 6. Actions (`dashboard/care_actions.py`)

The route `POST /api/care/<IDEA-n>/plan|apply` takes six more forms: `accept-project`,
`accept-epic`, `accept-duplicate`, `reject-project`, `reject-epic`, `reject-duplicate`. Identity,
CSRF check, audit line, cache expiry and the plan token are those of SPEC-0894 §5.

- A plan or apply needs the proposal of that kind on the `proposals` list of `idea_care.view`. The
  token is bound to the caller, the idea, the form, its state, title and Summary, and that listed
  proposal. A missing proposal or a changed bound fact is refused with 409 and writes nothing.
- Apply calls `idea_sort.accept` or `idea_sort.reject` with `decided_by` "a person on the Ideas
  page". Both get an `env` argument passed to `idea_care.who`; the dashboard passes an empty one, so
  the entry reads `Carried out by: a person` however the server was started. Their refusals are
  relayed as the 409's error text.

The preview's effects:

| Form | Effects |
|---|---|
| `accept-project` | The idea's project is set to the value. |
| `accept-epic` | The idea's epic is set to the value; the epic's spec is not changed. |
| `accept-duplicate` | The idea is dropped as a duplicate of the value (with its title); Undo on this page reopens it. |
| `reject-*` | The idea is not changed otherwise; `nw` does not propose this value (for a duplicate, this pair) again. |

An accepted duplicate is a close by `nw` at a person's word (SPEC-0896 §6), so the page then shows
it as closed by `nw`, with Undo.

### Map changes

- `Dashboard`: uses `Idea care` (reads and answers); `does` unchanged.

## Alternatives considered

- **A list of proposals in its own panel** — changes the approved layout, and the idea asks for the
  proposals on the idea and among the ideas `nw` asks about.
- **A third filter for proposals** — a proposal is a question `nw` asks, and the idea asks for it
  among those.
- **Buttons beside each proposal line** — a second place for actions; the row of actions already has
  preview and confirm.
- **No date on a proposal** — the filter is ordered newest first and the feed is by day.

## Acceptance criteria

- [x] An open idea with a standing project, epic or duplicate proposal shows one line per proposal
      under its title, with the value, its title where it has one and why, also an idea with no
      project; a proposal that no longer stands shows nowhere.
- [x] `nw asks N` counts and lists each idea with a question or a proposal once, newest first, and
      follows the chosen project.
- [x] "What changed lately" holds one `nw asks` line per idea with a dated question or proposal, and
      no counted check line includes an idea with a proposal.
- [x] A new proposal is stored with its date, a repeated rule pass keeps that date, and a proposal
      stored without one is still listed and can be answered.
- [x] Accept sets the project or epic, or closes the duplicate with `:FOLDED_INTO:`, as `nw idea
      care accept` does; the Log entry says a person decided and carried it out, also when the
      server's environment is that of an agent session.
- [x] Reject records the value in `:NW_REJECTED:` as `nw idea care reject` does, and the proposal
      leaves the page.
- [x] Each of the six actions is previewed first and audited, and shows on the page after the apply.
- [x] A plan or apply for a proposal that is missing, no longer stands or changed since the preview,
      or with a wrong CSRF or plan token, is refused and writes nothing.
- [x] An accepted duplicate shows as closed by `nw`, and its Undo reopens it.
- [x] A saved build without `care.proposals` draws as before.
- [x] The system map gives the use of `Idea care` by `Dashboard` the label `reads and answers`.

## Test plan

- **Automated tests:**
  - `tests/test_dashboard_idea_care.py` (has `pytestmark = pytest.mark.fast`), on a temporary ideas
    file and data dir: `care.proposals` in rows and details for each kind, an idea with no project,
    a proposal that no longer stands and one with no date; the feed lines and the checked count;
    plan and apply of the six forms with the written fields, Log entry and audit line, with an agent
    environment set for the server; each refusal; Undo of an accepted duplicate.
  - `tests/test_idea_sort.py`: the date is stored, kept by a second rule pass and listed; an older
    entry without it; the `env` argument of `accept` and `reject`.
  - `tests/js/ideas.test.js`, run by `node --test tests/js/ideas.test.js`: the filter's count and
    order, the proposal lines, the buttons' preview and confirm across a redraw, and a row without
    `care.proposals`.
  - `tests/test_system_map.py`: the map loads with the changed label.
- **Existing tests:** `tests/test_dashboard_page_logic.py`, `tests/test_idea_care.py`,
  `tests/test_dashboard_idea_actions.py`, `tests/test_dashboard_ideas_integration.py` and
  `tests/test_dashboard_assets.py` pass.
- **Manual verification:** none.
- **Regression guard:** `python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit
  0, and the project's gates pass.

### Test record (2026-12-29)

Run on this computer, all passing:

- `node --test tests/js/ideas.test.js` (55) and `node --test tests/js/ideas_reader.test.js` (42).
- `uv run pytest -q tests/test_dashboard_idea_care.py tests/test_idea_sort.py tests/test_system_map.py`
  (275), then `tests/test_dashboard_idea_care.py` again after one more assertion (46).
- `uv run pytest -q tests/test_dashboard_page_logic.py tests/test_idea_care.py
  tests/test_dashboard_idea_actions.py tests/test_dashboard_assets.py` (207) and
  `tests/test_dashboard_ideas_integration.py` (71).
- `python3 tools/test_tiers.py --check`, `python3 tools/system_map.py` and
  `python3 tools/spec_lint.py` exit 0.

The affected tests were left to gating.

Tests per criterion (`care` = `tests/test_dashboard_idea_care.py`, `sort` =
`tests/test_idea_sort.py`, `js` = `tests/js/ideas.test.js`):

- AC1: care::test_rows_and_details_carry_the_proposals,
  care::test_a_proposal_that_no_longer_stands_is_nowhere_and_one_may_lack_a_date,
  js::"one line per proposal under the title, after the question's, as text with ids as links"
- AC2: js::"`nw asks` holds each idea with a question or a proposal once, newest first"
- AC3: care::test_the_feed_has_one_line_per_idea_and_counts_no_proposed_one,
  care::test_a_checked_idea_with_a_proposal_is_not_counted
- AC4: sort::test_a_proposal_keeps_its_date_and_an_older_one_has_none
- AC5: care::test_each_answer_is_previewed_applied_and_audited (the three `accept-` cases),
  sort::test_the_env_given_says_who_answers
- AC6: care::test_each_answer_is_previewed_applied_and_audited (the three `reject-` cases)
- AC7: care::test_each_answer_is_previewed_applied_and_audited,
  js::"Accept and Reject are offered per proposal, previewed, then confirmed across a redraw"
- AC8: care::test_a_bad_csrf_value_or_plan_token_writes_nothing,
  care::test_a_proposal_changed_since_the_preview_is_not_answered,
  care::test_a_refusal_of_accept_or_reject_is_relayed,
  care::test_an_answer_for_an_id_two_ideas_carry_is_refused
- AC9: care::test_an_accepted_duplicate_shows_as_closed_and_undo_reopens_it
- AC10: js::"a row without `care.proposals` shows no proposal line or button"
- AC11: `tests/test_system_map.py` (the `Dashboard` uses `Idea care` assertion)

### As shipped

Built to the Design. Two existing assertions changed with it: a checked idea's `care` in
`tests/test_dashboard_idea_care.py` now has `proposals: []` (§2), and the map label asserted in
`tests/test_system_map.py` is `reads and answers` (Map changes).

## Rollout / migration

No data moves. Proposals already stored have no date: they show on their idea and in the filter,
listed after the dated ones, and have no line in "What changed lately".

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
