---
id: SPEC-0850
title: The Get started guide works exactly as written
short_title: "Get started works as written"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2067
parent: SPEC-0844
kind: feature
tags: [onboarding, docs]
---

## Context

A new user who follows `docs/product/guides/get-started.md` cannot finish it. What the walk of
2026-12-28 and the code show:

- `nw spec new --from-idea IDEA-001` is refused with "has no epic link". A new idea with no
  `:EPIC:` is refused by `_epic_link` (`src/nightwright/agentic/queue.py`), the one check of
  `nw queue add`, `nw spec new` and `nw spec reserve` (SPEC-0726, SPEC-0730, SPEC-0738). Epics
  are how nightwright plans its own work; a new project has none.
- `docs/specs/TEMPLATE.md` has the comment `# milestone: "M?: <phase>"`, which `nw spec lint`
  reports as a leftover placeholder once the spec is `accepted`. The guide also asks the reader to
  fill in three sections only, which leaves the template's other placeholders in place.
- The README's install steps require `agentic.conductor.prices` and launch a conductor. The guide
  does neither. Neither mentions the dashboard, and neither says that the agents that change code
  run with `permission_mode: bypassPermissions` by default.
- The product page advertises `nw spec verify`, which refuses every spec of an outside project
  (`src/nightwright/verify.py`, SPEC-0117).
- No test runs the documented commands, so the guide can go stale unnoticed.

An **outside project** here is any project other than nightwright's own (`INTERNAL_PROJECT` in
`src/nightwright/rules.py`).

```nw-picture
part: Ideas and specs
picture: none
```

## Goals / Non-goals

**Goals**
- A new user gets from install to a queued item by copying the guide's commands and file contents.
- The README and the guide say the same about configuration, the conductor, the dashboard and what
  the agents are allowed to do.
- `nw spec verify` works for the spec the guide has the reader write.
- A test fails when the guide stops working.

**Non-goals**
- Changing the default permission mode, or other neutral defaults and wording (IDEA-2069).
- Reporting setup problems before work starts, including changes to `nw doctor` (IDEA-2070).
- What an empty dashboard shows (IDEA-2068).
- How an idea without a project is treated (IDEA-2065).
- Changing the epic rules for nightwright's own ideas, or what `nw spec lint` counts as a
  placeholder.

## Decision

For an outside project a missing epic means "no epic": nothing is refused, warned or reported as
missing. The spec templates no longer carry a line that fails lint. The guide gives complete file
contents and every command, the README agrees with it, and both name the dashboard and state the
permission mode of the agents that change code. `nw spec verify` accepts outside specs. A test reads the commands from the
guide and runs them in an isolated home.

This replaces two earlier rules for outside projects only: the epic-link refusal of SPEC-0726 and
SPEC-0730, and SPEC-0117's refusal of outbound ids. The rest of those specs stands.

## Design

### Missing epic (`agentic/queue.py`, `identity.py`)

- `_epic_link`: when the idea has no epic source (no `:EPIC:`, none given, no Breakdown line naming
  it) and the spec's `project` is an outside project, return `(None, [])`. Nothing is written to
  the idea, so a Breakdown line added later does not conflict with a stored `none`. The scaffolded
  spec gets `parent: none` as `specs._idea_parent` already does.
- This covers `nw spec new --from-idea`, `nw spec reserve --specs-dir DIR --from-idea` and
  `nw queue add` of an idea, which share the function.
- Without `--specs-dir` the reserved number is one of nightwright's own specs, so the epic rule of
  nightwright's own project still applies.
- Unchanged for outside projects: a given or stored epic that does not exist, conflicting epics,
  and the `source_idea` / `parent` keys required in a spec's front matter.
- `identity.py`, the link check behind `nw links check`: no `missing_epic` entry for a record whose
  project is an outside project. `unresolved_epic` and `conflicting_epic` are unchanged.

### Templates

In `docs/specs/TEMPLATE.md` and `docs/specs/TEMPLATE-epic.md` the commented example becomes
`# milestone: "M1: first release"`. The placeholder rule in `specmeta.py` and `tools/spec_lint.py`
stays.

### `nw spec verify` for outside specs (`verify.py`)

`verify_spec` no longer raises for an outbound id. It finds the outbox spec, and audits the file at
its `target_spec_path` (the copy in the project's repo, which campaigns update) when that file
exists, else the outbox copy. It calls `verify_spec_file` with that file's directory as
`specs_dir` and the same `cfg`, so the checks and the `nw.spec.verify.v1` payload are those of an
internal spec. An unknown id is still an error that names the id. `--file` is unchanged. The
command's help, `skills/nw-verify/SKILL.md` and `skills/nw-implement-spec/SKILL.md` stop saying
that the command is for internal ids only; the judgment part of the `/nw-verify` procedure for
portable specs stays.

### The guide (`docs/product/guides/get-started.md`)

Keep its five steps and change what stops a reader:

- **Before you begin:** the repository has a GitHub remote (the `pr` policy pushes to it). A short
  paragraph says: "The agents that change your code (such as the implementer) run with
  `permission_mode: bypassPermissions` by default, so they can run any command as your user without
  asking. `agents.permission_mode` in `.nw/project.yaml` accepts `dontAsk` or `acceptEdits` for
  them instead. Reviewers are read-only and do not use this setting."
- **Setup:** commands for any directory the later steps need. Setup says that `nw doctor` reports
  `agentic.prices` until prices are set, and that this matters only for launching the conductor or
  a steward.
- **Spec:** the markdown block is the whole body below the front matter, with `Context`,
  `Decision`, `Acceptance criteria`, `Test plan` and `Definition of done`, and the reader replaces
  the scaffolded body with it. `nw spec lint ACME-0001` follows. One sentence says what to do when
  the review answers `revise`.
- **Commit and push:** the `git` commands that commit `.nw/project.yaml` and the exported spec on
  the main branch and push it to `origin`, because with the `pr` policy a campaign starts from
  `origin/main`.
- **Queue:** `nw queue add ACME-0001` (the dry run) before the `--yes` form.
- **After the merge:** pull, then `nw spec verify ACME-0001`.
- **Dashboard:** `nw dashboard install` for systems with systemd, and `nw serve --dashboard` run in
  a terminal for the others, with the address to open.
- The conductor stays optional, and the guide says that launching it needs
  `agentic.conductor.prices`.

### README

"Install and start working" uses the same configuration keys and the same order as the guide, lists
the conductor and steward as optional with the prices requirement there, shows the two dashboard
routes, states the permission mode with the same paragraph as the guide (limited to the agents
that change code), and points to the guide.

### Guide test (`tests/test_get_started_guide_e2e.py`)

- The test sets `HOME` to a temporary directory and unsets the `NW_*` and `XDG_*` directory
  variables, so the paths the guide names are the ones used. It creates the example repository at
  `~/src/acme` with a first commit, sets a git identity, and uses the fake persona runner
  (`NW_AGENTIC_FAKE_SCRIPT`) to answer `nw spec review` with `approve`. It needs no network,
  `claude` or `gh`.
- The example repository has a local bare repository as `origin`, so the guide's `git push` runs
  without network.
- `nw doctor --fix-hints` is run, and its exit status is not checked, because it reports on the
  host's tools and on optional settings; the test fails only if it crashes.
- It reads the fenced blocks of the guide: `yaml` blocks become the config file and the edited keys
  of `.nw/project.yaml`, the `markdown` block becomes the spec body, and every command line of the
  `bash` blocks is run in the guide's order with the worktree's `nightwright`. Setting
  `status: accepted` is the one edit the test makes that the guide states in prose.
- A command that cannot run in a test is on an explicit list in the test, each with its reason:
  clone, `uv sync`, `uv tool install`, `nw queue run --detach`, `nw queue watch`,
  `nw campaign log` and `git pull`. `nw dashboard install` runs with `--dry-run`, and
  `nw serve --dashboard` is started on a loopback port, asked for `/api/snapshot` and stopped.
  A command that is neither run nor listed fails the test.
- Every `nw` command in the README's install section must be one the guide has, or on a second
  explicit list (`nw skills install`, `nw completion install`, `nw queue conductor-launch`,
  `nw queue steward-launch`).
- A failure the test finds in a step not named above is fixed in the guide or in `nw`, and noted
  under `### As shipped`.

## Alternatives considered

- **Show `--no-epic` in the guide** — makes a new user learn about epics to add one flag.
- **Write `:EPIC: none` for outside ideas** — conflicts with a Breakdown line added later.
- **Correct the product page instead of supporting outside specs** — the loop's users build outside
  projects, and `verify_spec_file` already audits any spec file.
- **A separate test script with its own command list** — drifts from the guide.

## Acceptance criteria

- [x] In an isolated home, the guide's commands and file contents, used in order, succeed
      (`nw doctor` may report findings) up to and including `nw queue add ACME-0001` (a dry run) and
      `nw queue add ACME-0001 --yes`, and after the guide's commit and push, `origin/main` holds
      `.nw/project.yaml` with the guide's gate and the exported spec.
- [x] A new idea of an outside project with no epic is promoted by `nw spec new --from-idea` and
      `nw spec reserve --specs-dir DIR --from-idea`, and queued by `nw queue add`, with no epic
      refusal or warning.
      The spec has `parent: none` and the idea gets no `:EPIC:`.
- [x] The same idea in nightwright's own project is still refused, as is an outside idea with an
      unknown or conflicting epic, and `nw spec reserve --from-idea` without `--specs-dir` for an
      outside idea with no epic.
- [x] `nw links check` reports no `missing_epic` for an outside project, and still reports it for
      nightwright's own.
- [x] A spec scaffolded from either template has no `# milestone: "M?` line, and the guide's
      finished spec passes `nw spec lint` with status `accepted`.
- [x] `nw spec verify ACME-0001` audits the copy in the project's repo, or the outbox copy when
      there is none, and `--strict` exits 1 when a mechanical check fails.
- [x] The guide and the README both show `nw dashboard install` and `nw serve --dashboard`, state
      that the agents that change code run with `bypassPermissions` by default and how to change it,
      and describe the conductor as optional with `agentic.conductor.prices` needed to launch it.
- [x] The guide says that `nw doctor` reports `agentic.prices` until prices are set, and that this
      matters only for launching the conductor or a steward.
- [x] The test fails when the guide gains a command that is neither run nor listed, or the README's
      install section gains an `nw` command that the guide and the list lack.

## Test plan

- **Automated tests:**
  - New `tests/test_get_started_guide_e2e.py`, with `pytestmark = pytest.mark.integration`: the
    guide walk and README check of *Design*; the finished spec passes `nw spec lint`; the
    dashboard answers on loopback; assertions on the permission mode, dashboard and conductor
    statements in both files and on the `agentic.prices` sentence in the guide; the check of
    unlisted commands, exercised on a sample text; `.nw/project.yaml` and the exported spec on
    `origin/main` of the bare repository.
  - `tests/test_queue_add_links.py`: outside and own project with no epic, through `queue add`,
    `spec new` and `spec reserve --specs-dir`; unknown and conflicting epics, and an outside idea
    through `spec reserve` without `--specs-dir`, still refused.
  - `tests/test_links_check.py`: `missing_epic` by project.
  - `tests/test_verify.py`: replace `test_verify_outbound_refused` with tests of the repo copy, the
    outbox fallback, an unknown outbound id and `--strict`.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none; the guide walk is the new test.
- **Regression guard:** the named test files and the project's gates pass, and
  `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-28)

`uv run pytest -q tests/test_get_started_guide_e2e.py tests/test_queue_add_links.py
tests/test_links_check.py tests/test_verify.py tests/test_docs_readme_front_door.py` passed, as did
the product docs tests (`test_docs_product_reference`, `_guides`, `_ia`, `test_docs_two_pillars`).
`python3 tools/test_tiers.py --check` and `python3 tools/spec_lint.py` exit 0. The affected tests
were left to gating.

- AC1: `tests/test_get_started_guide_e2e.py::test_the_guide_works_as_written`
- AC2: `tests/test_queue_add_links.py::test_an_outside_idea_needs_no_epic`
- AC3: `tests/test_queue_add_links.py::test_an_own_idea_without_an_epic_is_still_refused`,
  `::test_a_new_idea_without_an_epic_is_refused_and_unchanged`,
  `::test_an_outside_idea_with_a_bad_epic_is_still_refused`,
  `::test_a_reserve_without_a_specs_dir_is_nightwrights_own`
- AC4: `tests/test_links_check.py::test_missing_epic_by_project`
- AC5: `tests/test_get_started_guide_e2e.py::test_the_guide_works_as_written`
- AC6: `tests/test_verify.py::test_verify_outbound_audits_the_copy_in_the_repo`,
  `::test_verify_outbound_falls_back_to_the_outbox_copy`, `::test_cli_verify_outbound_strict`,
  `::test_verify_unknown_outbound_id_is_named`
- AC7: `tests/test_get_started_guide_e2e.py::test_both_pages_state_permissions_dashboard_and_conductor`
- AC8: `tests/test_get_started_guide_e2e.py::test_the_guide_explains_the_doctor_prices_finding`
- AC9: `tests/test_get_started_guide_e2e.py::test_a_command_neither_run_nor_listed_is_reported`,
  `::test_the_readme_install_section_follows_the_guide`

## Rollout / migration

One change, no data migration. Specs already scaffolded keep their milestone comment; deleting that
line clears the lint error.

### As shipped

- The guide test sets `NW_AGENTIC_RUNNER=fake` as well: `NW_AGENTIC_FAKE_SCRIPT` alone does not
  select the fake runner. Besides the list of commands that cannot run, it keeps the list of the
  commands it runs, so that a new command is in neither and fails.
- The guide's criterion starts with "I can", so that `nw spec lint` and `nw spec export` do not warn
  about a missing outcome. `nw spec lint` still warns that there is no `## Design` section.
- The guide adds `mkdir -p ~/.config/nightwright ~/org`, and commits the config together with the
  spec at the end of step 3.
- To stay within SPEC-0147's 120 lines, the README's install section is compact and some README
  paragraphs are rewrapped. The lines `nw snapshot` (the retention note still names it), `nw
  profiles list` and the quick tour's `nw queue conductor-launch` are gone, as are `uv run nw
  --help` and the notes on `nw_checkout`, the default `org_ideas_file` and Cursor's price table.
- `tests/test_links_check.py::test_project_named_only_by_an_idea` relied on `missing_epic` for an
  outside project. Its idea now names an unknown epic, which is still a finding.
- `test_verify_outbound_refused` is replaced, as the Test plan says.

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
