---
id: SPEC-0807
title: A child idea in another project than its epic gets a spec
short_title: "Epic in another repo"
status: done
owner: user
created: 2026-12-27
updated: 2026-12-27
source_idea: IDEA-1955
parent: none
kind: feature
---

## Context

A campaign for an idea whose epic lives in another project's repo cannot get a spec.
IDEA-1896 (project boardwright) has `:EPIC: SPEC-0785`, a `kind: epic` spec in nightwright's
`docs/specs/` whose Breakdown names IDEA-1896 as a boardwright child. `epic_context`
(`src/nightwright/agentic/spec_write.py:573`) looks only in the campaign's own worktree and raises
`:EPIC: SPEC-0785 is not an epic spec`, so campaign IDEA-1896-20261227-c91d parked with
`spec_write_failed`. Every later cross-project child parks the same way.

A bare `parent: SPEC-0785` would not be enough: two repos can both have that number, and a copy of
`tools/spec_lint.py` in the child repo rejects an id it does not have (rules 6 and 7). The identity
index (`src/nightwright/identity.py`) already reads the specs of every registered project.

```nw-picture
part: Ideas and specs
pictures:
  - type: stored data
    title: A spec can now belong to an epic that is in another project
    records:
      - {name: Idea, fields: ["the number of its epic"]}
      - {name: Child spec, where: "the idea's repo", fields: ["its epic, with the project if elsewhere"], mark: changed}
      - {name: Epic, where: "the epic's repo", fields: ["the ideas it breaks down into"]}
    links:
      - [Idea, Child spec, becomes]
      - [Child spec, Epic, belongs to]
      - [Epic, Idea, lists]
```

## Goals / Non-goals

**Goals**
- The spec writer finds an epic that lives in another project's repo and gets its text.
- `parent:` names that epic together with its project, and `tools/spec_lint.py`, run on the child
  repo's specs, accepts it.
- The writer prompt, `validate_spec_change`, the link checks, the identity index and the
  dashboard's epic grouping read that value the same way.
- A missing epic is reported with the repos that were looked in.

**Non-goals**
- Changing the `:EPIC:` idea property. It stays a bare id.
- Changing how `nw spec new --from-idea` or outbound (outbox) specs fill `parent:`.
- Reading another repo from `tools/spec_lint.py`. A lint run has one checkout.
- `nw links repair` writing a qualified `parent:`. It keeps reporting such a missing line as
  `unexpressible`.

## Decision

A `parent:` value is either a bare id, which means an epic in the same repo (unchanged), or
`<Project>/<id>` (for example `parent: Meta-Tools/SPEC-0785`), which means an epic in that project.
The spec writer resolves the idea's `:EPIC:` to one of the two with a rule that the identity index
also uses. The linter checks only the form of a qualified value, because it cannot see the other
repo. The writer, which can, has already checked that the epic exists.

## Design

### The value

- `spec_links.split_ref(value) -> (project | None, id)`: the one parser of the qualified form.
  A project matches `[A-Za-z0-9][A-Za-z0-9_.-]*`, an id `[A-Z][A-Z0-9]*-[0-9]{4}`. It stays
  stdlib-only, like the rest of `spec_links.py`.
- `docs/specs/spec.schema.json`: the `parent` pattern becomes
  `^(SPEC-[0-9]{4}|none|[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Z][A-Z0-9]*-[0-9]{4})$`.
- `docs/specs/SCHEMA.md`: the `parent` row and *Epics & sub-specs* describe both forms.

### Which epic an `:EPIC:` means

One function in `identity.py` resolves a bare `:EPIC:`. The writer, `_epic_sources`,
`idea_epic_sources` (the link check of `nw queue add`, `nw spec new` and `nw spec reserve`) and
`links_repair._idea_ref` all use it. For id E and an idea of project P, the first that applies:

1. The epic with id E whose Breakdown names the idea (`existing IDEA-N`). If epics with id E in two
   projects both name it, the result is ambiguous.
2. The epic E of project P.
3. The epic E of the internal project (`Meta-Tools`).
4. None.

"Epic" means a spec with `kind: epic`. A spec with that number and another kind is skipped. For
project P the writer reads the campaign's worktree, not the main checkout. A third project's epic
is found only through rule 1.

`_epic_ref` also reads a qualified value: it takes the project and id as written, with no fallback
to another project. So the `parent` source, the `:EPIC:` source and the Breakdown source of one
child give the same `(project, id)` and do not report `conflicting_epic`.

### Spec writer

- `_prepare_spec_write` resolves the epic in every mode that resolves it today and records
  `state.spec_write.parent`: the bare id when the worktree has the epic, else
  `<epic project>/<id>`. `state.idea.epic` is not changed.
- An idea with no `:EPIC:` that exactly one epic's Breakdown names, in another project, records
  `<epic project>/<id>`. `_idea_record_epic` and `_amend_link_idea` take the epic from that
  Breakdown (today `breakdown_epic` returns none for it), rule 1 above gives its project, and
  `epic_context` reads it from that repo. `breakdown_epic` and `nw spec new --from-idea` stay
  unchanged.
- `epic_context` returns the epic's text from the repo where it was found. Its wording asks for
  `parent: <recorded value>` and, for another repo, says which project the epic is in. The listed
  children are the specs of the epic's repo with `parent: <id>` and those of the worktree with the
  recorded value, each once.
- `write_rules`, `_front_matter_problems` and `_amend_links` use the recorded value in place of
  `idea.epic`. An amend resolves it for its `link_idea`. A split keeps copying the original's
  `parent`.
- If the worktree's `spec.schema.json` rejects the qualified value, no writer is started. The
  `ValueError` names the value and the schema file.
- Errors (the campaign parks `spec_write_failed`, as today):
  - `:EPIC: <id> not found in <project> (<directory>), ...`, listing every repo looked in. A spec
    with that number that is not an epic is added as `<project>'s <id> is not kind: epic`.
    A project that cannot be read is marked `unreadable`.
  - `:EPIC: <id> is ambiguous: ...`, naming both epics.
  - An epic of the campaign's own project that is in the main checkout but not in the worktree is
    reported as such, so that the branch can be updated.

### Linter and other readers of `parent`

- `tools/spec_lint.py`: rules 6 and 7 skip a qualified `parent` (the schema checks its form). It
  never counts as a child of a local epic with the same number, in the done rule or the ledger
  rollup. The Breakdown conflict check needs no change: a qualified value differs from every local
  epic id, so a local epic naming the same idea is still a conflict.
- `agentic/orders.py`: files the child under `(named project, id)`, not under the child's project.
- `agentic/followups.py` and `agentic/remainders.py`, which copy `parent` into a new idea's
  `:EPIC:`: they copy the bare id, or no epic when the child's repo has its own epic with that
  number (the bare id would then mean the wrong one).

### Dashboard

- `agentic/roadmap_view.py`: `_LINK` accepts the qualified form. A row's `parent` becomes
  `{id, title, project}`, with `project` only for another repo, and the title is read from that
  repo (null when it cannot be read).
- `static/lanes.js` groups and matches children by `parent.project || project`.
  `static/app.js` shows `Part of: <Project>/<id> <title>` in the existing line.
- The ideas pages and the roadmap map already read identity records and need no change.

## Alternatives considered

- **Bare `parent: SPEC-NNNN`, resolved by the identity rule.** The child repo's lint would have to
  accept any unknown number, and a number both repos have would silently mean the local spec.
- **A separate `parent_project:` key.** A reader that ignores the new key would still read a local
  spec. A qualified value matches no local id, so it cannot be taken for one.
- **Copy the epic into the child repo.** Two copies of an epic would drift.

## Acceptance criteria

- [x] A campaign of an idea in another project than its epic gets through the spec writer: the
      writer prompt holds the epic's text and asks for `parent: <Project>/<id>`, with or without
      `:EPIC:` when the epic's Breakdown names the idea.
- [x] A spec with that value passes `validate_spec_change` and this repo's `tools/spec_lint.py`,
      run on the child repo's specs directory. A bare or differently qualified `parent` is rejected
      by `validate_spec_change`.
- [x] When the child repo has an unrelated non-epic spec with the epic's number, the other repo's
      epic is used and lint does not report `is not kind 'epic'`.
- [x] When both repos have an epic with that number, the one whose Breakdown names the idea is
      used; with no Breakdown line, the child repo's own; with both naming it, the campaign parks
      with `ambiguous`.
- [x] A missing epic parks with `not found in` followed by every repo looked in, and no message
      says `not an epic spec`.
- [x] A same-repo epic gives the same `parent`, prompt children and lint result as before.
- [x] A worktree schema that rejects the qualified value parks before a writer run starts.
- [x] The identity index gives a child with a qualified `parent`, its `:EPIC:` and the Breakdown
      line one epic and epic project, with no `conflicting_epic` finding, and `idea_epic_sources`
      reports no fault for it when both repos have an epic with that number.
- [x] `tools/spec_lint.py` does not count a child with a qualified `parent` under a local epic of
      the same number.
- [x] The roadmap rows and the lanes group the child under the other project's epic, and order
      expansion files it under that epic.
- [x] A follow-up or remainder idea made from such a child gets the bare `:EPIC:`, or none when
      the child repo has its own epic with that number.
- [x] `docs/specs/SCHEMA.md` describes the qualified form.
- [x] (post-merge) Campaign IDEA-1896-20261227-c91d, resumed, gets past spec writing with
      `parent: Meta-Tools/SPEC-0785`. Check: resume the campaign and read the `parent:` line of the
      spec it writes.

## Test plan

- **Automated tests:**
  - New `tests/test_spec_write_cross_repo.py` (`pytestmark = pytest.mark.fast`), with two temporary
    repos and a project registry (`tests/identity_fixtures.py` where it fits):
    - child in another repo: epic text and qualified value in the context and write rules; a spec
      with that value passes `validate_spec_change` and the loaded `tools/spec_lint.py` checks on
      the child's specs directory; a bare value is rejected;
    - same number in both repos: non-epic local spec; two epics with a Breakdown line on the other
      one, on neither, and on both;
    - epic missing: the message lists both repos and the non-epic match;
    - same-repo epic: bare value and child list unchanged;
    - no `:EPIC:`, only a Breakdown line in the other repo: the campaign's idea record and an
      amend both get the epic, and the writer asks for the qualified value;
    - worktree schema that rejects the qualified value;
    - a local epic with the same number does not count the child (done rule and rollup), and a
      local Breakdown naming the same idea is still a link conflict.
  - `tests/test_agentic_spec_writer.py`: a campaign in a second project with an internal epic
    writes its spec and does not park; update any assertion on the old message.
  - `tests/test_identity.py`: qualified `parent`, `:EPIC:` and Breakdown agree, with and without a
    local spec of the same number; with an epic of that number in both repos and the other one's
    Breakdown naming the idea, `epic_fault` of `idea_epic_sources` is empty.
  - `tests/test_roadmap_view.py`: the row's `parent` holds the other project and title.
  - `tests/test_dashboard_page_logic.py`: lanes group and match by the parent's project.
  - `tests/test_orders.py`: the child is filed under the other project's epic.
  - `tests/test_agentic_remainders.py`: the `:EPIC:` of a remainder or follow-up idea, both cases.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none before merge.
- **Regression guard:** the same-repo cases above and the existing tests of the named files;
  `python3 tools/spec_lint.py` exits 0; the project's gates pass.

### Test record (2026-12-27)

Ran `uv run pytest -q -n 5` on `tests/test_identity.py`, `tests/test_orders.py`,
`tests/test_roadmap_view.py`, `tests/test_dashboard_page_logic.py`,
`tests/test_agentic_remainders.py`, `tests/test_spec_write_cross_repo.py` and
`tests/test_agentic_spec_writer.py`: 455 passed and one source guard failed, on a line since
rewritten. After that fix `tests/test_identity.py` and `tests/test_spec_write_cross_repo.py` passed.
`python3 tools/test_tiers.py --check` exits 0. The affected tests are left to gating. Below, `XR` is
`tests/test_spec_write_cross_repo.py` and `SWR` is `tests/test_agentic_spec_writer.py`.

- AC1: `SWR::test_child_of_an_epic_in_another_repo_is_written` (with `:EPIC:` and Breakdown only),
  `XR::test_a_child_known_only_from_a_breakdown_line`,
  `SWR::test_amend_adds_the_qualified_parent_of_an_epic_in_another_repo`
- AC2: `XR::test_epic_in_another_repo_is_found_quoted_and_accepted`
- AC3: `XR::test_a_local_non_epic_with_the_same_number_is_passed_over`
- AC4: `XR::test_two_epics_with_one_number`, `XR::test_a_third_project_s_epic_needs_a_breakdown_line`
- AC5: `XR::test_a_missing_epic_names_every_repo_looked_in`,
  `XR::test_an_own_epic_missing_from_the_worktree_is_reported_as_such`,
  `SWR::test_epic_idea_naming_no_epic_spec_parks_without_a_run`
- AC6: `XR::test_a_same_repo_epic_is_unchanged`,
  `SWR::test_epic_child_is_written_with_the_parent_and_the_prompt_names_the_epic`
- AC7: `SWR::test_a_schema_without_the_qualified_form_parks_before_a_writer_run`,
  `XR::test_a_schema_that_rejects_the_qualified_value`
- AC8: `tests/test_identity.py::test_a_qualified_parent_epic_and_breakdown_agree`,
  `tests/test_identity.py::test_a_breakdown_line_picks_between_two_epics_of_one_number`
- AC9: `XR::test_a_local_epic_of_the_same_number_does_not_count_the_child`
- AC10: `tests/test_roadmap_view.py::test_a_parent_in_another_project_has_its_project_and_title`,
  `tests/js/page_logic.test.js` "lanes: a child of an epic in another project ..." (run by
  `tests/test_dashboard_page_logic.py::test_page_logic_under_node`),
  `tests/test_orders.py::test_a_child_of_another_projects_epic_is_in_its_order`
- AC11: `tests/test_agentic_remainders.py::test_a_part_and_a_follow_up_of_a_qualified_parent`
- AC12: `XR::test_schema_doc_describes_the_qualified_form`

Added after review, for edge cases: `SWR::test_amend_of_a_spec_with_a_parent_never_resolves_the_idea_s_epic`
(checked to fail without the guard),
`SWR::test_amend_parks_before_a_writer_run_when_the_schema_rejects_the_parent` and
`XR::test_a_breakdown_line_gives_no_epic_when_two_list_the_idea_or_it_is_outbound`. The amend and
`two_list` tests of both files passed (26).

After the second review: `XR::test_an_own_epic_only_on_a_live_branch_is_not_replaced_by_another_repo_s`
(AC4, AC5) and `tests/test_identity.py::test_a_breakdown_line_picks_the_epic_of_an_outbound_spec_s_bare_parent`
(AC8). `XR` and `tests/test_identity.py` passed.

## Rollout / migration

No data moves. Existing bare `parent:` values keep their meaning. A repo with its own copy of
`spec.schema.json` and an older `parent` pattern gets a park that names the file to widen. That check
reads only the schema, not the repo's linter.

Before resuming IDEA-1896-20261227-c91d, boardwright's copies of `spec.schema.json` and
`tools/spec_lint.py` must accept the qualified form. On 2026-12-27 its main checkout has neither
file, so nothing there needs a change unless one has been added. After the merge and that check,
resume the campaign.

### As shipped (2026-12-27)

- A follow-up or remainder idea gets the bare `:EPIC:` only when rules 2 and 3, applied to its own
  project, give the epic that `parent` names; otherwise none. This also covers an epic in a third
  project, where the Design's rule would have copied an id that resolves to nothing.
- The roadmap also sets `parent` on the row of another project's campaign, read from the campaign's
  spec when its value is qualified. A child in another repo has no listed spec row, so without this
  it would not be grouped under the epic.
- An epic of the idea's own project that is only on another live campaign's branch parks the writer
  too, rather than another repo's epic of that number standing in for it.
- An amend resolves its `link_idea`'s epic only when the spec has no `parent` line, so an amend that
  adds no `parent` never parks on it.

## Split remainders

- IDEA-1970 — Count children in other repos when an epic closes — the done rule and ledger rollup of `tools/spec_lint.py`, the dashboard's epic tally and closable mark, `nw spec verify` and the next hints see only same-repo children; count qualified-parent children wherever the other repos can be read (needs: this)
- IDEA-1971 — Accept a qualified parent in other repos' linters — widen the `parent` pattern in `docs/specs/spec.schema.json` and make rules 6 and 7 of `tools/spec_lint.py` skip a qualified value in each project that carries its own copy, boardwright first if it has one by then (needs: this)

## Post-merge checks

- AC13 — passed 2026-12-27 — IDEA-1955-20261227-892f — resume the campaign and read the `parent:` line of the spec it writes. — evidence: 2026-12-27: IDEA-1896-20261227-c91d was resumed at 21:11 with the runner on 5c489581. Its spec was written at 21:22 and accepted at 21:23; boardwright's docs/specs/0003-system-map-for-boardwright.md on the campaign branch has 'parent: Meta-Tools/SPEC-0785'.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual steps performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
