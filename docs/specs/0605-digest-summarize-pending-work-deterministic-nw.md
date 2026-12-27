---
id: SPEC-0605
title: "Pending-work digest core: deterministic nw.digest.v1 facts, nw digest --pending, optional cached model paragraph"
status: done
owner: user
created: 2026-11-28
updated: 2026-11-28
kind: feature
tags: [digest, agentic]
source_idea: IDEA-1496
parent: none
---

## Context

Everything a human has to act on is spread over several surfaces: `nw hub --json`
(`nw.hub.v1`, `report.hub_payload`) lists ideas, active specs and the agentic campaign
index; `nw escalations list` lists open escalation records
([SPEC-0232](./0232-escalation-records-wt-queue-escalate-and-notify.md)); the queue's
`park_view` (`agentic/queue.py`, [SPEC-0222](./0222-queue-watch-needs-you-vs-conductor-handling.md))
says whether a parked campaign waits for the human or for the conductor; ideas carry
clocked hours (`explore.clock_fields`). Nothing answers "what is pending for me right now?"
in one place.

Note on names: bare `nw digest` already means **tracked hours** (`cli.py` `digest_cmd`,
`report.digest`, [SPEC-0008](./0008-time-task-join-and-digests.md)). The pending digest is
therefore a **mode flag** (`--pending`) on that command, never a replacement for the hours view.

IDEA-1496 describes three parts: the digest core, a TUI Digest tab and a desktop notifier.
They are separate subsystems with one shared contract, the `nw.digest.v1` schema. This spec
is the **first part, the digest core**, and fixes that schema. The other two are follow-up
specs that depend on it (see Non-goals).

## Goals / Non-goals

**Goals**
- G1. `nw digest --pending [--json]` computes a deterministic digest of pending work and
  prints it as `nw.digest.v1` (JSON) or a readable summary. No model is involved in the facts.
- G2. Every item is classified `needs_you` (the human must act) or `fyi` (the conductor or the
  queue is on it), using the existing ownership rule (`queue.park_owner`, SPEC-0222).
- G3. An optional prose paragraph (`--prose`) summarises the facts. It is cached with a
  timestamp and a facts fingerprint, and is generated only when explicitly asked for.
- G4. A stable, documented on-disk cache of the last digest, so later consumers can render it
  without recomputing and without a model.

**Non-goals** (each is a follow-up spec that `depends_on` SPEC-0605 and may start once this
one is `accepted`; the idea groups the three as an epic, and this spec is its first child)
- **TUI Digest tab.** A sixth tab (key `6`, `DigestView`) that renders the cached digest
  (`last.all.json`, showing the age of `generated_at`), refreshes facts on `r` in a worker
  thread, regenerates prose only on `R`, and never calls the model on repaint.
- **Digest notifier and timer.** `digest.notify.*` config (cadence default daily 09:00, quiet
  hours, skip-when-empty, `min_items`, since-last-nudge diff, one nudge per interval) with a
  locked state file, delivery through a notify path factored out of `agentic/escalations.py`
  (`notify-send` / `osascript`), `--notify [--dry-run]`, and a systemd user timer.
- Changing the tracked-hours `nw digest` output or its `--week/--last/--by` flags.
- Changing which situations park or escalate, or acting on items from the digest (it only
  reports and gives a command hint).

## Decision

Add a read-only collector, `nightwright/digest.py`, whose `build(cfg, *, project=None, now=None)`
is a **pure function**: it reads existing sources, returns the `nw.digest.v1` dict and writes
nothing. `nw digest --pending` calls it and is the only writer of the cache files. Prose is a
separate, opt-in, cached artifact kept beside the facts, never inside what `build` computes.
Parked campaigns are read from the campaign store and classified by `queue.park_view`; ideas
and internal specs come from `hub_payload`.

## Design

**CLI.** `digest_cmd` gains `--pending` (mode flag), `--json`, `--prose`, `--refresh`,
`--project P` and `--no-cache`. `--prose`, `--refresh`, `--project` and `--json` are only
valid with `--pending`. `--pending` is mutually exclusive with `--week`, `--last`, `--by` and
the date argument; combining them is a usage error. Without `--pending`, behaviour is unchanged.

**Collector.** `digest.build(cfg, *, project=None, now=None)`; `now` is passed through every
age computation so output is deterministic for a given input.

| Item `kind` | Exact reader | Class |
|---|---|---|
| `open_escalation` | `escalations.open_live(cfg)` | `needs_you` |
| `parked_campaign` | `store.list_campaigns(cfg, project=project, state="PARKED")`, then for each state `queue.park_view(cfg, state, now, EV.settings(cfg))` (`EV` is `agentic.events`) | `needs_you` when `park_view["owner"] == "human"` (`main_not_on_base`, `human_decision`, `restart`); `fyi` when `"conductor"`. A campaign that has an open live escalation is folded into that escalation item (its `ref` carries the campaign id) and is not listed twice |
| `stale_spec` | `hub_payload(cfg, tasks_slice="none", project=project)["internal"]` rows with `status: in-progress` whose `updated` is older than `digest.stale_days` (default 14) and that no non-terminal campaign references (campaigns from the same `list_campaigns` read, matched on `spec_id`) | `fyi` |
| `idea_no_summary` | `hub_payload(...)["ideas"]` rows in an open state whose `Summary` section is empty (the `explore` section reader) | `fyi` |

`hub_payload` is used only for ideas and internal specs; its `agentic.campaigns` rows hold
`park_reason` only and are not used.

Each item is `{kind, key, title, detail, class, ref, age_s, command}`. `key` is stable for the
same underlying thing (`escalation:ESC-0007`, `campaign:<id>`, `spec:SPEC-0123`,
`idea:IDEA-0042`). `command` is a copy-pasteable hint (`nw escalations show ESC-0007`, ...).
Items are ordered `needs_you` first, then by descending `age_s`, then by `key`.

**Payload.**

```json
{
  "schema": "nw.digest.v1",
  "generated_at": "2026-11-28T09:00:00+00:00",
  "scope": {"project": null},
  "needs_you": [ {"kind": "open_escalation", "key": "escalation:ESC-0007", "...": "..."} ],
  "fyi": [ ],
  "counts": {"needs_you": 1, "fyi": 0},
  "next_action": {"key": "escalation:ESC-0007", "command": "nw escalations show ESC-0007"},
  "clocked": [ {"spec_id": "SPEC-0123", "hours": 2.5} ],
  "fingerprint": "sha256 of the sorted item keys and classes",
  "prose": null
}
```

- `next_action` is the first `needs_you` item, else the first `fyi` item, else `null`.
- `clocked` sums closed-clock hours (`explore.clock_fields` / `Task.clock`) per spec across
  ideas whose `:SPEC:` names it; specs with 0 hours are omitted.
- `fingerprint` hashes only item keys and classes, so a changed `age_s` is not new work.
- A source that fails drops its own items and adds `{"errors": [{"source", "error"}]}` to the
  payload; it never aborts the digest (as `_hub_agentic` does for the hub). Exit code 0.

**Cache files** under `<cache_dir>/digest/`, keyed by scope: `all` for an unscoped run, else the
`--project` value with characters outside `[A-Za-z0-9._-]` replaced by `_`.
- `last.<scope>.json` is the `nw.digest.v1` payload (without `prose`). `nw digest --pending`
  writes it atomically (temp file and rename) after a successful `build`, for its own scope only,
  so a `--project P` run never touches `last.all.json`. `--no-cache` skips the write. `build()`
  itself never writes.
- `prose.<scope>.json` is `{"text", "generated_at", "fingerprint", "model"}`, written only by
  `--prose`.
- The files are safe to delete. Nothing else is written: no org file, spec, campaign,
  escalation record or mailbox message.

**Prose (opt-in, cached).** `--prose` runs the facts through a one-shot model call whose
command is `digest.prose.command` (an argv list reading the prompt on stdin; default
`["claude", "-p"]`, the CLI `meetings.py` already shells out to). The prompt contains only the
deterministic JSON; prose never alters the facts.
- `--pending` without `--prose` never runs the model. A cached paragraph is attached as `prose`
  (`text`, `generated_at`, `model`) with `stale: true` when its fingerprint differs from the
  current one.
- `--prose` regenerates only when there is no cache, the fingerprint changed, or the cache is
  older than `digest.prose.max_age_s` (default 86400); otherwise it reuses the cache.
  `--prose --refresh` always regenerates.
- A missing or failing model command leaves `prose: null` (or the stale cache with
  `stale: true`), adds a `prose` entry to `errors`, and exits 0.

**Text output.** Without `--json`, the command prints "Needs you" and "FYI" sections (a dim
"nothing pending" line when both are empty), the next action and the cached prose if any.

## Alternatives considered

- **Model-written digest end to end** — non-deterministic, costs tokens on every view and is
  hard to test. The facts are computed; the model only paraphrases them on request.
- **A new top-level command (`nw pending`)** — a third place where "digest" means something;
  the idea chose a mode flag on the existing command.
- **One spec for core, tab and notifier** — three subsystems with different failure modes
  (a lock, a systemd timer, a Textual widget) in one campaign. The idea asked for an epic with
  children, so only the schema-defining core lands here.
- **`build()` writing the cache** — makes every reader a writer and lets a `--project` run
  clobber the unscoped digest; the CLI owns the write instead, keyed by scope.

## Acceptance criteria

- [x] `nw digest --pending --json` prints one object with `schema: "nw.digest.v1"` and the
  keys `generated_at`, `scope`, `needs_you`, `fyi`, `counts`, `next_action`, `clocked`,
  `fingerprint`, `prose`.
- [x] Bare `nw digest`, `--week`, `--last` and `--by` output is unchanged; `--pending` with
  `--week`, `--last`, `--by` or a date, and `--prose`/`--refresh`/`--project`/`--json` without
  `--pending`, are usage errors.
- [x] An open live escalation is a `needs_you` item once, with its campaign's park folded into
  it; a campaign parked with a human-owned reason is `needs_you`, with a conductor-owned reason
  `fyi`, both via `queue.park_view`.
- [x] An `in-progress` spec older than `digest.stale_days` with no non-terminal campaign is an
  `fyi` `stale_spec` item (a younger one, or one with a live campaign, is not listed); an open
  idea with an empty Summary is an `fyi` `idea_no_summary` item (one with a Summary is not).
- [x] `next_action` is the first `needs_you` item, else the first `fyi`, else `null`; `clocked`
  sums closed clock hours per spec and omits zero-hour specs.
- [x] For identical inputs and `now`, two `build` calls return identical JSON, and
  `fingerprint` does not change when only `age_s` changes.
- [x] A failing source yields an `errors` entry and the rest of the digest, exit code 0.
- [x] Without `--prose` the model command is never run, with or without a prose cache.
- [x] `--prose` writes `prose.<scope>.json`; a repeat with the same fingerprint and a young cache
  does not call the model; `--refresh`, a changed fingerprint or an expired cache does; a stale
  cache is returned with `stale: true`; a missing or failing command gives `prose: null` (or the
  stale cache) and exit 0.
- [x] `nw digest --pending` writes `last.<scope>.json` atomically; a `--project P` run writes
  `last.P.json` and leaves `last.all.json` byte-identical; `--no-cache` and `build()` write
  nothing; no org, spec, campaign, escalation or mailbox file is written by any digest path.

## Test plan

- **Automated tests.** One new module, `tests/test_digest_pending.py`, with
  `pytestmark = pytest.mark.fast` (SPEC-0490: no TUI, remote or integration imports; it uses the
  temp-config helpers of `tests/test_hub.py` and `tests/test_agentic_e2e.py`). Fixtures: ideas
  (with and without Summary, one with clock entries), specs (young and old `in-progress`), PARKED
  campaigns of each owner, an open escalation bound to one of them, and a fake model command that
  counts invocations in a temp file.
- **Criterion to test map**

| Acceptance criterion | Test (in `tests/test_digest_pending.py`) |
|---|---|
| schema and keys | `test_payload_schema_and_keys` |
| unchanged hours view, usage errors | `test_bare_digest_output_unchanged`, `test_pending_flag_conflicts` |
| escalation fold, park owners | `test_open_escalation_folds_park`, `test_park_owner_classification` (asserts `park_view` is called with `EV.settings(cfg)` and `now`) |
| stale spec, empty Summary | `test_stale_spec_rule`, `test_idea_no_summary_rule` |
| next_action, clocked | `test_next_action_order`, `test_clocked_per_spec` |
| determinism, fingerprint | `test_build_deterministic`, `test_fingerprint_ignores_age` |
| failing source | `test_source_failure_adds_errors_entry` |
| no model without `--prose` | `test_no_model_call_without_prose` (fake command fails the test if run) |
| prose cache | `test_prose_cache_reuse_refresh_and_expiry`, `test_prose_stale_flag`, `test_prose_command_missing_or_failing` |
| cache files and read-only | `test_last_json_written_atomically`, `test_project_run_does_not_overwrite_unscoped_cache`, `test_no_cache_and_build_write_nothing`, `test_digest_writes_only_cache_dir` (snapshots the org, specs, campaign and escalation dirs before and after) |

- `python3 tools/test_tiers.py --check` exits 0 (the one new module carries exactly one
  module-level marker, `pytestmark = pytest.mark.fast`). While iterating run only affected tests:
  `python3 tools/affected_tests.py --run uv run pytest -q`.
- **Manual verification.**
  1. `uv run nw digest --pending --json | python3 -m json.tool` on the real data: the schema,
     classification and `next_action` look right; `ls ~/.cache/nightwright/digest/` (or
     `<cache_dir>/digest/`) shows `last.all.json`.
  2. `uv run nw digest` still prints today's hours.
  3. `uv run nw digest --pending --project Meta-Tools --json`: `last.Meta-Tools.json` appears and
     `last.all.json`'s modification time is unchanged.
  4. `uv run nw digest --pending --prose` once with the real model command; run
     `uv run nw digest --pending --json` again: the paragraph is attached and no model process
     starts (check with `ps` or by setting `digest.prose.command` to a failing script).
- **Regression guard.** `test_bare_digest_output_unchanged` pins the hours view; existing hub,
  escalation and queue tests run under the affected-tests gate; `python3 tools/spec_lint.py`
  exits 0.

### Test record (2026-11-28)

- `uv run pytest -q tests/test_digest_pending.py`: 23 passed (every row of the criterion-to-test
  map above, plus `test_project_scope_filters_campaigns_and_specs` and `test_text_output`).
- `uv run pytest -q tests/test_completion.py tests/test_hub.py tests/test_docs_product_*.py
  tests/test_docs_captures.py` and the other non-agentic tests that mention `digest`: all pass
  (`tests/test_completion.py` required `--project` to carry `C.complete_project`).
- `python3 tools/test_tiers.py --check` exits 0; `python3 tools/spec_lint.py` exits 0.
- Manual 1 and 3 against the real data with `NW_CACHE_DIR=/tmp/nwcache`: `--pending --json`
  printed `nw.digest.v1`; `--pending --project Meta-Tools` wrote `last.Meta-Tools.json` beside
  `last.all.json`. Manual 2 is pinned by `test_bare_digest_output_unchanged` (dispatch of every
  hours-view flag). Manual 4 (the real `claude -p`) was not run: the model command is always a
  fake in the tests, and starting a billed model call was out of scope for the queue run.
- Gate follow-up: the text view printed through `click.echo`, which `tests/test_rich_output_guard.py`
  flags; it now goes through `nightwright.console` (markup and highlight off, so `[29d]` ages
  stay literal). The JSON path reuses the allowlisted `report._dump_json`. Guard, digest and
  completion tests: 72 passed.
- The full suite was left to gating.

### As shipped (2026-11-28)

- `digest.prose.timeout_s` (default 120) bounds the model command; a timeout is a `prose` entry in
  `errors` and leaves `prose` null (or the stale cache). A non-list or empty
  `digest.prose.command` is the same kind of error.
- `errors` is present in the payload only when a source failed; the schema keys listed in the
  first criterion are always present. When `--prose` is not given the cached paragraph is attached
  as `prose` `{text, generated_at, stale, model}`; `last.<scope>.json` is written before the
  prose is attached, so it always holds `prose: null`.
- `idea_no_summary` lists open (not done) ideas that have a non-empty state, no `:SPEC:` and no
  `:HANDED_OFF:`, and whose Summary section is empty (a governed or handed-off idea no longer
  needs one). `stale_spec` and `clocked` read `hub_payload` rows (`internal`, and the idea rows'
  `spec` and `clocked_hours`).
- The campaign list is one unscoped `store.list_campaigns(cfg)` read; PARKED rows are filtered by
  `--project` in Python (`project or INTERNAL_PROJECT`), while the live-campaign test for
  `stale_spec` uses every non-terminal campaign. With `--project` other than the internal project
  the `stale_spec` source is skipped (internal specs belong to it); open escalations are filtered
  on their `project` field.
- `--no-cache` and `--json` etc. outside `--pending` are usage errors, like the other
  `--pending`-only flags. `--refresh` without `--prose` is a usage error.
- Command hints: `nw escalations show`, `nw campaign show`, `nw spec status`, `nw idea show`.

## Rollout / migration

No data migration. The cache lives under `<cache_dir>/digest/` and is safe to delete. When this
spec is `accepted`, the TUI-tab and notifier follow-up specs are written against the schema above
and list SPEC-0605 in `depends_on`.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected automated tests pass; manual steps performed and noted.
- [x] No regressions (affected tests at the close gate; the `nw digest` hours view unchanged).
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` regenerated with `python3 tools/spec_lint.py --write-ledger`;
  `python3 tools/spec_lint.py` exits 0.

## Open questions

- None. `stale_days` 14, `prose.max_age_s` 86400 and `claude -p` for prose are starting values;
  tune them from use.
