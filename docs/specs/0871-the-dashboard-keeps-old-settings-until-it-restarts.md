---
id: SPEC-0871
title: "The dashboard rereads config.yaml when it changes"
short_title: "Dashboard rereads its settings"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2172
parent: SPEC-0844
kind: feature
tags: [dashboard, config]
---

## Context

On 2026-12-28 `develops_nw: true` was added to `config.yaml` 50 s after the dashboard had
restarted. The runner reloaded it within a minute (`config_reloaded`). The dashboard kept its
start-up settings, hid nw's project and gave no sign. It needed a restart or the next code merge.

- The runner watches the file with `ConfigWatch` (`src/nightwright/agentic/queue.py`): it compares
  `(mtime_ns, size)` each tick, loads and validates a changed file, and keeps the old settings when
  that fails (SPEC-0226).
- `nw serve --dashboard` loads the settings once. The same `cfg` dict is held by the servers, the
  snapshot, roadmap and ideas caches, the stream hub, the listener supervisors and the notice
  watcher. Some values are copied out of it at construction.
- The cache watermarks (`dashboard/snapshot.py`, `dashboard/ideas.py`) cover the queue's state, not
  the settings. The documents saved for the next server process (SPEC-0705) do not record which
  settings built them.

## Goals / Non-goals

**Goals**
- A change to `config.yaml` reaches the running dashboard without a restart.
- No page is served with a document built under the settings from before the change.
- A file that does not load keeps the previous settings, and the dashboard says so.
- A setting that needs a restart is named on the page and in `nw dashboard status`.

**Non-goals**
- Watching other settings files: a project's `.nw/project.yaml`, `<config_dir>/profiles/`,
  `mappings.yaml`, the ntfy or push stores (those are read as they are today).
- Changing how the runner reloads, or what it journals.
- Restarting the dashboard by itself for a setting that needs a restart.
- A dashboard that *starts* on a file that cannot be parsed: it fails as every `nw` command does
  today, because there are no previous settings to keep.
- A new page layout.

## Decision

The dashboard server rereads `config.yaml` when it changes, with the same load and validation as the
runner, and applies it in place to the settings every part of the server already holds. Each cached
or saved document carries a stamp of the settings it was built with, and a document with another
stamp is never served. A file that does not load leaves the previous settings in use and is named on
the page and in `nw dashboard status`, as is each changed setting that the running server cannot
apply.

## Design

### Shared load

Move the body of the runner's reload (the missing / empty / not-a-mapping check, the loader call,
`validate_runner_cfg` with the live campaigns, and the "rewritten while we read it" retry) into one
function in `agentic/queue.py`. `ConfigWatch._reload_user` calls it and keeps its journal events and
lease entries. The runner's behavior does not change.

### `agentic/dashboard/livecfg.py` (new)

`LiveConfig(cfg, loader=config.load_config)`, created by `_serve_dashboard` before the server and
its saved documents, and reachable by both listeners and HTTPS through the shared cache.

- `check()`: stats `<config_dir>/config.yaml`. An unchanged `(mtime_ns, size)` costs that one stat.
  A changed file goes through the shared load. One lock serializes reloads. Returns at once when
  `config_dir` is unset.
- **First check, at construction:** if the file exists it is loaded then, so an edit made between
  the CLI's own load and the server's start is not missed. No file is no error.
- **Success:** under the lock, updates the shared dict in place: sets every key of the new load and
  removes the keys that the previous load had and the new one does not. Holders of `cfg` see the new
  values without being rebuilt.
- **Failure** (does not parse or validate, empty, or removed after it existed): the settings stay.
  The error is recorded as one line (type and message, at most 200 characters) with its time.
- It sets two private keys in `cfg` (`config_diff` already ignores `_*`):
  `_config_stamp`, a hash of the applied file's bytes (the same for the same content across
  processes), and `_config_state`, the load error and the restart list.
- After a reload that applies or fails, it calls `expire()` on the shared snapshot cache, which
  also expires the roadmap and ideas caches.
- `view()`: a shallow copy of `cfg` taken under the lock. Every document build, its watermark and
  its stamp use one view, so one build never mixes old and new settings.
- It prints one line to stderr (the journal) per applied change (the changed keys from
  `config_diff`) and per new load error. It writes no queue event and nothing outside the
  dashboard's directory (SPEC-0400 invariant 1).

### When it checks

At the start of every HTTP request, before authentication; on each tick of the stream hub; and in
the serve loop's 1 s tick.

### No page with the old settings

- `snapshot.watermark` and the ideas watermark include `_config_stamp` and `_config_state`; the
  roadmap cache uses the same.
- Every cache that holds a built document or a value derived from settings (snapshot, roadmap,
  ideas, the encoded bodies and any reader cache beside them) is expired after a reload. The
  implementer makes any of them that `SnapshotCache.expire()` does not reach expire with it.
- A document records the stamp of the view it was built with. One whose stamp differs from the
  current stamp is treated as no document: `get()`, `peek()`, `held()`, the ideas view and an open
  stream never hand it out, and a request waits for the new build or answers as before a first
  build (`Loading`).
- `LastDoc` saves the document's stamp and `load()` returns None for another stamp, a record with
  no stamp included.
- The ideas build file (`ideas.py`, restored by `IdeasCache._restore`) records the stamp of the view
  its build process was given. A file with another stamp, or with none, is not restored.
- A load error changes `_config_state` and not the stamp: the documents built with the previous
  settings stay valid and are rebuilt to carry the notice.

### Values copied at construction

These are read again after a reload: `refresh_s` and `max_stale_s` (all caches and the hub),
`tail_poll_s`, `max_clients`, `tailnet_recheck_s`, `notify.interval_s`, and `allowed_logins`. A
changed `allowed_logins` clears the whois gate's cached verdicts, so a removed login loses access at
its next request or stream heartbeat. A lookup already running when the list changes does not
store its verdict. A value given to a constructor explicitly (test seams) stays.
The implementer searches `agentic/dashboard/` for any other copy and treats it the same way.

### Settings that need a restart

The server remembers the parsed start-up values and lists each one that now differs. Setting it back
removes it from the list.

| Setting | Listed when | What is said |
|---|---|---|
| `agentic.dashboard.push.enabled` | it differs | restart the dashboard |
| `agentic.dashboard.push.https_port` | it differs and push is on | restart the dashboard |
| `agentic.dashboard.code_check_s` | it differs | restart the dashboard |
| `agentic.dashboard.bind` | it differs | not used by the running service: set the address and port with `nw dashboard install --bind … --port …` |

The bind address and port of the service come from the `--bind` flag in its unit, not from
`config.yaml`, so a restart would not apply `agentic.dashboard.bind`; the line says where to set
them. "Restart the dashboard" is shown with `systemctl --user restart nw-dashboard`.

### Page

The snapshot gains `health.config`:
`{"load_error": null | {"message", "since"}, "restart_required": [{"key", "how"}]}`. It is shown to
everyone, whatever `develops_nw` says (SPEC-0844: problems of the running service show to all).
`static/home.js` adds, inside existing areas only:

- the header's health line: the warnings `settings not loaded` and `restart needed`;
- the status panel that the health line opens (runner alive or not): `config.yaml does not load:
  <message>. The dashboard still uses the settings from before.` and one `Restart needed: <key>:
  <how>` line per entry.

With neither, the page looks as it does today. The text wraps at phone width.

### `nw dashboard status`

The server writes the same object as `config` in `server.json`, in the first record and again when
it changes. `lifecycle.status` adds a load error to `problems` (so the command exits 1) and each
restart entry to `warnings`; `--json` carries both. A record without the key adds nothing. A
`config.yaml` that cannot be parsed stops the status command itself with the parse error, as for
every `nw` command today; the page is where that case is named.

```nw-picture
part: Dashboard
pictures:
  - type: design change
    title: The dashboard rereads its settings file when it changes
    inside: Dashboard
    parts:
      - {name: Web server, mark: changed, says: Checks for a change before each request, file: src/nightwright/agentic/dashboard/server.py}
      - {name: Settings reload, mark: new, says: Keeps the last settings that load, file: src/nightwright/agentic/dashboard/livecfg.py}
      - {name: Page caches, mark: changed, says: Never serve a page built with old settings, file: src/nightwright/agentic/dashboard/snapshot.py}
      - {name: Queue, mark: changed, says: Shares its load and check of the file, file: src/nightwright/agentic/queue.py}
    links:
      - [Web server, Settings reload, asks to check]
      - [Settings reload, Queue, loads with]
      - [Settings reload, Page caches, expires]
```

## Alternatives considered

- **Exit and let systemd restart, as for new code:** simple, but a dashboard started by hand would
  just stop, a broken file could not keep the old settings, and open streams drop on every edit.
- **Build new servers and caches around the new settings:** many holders to rewire, and the
  listeners would have to be rebound for a change that concerns one value.
- **A timer only, without the per-request check:** a page requested right after an edit could still
  be built from the old settings.

## Acceptance criteria

- [x] After `config.yaml` changes under a running dashboard (for example `develops_nw: true` added),
      the next snapshot, roadmap and ideas requests answer with the new settings or `Loading`, never
      with the old ones, and answer with the new settings once their build has ended, with no
      restart, also when the change is made within `refresh_s` of the last build.
- [x] No document with another settings stamp is served: not from a cache, not on an open stream and
      not from a file saved by an earlier server process (the `LastDoc` files and the ideas build
      file).
- [x] A changed file that does not parse, does not validate, is empty or was removed leaves the
      previous settings in use; `health.config.load_error` names it, and it clears when the file
      loads again.
- [x] Starting with no `config.yaml` reports no error, and creating the file later applies it.
- [x] A file edited between the CLI's load and the server's start is applied.
- [x] The values listed under *Values copied at construction* take effect without a restart, and a
      login removed from `allowed_logins` is refused at its next request.
- [x] A change to a setting in the restart table is listed in `health.config.restart_required`, and
      setting it back removes it.
- [x] The header's health line and the status panel show the load error and the restart entries, and
      show nothing new when there are none.
- [x] `nw dashboard status` exits 1 and names a validation error of the running server, names each
      restart entry as a warning, and reports both in `--json`.
- [x] The runner reloads, rejects and journals as before.

## Test plan

- **`tests/test_dashboard_config_reload.py`** (new, one module-level
  `pytestmark = pytest.mark.fast`), in an isolated config and data dir with an in-process server on
  loopback and injected clocks: after a change made within `refresh_s` of the last build, snapshot,
  roadmap and ideas answers are never old, and show the change once the build ends; old-stamp
  documents are refused by `get()`, `peek()`, `held()`, the ideas view, `LastDoc.load()` and the
  restore of the ideas build file (`IdeasCache._restore`, a file with no stamp included); invalid,
  empty and removed files keep the old values and set and then clear `load_error`; no file at start,
  then created; an edit before construction; each value copied at construction, the gate's verdict
  cache included (also a lookup running during the change); each row of the restart table, set and
  reverted; a `server.json` record carrying `config`, and `lifecycle.status` turning it into
  problems and warnings.
- **`tests/test_dashboard_layout.py`** (extended): the health line and status panel words with a
  load error, with restart entries and with neither, at phone width.
- **`tests/test_agentic_config_reload.py`** (run; extended only if the shared function needs it):
  the runner's reload is unchanged.
- **`tests/test_dashboard_lifecycle.py`** (run): status and record behavior for existing fields is
  unchanged.
- `python3 tools/test_tiers.py --check` exits 0.
- **Regression guard:** the project's gates pass.

### Test record (2026-12-28)

Run and passing:

- `uv run pytest -q tests/test_dashboard_config_reload.py`, and again with
  `tests/test_dashboard_assets.py` and `tests/test_dashboard_tokens.py` after the gate fix (130 in
  all).
- `uv run pytest -q` on that file with `tests/test_agentic_config_reload.py`,
  `tests/test_dashboard_lifecycle.py` and `tests/test_dashboard_snapshot.py`.
- `tests/test_dashboard_layout.py` on a worker (`nw gate test`, GATEJOB-5467).
- After the review, `tests/test_dashboard_config_reload.py` again (48). The new start-up, ideas
  build and CLI wiring tests were also seen to fail with the behavior they guard broken.
- `python3 tools/test_tiers.py --check` exits 0.

The affected tests and the regression guard are left to gating.

Tests per criterion (`T` = `tests/test_dashboard_config_reload.py`):

- AC1: `T::test_requests_show_a_change_and_never_the_old_settings`,
  `T::test_a_hub_tick_applies_a_change`
- AC2: `T::test_the_snapshot_cache_never_serves_an_old_stamp`,
  `T::test_a_change_during_a_build_is_loading_not_old`,
  `T::test_a_held_copy_of_an_old_stamp_is_not_handed_out`,
  `T::test_an_open_stream_never_writes_an_old_document`,
  `T::test_saved_documents_of_another_stamp_are_refused`,
  `T::test_start_up_refuses_a_saved_document_of_other_settings`,
  `T::test_a_change_during_an_ideas_build_is_loading_not_old`,
  `T::test_a_restored_document_is_not_served_after_a_change`,
  `T::test_the_ideas_build_file_is_restored_only_with_the_same_stamp`,
  `T::test_the_real_ideas_build_records_the_stamp_of_its_view`,
  `T::test_the_ideas_view_is_never_old`
- AC3: `T::test_a_file_that_does_not_load_keeps_the_settings`,
  `T::test_a_load_error_reaches_the_snapshot_and_clears`,
  `T::test_a_file_rewritten_while_read_is_read_again`,
  `T::test_a_profile_a_live_campaign_names_cannot_be_removed`
- AC4: `T::test_no_file_is_no_error_and_a_later_file_is_applied`
- AC5: `T::test_an_edit_made_before_construction_is_applied`
- AC6: `T::test_copied_values_follow_the_settings`, `T::test_explicit_values_stay`,
  `T::test_a_removed_login_is_refused_at_its_next_request`,
  `T::test_a_lookup_running_during_the_change_is_not_kept`,
  `T::test_nw_serve_wires_its_listeners_to_the_settings`
- AC7: `T::test_a_restart_setting_is_listed_until_set_back`,
  `T::test_the_https_port_is_listed_only_with_push_on`
- AC8: `tests/test_dashboard_layout.py::test_the_settings_notes_are_in_the_health_line_and_panel_on_a_phone`,
  `T::test_the_health_line_of_the_other_pages_says_so_too`
- AC9: `T::test_status_reports_a_live_servers_config`,
  `T::test_status_says_nothing_without_a_live_record_of_it`,
  `T::test_nw_serve_applies_edits_and_records_them`
- AC10: `tests/test_agentic_config_reload.py` (unchanged),
  `T::test_the_runner_and_the_dashboard_share_one_load`

### As shipped

- **The stamp** is a hash of the loaded settings without the `_*` keys (canonical JSON), not of the
  file's bytes: it is defined with no file (the defaults), is the same across processes, and a
  comment-only edit does not change it.
- The shared load is `queue.load_user_config`. `livecfg.view()`, `state()` and `mark()` are module
  functions over the two private keys, so a `cfg` with no `LiveConfig` behaves as before.
- A request after a change waits up to `PEEK_WAIT_S` for the new build, then answers `Loading`.
- Beside the caches, a reload clears `flowcards._CACHE` and drops the flow aggregate reader; the
  names looked up for a campaign page are keyed by the stamp.
- `health.config` is always in the snapshot, so the health key set in
  `tests/test_dashboard_snapshot.py` gained `config`.
- The other pages' health line (`app.js` `assess`) says the two warnings as the home page's does.
- A load error names the file as `config.yaml`, so a long path does not cut off the reason.
- `nw dashboard status` reads `config` only from the record of a live server.

## Rollout / migration

Nothing to migrate. The dashboard restarts onto the new code after the merge. Documents saved by the
previous server, the ideas build file included, have no stamp, so the first pages after that restart
wait for a fresh build once.

## Split remainders

None.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; automated tests pass; no regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
