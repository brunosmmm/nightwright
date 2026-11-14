# Full setup walkthrough (nine steps)

!!! note "Reference"
    This is the long operator walkthrough, with a check after every step. For the short first run
    that ends in a pull request, use [Get started](get-started.md).

This guide takes you from nothing to a spec built and merged by the agentic loop. Each step
ends with a **check**, so you know it worked before you move on. Allow about an hour the
first time.

```mermaid
flowchart LR
    S1["1 · Install"] --> S2["2 · Configure"] --> S3["3 · Register<br/>a project"] --> S4["4 · Describe the<br/>project for the loop"]
    S4 --> S5["5 · Capture<br/>an idea"] --> S6["6 · Explore it"] --> S7["7 · Write &<br/>review the spec"] --> S8["8 · Run the loop"] --> S9["9 · Watch it<br/>merge"]
```

## 1 · Install

```bash
git clone https://github.com/brunosmmm/nightwright.git && cd nightwright   # or git@github.com:brunosmmm/nightwright.git
uv sync                                 # creates .venv
uv tool install --editable .            # puts `nw` on your PATH, editable
nw skills install                       # installs /nw-* skills for Claude Code / Cursor
```

!!! check "Check"
    `nw --help` lists `idea`, `spec`, `queue`, `campaign` and `mailbox`. (A different tool on
    PyPI is also called `nw`. If its help talks about static sites, you have the wrong one.)

Install **editable**. The skills, the internal specs, and the agentic runner all run from
this checkout, and a `git pull` (or a merge by the loop) takes effect without reinstalling.

The queue defaults to the `claude` CLI. Cursor personas need the optional `cursor`
extra (`uv sync --extra cursor`) and `CURSOR_API_KEY` in the environment.
Conductor and steward launches still use `cursor-agent` (`cursor-agent login`).
Then `nw queue backend --host cursor --yes` (or `--runner cursor` on `queue add` /
`conductor-launch`).

## 2 · Configure

nightwright keeps its config and data outside the repo (XDG):

| Path | Holds |
|---|---|
| `~/.config/nightwright/config.yaml` | where your org files live, timezone, outbound projects |
| `~/.local/share/nightwright/` | the data dir: campaigns, ledgers, events, mailbox, backups |
| your org dir (e.g. `~/org/`) | `ideas.org`: your ideas, as plain text you own |

Coming from the tool's earlier name, `wt`? Run `nw migrate-from-wt` once. It is a dry run by
default, and `--yes` applies it. It moves `~/.config/wt` and `~/.local/share/wt` here and fixes
the paths in campaign state. Then run `nw skills install` to replace the old `wt-*` skills and
allow rules.

```yaml
# ~/.config/nightwright/config.yaml (minimal)
org_files: [~/org]
org_ideas_file: ~/org/ideas.org
timezone: Europe/Lisbon
```

!!! check "Check"
    `nw idea "hello nightwright"` prints `✓ IDEA-001 …`, and `nw ideas` lists it.

## 3 · Register a project

Ideas and campaigns belong to a **project**, a repository the loop works on. nightwright's own repo
is the built-in project `Meta-Tools`. Register others by path:

```bash
nw projects add Acme --repo ~/src/acme --yes
nw projects                      # every project: topics, outbound, repo
```

!!! check "Check"
    `nw projects` shows `Acme`, with its repo path.

## 4 · Describe the project for the loop

The loop needs to know how to test and merge your code. That lives **in the repo**, in
`.nw/project.yaml`:

```bash
nw projects init Acme            # prints a starter (dry run)
nw projects init Acme --yes      # writes <repo>/.nw/project.yaml
```

```yaml
# <repo>/.nw/project.yaml — what `nw projects init Acme --yes` writes, trimmed
schema: nw.project.v1
project: Acme
base: main
gates:
  - name: tests
    cmd: echo "replace with your test command"
    timeout_s: 1200
    required: true
    when: always               # loop | close | always
merge:
  policy: pr                   # merge | pr | draft-pr
worktrees:
  setup: []                    # e.g. [uv sync], run once in each new worktree
```

Replace the echo command with the project's real test. `policy: pr` (the starter) opens a
pull request and the campaign ends `HANDED_OFF`. Set `policy: merge` if you want a
fast-forward onto main that ends `MERGED`. Commit the file. Campaigns read it from main.
A campaign branch may only raise a gate's `timeout_s`, up to `gate_budget_s`.

!!! check "Check"
    `nw projects config Acme` prints the resolved file with the defaults filled in, and no
    errors.

## 5 · Capture an idea

```bash
nw idea capture "CSV export for the weekly report" --project Acme --kind improvement
```

!!! check "Check"
    `nw next` shows it with a suggested next command.

See [Capture ideas](../ideas/capture.md) for the details.

## 6 · Explore it

Write down what you learn until the idea could be built by someone with no context:

```bash
nw idea summary IDEA-002 --set "Weekly report has no machine-readable export. Add
  'nw report --week --csv': one row per project+topic, hours as decimals. Out of scope:
  XLSX, scheduling."
nw idea questions IDEA-002 --add "Include zero-hour topics?"
nw idea log IDEA-002 --note "report.py builds rows in week_rows; reuse it"
nw idea questions IDEA-002 --resolve 1        # once decided (record the answer in Summary)
```

Or, in an agent session: `/nw-explore IDEA-002`.

!!! check "Check"
    Your answer to "is it ready?" on [Explore](../ideas/explore.md#is-it-ready) is yes.

## 7 · Write and review the spec

```bash
nw spec new --from-idea IDEA-002      # Acme is outbound: writes the data-dir outbox
```

Acme was registered with a repo, so this does not write `docs/specs/` in the Acme checkout.
It writes `ACME-0001-….md` under the nightwright data-dir outbox. The id is `ACME-0001`,
not an internal `SPEC-` id. Fill in the Decision, Design, Acceptance criteria and Test plan, or let an
agent do it with `/nw-new-work IDEA-002`, and set `status: accepted`. Then one review, and
export the portable file into the Acme repo:

```bash
nw spec review ACME-0001              # one review: approve | revise | split
nw spec review ACME-0001 --show       # print the stored verdict; runs nothing
nw spec export ACME-0001              # drop the portable spec into the Acme repo
```

A second `nw spec review` without `--show` or `--force` errors "already reviewed".
`--force` starts another review. It does not admit the spec. An `approve` of the current
text admits it. A `revise` or `split` whose text you then edit is also admitted, without
another review. See [Write a spec the loop can build](../ideas/spec.md) and
[Outbound](outbound.md).

!!! check "Check"
    `nw spec review ACME-0001 --show` says `approve`.

## 8 · Run the loop

```bash
nw queue add ACME-0001                # dry run: shows the plan; export must exist
nw queue add ACME-0001 --yes          # queue it
```

Then start the conductor in Claude Code or Cursor: `/nw-conduct`. It starts the runner
(`nw queue run`) if it isn't running, and watches every event from then on.

Prefer to have nightwright start the conductor session for you? `nw queue conductor-launch`
does (`--runner cursor` for Cursor). A Claude launch exits 1 until `config.yaml` has a price
for the model, for example
`agentic: {conductor: {prices: {"claude-": {input: 3, output: 15}}}}` (dollars per million
tokens, keys are model-name prefixes). Cursor launches skip that table. See
[Operating the loop](../loop/operate-reference.md#launching-the-conductor-and-stewards).

!!! check "Check"
    `nw queue list` shows the campaign, and within a minute it moves from QUEUED to OPENING
    to IMPLEMENTING.

## 9 · Watch it merge

```bash
nw queue watch                        # live dashboard
nw campaign log ACME-0001-… --tail 20 # the story so far
```

You'll see it implement, run your gates, get reviewed, rebase onto main, and re-run the
gates. If it parks, the reason tells you why. See
[when something parks](../loop/operate-reference.md#when-something-parks).

!!! check "Check"
    With the starter's `policy: pr`, the campaign ends `HANDED_OFF` when the pull request
    is open. With `policy: merge`, it ends `MERGED` and `git log` on main shows the
    implementer's commits.

## Where next

- **Make your ideas better inputs:** [Ideas to specs](../ideas/index.md).
- **Understand the machine you just ran:** [How the agentic loop works](../loop/index.md).
- **Track the hours around the work:** [Track time](track-time.md).
