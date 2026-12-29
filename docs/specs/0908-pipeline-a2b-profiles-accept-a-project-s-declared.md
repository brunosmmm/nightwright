---
id: SPEC-0908
title: "Pipeline A2b: profiles accept a project's declared reviewers"
short_title: Profiles accept declared reviewers
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
milestone: "M9: agentic workflow"
kind: feature
parent: SPEC-0348
tags: [agentic, review, personas, profiles, project-config]
source_idea: IDEA-2305
depends_on: [SPEC-0370, SPEC-0371, SPEC-0394]
---

## Context

A project can declare its own reviewers in `<main checkout>/.nw/personas/`
([SPEC-0371](./0371-pipeline-a2-role-limited-custom-personas.md)), with run settings and a
request builder ([SPEC-0394](./0394-declared-persona-run-settings-routing-and-requests.md)). No
profile can list one:

- `profiles._check_reviewers` (`src/nightwright/agentic/profiles.py`) accepts only the builtin
  read-only reviewers, and requires a `personas.<name>` settings entry for each.
- `profiles.validate_profile_doc` refuses every non-builtin name under `personas:`.
- `profiles.reviewers_of` returns `profile["reviewers"]` as written, and the queue reads its
  review set from it. A declared name reaching the queue would fail in `get_persona` (builtin
  only without a project root) or leave `_pending_reviewers` waiting.

This is child A2b of the epic. The human decided on 2026-12-29 (ESC-0163) that nightwright is
changed once a trial shows a board reviewer finds known faults; the trial (IDEA-2303) found 8 of
9. Pipeline A3 (IDEA-717) follows and makes the queue run these reviewers.

```nw-picture
part: Agent runs
picture: none
```

## Goals / Non-goals

**Goals**
- G1. A project's profile may list the read-only reviewers that the same project declares, next
  to or in place of the builtin ones.
- G2. An unknown or non-reviewer name is refused with a message that names the profile, the
  persona and what is wrong.
- G3. Every other project and profile resolves and runs as before.
- G4. Until A3, the queue never requests or waits for a declared reviewer. A listed declaration
  that is broken or removed still makes the profile fail to resolve, as any broken profile does
  today.

**Non-goals**
- Running declared reviewers in the queue (review set, `when` / `required`, triage, adoption,
  watch chips, a `config_invalid` park of its own for declarations): Pipeline A3, IDEA-717. Here
  a listed broken declaration parks only through the existing broken-profile path.
- Pipeline definitions and selection (B1 to B4).
- Reviewers declared in the user config dir (`<config dir>/personas/`): refused in profiles as
  today. The idea asks for the reviewers the project declares.
- Declared names in builtin, user or `config.yaml` profile layers: refused as today. A profile
  of a project is one in its `.nw/profiles/`.
- Declared implementer or triager personas in profiles.

## Decision

A profile in a project's `.nw/profiles/` may name that project's declared reviewers in
`reviewers:`, and may override their run settings under `personas.<name>`. Names are checked
against the declarations in the project's main checkout when the profile is resolved. No
`personas.<name>` entry is added to the resolved profile, so
`personas.declared_settings` (SPEC-0394) keeps supplying the settings.
`profiles.reviewers_of`, the queue's one source for the review set, returns only the builtin
reviewers of the list, or `conformance_reviewer` when none is left. `queue.py` is not edited.

## Design

Example, `<main checkout>/.nw/profiles/balanced.yaml`:

```yaml
schema: nw.profile.v1
reviewers: [conformance_reviewer, board_reviewer]   # board_reviewer: .nw/personas/
personas:
  board_reviewer: {effort: high}                    # optional override
```

All code changes are in `agentic/profiles.py` and `agentic/cli_profiles.py`.

**File validation.** `validate_profile_doc` takes a flag that lets an unknown name under
`personas:` through; `load_layers` sets it for the `project` layer only (through `_read_dir`).
The settings keys of such an entry are validated as for any persona. The default and the other
three layers are unchanged.

**Resolution.** `_resolve` also receives `cfg` and `project_root` (from `resolve_profile`,
`check_all` and `cli_profiles`; `builtin_profiles` passes none). Only when the merged profile
names a non-builtin persona, in `reviewers` or `personas`, does it call
`persona_defs.scan(project_root, user_dir=user_personas_dir(cfg))` and keep the `project` layer
entries. Without a `project_root` there are none. `project_root` is the project's main checkout,
so a campaign worktree's copy is never read.

**`_check_reviewers`** takes those entries. A name is accepted when it is a builtin reviewer (as
today), or a valid declared entry with `role: reviewer`. A declared reviewer needs no
`personas.<name>` entry; one with `read_only: false` is refused. The listing must come from the
project layer: the last delta in the chain that sets `reviewers` is a `project` layer file.

| Case | Message (after `profile '<p>': `) |
|---|---|
| no builtin and no project declaration of that name | `unknown reviewer persona '<n>'; known reviewers: <builtins and the project's declared reviewers>` |
| builtin or declared persona with another role | `persona '<n>' is not a reviewer persona` |
| declaration has problems | `reviewer '<n>' has a broken declaration: <first problem> (see nw personas validate)` |
| declared reviewer, list set outside `.nw/profiles/` | `reviewer '<n>' is declared by the project; only a profile in its .nw/profiles may list it` |
| listed twice, or `read_only: false` | as today |

A non-builtin name under `personas:` that is not a valid declared reviewer is refused as
`<origin>: personas.<n>: unknown persona; known: …`, or with `not a reviewer persona` for a
declared persona of another role.

A listed declaration that is later broken or removed makes the profile fail to resolve, which
the queue treats like any other broken profile. For a live campaign between two runs,
`queue.tick` parks it `config_invalid` with `profile: <message>` as the detail and starts no
run, and resumes it once the profile resolves again. This is today's code in `queue.py`.

**Queue filter.**

```python
def reviewers_of(profile):
    from . import personas as PS
    return [r for r in profile.get("reviewers") or [] if r in PS.REVIEWER_PERSONAS] \
        or ["conformance_reviewer"]
```

The resolved `profile["reviewers"]` keeps the list as written (`nw profiles show|list`,
`profile_sha256`). A3 replaces this filter.

**Telling the user.** A `check_all` result for an ok profile that lists declared reviewers gets
`not_run: [names]`; other results keep today's keys. `nw profiles check` prints under that
profile: `declared reviewers not run yet (Pipeline A3): <names>; the queue runs <reviewers_of>`.
`--json` carries `not_run`.

**Docs.** In `docs/product/loop/persona-runs.md`, *Declared personas*, replace the statement that
profiles cannot name them: a `.nw/profiles/` profile may list the project's declared reviewers,
and the queue does not run them until A3.

## Alternatives considered

- **Accept declared names from any profile layer resolved for the project** — several callers
  resolve a profile without a project root (for example `queue.slots_for` and the merge
  request), so a user or `config.yaml` profile naming a project reviewer would work in some
  commands and fail in others. A `.nw/profiles/` file is only seen with the root.
- **Copy the role-default settings into `personas.<name>` at resolve time** — the copy would
  outrank the definition's own `model` (ruled out in SPEC-0394).
- **Filter in `queue.py`** — `reviewers_of` also serves `waits`, `escalations` and the TUI; one
  filter there covers them all and leaves the queue module untouched.

## Acceptance criteria

- [x] AC1. A `.nw/profiles` profile resolved for its project accepts
      `reviewers: [conformance_reviewer, board_reviewer]` and `[board_reviewer]`, where
      `board_reviewer` is a declared reviewer, with and without a `personas.board_reviewer`
      entry; `profile["reviewers"]` is the list as written and no entry is added under
      `personas`.
- [x] AC2. A `personas.board_reviewer` entry in that profile reaches
      `personas.declared_settings` and overrides the definition's value; a bad setting key or
      value in it is refused.
- [x] AC3. Each row of the message table is refused with that message, including a declared
      implementer, a broken declaration, a user-declared reviewer and another project's
      reviewer; a non-reviewer or unknown name under `personas:` is refused.
- [x] AC4. A user-layer or `config.yaml` profile naming a declared reviewer, and any resolution
      without a `project_root`, is refused as before; a `.nw/personas/` copy in a campaign
      worktree has no effect.
- [x] AC5. `reviewers_of` returns only the builtin reviewers of the list, and
      `["conformance_reviewer"]` when the list holds only declared ones.
- [x] AC6. Driven by `queue.tick` with a `FakeRunner`, a campaign whose profile lists
      `[conformance_reviewer, board_reviewer]`, and one listing `[board_reviewer]` alone, run
      only `conformance_reviewer`, leave `REVIEWING` without parking, and never request
      `board_reviewer`. When the listed declaration is broken or removed while the campaign is
      live (between two runs), `queue.tick` parks it `config_invalid` with the profile message in
      the detail and starts no run; once the declaration is valid again the campaign resumes.
- [x] AC7. `nw profiles check` (human and `--json`) reports the declared reviewers that are not
      run; output for profiles without them is unchanged.
- [x] AC8. `docs/product/loop/persona-runs.md` states that a `.nw/profiles` profile may list
      declared reviewers and that the queue does not run them yet.

## Test plan

- **Automated tests:** new `tests/test_agentic_declared_reviewers_integration.py`, with
  `pytestmark = pytest.mark.integration`, on a temporary git project with `.nw/personas/` and
  `.nw/profiles/`:
  - resolution and settings (AC1, AC2);
  - one case per refusal and per refused layer (AC3, AC4);
  - `reviewers_of` (AC5);
  - two real `queue.tick` campaigns with a `FakeRunner` (AC6);
  - a `queue.tick` case that breaks, then removes, the listed declaration of a live campaign:
    each time it parks `config_invalid` with the profile message and starts no run, and it
    resumes after the declaration is restored (AC6);
  - `nw profiles check` through the CLI runner (AC7).
- `python3 tools/test_tiers.py --check` exits 0.
- **Regression guard:** `tests/test_agentic_profiles.py`, `tests/test_agentic_profiles_cli.py`,
  `tests/test_agentic_persona_registry.py`, `tests/test_agentic_persona_defs.py` and
  `tests/test_agentic_persona_run_settings.py` pass unchanged; the project's gates pass.
- **Manual verification:** read the changed docs paragraph against AC8.

### Test record (2026-12-29)

`uv run pytest -q -n 4` over the new file, `tests/test_agentic_profiles.py`,
`tests/test_agentic_profiles_cli.py`, `tests/test_agentic_persona_registry.py`,
`tests/test_agentic_persona_defs.py` and `tests/test_agentic_persona_run_settings.py`: 397
passed. `python3 tools/test_tiers.py --check` and `python3 tools/system_map.py` exit 0. The
affected tests and the suites are left to the queue's gates.

Manual: read the *Declared personas* paragraph of `docs/product/loop/persona-runs.md` against
AC8; it states both points.

- AC1: `tests/test_agentic_declared_reviewers_integration.py::test_project_profile_accepts_a_declared_reviewer`
- AC2: `tests/test_agentic_declared_reviewers_integration.py::test_profile_entry_overrides_the_definition`,
  `::test_bad_setting_of_a_declared_reviewer_is_refused`
- AC3: `::test_unknown_user_declared_and_other_project_reviewers`,
  `::test_non_reviewer_in_reviewers`, `::test_broken_declaration_in_reviewers`,
  `::test_a_name_also_declared_by_the_user_is_broken`, `::test_listed_twice_and_read_only_false`,
  `::test_list_set_outside_the_project_layer`, `::test_bad_name_under_personas`,
  `::test_bad_name_under_personas_names_the_extended_file`
- AC4: `::test_list_set_outside_the_project_layer`,
  `::test_personas_entry_outside_the_project_layer_is_refused`,
  `::test_no_project_root_refuses_a_declared_name`,
  `::test_broken_or_removed_listed_declaration_parks_and_resumes` (the worktree's valid copy
  does not stand in for the main checkout's)
- AC5: `::test_reviewers_of_leaves_declared_reviewers_out`
- AC6: `::test_campaign_runs_only_the_builtin_reviewers`,
  `::test_broken_or_removed_listed_declaration_parks_and_resumes`
- AC7: `::test_check_reports_the_reviewers_not_run`,
  `::test_check_output_without_declared_reviewers_is_unchanged`
- AC8: `::test_docs_say_a_project_profile_may_list_declared_reviewers`

### As shipped (2026-12-29)

Built to the Design, with these points settled:

- **Placeholder names in the usage-limit tests.** `test_step_personas` and
  `test_any_of_several_backends_and_a_spawn_that_raises` in `tests/test_usage_limit_waits.py`
  listed made-up reviewer names, which the queue filter now leaves out. They use builtin reviewer
  names; their assertions check the same things.
- **One existing assertion changed.** The regression guard expects
  `tests/test_agentic_profiles.py` to pass unchanged, but it asserted
  `reviewers_of({"reviewers": ["x"]}) == ["x"]`, which AC5 and the queue filter rule out. It
  now expects `["conformance_reviewer"]`, and a second line checks that a builtin next to the
  unknown name is kept. The other four guard files are unchanged.
- **Order of checks** for a `reviewers` entry, first match wins: listed twice; unknown name;
  broken declaration; not a reviewer role; list set outside `.nw/profiles/`;
  `read_only: false`.
- **`personas:` refusals** all start `profile '<p>': <origin>: personas.<n>:`, and a declared
  persona with problems is reported as `broken declaration: <first problem> (see nw personas
  validate)`, not as unknown.
- **AC4 messages:** a user or `config.yaml` list gets the "only a profile in its .nw/profiles
  may list it" message; without a `project_root` a declared name is an unknown reviewer persona.
- **No cache for the declaration scan.** It runs once per resolve of a profile that names a
  non-builtin persona; that cost on `nw queue watch` is accepted until A3.

## Rollout / migration

No data migration: no profile can name a declared reviewer today. A3 (IDEA-717) then removes the
filter and the `not run yet` note.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; manual step performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

_None._
