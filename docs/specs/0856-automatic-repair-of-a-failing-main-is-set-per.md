---
id: SPEC-0856
title: "Automatic repair of a failing main is set per project"
short_title: "Main repair is set per project"
status: proposed
owner: user
created: 2026-12-28
source_idea: IDEA-2110
parent: SPEC-0844
kind: feature
milestone: "M9: agentic workflow"
tags: [dashboard, onboarding]
---

## Context

[SPEC-0847](./0847-check-every-project-s-main-once-a-day-when-it.md) checks the main of every
project. A failing main then starts the automatic repair of
[SPEC-0420](./0420-red-main-fix-forward-and-revert.md): fix campaigns, and an undo (revert) of the
breaking merge. Its switches under `agentic.red_main` (`enabled`, `fixforward_attempts`, `revert`)
are global, so a user who registers a project can find that nw changes it without being asked. The
human decided in ESC-0127 that other projects are report only.

## Goals / Non-goals

**Goals**

- Repair and undo are set per project and are off for every project until the user turns them on.
- With repair off, a failing main is still recorded and reported, and merges are still held.
- The dashboard and the escalation say that nobody is working on it because repair is off.
- With repair off, the user can ask for one repair attempt.

**Non-goals**

- Changing when main is checked, what opens or closes a red episode, or the merge hold.
- Making `fixforward_attempts`, `hold_merges` or `escalate_after_s` per project.
- Changing `agentic.red_main.enabled: false`, which still turns all red-main handling off.
- A dashboard control for the setting.
- How the main status names each project (IDEA-2062, SPEC-0846).

## Decision

Two new switches per project in `config.yaml`, both false unless set:

```yaml
agentic:
  red_main:
    projects:
      Meta-Tools: {repair: true, revert: true}
```

`repair` lets the queue open fix campaigns for that project. `revert` also lets it undo the breaking
merge after the fix attempts fail; it does nothing without `repair`. With `repair` off the queue
opens no fix or revert campaign and does not search for the breaking merge. It records the episode,
holds the merges, and escalates once, saying that repair is off and offering one repair attempt.

```nw-picture
part: Merging
picture: none
```

## Design

### The setting

- `redmain.settings(cfg)` returns `projects` from `agentic.red_main.projects`. A value that is not a
  mapping, an entry that is not a mapping and a switch that is not a boolean count as off.
- A new `redmain.repair_for(cfg, project)` returns `(repair, undo)`. `repair` is the project's
  `repair`. `undo` is `repair` and the project's `revert`, unless the global
  `agentic.red_main.revert` is `false`. A stored global `false` stays a veto; a global `true`, or
  none, turns nothing on.
- The key of an entry is the registered project name, matched exactly.
- `fixforward_attempts` stays global and applies to projects with repair on.

### The decision (`redmain.step`)

The checks for a fix in flight, a pending fix and `awaiting_refresh` stay as they are. Then, with
repair off:

- `repair_once` set in `red.json`: `open_fixforward`, reason `one-time repair`, whatever the
  attempt count is. The usage-exhausted wait still applies.
- Else, with no escalation on the episode: `escalate`, without trying anything first.
- Else: `none`.

This holds for sentinel and cadence episodes. Every escalation filed while repair is off uses the
repair-off text below, including the ones `step` files after `escalate_after_s` for a pending or
unconfirmed red.

With repair on the flow is as today, with `undo` in place of the global `revert` for localizing and
reverting.

A fix or revert campaign that already exists when repair is turned off runs to its end. No new one
is opened.

### The escalation

`redmain.escalation_plan` with repair off:

- Question: `Red base on <project> (episode N, since T): automatic repair is off for this project,
  so nobody is working on it. Non-fix merges are held until it is green.` After a failed one-time
  repair it also names that campaign and says the attempt failed. It never says that automatic
  fixing is exhausted.
- Facts: the failing tests, the fix campaigns so far, and the setting that turns repair on
  (`agentic.red_main.projects.<project>.repair`).
- Options: (1) repair it once: `nw queue sentinel resume-fix --project <project> --yes`;
  (2) fix or revert it by hand (`nw queue merge <name> --fixes-red`), naming the newest suspect
  merge; (3) accept red for now: `nw queue sentinel clear --project <project>`.
- Topic `scope` and no recommendation, so only the human answers it and it never times out into a
  repair. With repair on, the record stays as today (recommendation 1, `recovery`).

`red.json` gains `escalation_repair_off`, true for such an escalation. When repair is on for a
project whose open episode has one, the next tick withdraws it and clears both fields, so the
normal flow can escalate again later.

### One-time repair

`nw queue sentinel resume-fix` keeps its name, dry run and `--yes`. With repair off,
`redmain.resume_fix` sets `repair_once` instead of adding to `resume_credit`, withdraws the
episode's escalation if it is still open, and clears `escalation`, so a failed attempt is reported
again. `redmain.open_fixforward` clears `repair_once`. An undo is never part of a one-time repair.
The command's output and help say which of the two it did. `repair_once` and
`escalation_repair_off` do not carry over to another episode.

### What is shown

- A new `redmain.nobody_working(...)` is true for an open episode when repair is off, `repair_once`
  is not set, no fix is in flight (`fix_in_flight`, which counts a `--fixes-red` merge) and no
  merged fix awaits its check.
- `hold_info` carries it, and `hold_cause` then ends with `nobody is working on it` in place of
  `no fix in flight` or of the promise that a fix opens after the re-run. The hold reason on the
  command line and the dashboard follows from this.
- `dashboard/snapshot.py` `_main_red` adds `nobody` to each row.
- `dashboard/static/home.js`: in the Main panel, a row with `nobody` says `Nobody is working on it`
  where it now says `Not running yet`. The main status in the top strip adds
  `nobody is working on it` when every open episode has `nobody`. Both are text in existing areas.
  If the main status names each project when this is built, the text goes on that project's entry.
- `nw queue sentinel status` adds `repair` and `revert` (the effective values) to its JSON and
  prints them.

### Documentation

`docs/product/loop/operate-reference.md` (*When the base turns red*) describes the two switches,
the default and the one-time repair. Shipped skill text that says a red main is repaired
automatically says that this needs the project's `repair` switch.

## Alternatives considered

- **The switch in the project's `.nw/project.yaml`** — a cloned repository could then turn repair on
  for a new user, and campaigns can edit that file.
- **A global default with per-project overrides** — one line would turn repair on for every project,
  including ones registered later.
- **Turning `enabled` into the per-project switch** — it also turns off the episode and the merge
  hold, which stay.
- **A new command for the one-time repair** — `resume-fix` already means one more attempt.

## Acceptance criteria

- [ ] With no `agentic.red_main.projects` entry, a red run opens an episode and holds non-fix merges,
      and no fix campaign, revert campaign or culprit search starts, for sentinel and cadence reds.
- [ ] With `repair: true` for one project, that project gets fix campaigns and another red project
      gets none.
- [ ] Undo runs only with `repair: true` and `revert: true` for the project, and never with a global
      `revert: false`.
- [ ] A value of the wrong type turns nothing on.
- [ ] With repair off, one escalation is filed per episode. It says repair is off and nobody is
      working on it, does not say fixing is exhausted, offers the one-time repair, and is
      human-only, so it is never auto-applied.
- [ ] `resume-fix --yes` with repair off opens exactly one fix campaign; if it fails, no second one
      opens and a new escalation says so. No undo follows.
- [ ] Turning repair on during an open episode withdraws the repair-off escalation and starts the
      normal flow.
- [ ] With repair off and nothing working on it, the merge hold reason, the dashboard's main status
      and its Main panel say `nobody is working on it`; with a fix in flight they do not.
- [ ] On a 390 px wide dashboard the added text causes no sideways scrolling.
- [ ] `agentic.red_main.enabled: false` behaves as before.
- [ ] The documentation states the default and how to turn repair on.

## Test plan

- **Automated tests:** new `tests/test_red_main_repair_setting.py` with the module-level marker
  `pytestmark = pytest.mark.fast`, on temporary repositories and an isolated data directory:
  - `repair_for` with no entry, each switch, wrong types and the global veto;
  - `step` and the tick for two red projects, one with repair on, for a sentinel and a cadence red;
  - the repair-off escalation: text, options, human-only, one per episode, also for a pending and an
    unconfirmed red;
  - the one-time repair: dry run, one campaign, its failure, the new escalation, no undo;
  - repair turned on and off during an episode;
  - `hold_cause` and the `_main_red` rows, with and without a fix or a `--fixes-red` merge;
  - `enabled: false`.
- **Dashboard:** `tests/test_dashboard_layout.py` gains a case at 390 and 1280 px with a repair-off
  red: the strip and the Main panel show the text and nothing scrolls sideways.
  `tests/test_dashboard_home_data.py` covers the row field if it asserts the `main` rows.
- **Changed tests:** tests that expect automatic repair turn it on in their config. These include
  `tests/test_redmain.py`, `tests/test_redmain_e2e.py`, `tests/test_agentic_cadence_run.py`,
  `tests/test_agentic_reexec.py`, `tests/test_campaign_limit_integration.py`,
  `tests/test_daily_main_check.py`, `tests/test_order_actions.py`,
  `tests/test_order_provenance.py`, `tests/test_thrash_brakes.py` and `tests/test_skills.py`.
  These files, the new one and the two dashboard files pass.
- **Tier check:** `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** none before merge.
- **Regression guard:** the project's gates pass.

## Rollout / migration

No data moves. A `red.json` without the new fields reads as unset. From the merge on, no project is
repaired automatically until its switches are set, nw's own included; fix campaigns already open run
to their end.

After the merge, steward:Meta-Tools removes the global off switch from the human's `config.yaml` and
sets `repair: true` and `revert: true` for Meta-Tools only. No campaign agent edits that file, and
this spec's completion does not wait for it.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; automated tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
