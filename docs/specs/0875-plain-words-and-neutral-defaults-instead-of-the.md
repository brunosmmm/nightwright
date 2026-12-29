---
id: SPEC-0875
title: "Plain words and neutral defaults instead of the owner's setup"
short_title: "Plain words and neutral defaults"
status: accepted
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2069
parent: SPEC-0844
kind: feature
milestone: "M9: agentic workflow"
tags: [dashboard, onboarding]
depends_on: [SPEC-0869]
---

## Context

This is a child of [SPEC-0844](./0844-nw-ready-for-other-people.md). A new user meets two problems.

**Words.** The main page says `conductor down`, `steward down`, `stale lease` and `draining`
(`dashboard/static/home.js` `troubleModel` and the status strip, `dashboard/static/app.js` `assess`).
None of them says what stopped or what to do. `herdr watch` already shows only with `develops_nw`
(SPEC-0861).

**The owner's setup as defaults.**

- `config.py` defaults `timezone` to `America/New_York`; `doctor.check_timezone` repeats it.
- `meetings.refresh_meetings` always asks the calendar for `Eastern Standard Time`.
- `worknames._SEED` gives four of the owner's project names fixed colors.
- `migrate.DEFAULT_OLD_CHECKOUT` and `DEFAULT_NEW_CHECKOUT` are paths under `/home/bruno`.
- The org defaults are under `~/work/org`, with ideas in an `ai/` subfolder. The Get started guide
  already uses `~/org`.
- Errors in `specs.py` and `spec_scope.py` call nightwright `wt`.

Nothing on the page says why opening it on a phone needs Tailscale (`dashboard/auth.py`).

## Goals / Non-goals

**Goals**
- Each of the four words is replaced by words that say what stopped, with what to do one click away.
- No default comes from the owner's machine, name or projects.
- An existing install keeps its stored settings, its folders and its project colors.
- The page says why phone access needs Tailscale.

**Non-goals**
- Any change to who may reach the dashboard: `auth.py` behavior stays as it is.
- Command line output (`nw queue dashboard` and the like): the idea names main page words.
- Internal names (`conductor`, `steward`, `lease`, `draining` in records, events and commands).
- How meeting times are parsed or stored: only the zone asked for changes.
- A new page layout: only text inside existing areas changes.

## Decision

The page uses plain words for a stopped or slowing part, and the card behind the status strip says
what to do, with the command. Defaults come from the system or are generic. Where a changed default
could move an existing install, the old value stays in force for it. `work_root` stays `~/work`: it
is only a hint for grouping folders, the home folder is the next hint, and a missing folder changes
nothing.

## Design

### Words

`home.js` holds the words once and exports them; `app.js` `assess` takes them from `noticeLib()`, so
the home header (`troubleModel`) and the header of the other pages use the same words. Each state
shows where it shows today:

| State | Home status strip | Header, home page | Header, other pages |
|---|---|---|---|
| Conductor stopped | `■ parked items not handled` | `parked items not handled` | `parked items not handled` |
| Steward stopped | `! project helper stopped` | not shown, as today | not shown, as today |
| Lease held but stale | `■ runner not responding`, in place of `■ runner stopped` | `runner not responding`, in place of `runner down` | `runner not responding`, in place of `stale lease` |
| Draining, reason `code_changed` | no draining fact, as today | `runner restarting, no new work yet` | `runner restarting, no new work yet` |
| Draining, any other reason | no draining fact, as today | `runner stopping, no new work` | `runner stopping, no new work` |

Dots and levels stay as today, as do the strip's `■` and `!` marks. For users without `develops_nw`,
the `code_changed` case keeps the SPEC-0861 `UPDATING` sentence in place of the table's text. A lease
that is not held still reads `runner down` in the headers and `runner stopped` in the strip, and
`runner not started yet` stays.

In the runner card (`home.js`, the `runner` card the strip facts open), in both its stopped and
its alive form:

- **Conductor stopped:** `The conductor, the agent session that handles parked items, stopped. Start
  it in a terminal: nw queue conductor-launch`
- **Steward stopped**, one line per project (the part of `address` after `steward:`): `The helper for
  <Project> (its steward) stopped. Start it: nw queue steward-launch <Project>`
- **Draining:** `code_changed`: `It restarts by itself. Nothing to do.` Otherwise: `It finishes the
  running work and stops. Start it again after that.`
- **Not responding:** the card already shows the SPEC-0869 restart command; no change.
- The row `Draining: yes/no` becomes `Takes new work: no/yes`, hidden in the same cases as today.

The worker mark `draining` on the main page becomes `finishing, takes no new work`.

### Phone access

The runner card ends, in every form, with this fixed text:

`Phone access needs Tailscale. The dashboard has no password: away from where it runs, it answers
only devices on your Tailscale network, and Tailscale says who each one is. Install Tailscale where
nw runs and on the phone, then restart the dashboard.`

### Time zone

- `DEFAULTS["timezone"]` becomes `None`.
- New `config.system_timezone(env=os.environ, localtime="/etc/localtime",
  timezone_file="/etc/timezone") -> str | None` returns the first name `ZoneInfo` accepts from: `TZ`
  (a leading `:` removed; a path is read like `localtime`), the part of the resolved `localtime`
  path after `zoneinfo/`, the first line of `timezone_file`.
- When the setting is empty, loading sets `cfg["timezone"]` to that name, or `UTC` when there is
  none, and `cfg["_tz"]` from it. A set value behaves as today.
- `check_timezone` with no setting: `ok`, `<name> (from the system)`; `warn` with the current fix
  text when the system gives no name and `UTC` is used.

### Meeting import

`refresh_meetings` asks for `Eastern Standard Time` when `cfg["timezone"]` is `America/New_York`,
`US/Eastern` or `EST5EDT` (the prompt is then unchanged), and otherwise for `cfg["timezone"]` as is.
Microsoft Graph documents both forms of name; the m365 tool was not called for this spec. A failed
refresh keeps today's warning and leaves `meetings.jsonl` unchanged.

### Project colors

`_SEED` is removed: a missing `project-colors.json` starts empty and slots go out by first sight. An
existing file is read as today and no stored slot changes. For a damaged or unreadable file, the slot
is `1 + zlib.crc32(name) % 8`, so colors are stable and nothing is written.

### Folders and paths

- `DEFAULTS`: `org_files: ["~/org"]`, `org_capture_file: "~/org/inbox.org"`,
  `org_ideas_file: "~/org/ideas.org"`.
- While `~/work/org` is a directory, each of these three keys that the user's YAML does not set
  keeps its old value (`~/work/org`, `~/work/org/inbox.org`, `~/work/org/ai/ideas.org`).
- `migrate.DEFAULT_OLD_CHECKOUT` and `DEFAULT_NEW_CHECKOUT` are `os.path.expanduser` of `~/work/wt`
  and `~/work/nightwright`; the `--old-checkout` and `--new-checkout` help texts say so.
- `docs/product/guides/org-storage.md` and `docs/product/concepts/time-and-retention.md` state the
  new defaults and the old-folder rule.

### Old name

The messages raised in `specs.py` and `spec_scope.py` say `nightwright` where they say `wt`.
Comments, docstrings and legacy readers (`legacy.py`, `migrate.py`) stay.

```nw-picture
part: Dashboard
picture: none
```

## Alternatives considered

- **Move every install to the new folders** — existing ideas would disappear from view.
- **Write the detected zone or folders into `config.yaml`** — nw would edit the user's file.
- **A separate phone or help panel** — it would change the approved layout.
- **Allow the local network** — the idea says not to loosen access.

## Acceptance criteria

- [ ] For a stopped conductor, a stopped steward, a stale lease and both drain reasons, the home
      strip and the page header show the texts of Design › Words in the places it names, and neither
      shows `conductor down`, `steward down`, `stale lease` or `draining`.
- [ ] The runner card names what stopped and what to do for a stopped conductor, each stopped
      steward and both drain reasons, with the commands of the Design.
- [ ] The runner card shows the Tailscale text when the runner is alive, stopped and never started.
- [ ] With no `timezone` set, the loaded zone is the system's (`UTC` when it has none), a set value
      is used unchanged, and `nw doctor` reports as in the Design.
- [ ] The meeting prompt names `Eastern Standard Time` for an Eastern zone and the configured zone
      otherwise.
- [ ] A new install gives no project name a preset color, and an existing `project-colors.json`
      keeps every slot.
- [ ] Without `~/work/org` the three org defaults are under `~/org`; with it, the unset ones keep
      their old values; set values are never replaced.
- [ ] No default or help text of `nw migrate-from-wt` contains another user's home folder.
- [ ] No message string in `specs.py` or `spec_scope.py` calls nightwright `wt`.

## Test plan

- **Automated tests:**
  - New `tests/test_neutral_defaults.py` (`pytestmark = pytest.mark.fast`), in an isolated `HOME`:
    `system_timezone` for each source, order and invalid value; loading with and without
    `timezone`; `check_timezone` for both unset results; the meeting prompt for an Eastern and
    another zone (with `subprocess.run` faked); colors for a missing, existing and damaged file;
    org defaults with and without `~/work/org` and with set values; the migrate defaults under
    another `HOME`; a scan of the string constants (docstrings excluded) of `specs.py` and
    `spec_scope.py` for the word `wt`.
  - `tests/js/page_logic.test.js`, run by `tests/test_dashboard_page_logic.py`: the strip and header
    texts for each state, the card lines and the Tailscale text; existing expectations of the old
    words are updated.
  - `tests/test_doctor.py`, `tests/test_docs_product_guides.py` and
    `tests/test_get_started_guide_e2e.py`, updated where the new defaults require it.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** view the status strip and runner card at a width of 390 px with a
  stopped conductor, using `tests/js/browser_drive.js` or a browser; nothing is cut off. When no
  browser is available, record that under `### Test record`.
- **Regression guard:** the project's gates pass.

## Rollout / migration

- No data moves and no config is written.
- An install that sets an Eastern `timezone` sees no change in time handling. One that sets another
  zone sees no change except in meeting import: the next import asks for that zone. Records already
  in `meetings.jsonl` keep their Eastern times until those events are imported again.
- An install that sets no `timezone` now follows the system zone, in meeting import too; on a system
  set to New York that is the same, elsewhere day boundaries in reports follow the local zone, and
  stored meeting records behave as in the line above.
- An install with `~/work/org` keeps its folders. One without it and without `org_files` now reads
  `~/org`.

## Split remainders

None.

## Definition of done

- [ ] Acceptance criteria all met.
- [ ] Test plan executed; the named tests pass.
- [ ] No regressions.
- [ ] Spec body updated to match what shipped.
- [ ] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
