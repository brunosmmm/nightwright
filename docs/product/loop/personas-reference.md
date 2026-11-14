# Personas: full roster

The detailed reference for every builtin persona. For the short list a human needs, read [Personas](personas.md).


A persona is one judgment step of the loop: write code, triage a failing gate, review a
change, collate findings, map acceptance criteria, write a spec or review one, resolve a
rebase conflict, or decide a diverging fix loop. Each persona is a fresh, headless run with
its own budget and wall-clock timeout. It returns one verdict. Code decides what happens
next.

By default a persona runs on `claude -p`. Cursor and Pi are opt-in runners for personas; the
conductor and the steward are interactive sessions, not personas.

## The roster

The twelve builtin personas. The model column is the **balanced** profile, which is the
default. Under lean `tiers` the models differ: the three reviewers and the implementer run on
sonnet (high), the `marshal` tier personas on haiku, and only the one deep adversarial pass on opus. The other profiles change models (see the notes below the table).

| Persona | Runs in | Tier | Default model | Reads | Returns | Edits the worktree |
|---|---|---|---|---|---|---|
| `implementer` | IMPLEMENTING, every loop | judge | sonnet, high | The spec, context files, last gate results, earlier verdicts, the brief from the previous loop | Verdict: `status` (`done`, `partial`, `blocked`) and `summary`. The runner commits the changes | Yes |
| `gate_triager` | TRIAGING, after a required gate fails | marshal | sonnet, medium | Gate results, known flaky tests, what the implementer reported, the brief, the spec | Verdict: `disposition` (`fix`, `retry_gate`, `waive`, `escalate`) and `confidence` | No |
| `conformance_reviewer` | REVIEWING, every loop | judge | opus, high | The spec, gate results, test files touched, the diff against base (up to 1,500 lines), earlier verdicts | Verdict: `pass` or `fix`, `score`, `findings`, `ac_assessment` (met or not, per AC), `fix_brief` | No |
| `test_reviewer` | REVIEWING, every loop (opt-in in `frugal`) | judge | opus, high | The spec, gate results, tests touched (computed from git), the diff, earlier verdicts | Verdict: `verdict`, `score`, `findings`, `coverage_assessment`, `fix_brief` | No |
| `adversarial_reviewer` | REVIEWING, every loop (opt-in in `frugal`). Also the one deep pass of a raised campaign under `tiers` | judge (deep for that pass) | opus, high | The spec (for intent), the diff, changed files, gate summary, earlier verdicts | Verdict: `verdict`, `score`, `findings` with a closed `category` and a `trigger`, `fix_brief` | No |
| `review_marshal` | REVIEWING, before the reviewers of each loop (lean `packet`) | marshal | haiku, medium | The packet that code built (ACs, diff stat, delta, condensed gate results, earlier findings) and its own input | `ac_map`: per AC the hunks, tests and `coverage` (`covered`, `partial`, `none`) | No |
| `findings_collator` | REVIEWING, after every reviewer of a loop has a valid verdict, before routing (lean `collator`) | marshal | haiku, medium | The reviewers' findings, the packet, and the spec's Decision and Design sections | `collated`: per finding its merged ids, `tie` (AC, decision, design, file or none), `scope` (`in` or `out`), `reason`, `severity` | No |
| `review_triager` | REVIEWING, only when the score alone forces a fix and the profile's `review.triager` is on | marshal | sonnet, medium (haiku in `frugal`, where it is off) | The spec and the triage input: score, pass score, the verdicts, and the waivable findings by id | `waive`: a list of `{id, reason}` for `minor` and `nit` findings, and a `note` | No |
| `spec_writer` | SPEC_WRITING, idea campaigns only | judge | sonnet, high | The idea, the epic text if any, the spec template and schema, the pending brief (problems or review findings), and the current spec when revising | Verdict: `status` (`written` or `blocked`) and `spec_path` | Yes (writes the spec file) |
| `spec_reviewer` | SPEC_REVIEW, idea campaigns. Also `nw spec review`, before a spec is admitted | judge | sonnet, high | The schema and rules, the source idea, the spec text | Verdict: `verdict` (`approve`, `revise`, `split`), `size` (`xs` to `xl`), findings | No |
| `conflict_resolver` | CLOSING, when the rebase onto the target conflicts (up to 2 per entry into CLOSING; `merge.resolver: false` opts out) | judge | sonnet, high | The conflicted paths, what the campaign and the target changed in them, the commits that landed and their specs, generated files, the spec | Verdict: `status` (`resolved` or `gave_up`) and `summary`. The runner then checks the result | Yes (performs the rebase) |
| `divergence_triager` | DIVERGENCE_TRIAGE, when the fix rounds stop converging | judge | sonnet, medium | The spec, the divergence input (blockers), the pending brief, the diff, gate results, earlier verdicts | `pick`: `extra_round`, `rework` or `escalate`, with a `why` and the labelled `items` | No |

The personas that code computes rather than the model: the packet (`packet-loop-N.json`,
built before `review_marshal` runs) and the tests-touched list the test reviewer reads.

### Notes on the table

- **Delta reviewers are not extra personas.** Under `packet`, from loop 2, the three reviewers
  above (`conformance_reviewer`, `test_reviewer`, `adversarial_reviewer`) run in delta mode.
  They review only the change since the last loop and see only their own open findings.
- **Who may edit.** Only the implementer, the spec writer and the conflict resolver may edit
  the worktree. Every other persona is read-only: it keeps read, grep, glob and ls, and gets
  no shell or edit tools.
- **Other profiles.** `frugal` uses haiku for `gate_triager` and `review_triager`, sonnet
  for the reviewers and the spec steps, and runs only the conformance reviewer by default.
  `thorough` uses opus for the implementer, the conflict resolver, the reviewers and the spec
  steps, and sonnet for the gate and review triagers. `review_marshal` and `findings_collator`
  are not listed in any profile; code gives them haiku at medium effort in all of them.
- **Declared personas** (a project's own `.nw/personas/` files) are validated and listed by
  `nw personas`, but the queue does not run them yet. Details are in the
  [reference](persona-runs.md#declared-personas).

## What changes under lean mode

Lean mode adds two personas and changes models and sessions. It adds no persona for `tiers`,
`sessions` or `spec_sessions`.

| Flag | Change to the personas |
|---|---|
| `tiers` | No new persona. Models and effort come from the tier, not the profile alias (below) |
| `packet` | `review_marshal` runs before each review loop's reviewers. The reviewers read the packet and, from loop 2, review the delta |
| `collator` | `findings_collator` runs after the reviewers and before routing |
| `sessions` | `implementer`, `conformance_reviewer`, `test_reviewer` and `adversarial_reviewer` resume their session when they can |
| `spec_sessions` | In idea campaigns, `spec_writer` and `spec_reviewer` resume their session |

Under `tiers`, on the Claude backend, each persona's tier sets its model and effort:

| Tier | Model | Effort | Personas (tier as declared) |
|---|---|---|---|
| `marshal` | haiku | medium | `gate_triager`, `review_triager`, `review_marshal`, `findings_collator` |
| `judge` | sonnet | high | every other persona, including the three reviewers |
| `deep` | opus | high | the one extra `adversarial_reviewer` pass of a raised campaign |

A model set for a persona in a user, config or project profile, or a declared persona's own
`model:`, still wins over the tier. The builtin profile's aliases do not. So under `tiers` the
opus reviewers of `balanced` run as sonnet unless a profile sets their model.

For the rules of each flag, see [Lean mode](lean.md). For the review and triage flow, see
[Reviews](reviews.md).
