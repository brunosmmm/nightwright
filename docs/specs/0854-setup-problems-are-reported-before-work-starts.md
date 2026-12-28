---
id: SPEC-0854
title: Setup problems are reported before work starts
short_title: "Setup problems reported early"
status: done
owner: user
created: 2026-12-28
updated: 2026-12-28
source_idea: IDEA-2070
parent: SPEC-0844
kind: feature
milestone: "M9: agentic workflow"
tags: [onboarding, cli, export]
depends_on: [SPEC-0850]
---

## Context

A new user meets four setup problems late, or with no usable message:

- **Spec review.** Without the `claude` command, `nw spec review` says only
  `spec review of ID failed (see <run folder>)`. The reason is in the run's result text
  (`run_spec_review`, `src/nightwright/agentic/spec_review.py`), which the message drops.
  `backend_preflight.check` passes `claude` without looking (SPEC-0486).
- **No git remote.** A project with `merge.policy: pr` or `draft-pr` and no git remote passes the
  `nw queue add` dry run and `nw doctor`. The campaign then parks when it opens, because
  `_open_start` (`src/nightwright/agentic/queue.py`) cannot fetch the base branch.
- **Export.** `nw spec export` accepts an outbound spec that still is the template: the
  placeholder rule runs only in `nw spec lint`, and only from status `accepted`. After an edit of
  the spec, exporting again is refused until `--force`, even when nobody touched the copy that nw
  wrote (`src/nightwright/export.py`).
- **Doctor.** `agentic.prices` is a failure when no price is configured, so `nw doctor` exits 1
  for a user who never launches a conductor or a steward.

```nw-picture
part: Command line and terminal app
picture: none
```

## Goals / Non-goals

**Goals**
- A failed `nw spec review` says why it failed and what to do next.
- A pull-request project without its git remote is reported by `nw doctor` and by `nw queue add`
  before a campaign exists.
- An unfinished spec is not exported, and exporting again after an edit needs no `--force` while
  nw's copy is as nw wrote it.
- `nw doctor` passes on the simple path.

**Non-goals**
- Checking that a remote is reachable, or that the user may push to it. No command added here uses
  the network.
- A `claude` preflight that holds queue steps.
- The failure messages of other agent runs (order scout, work suggestions).
- Changing which lines `specmeta.first_placeholder` and `tools/spec_lint.py` count as
  placeholders.
- Neutral wording and defaults (IDEA-2069) and the empty dashboard (IDEA-2068).

## Decision

`nw spec review` prints the reason of a failed run and the next step. A project that merges by
pull request and has no such git remote is a `nw doctor` failure and a `nw queue add` refusal.
`nw spec export` refuses an unfinished spec, and overwrites without `--force` a copy that is still
exactly what nw last wrote there. Missing conductor prices are a doctor warning while no price is
configured.

## Design

### Spec review failure (`agentic/spec_review.py`, `run_spec_review`)

The error for a run that timed out, failed or returned a bad verdict becomes:

    spec review of ID <why>: <reason>. Next: <step> (run folder: <dir>)

- `<reason>`: for a run that timed out, `no result within <timeout_s> s`. Otherwise the last
  non-empty lines of `result.result_text`; raw stream JSON is never used. `parse_result`
  (`agentic/runner.py`) puts the tail of stdout there when the stream holds no `result` event, so a
  line that starts with `{` is dropped (a whole event, or one cut at its end), and so is the first
  line of a text that fills the whole tail (`_TAIL_CHARS`, an event cut at its start). When that
  leaves nothing, the last non-empty lines of the run's `stderr.log`, filtered the same way. On one
  line, at most 500 characters. With neither, the message has no `: <reason>` part. A schema
  mismatch keeps its own `<why>` and has no reason part.
- `<step>` when the reason says `claude not found`: "install Claude Code
  (https://docs.anthropic.com/en/docs/claude-code), run `nw doctor`, then `nw spec review ID`".
- `<step>` otherwise: "run `nw doctor`, then `nw spec review ID` again".

The same text reaches a review the runner does for the command (`runner_jobs`), because it is the
exception message. A failed run stores no review, so the repeated command needs no `--force`.

### Missing git remote

A helper in `agentic/project.py`, `missing_remote(root, doc) -> str | None`, returns the remote
name when `merge.policy` is `pr` or `draft-pr` and `git -C root remote get-url <remote>` fails.
The remote is `merge.remote`, else `origin`, as in `_open_start`.

- **`nw queue add`:** every plan that would open a campaign (a spec id, an idea id, each item of a
  batch) refuses, in the dry run and with `--yes`, with no override: "`<Project>` merges by `pr`
  but its repository has no git remote `origin`; add it (`git remote add origin <url>`) or set
  `merge.policy: merge` in `.nw/project.yaml`". Nothing is written.
- **`nw doctor`:** a check `project.<Name>.remote`, emitted only for a project that merges by pull
  request: `ok` when the remote exists, else `fail` with the same two ways out as the fix.
- Existing test fixtures that use a pull-request policy without a remote get a remote.

### Unfinished specs (`specmeta.py`, `export.py`, `outbox_lint.py`)

`specmeta.unfinished(text) -> (line, description) | None` finds, outside fenced blocks:

1. what `first_placeholder` finds, at any status;
2. in any section except `Clock Log` and `Definition of done` (whose prompts a finished spec may
   keep), a paragraph that starts with `<` and a capital letter, ends with `>` and holds a space
   (a template prompt);
3. in `Acceptance criteria`, a task bullet whose only text is `…`.

- `export_spec` raises for an unfinished spec, for every scheme, and names the line. The check is
  on the content, not the status: a finished `draft` exports as before. `--force` exports it and
  prints the finding as a warning.
- `nw spec lint` reports the finding under the code `unfinished`: an error from status `accepted`
  (not repeated where `placeholder` already reports it), a warning before. The command's help,
  which says that a passing spec is one a non-forced export accepts, names the warning.

### Exporting again (`export.py`)

`PROVENANCE.md` already records each export. After a path, its line now holds
`(sha256:<16 hex>)` of what nw wrote there (for a spliced file, of nw's block without trailing
whitespace). The hash is recorded only when the file (or block) on disk equals this export's
render after writing.

A file or block is **nw's unedited copy** when its current hash equals the one in the latest
`PROVENANCE.md` line of the same outbound id that names the path. A latest line with no hash for
the path means it is not.

- `_write_native_spec`, `_write_owned` and `_splice` overwrite nw's unedited copy without
  `--force`, with the new render as it is (status and `updated` from the outbox spec).
- Otherwise they behave as now: a divergent file is refused, and the SPEC-0041 rule still keeps
  the target's `status` and `updated` when the source content is unchanged.
- A copy exported before this change has no hash, so it keeps the old rules until it is written
  once more with a render equal to the file.
- The `nw-export` skill says when `--force` is still needed.

### Conductor prices (`doctor.py`, `check_prices`)

With `agentic.conductor.prices` empty or unset, an unpriced launch model is `warn`, with the
summary saying that prices are needed only to launch a conductor or a steward, and the same `fix`.
With prices configured, a launch model they miss stays `fail`. The launch commands are unchanged.
The sentence on `agentic.prices` in `docs/product/guides/get-started.md` (and in the README if it
has one) says that `nw doctor` warns, and `tests/test_get_started_guide_e2e.py` follows it.

## Alternatives considered

- **A `claude` preflight before the review** — the run already fails at once with the reason; only
  the message lost it.
- **Warn in `nw queue add` for a missing remote** — the campaign would still park when it opens.
- **Refuse to export every `draft`** — a finished draft is not the problem, and the status would
  refuse specs that export today.
- **Compare the copy's body with its `source_content_hash`** — covers only the native scheme and
  misses a status the target changed.
- **Never fail on missing prices** — a user who configured some prices expects the others to be
  checked.

## Acceptance criteria

- [x] With no `claude` to be found, `nw spec review` exits non-zero and its message holds
      `claude not found`, the install step, `nw doctor` and the command to repeat.
- [x] A review run that fails for another reason prints the run's reason when it has one, the next
      step and the run folder; a run that timed out prints `no result within <timeout_s> s` as the
      reason. The message holds no raw stream JSON, and a failure that wrote only to stderr shows
      that text.
- [x] For a `pr` or `draft-pr` project without its remote, `nw queue add` of a spec id and of an
      idea id is refused, as a dry run and with `--yes`, writes nothing, and names both ways out.
      With the remote, or with `merge.policy: merge`, it is accepted as before.
- [x] `nw doctor` reports `project.<Name>.remote` as `fail` for such a project, `ok` when the
      configured remote exists, and emits no such check for a `merge`-policy project.
- [x] `nw spec export` refuses a freshly scaffolded outbound spec, and one with a template prompt
      left in any section except `Clock Log` and `Definition of done`, Design included, writing
      nothing; `--force` exports it with a warning; a finished `draft` spec exports, and so does a
      finished spec that keeps the `Clock Log` and `Definition of done` prompts.
- [x] `nw spec lint` reports `unfinished` as a warning for a `draft` spec and as an error for an
      `accepted` one, unless `placeholder` already reports that line.
- [x] After an edit of the outbox spec, `nw spec export` overwrites nw's unedited copy without
      `--force`, for the native scheme, an owned file and a spliced block.
- [x] A copy whose body or status the target changed is still refused when the source changed, and
      still keeps its `status` when the source did not; a copy with no recorded hash is refused as
      before.
- [x] `nw doctor` exits 0 with `agentic.prices` as `warn` when no price is configured and nothing
      else fails, and fails it when prices are configured and miss a launch model.

## Test plan

- **Automated tests** (all existing modules, which keep their tier markers):
  - `tests/test_spec_review_store.py`: missing `claude` (a `HOME` and `PATH` without it, or a
    runner returning that result), another failure, a timeout whose stdout is a cut event stream,
    a failure that wrote only to stderr.
  - `tests/test_queue_add_links.py`: the remote refusal for spec and idea, dry run and `--yes`;
    accepted with a remote and with the `merge` policy.
  - `tests/test_doctor.py`: `project.<Name>.remote`; prices `warn` and `fail` (update
    `test_exit_codes_warn_only_then_missing_price`).
  - `tests/test_export.py`: unfinished refusal (a leftover Design prompt included), `--force`,
    finished draft, export with only the `Clock Log` and `Definition of done` prompts left;
    re-export over an unedited copy, an edited body, an edited status, a copy with no hash.
  - `tests/test_export_schemes.py`: re-export of an owned file and a spliced block, unedited and
    edited.
  - `tests/test_outbox_lint.py`: the `unfinished` severities.
  - `tests/test_get_started_guide_e2e.py`: the reworded prices sentence; the guide walk still
    passes.
- **Manual verification:** none.
- **Regression guard:** the named test files and the project's gates pass, and
  `python3 tools/spec_lint.py` exits 0.

### Test record (2026-12-28)

`uv run pytest -q -n 4` on `test_spec_review_store`, `test_queue_add_links`, `test_doctor`,
`test_export`, `test_export_schemes`, `test_outbox_lint`, `test_get_started_guide_e2e`,
`test_agentic_e2e` and `test_fit_log`: 379 passed. `python3 tools/spec_lint.py` and
`python3 tools/test_tiers.py --check` pass. The affected tests were left to gating.

After review, with the Open questions rule added: `test_export`, `test_export_schemes`,
`test_fit_log` and `test_outbox_lint`, 160 passed (the leftover prompt of each template is a case
of `test_export_refuses_one_leftover_in_a_section`).

- AC1: `tests/test_spec_review_store.py::test_missing_claude_names_the_reason_and_the_install_step`,
  `::test_launch_error_result_gets_the_install_step`
- AC2: `tests/test_spec_review_store.py::test_failed_review_prints_the_runs_reason`,
  `::test_timed_out_review_prints_the_limit_not_the_cut_stream`,
  `::test_stream_without_a_result_falls_back_to_stderr`,
  `::test_stderr_only_failure_shows_that_text`, `::test_failure_without_any_text_has_no_reason_part`,
  `::test_long_reason_keeps_its_last_500_characters_on_one_line`,
  `::test_schema_mismatch_has_no_reason_part`
- AC3: `tests/test_queue_add_links.py::test_add_without_the_remote_is_refused`,
  `::test_add_refuses_each_item_of_a_batch_without_the_remote`,
  `::test_add_with_the_remote_or_merge_policy_is_accepted`,
  `::test_a_remote_that_cannot_be_asked_counts_as_missing`
- AC4: `tests/test_doctor.py::test_project_remote_fails_without_it_and_is_ok_with_it`,
  `::test_project_remote_is_not_checked_for_a_merge_project`
- AC5: `tests/test_export.py::test_export_refuses_a_fresh_scaffold_and_writes_nothing`,
  `::test_export_refuses_one_leftover_in_a_section`,
  `::test_export_force_writes_an_unfinished_spec_with_a_warning`,
  `::test_export_accepts_a_finished_draft_keeping_clock_log_and_done_prompts`,
  `::test_unfinished_ignores_what_is_not_a_template_prompt`,
  `::test_cli_spec_export_refuses_an_unfinished_spec`
- AC6: `tests/test_outbox_lint.py::test_unfinished_is_a_warning_before_accepted_and_an_error_from_it`,
  `::test_unfinished_is_not_repeated_where_placeholder_reports_the_line`
- AC7: `tests/test_export.py::test_reexport_after_an_edit_overwrites_the_unedited_copy`,
  `tests/test_export_schemes.py::test_reexport_of_an_owned_file_and_a_spliced_block`
- AC8: `tests/test_export.py::test_reexport_refuses_a_copy_the_target_changed_when_the_source_changed`,
  `::test_reexport_keeps_target_status_and_records_no_hash_for_it`,
  `::test_reexport_refuses_a_copy_with_no_recorded_hash`
- AC9: `tests/test_doctor.py::test_exit_codes_warn_only_then_missing_price`

### As shipped

- The `nw queue add` refusal and the doctor fix name the project's configured remote
  (`git remote add <remote> <url>`), not always `origin`.
- One rule was added to `specmeta.unfinished`: the templates' Open questions bullet
  (`- <resolve these before moving to …>`, and the epic template's `- <resolve before …>`) is a
  template prompt, although it starts in lowercase. `first_placeholder` is unchanged.
- No shipped scheme emits a spliced block, so its re-export is tested through a scheme the test
  defines.
- Test fixtures changed because of the new refusals: tests that export a scaffolded spec fill the
  template's prompts first (`tests/outbound_fixtures.py`), and `make_repo` gives a pull-request
  project an `origin`. The guide test follows the reworded prices sentence.

## Rollout / migration

One change, no data migration. Older `PROVENANCE.md` lines stay as they are.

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
