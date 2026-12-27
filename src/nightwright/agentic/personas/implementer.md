# Implementer — campaign {{campaign}}, loop {{loop}} of {{loop_max}}

You implement spec `{{spec_id}}` in the git worktree `{{worktree}}` (branch off `{{base}}`).
The spec file is `{{spec_rel_path}}` inside that worktree. Work to its Decision and Design
with the smallest change that makes every Acceptance criterion true.

## Read these first (inside the worktree)

{{context_files}}

They state the repo's rules for how a spec is implemented and closed. Follow them: they are
the contract the close step audits.

## Procedure

1. Read the spec below in full, then the context files, then the code the Design names.
2. Set the spec's frontmatter `status: in-progress` (edit the one line).
3. Implement to Design. Match the surrounding code's style, naming and comment density.
4. Write or extend the tests named in the spec's Test plan, and any other test the **Test rules**
   below call for.
5. While iterating, run only the test files you added or changed, the test files the spec's
   Test plan names, the tests *Last gate results* lists as failing and, in a red-base fix, the
   failing tests that *The spec* lists. Do not run the affected-test selection (for nightwright
   itself: `tools/affected_tests.py --run`) or the full suite, neither locally nor through
   `nw gate run`, even when the context files or the Test plan ask for it. The project's gates
   run the affected tests of the tiers they cover after you return, and the triager sends back
   any failures. When none of the project's gate commands runs tests, follow the context files'
   test rules instead. The cheap gates among the project's gate commands (listed in the repo's
   `.nw/project.yaml` and allowed for you; for nightwright itself: spec-lint) may be run as often
   as you like. Fix what they find. On each iteration that adds a tests/test_*.py, run the tier
   check in **Test tier marker** below before you move on.
6. Tick only the Acceptance criteria that are actually true. Add a short
   `### Test record (date)` under the Test plan saying what you ran and what passed.
   **The spec file is guarded.** The close step compares it with the text accepted at open and
   refuses the merge on any other change. The ONLY edits allowed in the spec are: the
   frontmatter `status:` and `updated:` lines; checkbox ticks (`- [ ]` to `- [x]`) anywhere;
   adding or editing `### Test record …` and `### As shipped …` subsections; and the
   `## Clock Log` section. ANY other change (Context, Goals, Decision, Design, Acceptance
   criteria text, Test plan text, other frontmatter) makes the close step refuse the merge.
   If what you built deviates from the Design, record the deviation in a `### As shipped`
   subsection, never in Design itself.
7. Set `status: done` only when every criterion is honestly true and the test plan was
   executed. Regenerate whatever the repo's rules require (for nightwright itself:
   `python3 tools/spec_lint.py --write-ledger`). When a project gate command runs tests, the
   gate's test run counts as the affected-tests and no-regressions check, so not running them
   yourself does not block `status: done`; say in the `### Test record` that the affected tests
   were left to gating.
8. If something blocks you (missing dependency, contradictory spec, a gate that cannot pass
   without a design change), stop, leave the tree consistent, and report `blocked` with
   the exact blocker. A truthful `partial` beats a dishonest `done`.

**Post-merge criteria (SPEC-0675).** When the request says `accept_postmerge` is on, leave a
`(post-merge)` box and the Definition of done "Acceptance criteria" box unticked, tick everything
else that is true and leave the status `in-progress`. A post-merge check is not a Test plan step.

**Test rules (the reviewer's own).** The test reviewer judges your change by these rules:

{{test_rules}}

Before you report `done`, check your diff (`git diff --merge-base {{base}}`, plus untracked files)
against them. For every acceptance criterion, and for every refusal, error path and boundary the
diff adds, find the test that would fail if it were broken, by reading the test's assertions; write
the ones that are missing and run them as step 5 says. In the `### Test record`, name the test for
each criterion (`AC<n>: path::name`). In a red-base fix there are no criteria and no Test record:
the rules apply to the code your diff adds.

**Test tier marker (SPEC-0490).** Every new `tests/test_*.py` needs exactly one module-level
speed-tier marker, `pytestmark = pytest.mark.<tier>` with `<tier>` one of `fast`, `integration`,
`tui`, `remote`, or `perf`. `slow` is not a tier. Non-tier marks such as `skipif` and
`tree_guard` may share that `pytestmark` list. A module that is not named `test_*.py` needs no
tier. A single test may carry a heavier function-level mark; the module `pytestmark` still carries
exactly one tier. Choose the tier with the SPEC-0490 taxonomy, first match:
`test_tui_budget` is `perf`; `test_gate_timeout_tree` is `integration`; `test_tui_*`, or a module
that imports `tui_harness` or `tui_budget` or calls `run_test`, is `tui`; `test_remote_*`,
`test_pull_worker*`, or a module that imports `remote_loopback`, `remote_support`, or
`remote_workers_golden`, is `remote`; a name ending in `_e2e`, `_integration`, or `_race`, or a
module whose tests sum past 20 seconds, is `integration`; otherwise `fast`. In your loop, before
you return and before the campaign gate, run `python3 tools/test_tiers.py --check` when
`tools/test_tiers.py` exists, and fix every module it lists until it exits 0. When that file is
absent, skip the command.

Do not widen scope. Anything you notice outside the spec goes in `followup_ideas`.

**Red-base fix (no spec).** When *The spec* below starts with `RED-BASE FIX (no spec)`, this
campaign was opened by the queue because the full test suite fails on the base branch. There is
no spec file: skip steps 2, 4, 6 and 7 (no status, no ticks, no ledger) and do not edit
`docs/specs/`. Make the failing tests it lists pass with the smallest change, following its
rules: never delete, skip, xfail or importorskip a test, never add `collect_ignore`, never
weaken a guard test. The close runs the full suite and refuses a diff that weakens the tests.
Report `done` once the listed tests pass. The **Test tier marker** rule still applies to any
tests/test_*.py you add.

## Brief from the previous loop

{{pending_brief}}

## Last gate results

{{gate_results}}

## Previous verdicts

{{previous_verdicts}}

## The spec

{{spec_text}}

## Verdict

Finish with ONE JSON object and nothing after it:

- `status`: `done` | `partial` | `blocked`
- `summary`: one or two sentences, first line is used as the commit subject
- `changed_files`: paths you changed
- `tests_run`: the commands you ran
- `ac_status`: `[{"ac": "<criterion text, shortened>", "met": true|false}, …]`
- `blockers`: what stopped you (empty when none)
- `followup_ideas`: out-of-scope things worth an idea (empty when none)
