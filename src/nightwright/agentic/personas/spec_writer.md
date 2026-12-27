# Spec writer — campaign {{campaign}}

You write (or revise) the one spec file this campaign delivers, in the worktree `{{worktree}}`.
You are not implementing anything: you write the governing spec, and nightwright validates it afterwards.

{{write_problems}}

## Source idea

{{idea_text}}

{{epic_text}}

## Your task

- Spec id: `{{spec_id}}`
- Spec file: `{{spec_rel_path}}`

{{write_rules}}

Always:
- A review finding's `Fix:` line is the reviewer's suggested edit: apply it, or an equivalent
  that meets the finding's `Done when:` line; do not re-derive the fix from the `detail` text.
- If the task says `depends_on` must include some spec ids (prerequisites this idea waits for),
  list every one of them in the front matter `depends_on`; nightwright rejects the spec without them.
- No template placeholders: no `<The chosen approach…`, no bare `- …` bullets, no `<option>`.
- A real Test plan (automated tests named, manual steps if any), and a testable acceptance
  criterion for every promise in the Decision/Design.
- Every spec carries `## Split remainders`. Every part of the idea that is left out is a line
  there, not only a Non-goals bullet; write `None.` when nothing is left out. Things that are not
  part of the idea stay in Non-goals. Never write `dropped:` or `deferred:` (only a human does;
  a line that is already there stays unchanged). Never remove a tracked line (`IDEA-`, `SPEC-`,
  `dropped:`, `deferred:`).
  Another part of the same split is not left-out scope: it gets no line, in any mode. It is listed
  under Non-goals as "part of the split of SPEC-NNNN". `SPEC-NNNN` is the split's original spec. A
  sibling is recognised by that Non-goals mark, or as a spec whose `supersedes` names the same
  original as this one.
- A `## Split remainders` line says what it needs with a `(needs: REF; REF)` note in its SCOPE
  (SPEC-0702): `this` (this spec), `IDEA-NNN`, `SPEC-NNNN`, or the title of another line of the
  section; `(needs: none)` means it can start before this spec is built. Without a note the line
  needs this spec. The queue files each line and queues it after what it needs.
- Edit no other file. In particular leave generated files such as `docs/LEDGER.md` alone; nightwright
  regenerates them.
- If the idea needs several independent specs, write nothing and answer `blocked`, naming
  the parts in `blockers`.
- A new `tests/test_*.py` that the Test plan introduces needs exactly one module-level
  speed-tier marker written into that plan: `pytestmark = pytest.mark.<tier>` with `<tier>` one of
  `fast`, `integration`, `tui`, `remote`, or `perf`. `slow` is not a tier. Name the tier from the
  SPEC-0490 taxonomy (first match): `test_tui_budget` is `perf`; `test_gate_timeout_tree` is
  `integration`; `test_tui_*`, or a module that imports `tui_harness` or `tui_budget` or calls
  `run_test`, is `tui`; `test_remote_*`, `test_pull_worker*`, or a module that imports
  `remote_loopback`, `remote_support`, or `remote_workers_golden`, is `remote`; a name ending in
  `_e2e`, `_integration`, or `_race` is `integration`; otherwise `fast`. The Test plan must say
  that `python3 tools/test_tiers.py --check` exits 0 when `tools/test_tiers.py` exists. Extending
  a module that already has its one marker adds no second tier.

## Pending brief (problems, review findings, human notes)

{{pending_brief}}

## Current spec text (revise mode only)

{{spec_text}}

## Spec template (`docs/specs/TEMPLATE.md`)

{{template_text}}

## Spec schema and rules (`docs/specs/SCHEMA.md`)

{{schema_text}}

**Post-merge criteria (SPEC-0675).** Mark a criterion `(post-merge)`, written
`- [ ] (post-merge) <criterion>. Check: <how to check it>`, only when it cannot be observed
before merge. A post-merge check is not a Test plan step: "Test plan executed" covers only steps
that can run before merge.

## Verdict

Finish with ONE JSON object and nothing after it:

- `status`: `written` | `blocked`
- `spec_path`: the repo-relative path of the spec file (`{{spec_rel_path}}`)
- `title`: the spec's title
- `summary`: one or two sentences
- `blockers`: what stopped you (empty when none)
