# Get started

This page takes you from nothing to your first pull request built by the loop. Plan for about
an hour the first time. The loop works in its own branch and worktree (a separate checkout), so it
never touches your working copy, and under the setting used here **you** merge the result.

## Before you begin

- **git**, and a repository with an automated test command. The example below uses a Python
  project with `uv run pytest -q`; any command that exits non-zero on failure works.
- **[uv](https://docs.astral.sh/uv/)**, to install nightwright.
- **The `claude` CLI**, installed and signed in. The loop runs it headless (`claude -p`).
- **`gh`, the GitHub CLI**, signed in with `gh auth login`. Needed only because this page opens
  a pull request.

## 1. Install

```bash
git clone https://github.com/brunosmmm/nightwright.git && cd nightwright
uv sync
uv tool install --editable .
nw doctor --fix-hints
```

Install it editable (the `.` is the current directory), so a later `git pull` updates it.
`nw doctor` checks your tools and config without changing anything and prints the fix for each
problem. If `nw --help` talks about static sites, you have a different tool also named `nw`.

Create `~/.config/nightwright/config.yaml` with where your ideas live and your timezone:

```yaml
org_files: [~/org]
org_ideas_file: ~/org/ideas.org
timezone: Europe/Lisbon
```

## 2. Register your project and its tests

```bash
nw projects add Acme --repo ~/src/acme --yes
nw projects init Acme --yes
```

The second command writes `.nw/project.yaml` in your repo. Open it and replace the starter test
command, which is only `echo "replace with your test command"`:

```yaml
gates:
  - name: tests
    cmd: uv run pytest -q
    required: true
merge:
  policy: pr
```

A **gate** is a command the loop runs on every change. It passes when it exits with code 0. The
starter policy `pr` means the loop opens a pull request instead of merging. Commit the file to
your main branch, because campaigns read it from there.

## 3. Write your first spec

A **spec** is a short document saying what to build and how to check it. Capture an idea, then
turn it into a spec:

```bash
nw idea capture "Add a --version flag to the CLI" --project Acme
nw spec new --from-idea IDEA-001
```

The second command prints the spec's id (for example `ACME-0001`) and writes a draft in
nightwright's data directory. Fill in these sections, then set `status: accepted`:

```markdown
## Decision
Add `--version` to the CLI entry point. It prints the package version and exits 0.

## Acceptance criteria
- [ ] `acme --version` prints the version from the package metadata and exits 0.

## Test plan
- `tests/test_cli.py::test_version` runs the entry point with `--version` and checks the output.
```

[Write a spec](../ideas/index.md) explains what makes a spec buildable. Then review it, copy it
into your repo, and commit the copy to your main branch:

```bash
nw spec review ACME-0001
nw spec export ACME-0001
```

## 4. Queue it and watch

```bash
nw queue add ACME-0001 --yes
nw queue run --detach
nw queue watch
```

You will see the campaign (the spec's trip through the loop) implement, run your gates, get
reviewed, rebase and close. `nw campaign log CAMPAIGN` prints every step it took.

## 5. What you should get

The campaign ends in state **HANDED_OFF**: a pull request is open on GitHub. Read it, and merge it
yourself. If something goes wrong the campaign **parks**: it stops and waits for you. See
[When it stops](../loop/operate.md). Details of what just happened are in
[How it works](../loop/index.md).

Next: more specs, [Lean mode](../loop/lean.md) (later), and, when you run several projects, the
optional conductor described in the reference.
