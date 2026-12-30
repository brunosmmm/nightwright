---
id: SPEC-0986
title: The settings check resolves a campaign's profile with its project's own profiles
short_title: "Settings check knows project profiles"
status: done
owner: user
created: 2026-12-29
updated: 2026-12-29
source_idea: IDEA-2403
parent: SPEC-0400
kind: feature
milestone: "M9: agentic workflow"
tags: [dashboard, queue, profiles, config]
depends_on: [SPEC-0226, SPEC-0237, SPEC-0871]
---

## Context

Since 17:19 on 2026-12-29 the dashboard said "settings not loaded", and `nw dashboard status` said
`config.yaml does not load: ValueError: unknown profile 'board'; known: balanced, cursor, …`.
`config.yaml` has no such name and loads without error.

The dashboard (SPEC-0871) and the runner (SPEC-0226) share `queue.load_user_config`, which calls
`validate_runner_cfg(cfg, campaigns)`. That check resolves the profile of every live campaign, but
passes only the name. `board` is defined by a project, in `<project>/.nw/profiles/board.yaml`, a layer
`resolve_profile` reads only when it gets `project_root`. So any live campaign on a project's own
profile makes the check fail. SPEC-0237 left the call without a project root on purpose, for the
queue-wide `slots`; it overlooked the campaigns' names.

Consequences while such a campaign is live:

- the dashboard reports a sound `config.yaml` as broken and refuses every edit of it;
- the runner would refuse an edit too, report `runner_config_invalid`, and not restart onto new nw
  code while the refusal stands (`ConfigWatch.user_invalid`).

Admission and the tick pass the project's root, so campaigns themselves run normally.

## Goals / Non-goals

**Goals**
- A live campaign's profile is resolved with its own project's root.
- A fault that is not in the edited settings neither blocks the reload nor is reported as
  `config.yaml` not loading; it is reported with the project and the file or folder.
- An edit of `config.yaml` that breaks a live campaign's profile is still refused.

**Non-goals**
- A new area on the dashboard: a campaign whose profile is broken is already parked
  `config_invalid` by the tick, and shows as such.
- Retrying a refused edit when the campaign that caused the refusal ends.
- Watching profile files (SPEC-0237: they are read on every tick).

## Decision

The check resolves each distinct (project, profile, project root) of the live campaigns with that
root. When one does not resolve, the settings already in use decide whose fault it is: if they
resolve it, the edit broke it and is refused as today; if they do not either, the edit is not the
cause, so it is applied and the fault is reported against the project. This amends the
SPEC-0226 bullet of SPEC-0237's design; the default profile, which alone sets the queue's `slots`, is
still resolved without a project.

## Design

- `validate_runner_cfg(cfg, campaigns=(), current=None)`: the default profile must resolve, with no
  project root. Each campaign profile is resolved with `repo.root`. A failure raises
  `project <name>, profile '<p>': <reason>`, unless `current` is given and fails for it too.
- `load_user_config(path, loader, campaigns, key, current=None)` passes `current` on. The runner
  gives its cfg and the dashboard its own.
- `campaign_profile_errors(cfg, campaigns)` returns `(project, profile, root, message)` per campaign
  profile that does not resolve. After a load that is applied, the runner journals each as
  `config_load_failed` with scope `project:<name>` and the project's `.nw/profiles` as path, and the
  dashboard writes one line to its log. Neither sets the "config.yaml does not load" state.
- `unknown profile …; known: …` ends with the project's profiles folder when one was searched, so the
  park of a campaign names the place too.

## Alternatives considered

- **Pass the root and still refuse on any failure.** One project's broken file would block the
  settings of all projects.
- **Never check campaign profiles.** Removing a profile from `config.yaml` that a live campaign uses
  would be applied and park the campaign; SPEC-0226 protects against that.
- **Blame by the file named in the error.** An unknown name has no file, and a project profile can
  extend one the edit removed. Comparing with the settings in use decides both.

## Acceptance criteria

- [x] With a live campaign on a profile only its project defines, a changed `config.yaml` is applied
      by the dashboard and by the runner, and no load error is reported.
- [x] With that project profile broken or missing, the edit is still applied, no load error or
      `runner_config_invalid` for `config.yaml` is reported, and the message names the project and the
      file or folder.
- [x] An edit that removes a profile a live campaign needs, directly or through a project profile
      that extends it, is refused and the previous settings stay.
- [x] A campaign parked for an unknown profile names the project's profiles folder.
- [x] The dashboard's check, run read-only against the real settings and campaigns, reports no error.

## Test plan

- **Automated tests:** `tests/test_dashboard_config_reload.py` and
  `tests/test_agentic_config_reload.py`: a project profile resolves; a broken and a missing one do not
  block; an edit that breaks the profile a project profile extends is refused.
  `tests/test_agentic_profiles.py`: the unknown-name message. They fail before the change.
- **Manual verification:** build `LiveConfig` from this branch over the real config and campaigns,
  before and after the change, and compare `load_error`.
  Done on 2026-12-29: the five recorded campaigns on `board` were each put, as live, beside the
  nine real live ones. Before: all five gave `unknown profile 'board'` as `load_error`. After:
  `load_error` is empty for all five; the two of ats-controller give no message, and the three of
  ats-fault-test, whose checkout has been deleted since, give one log line naming that project and
  its `.nw/profiles`.
- **Regression guard:** the existing tests that refuse removing a live campaign's profile stay as
  they are; the affected selection passed on the
  worker box (GATEJOB-5823, 2026-12-29).

## Rollout / migration

None. The dashboard restarts by itself on new code, and the message goes away then.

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
