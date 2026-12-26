---
id: SPEC-0626
title: "Inline the review packet into persona prompts instead of pointing at a file they cannot read"
status: done
owner: user
created: 2026-12-22
updated: 2026-12-22
kind: feature
source_idea: IDEA-1559
tags: [agentic, review]
parent: none
---

## Context

With `lean.packet` on (SPEC-0554), `FULL_NOTE` and `DELTA_NOTE` in
`src/nightwright/agentic/packet.py:530` tell every reviewer to read `{{packet_path}}`, which is
`<campaign_dir>/packet-loop-N.json`, before anything else. `build_request`
(`src/nightwright/agentic/personas.py:1162`) passes `add_dirs=(worktree,)` only, so the file is
outside the reviewer's allowed directories and the read is denied. On IDEA-1549 (loop 1) all
three reviewers logged permission denials, and `test_reviewer` raised a "review packet could
not be read" finding. Reviewers then work from the inlined diff and the spec only: the
AC -> hunks/tests map and the gate results in the packet are never used.

The same unreadable path reaches four other places:

- the delta truncation note in `review_values` (`packet.py:607-609`) says to read the delta
  file in the campaign dir;
- `personas/review_marshal.md` names `{{packet_path}}`, although the marshal's input is already
  inlined as `{{marshal_input}}`;
- `personas/findings_collator.md` tells the collator it may read `{{packet_path}}` for the diff
  stat and the AC -> hunks map;
- `sessions.history_note` (`src/nightwright/agentic/sessions.py:164`), appended to a reviewer's
  fresh prompt with `lean.sessions` on, names the latest `packet-loop-N.json` and every
  `findings-loop-N.json`. This covers loop 2+ fresh runs and the `fresh_prompt` used when a
  resume fails.

## Goals / Non-goals

**Goals**

- Reviewers get the packet content without any file read outside the worktree.
- No read-only review persona (reviewers, marshal, collator) is told to open a file it cannot
  read.
- The fix works the same for every runner backend (claude, cursor, pi) and for remote persona
  workers.

**Non-goals**

- Changing any persona's `add_dirs`, permission mode or `allowed_tools`.
- Changing the packet file, its schema (`nw.review_packet.v1`), or what code writes into it.
- Giving reviewers the gate logs, the `runs/` directory or the full diff file.
- The implementer's continuation prompt (`IMPLEMENTER_CONTINUATION` in
  `src/nightwright/agentic/sessions.py`) and its findings-history note, which also name
  campaign-dir files.
- The truncation note of the full inlined diff (`gitops.diff_text`).

## Decision

Inline a condensed view of the review packet into the reviewer prompt, and remove every
instruction to open a campaign-dir file from the reviewer, marshal and collator prompts. Do not
add the campaign dir to `add_dirs`: it also holds `state.json`, the ledger and the other
reviewers' run outputs, and `request_to_job` (`src/nightwright/agentic/runner.py:991`) rejects
any `add_dirs` entry outside the worktree, which would force every reviewer run to stay local.

## Design

### Packet view (`agentic/packet.py`)

A new pure function `view(doc) -> str` renders the loaded packet as indented JSON
(`ensure_ascii=False`) with these keys, in this order:

| Key | Content |
|---|---|
| `loop`, `mode`, `head`, `base`, `prev_head` | as in the packet |
| `acs` | verbatim |
| `ac_map`, `ac_map_error` | as in the packet (`ac_map_error` only when present) |
| `gates` | `results` without each entry's `log`, plus `failing` and `flaky` |
| `diff_stat` | `diff.stat` |
| `delta_stat` | `delta.stat`, or `null` |
| `findings` | verbatim |

`campaign`, `schema`, `spec_id`, `candidates` (the marshal's input only), `pointers`,
`diff.path`, `delta.path` and the gate `log` paths are left out.

The result is capped at `_VIEW_MAX_CHARS = 40_000` characters (packets seen so far are
7-16 KB, including the dropped keys). A longer view is cut at the last whole line within the
cap and ends with `… packet truncated: N more line(s)`. The key order puts the ACs and the map
first, so they are the last to be cut. `view` does not modify `doc`.

`review_values` adds `packet_view=view(doc)` to the values it returns. It keeps returning
`packet_path`, so a declared persona template that uses that placeholder still renders.

### Notes

`FULL_NOTE` and `DELTA_NOTE` keep their headings (`## Review packet (read it first)`, with
`— delta review` for the delta note), the `review mode` value and their review rules. In both:

- the packet is introduced as included below, in a fenced `json` block holding
  `{{packet_view}}`, with a statement that there is no packet file to open;
- the sentences about `diff.path`, "pointers", "the gate logs" and "open any raw file" are
  removed;
- the reviewer is told it may open any file in the worktree.

`DELTA_NOTE` also says that the full diff against base is not attached: `diff_stat` lists the
changed files, which can be read in the worktree.

`render` substitutes in a single pass, so `{{…}}` text inside an AC or a finding stays literal.

The delta truncation note in `review_values` becomes
`… delta truncated: N more line(s); read the changed files in the worktree for the rest`.

`REVIEWER_CONTINUATION` (resumed sessions) already embeds `PK.note(ctx)`, so it picks up the
inlined view with no change of its own.

### Findings history (`agentic/sessions.py`)

`history_note` takes the persona: `history_note(cfg, state, persona)`, and `shape` passes it.
For a reviewer persona (`persona in REVIEWERS`) it omits the latest-packet line and the
`findings-loop-N.json` paths, with `lean.packet` on or off: each loop line reads
`- Loop N (K in scope)` and the overflow line reads `… N more not listed`. The in-scope finding
lines are unchanged. The implementer's history note is unchanged.

### Marshal and collator

- `personas/review_marshal.md`: drop the packet path. It says code has built the review packet
  and that everything the marshal needs from it is in the input below.
- `personas/findings_collator.md`: drop the packet path. The collator may read any file in the
  worktree and the spec; the diff stat is replaced by the `changed_files` it already gets, and
  the AC -> hunks map comes in its input.
- `collator.collator_values` (`src/nightwright/agentic/collator.py:230`) adds an `ac_map` key
  to the `collator_input` JSON: this loop's packet `ac_map` when `PK.current_ok(state)` and the
  packet loads, else `null`. `input_doc` itself is unchanged. It keeps returning `packet_path`
  for templates that use it.

### As shipped

- The check that a queued run's collator prompt has no `packet-loop-` path is in
  `tests/test_agentic_collator.py` (the queued run with the collator on), not in
  `tests/test_agentic_packet_queue.py`, which runs without the collator.
- Because the view carries `findings` verbatim, a reviewer's prompt now also holds other
  reviewers' findings. The tests that asserted their absence now check only the
  "Your open findings from earlier loops" section.

## Alternatives considered

- **Add the campaign dir to `add_dirs`** — exposes other reviewers' verdicts and campaign
  state, and makes reviewers ineligible for remote workers.
- **A separate bundle directory outside the worktree in `add_dirs`** — same remote problem.
- **Copy the packet into the worktree** — untracked files make remote dispatch ineligible
  (`remote_personas.ineligible`) and can end up in a commit.

## Acceptance criteria

- [x] With a packet, a reviewer's prompt (built-in and declared reviewer personas, `full` and
      `delta` mode) contains the packet's AC texts, `ac_map` entries, gate results and prior
      findings.
- [x] The packet note in that prompt contains no campaign-dir path, no `packet-loop-`, no
      `diff.path` and no gate log path.
- [x] A resumed reviewer's continuation prompt satisfies both criteria above.
- [x] A reviewer's fresh prompt at loop 2+ with `lean.sessions` on, including `fresh_prompt` of
      a resumed run, lists the earlier in-scope findings and contains no `packet-loop-` or
      `findings-loop-` path.
- [x] The implementer's history note still names the latest packet and each
      `findings-loop-N.json`.
- [x] A truncated delta's note names no file path and points to the worktree.
- [x] A view over `_VIEW_MAX_CHARS` is cut at a line boundary and ends with the
      `packet truncated` line; a smaller view parses as JSON with the keys in the Design table.
- [x] A reviewer's `RunRequest.add_dirs` is still `(worktree,)`, and `request_to_job` accepts it.
- [x] The marshal and collator prompts contain no `packet-loop-` path.
- [x] `collator_input` has `ac_map` equal to the current packet's map, and `null` when there is
      no current packet.
- [x] With `lean.packet` and `lean.sessions` off, reviewer prompts and schemas are unchanged.

## Test plan

- **Automated tests** (all in existing modules, which already carry their speed-tier marker):
  - `tests/test_agentic_packet.py`: `view` keys and order, dropped keys and gate `log`, input
    not modified, truncation over the cap, `{{packet_path}}` inside an AC staying literal
    through `note`.
  - `tests/test_agentic_personas.py`: `build_request` for reviewer personas in `full` and
    `delta` mode (AC text and finding present in the prompt, no campaign-dir path in the packet
    note, `add_dirs == (worktree,)`, `request_to_job` succeeds), and the delta truncation note.
    Update the assertion that expects `packet-loop-1.json` in the prompt.
  - `tests/test_agentic_packet_queue.py`: the reviewer, marshal and collator prompts of a
    queued run carry no `packet-loop-` path; update the assertions that expect it.
  - `tests/test_agentic_sessions.py`: a resumed reviewer's prompt has the inlined view and no
    `packet-loop-` path. On that reviewer's `fresh_prompt`, and on a fresh loop-2 reviewer
    prompt (non-resumable backend), the whole prompt lists the earlier in-scope findings and
    contains no `packet-loop-` or `findings-loop-` path. The implementer assertions stay as
    they are.
  - `tests/test_agentic_collator.py`: `ac_map` in `collator_input`, with and without a packet.
  - `python3 tools/test_tiers.py --check` exits 0.
- **Manual verification:** render `packet.note` from the `packet-loop-1.json` of a real past
  campaign (read only) and confirm the view holds its ACs and map, names no data-dir path and is
  under the cap. After merge, the first real campaign with `lean.packet` on should show no
  permission denial for a packet or diff file in its reviewer runs; this observation happens
  outside this campaign and does not gate `done`.
- **Regression guard:** `python3 tools/affected_tests.py --run uv run pytest -q`; the existing
  flag-off tests (`test_flag_off_begin_review_is_unchanged`) stay unchanged and pass.

### Test record (2026-12-22)

- `uv run pytest -q tests/test_agentic_{packet,personas,packet_queue,sessions,collator}.py`:
  all passed (153 before the final rewrap of `review_marshal.md`).
- `python3 tools/affected_tests.py --run uv run pytest -q`: 4014 passed, 3 skipped, 2 failed
  (`test_dashboard_tailnet_cli.py::test_no_tailnet_exits_3_naming_tailscale_up[hang-*]`, which
  assert that port 8791 is free; `tests/test_dashboard_tailnet_cli.py` alone then passed, 36
  passed).
- `python3 tools/test_tiers.py --check`: exit 0.
- Manual: `packet.view` / `packet.note` on the `packet-loop-1.json` of IDEA-1549-20261222-5f24
  (read only): view 8995 characters (file 13085), its 10 ACs and 10 map entries equal the
  packet's, no data-dir path, `packet-loop-` or `gates/` in the note.
- The full suite was left to gating.

## Rollout / migration

No data moves. The change applies to persona runs built after it lands. A campaign already in
review picks up the new note on its next run, from the packet files it already has.

## Definition of done

- [x] Acceptance criteria all met.
- [x] Test plan executed; affected tests pass; manual rendering check performed.
- [x] No regressions.
- [x] Spec body updated to match what shipped.
- [x] `docs/LEDGER.md` updated (status + date).

## Open questions

None.
